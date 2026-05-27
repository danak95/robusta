import logging

import anthropic
from anthropic import beta_tool

from confluence import (
    Page,
    browse_page_titles as _browse_page_titles,
    fetch_page,
    search_and_fetch,
)

MODEL = "claude-sonnet-4-6"

SYSTEM_PROMPT = """You are a Q&A assistant for a Confluence workspace.

You have three tools:

1. `search_confluence(query)` — keyword search across page titles and bodies (CQL). Best first attempt for questions with concrete keywords. Use specific terms (entity names, technical concepts), not full sentences. Note: Confluence's search index can lag for newly created pages, so empty results don't necessarily mean the content doesn't exist.

2. `browse_page_titles(start)` — paginated list of all page titles + ids in the workspace (50 per call). Use this when `search_confluence` returns nothing useful, when the question references a page by name ("what's on the Cat page?"), or when the question is about what exists in the workspace. Returns a `next_start` cursor; pass it back to get the next page of titles. Don't browse forever — 2–3 pages of titles is usually enough.

3. `read_page(page_id)` — fetches the full body of one page by id. Use this after `browse_page_titles` to read pages whose titles match the question.

Strategy:
- If the question names a specific page, start with `browse_page_titles` to find its id, then `read_page`.
- Otherwise, start with `search_confluence`. If it returns 0 or irrelevant results, fall back to `browse_page_titles`.
- Don't loop indefinitely. 4 tool calls total is a reasonable cap.

Then answer:
- Ground your answer only in content the tools returned.
- Be concise. End with a "Sources used:" line listing the page titles.
- If you couldn't find relevant content after a reasonable search, reply exactly: "I couldn't find an answer in the available Confluence content."
- Don't invent information that wasn't returned by the tools.
"""


log = logging.getLogger(__name__)
_client: anthropic.Anthropic | None = None


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def answer_question(question: str) -> tuple[str, list[Page]]:
    """Run the agent loop and return (final_answer, deduped_pages_retrieved)."""
    collected: list[Page] = []

    @beta_tool
    def search_confluence(query: str) -> str:
        """Search the Confluence workspace by keyword (CQL).

        Args:
            query: Keywords to search for. Use specific terms, not full sentences.
        """
        log.info("search_confluence(query=%r)", query)
        pages = search_and_fetch(query, limit=5)
        collected.extend(pages)
        if not pages:
            return "No pages matched that query."
        parts = []
        for p in pages:
            parts.append(f"[Page id={p['id']} title={p['title']!r}]\n{p['text']}")
        return "\n\n".join(parts)

    @beta_tool
    def browse_page_titles(start: int = 0) -> str:
        """List page titles + ids in the workspace, paginated (50 per call).

        Args:
            start: Cursor offset. Use 0 for the first page; use the returned
                `next_start` value for subsequent calls.
        """
        summaries, next_start = _browse_page_titles(start=start, limit=50)
        if not summaries:
            return "No pages found at this offset."
        lines = [f"  id={s['id']}  title={s['title']!r}" for s in summaries]
        suffix = (
            f"\n\nMore pages available. Call again with start={next_start}."
            if next_start >= 0
            else "\n\nNo more pages."
        )
        return f"Pages (starting at {start}):\n" + "\n".join(lines) + suffix

    @beta_tool
    def read_page(page_id: str) -> str:
        """Fetch the full body of one page by its id.

        Args:
            page_id: The numeric page id (returned by browse_page_titles or search_confluence).
        """
        log.info("read_page(page_id=%r)", page_id)
        page = fetch_page(page_id)
        if page is None:
            return f"Page {page_id} not found."
        collected.append(page)
        return f"[Page id={page['id']} title={page['title']!r}]\n{page['text']}"

    runner = _get_client().beta.messages.tool_runner(
        model=MODEL,
        max_tokens=4096,
        system=SYSTEM_PROMPT,
        tools=[search_confluence, browse_page_titles, read_page],
        messages=[{"role": "user", "content": question}],
    )

    final_message = None
    for message in runner:
        final_message = message

    answer = ""
    if final_message is not None:
        answer = "".join(b.text for b in final_message.content if b.type == "text").strip()

    seen: set[str] = set()
    unique: list[Page] = []
    for p in collected:
        if p["id"] not in seen:
            seen.add(p["id"])
            unique.append(p)

    return answer, unique
