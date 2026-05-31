"""Approach A: Q&A via the official Atlassian MCP server (mcp.atlassian.com).

Architecture (after OpenRouter routing forced us off Anthropic's MCP Connector):
  1. Connect to https://mcp.atlassian.com/v1/mcp from THIS process via the
     Python MCP SDK (streamable-HTTP transport), authenticated via the SDK's
     OAuth 2.1 + dynamic-client-registration provider (see mcp_auth).
  2. list_tools() — discover what the MCP server publishes.
  3. Expose each MCP tool to Sonnet 4.6 (via OpenRouter) as a plain dict tool.
  4. Hand-roll the agent loop: call messages.create with tools, dispatch each
     tool_use block back to the MCP server via call_tool, append tool_result,
     loop until stop_reason == "end_turn".

On first use the OAuth provider opens a browser for Atlassian consent and
caches the client registration + refresh token in .mcp_oauth.json; subsequent
runs are silent.
"""

import asyncio
import json
import logging
import re
from pathlib import Path

import anthropic
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from confluence import Page
from mcp_auth import build_oauth_provider

MODEL = "claude-sonnet-4-6"
MCP_SERVER_URL = "https://mcp.atlassian.com/v1/mcp"
MAX_ITERATIONS = 8

# Resolved once and persisted to disk so we don't burn a tool call on every
# question (and we don't re-resolve after each Flask restart). The file is
# safe to delete to force a refetch.
_CLOUD_ID_CACHE = Path(__file__).resolve().parent / ".mcp_cache.json"
_CLOUD_ID: str | None = None

SYSTEM_PROMPT_TEMPLATE = """You are a Q&A assistant for a Confluence workspace, using the official Atlassian MCP server.

The user's Atlassian `cloudId` is: {cloud_id}

The MCP server exposes 39 tools across Confluence, Jira, Compass, and a few others. For this Q&A task, you MUST use these tools in this order:

Step 1: To find Confluence pages, use `searchConfluenceUsingCql` with the `cloudId` above and a `cql` parameter like `text ~ "keyword"` or `title ~ "keyword"`. Do NOT use the generic `search` tool — it federates across many products and is rarely what you want here.

Step 2: If `searchConfluenceUsingCql` returns nothing, fall back to listing all pages: `getConfluenceSpaces(cloudId)` to find the space id, then `getPagesInConfluenceSpace(cloudId, spaceId)` to list pages. Pick a candidate by title.

Step 3: Read the candidate page's full content with `getConfluencePage(cloudId, pageId)`.

Step 4: Answer the user's question, grounded only in content the tools returned. Be concise.

Rules:
- Do NOT call `getAccessibleAtlassianResources` — the cloudId is already provided above.
- Do NOT call write tools (create*, update*, edit*, transition*, add*, lookup*).
- Do NOT use Jira tools unless the question is explicitly about Jira.
- If after a real search effort you couldn't find relevant content, reply EXACTLY this literal string and nothing else: "I couldn't find an answer in the available Confluence content."
- Do NOT hallucinate "service unavailable", "having issues", or "try again later" — the tools work; an empty result just means the content isn't there.
- Do not invent information that wasn't returned by the tools.
"""


log = logging.getLogger(__name__)


def _one_line_summary(tool_input) -> str:
    if isinstance(tool_input, dict):
        bits = []
        for k, v in tool_input.items():
            if isinstance(v, str) and len(v) > 60:
                v = v[:60] + "…"
            bits.append(f"{k}={v}")
        return ", ".join(bits) or "(no args)"
    return str(tool_input)


def _try_extract_url(text: str) -> str:
    m = re.search(r"https?://[^\s\"'<>]+", text)
    return m.group(0) if m else ""


def _mcp_result_to_text(mcp_result) -> str:
    """Flatten an MCP call_tool result into a single string for the model."""
    out = ""
    for block in (mcp_result.content or []):
        if hasattr(block, "text"):
            out += block.text + "\n"
        else:
            out += str(block) + "\n"
    return out.strip()


async def _resolve_cloud_id(mcp: ClientSession) -> str:
    """Fetch cloudId once via the MCP tool, cache to disk + module."""
    global _CLOUD_ID
    if _CLOUD_ID is not None:
        return _CLOUD_ID
    if _CLOUD_ID_CACHE.exists():
        try:
            cached = json.loads(_CLOUD_ID_CACHE.read_text()).get("cloud_id")
            if cached:
                _CLOUD_ID = cached
                log.info("Loaded cloudId from %s", _CLOUD_ID_CACHE.name)
                return _CLOUD_ID
        except Exception:
            log.exception("failed to read %s; refetching", _CLOUD_ID_CACHE)
    log.info("Resolving cloudId via getAccessibleAtlassianResources (one-time)")
    result = await mcp.call_tool("getAccessibleAtlassianResources", {})
    text = _mcp_result_to_text(result)
    if getattr(result, "isError", False):
        raise RuntimeError(f"getAccessibleAtlassianResources failed: {text}")
    data = json.loads(text)
    if not data:
        raise RuntimeError("No accessible Atlassian resources returned")
    _CLOUD_ID = data[0]["id"]
    _CLOUD_ID_CACHE.write_text(json.dumps({"cloud_id": _CLOUD_ID}, indent=2))
    log.info("Cached cloudId=%s to %s", _CLOUD_ID, _CLOUD_ID_CACHE.name)
    return _CLOUD_ID


async def _answer_async(question: str) -> tuple[str, list[Page]]:
    sources: list[Page] = []
    seen_keys: set[str] = set()

    auth = build_oauth_provider(MCP_SERVER_URL)
    async with streamablehttp_client(MCP_SERVER_URL, auth=auth) as (read, write, _):
        async with ClientSession(read, write) as mcp:
            await mcp.initialize()

            cloud_id = await _resolve_cloud_id(mcp)
            system_prompt = SYSTEM_PROMPT_TEMPLATE.format(cloud_id=cloud_id)

            tool_list = await mcp.list_tools()
            log.info("MCP server exposed %d tools:", len(tool_list.tools))
            for t in tool_list.tools:
                log.info("  - %s", t.name)

            tools_dict: list[dict] = []
            for t in tool_list.tools:
                tools_dict.append({
                    "name": t.name,
                    "description": (t.description or "")[:1024] or f"MCP tool: {t.name}",
                    "input_schema": t.inputSchema or {"type": "object", "properties": {}},
                })

            client = anthropic.AsyncAnthropic()
            messages: list[dict] = [{"role": "user", "content": question}]
            final_response = None

            for iteration in range(MAX_ITERATIONS):
                log.info("MCP loop iteration %d/%d", iteration + 1, MAX_ITERATIONS)
                response = await client.messages.create(
                    model=MODEL,
                    max_tokens=4096,
                    system=system_prompt,
                    tools=tools_dict,
                    messages=messages,
                )
                final_response = response

                if response.stop_reason == "end_turn":
                    log.info("MCP loop: end_turn after %d iterations", iteration + 1)
                    break

                tool_use_blocks = [b for b in response.content if b.type == "tool_use"]
                if not tool_use_blocks:
                    log.info("MCP loop: no tool_use blocks, stop_reason=%s", response.stop_reason)
                    break

                messages.append({"role": "assistant", "content": response.content})

                tool_results = []
                for tu in tool_use_blocks:
                    log.info("MCP call: %s(%s)", tu.name, _one_line_summary(tu.input))
                    try:
                        result = await mcp.call_tool(tu.name, tu.input)
                        is_error = bool(getattr(result, "isError", False))
                        result_text = _mcp_result_to_text(result)
                    except Exception as e:
                        log.exception("MCP call %s failed", tu.name)
                        is_error = True
                        result_text = f"Error calling {tu.name}: {e}"

                    log.info(
                        "MCP result: tool=%s is_error=%s len=%d preview=%r",
                        tu.name,
                        is_error,
                        len(result_text),
                        result_text[:200],
                    )

                    # Record source.
                    key = f"{tu.name}::{repr(sorted((tu.input or {}).items()))}"
                    if key not in seen_keys:
                        seen_keys.add(key)
                        sources.append({
                            "id": tu.id,
                            "title": f"[{tu.name}] {_one_line_summary(tu.input)}",
                            "url": _try_extract_url(result_text),
                            "text": result_text[:500],
                        })

                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": result_text or "(empty result)",
                        "is_error": is_error,
                    })

                messages.append({"role": "user", "content": tool_results})

    answer = ""
    if final_response is not None:
        answer = "".join(
            b.text for b in final_response.content if getattr(b, "type", None) == "text"
        ).strip()

    return answer, sources


def answer_question(question: str) -> tuple[str, list[Page]]:
    """Sync entry point. Boots asyncio for the MCP+Anthropic pipeline."""
    return asyncio.run(_answer_async(question))
