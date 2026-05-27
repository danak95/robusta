import logging
import os
from typing import TypedDict

import requests
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)


class Page(TypedDict):
    id: str
    title: str
    url: str
    text: str


PAGE_TEXT_CHAR_LIMIT = 4000


def _auth() -> tuple[str, str]:
    return os.environ["CONFLUENCE_EMAIL"], os.environ["CONFLUENCE_API_TOKEN"]


def _base_url() -> str:
    return os.environ["CONFLUENCE_BASE_URL"].rstrip("/")


def search_pages(query: str, limit: int = 5) -> list[dict]:
    safe_query = query.replace('"', "")
    cql = f'(text ~ "{safe_query}" OR title ~ "{safe_query}") AND type = "page"'
    log.info("Confluence CQL: %s", cql)
    resp = requests.get(
        f"{_base_url()}/rest/api/search",
        params={"cql": cql, "limit": limit},
        auth=_auth(),
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()
    log.info("Confluence search returned %d results", len(data.get("results", [])))

    hits = []
    for r in data.get("results", []):
        content = r.get("content") or {}
        page_id = content.get("id")
        title = content.get("title")
        rel_url = r.get("url", "")
        if not page_id or not title:
            continue
        hits.append({
            "id": page_id,
            "title": title,
            "url": f"{_base_url()}{rel_url}" if rel_url.startswith("/") else rel_url,
        })
    return hits


def fetch_page_text(page_id: str) -> str:
    resp = requests.get(
        f"{_base_url()}/rest/api/content/{page_id}",
        params={"expand": "body.storage"},
        auth=_auth(),
        timeout=15,
    )
    resp.raise_for_status()
    html = resp.json().get("body", {}).get("storage", {}).get("value", "")
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    if len(text) > PAGE_TEXT_CHAR_LIMIT:
        text = text[:PAGE_TEXT_CHAR_LIMIT] + "…"
    return text


def fetch_page(page_id: str) -> Page | None:
    """Fetch one page's metadata and body. Returns None if not found."""
    resp = requests.get(
        f"{_base_url()}/rest/api/content/{page_id}",
        params={"expand": "body.storage"},
        auth=_auth(),
        timeout=15,
    )
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()
    html = (data.get("body") or {}).get("storage", {}).get("value", "")
    text = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    if len(text) > PAGE_TEXT_CHAR_LIMIT:
        text = text[:PAGE_TEXT_CHAR_LIMIT] + "…"
    webui = ((data.get("_links") or {}).get("webui")) or ""
    base = _base_url()
    url = f"{base}{webui}" if webui.startswith("/") else webui
    return {"id": data["id"], "title": data["title"], "url": url, "text": text}


def browse_page_titles(start: int = 0, limit: int = 50) -> tuple[list[dict], int]:
    """Paginated list of page titles + ids. Returns (page_summaries, next_start_or_-1)."""
    resp = requests.get(
        f"{_base_url()}/rest/api/content",
        params={"type": "page", "start": start, "limit": limit},
        auth=_auth(),
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    batch = data.get("results", [])
    summaries = [
        {"id": p["id"], "title": p["title"]}
        for p in batch
        if p.get("id") and p.get("title")
    ]
    has_more = len(batch) == limit and "next" in (data.get("_links") or {})
    next_start = start + limit if has_more else -1
    log.info("browse_page_titles start=%d → %d titles (next_start=%d)", start, len(summaries), next_start)
    return summaries, next_start


def search_and_fetch(query: str, limit: int = 5) -> list[Page]:
    hits = search_pages(query, limit=limit)
    pages: list[Page] = []
    for h in hits:
        try:
            text = fetch_page_text(h["id"])
        except requests.RequestException:
            continue
        pages.append({"id": h["id"], "title": h["title"], "url": h["url"], "text": text})
    return pages
