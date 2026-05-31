"""One-off benchmark script: run both REST and MCP backends on the same
questions, capture latency / tokens / tool calls / answer, save to bench.json.

Run: .venv/bin/python bench.py
"""
import asyncio
import json
import logging
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env", override=True)

import anthropic
from anthropic.resources.messages import Messages, AsyncMessages
from anthropic.resources.beta.messages.messages import (
    Messages as BetaMessages,
    AsyncMessages as AsyncBetaMessages,
)

# Patch the SDK to record every (input_tokens, output_tokens, tool_calls).
_per_request_log: list[dict] = []


def _record_response(resp):
    usage = getattr(resp, "usage", None)
    tools = [b.name for b in getattr(resp, "content", []) if getattr(b, "type", None) == "tool_use"]
    _per_request_log.append({
        "input_tokens": getattr(usage, "input_tokens", 0) if usage else 0,
        "output_tokens": getattr(usage, "output_tokens", 0) if usage else 0,
        "tools_called": tools,
    })


# Patch at the _post level so we catch tool_runner (which calls _post directly,
# bypassing .create). The response is a Pydantic Message with usage + content.
from anthropic._base_client import SyncAPIClient, AsyncAPIClient

_orig_sync_post = SyncAPIClient.post
_orig_async_post = AsyncAPIClient.post


def _sync_post(self, *a, **kw):
    resp = _orig_sync_post(self, *a, **kw)
    if hasattr(resp, "usage") and hasattr(resp, "content"):
        _record_response(resp)
    return resp


async def _async_post(self, *a, **kw):
    resp = await _orig_async_post(self, *a, **kw)
    if hasattr(resp, "usage") and hasattr(resp, "content"):
        _record_response(resp)
    return resp


SyncAPIClient.post = _sync_post
AsyncAPIClient.post = _async_post


# The same patching works for the beta tool_runner since it sits on top of
# the same Messages.create — every iteration produces a response we'll log.

logging.basicConfig(level=logging.WARNING)  # keep output quiet

from claude_client import answer_question as answer_rest
from claude_client_mcp import answer_question as answer_mcp


QUESTIONS = [
    "What color is the dog?",
    "What color is the cat?",
    "What animals are documented in this workspace and what do they look like?",
    "What templates are available in this workspace?",
]


def run_one(backend: str, fn, question: str) -> dict:
    _per_request_log.clear()
    started = time.monotonic()
    err = None
    try:
        answer, pages = fn(question)
    except Exception as e:
        answer, pages = "", []
        err = repr(e)
    elapsed_ms = int((time.monotonic() - started) * 1000)

    total_in = sum(r["input_tokens"] for r in _per_request_log)
    total_out = sum(r["output_tokens"] for r in _per_request_log)
    all_tools: list[str] = []
    for r in _per_request_log:
        all_tools.extend(r["tools_called"])

    return {
        "backend": backend,
        "question": question,
        "elapsed_ms": elapsed_ms,
        "input_tokens": total_in,
        "output_tokens": total_out,
        "llm_round_trips": len(_per_request_log),
        "tool_calls": all_tools,
        "page_titles": [p["title"] for p in pages],
        "answer": answer,
        "error": err,
    }


def main():
    results: list[dict] = []
    for q in QUESTIONS:
        for backend, fn in [("rest", answer_rest), ("mcp", answer_mcp)]:
            print(f"--- {backend.upper()}: {q!r}")
            r = run_one(backend, fn, q)
            print(f"   elapsed={r['elapsed_ms']}ms tokens={r['input_tokens']}in/{r['output_tokens']}out trips={r['llm_round_trips']} tools={r['tool_calls']}")
            if r["error"]:
                print(f"   ERROR: {r['error']}")
            results.append(r)

    out = Path("bench.json")
    out.write_text(json.dumps(results, indent=2))
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
