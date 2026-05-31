# Confluence Q&A Agent

Simple Flask web app that answers natural-language questions using content from a Confluence workspace, with Claude Sonnet 4.6 as the LLM. The UI exposes two backends — **REST** and **MCP** — selectable via a radio button on the page.

## Two backends

### REST (custom tools)

The app hand-rolls three tools (`search_confluence`, `browse_page_titles`, `read_page`) that wrap Confluence's REST API and registers them with the Anthropic SDK's `beta_tool` runner. Claude drives the agent loop; we just provide the implementations. See [claude_client.py](claude_client.py) and [confluence.py](confluence.py).

### MCP (official Atlassian server)

This backend connects to Atlassian's hosted MCP server at `https://mcp.atlassian.com/v1/mcp`, which exposes ~39 tools across Confluence, Jira, and Compass. See [claude_client_mcp.py](claude_client_mcp.py).

**Why it's wired up this way.** The natural fit would be Anthropic's [MCP Connector](https://docs.claude.com/en/api/agent-sdk/mcp) — Claude calls the MCP server directly, server-side, and we never touch it. But this project routes Claude calls through OpenRouter, and OpenRouter doesn't implement the MCP Connector. The way out is to stop using the Anthropic Connector and instead run an MCP client *locally* (in this Flask process) that talks to `mcp.atlassian.com` directly, then expose its tools as ordinary Anthropic tools to the model through OpenRouter:

1. Open a streamable-HTTP MCP session to `mcp.atlassian.com/v1/mcp` from the Flask process.
2. `list_tools()` to discover what the server publishes.
3. Pass each tool through to `messages.create(..., tools=[...])` as a plain Anthropic tool dict.
4. Run the agent loop ourselves: each `tool_use` block from Claude is dispatched to the MCP server via `call_tool`, and the result is appended as a `tool_result` until `stop_reason == "end_turn"`.

**OAuth gotcha.** Atlassian's Remote MCP runs its own OAuth 2.1 issuer at `cf.mcp.atlassian.com` — tokens minted by the standard 3LO flow against `auth.atlassian.com` are accepted at `initialize()` but fail every tool call with a misleading generic error. The fix is to use the MCP Python SDK's `OAuthClientProvider` (RFC 7591 Dynamic Client Registration + PKCE), which targets the correct issuer. See [mcp_auth.py](mcp_auth.py). On first request a browser tab opens for Atlassian consent; the client registration + refresh token are cached in `.mcp_oauth.json` for subsequent runs.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# edit .env and fill in:
#   CONFLUENCE_BASE_URL  e.g. https://yourcompany.atlassian.net/wiki
#   CONFLUENCE_EMAIL     account email used to mint the API token
#   CONFLUENCE_API_TOKEN https://id.atlassian.com/manage-profile/security/api-tokens
#   ANTHROPIC_API_KEY    https://console.anthropic.com/  (or OpenRouter key + ANTHROPIC_BASE_URL)

python app.py
# open http://127.0.0.1:5000
```

The MCP backend needs no additional setup — picking the MCP radio button on the first ask triggers the browser-based OAuth flow.

## Files

- [app.py](app.py) — Flask app (`/` serves UI, `/ask` handles Q&A, dispatches to REST or MCP backend).
- [confluence.py](confluence.py) — Confluence REST client (search + fetch + HTML→text).
- [claude_client.py](claude_client.py) — REST backend: builds the prompt and calls Claude Sonnet 4.6 with custom tools.
- [claude_client_mcp.py](claude_client_mcp.py) — MCP backend: agent loop bridging Anthropic tool use ↔ Atlassian MCP server.
- [mcp_auth.py](mcp_auth.py) — OAuth 2.1 client for Atlassian MCP (DCR + PKCE, file-backed token cache).
- [templates/index.html](templates/index.html) — Single-page UI (vanilla JS, no build step).
- [requirements.txt](requirements.txt) — Python deps.
- `.env` — App env vars.
- `.mcp_oauth.json` — auto-generated OAuth client + token cache for the MCP backend.
- `.mcp_cache.json` — auto-generated cache of the Atlassian cloudId (avoids re-fetching on every question). Safe to delete to force a refresh.

## Limitations

- **Local-dev only.** No auth, debug mode on. Don't expose to the internet as written.
- **No conversation memory.** Each `/ask` is independent.
- **Retrieval quality (REST) is bounded by Confluence's `siteSearch` operator.** If answers feel off, the upgrade path is pre-indexing pages with embeddings.
- **Page bodies are truncated to ~4000 chars each** before being sent to Claude. Long pages may lose detail toward the end.
