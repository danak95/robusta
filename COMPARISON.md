# Approach A (Official Atlassian MCP) vs Approach B (Custom REST Tools)

Both backends answer Confluence questions using Claude Sonnet 4.6. Approach A relies on the official Atlassian MCP server (`mcp.atlassian.com/v1/mcp`) via Anthropic's MCP Connector. Approach B is the custom REST integration with three handwritten tools (`search_confluence`, `browse_page_titles`, `read_page`).

> **Status:** this document is the framing + axes. The "Findings" sections under each axis are filled in once both backends have been exercised on real questions. Until then they read `(pending real run)`.

## Setup for Approach A — what the user has to do

1. Register an OAuth 2.0 integration at https://developer.atlassian.com/console/myapps/.
   - Add Confluence read scopes: `read:confluence-content.all`, `read:confluence-space.summary`, `read:confluence-content.summary`, `read:me`, `offline_access`.
   - Add callback URL: `http://localhost:8765/callback`.
   - Copy Client ID and Client Secret.
2. Put `ATLASSIAN_OAUTH_CLIENT_ID` and `ATLASSIAN_OAUTH_CLIENT_SECRET` into `.env`.
3. Run `python get_mcp_token.py`. Browser opens, click Accept. Script prints an access token.
4. Paste the token into `.env` as `ATLASSIAN_OAUTH_TOKEN`. **Repeat every ~1 hour** — Atlassian access tokens expire.

Compare to Approach B: paste one long-lived `CONFLUENCE_API_TOKEN` into `.env`. Done.

## How they're wired in code

| | Approach A (MCP) | Approach B (REST) |
|---|---|---|
| Local code per request | One call: `client.beta.messages.create(mcp_servers=..., tools=[{"type": "mcp_toolset"}])` | Tool runner loop over three Python functions |
| Tool execution | Anthropic-side (it talks to mcp.atlassian.com directly) | Client-side (our process makes HTTPS calls to Confluence) |
| Tool definitions | Discovered at request time from the MCP server | Hardcoded in `claude_client.py` |
| Dependencies | `anthropic` only | `anthropic` + `requests` + `beautifulsoup4` |

## Test questions

Run the same four questions through both backends and capture the result. These are the same questions used to debug Part 1, picked because they previously exposed weak spots in CQL search.

| # | Question | Why it's interesting |
|---|---|---|
| 1 | What's written in the Cat page? | Exact-title lookup. In Part 1, CQL search returned 0 — REST recovered via `browse_page_titles`. Does MCP have an equivalent fallback? |
| 2 | What pages exist in the workspace? | Enumeration question. Tests whether MCP exposes a "list all pages" tool. |
| 3 | Summarize everything about animals. | Semantic phrasing, no concrete keyword. Pure retrieval-quality test. |
| 4 | What's in the Dog page? | Sanity check; should behave like #1. |

### Run log template (one block per question per backend)

```
Q: "<question>"
Backend: <rest|mcp>
elapsed_ms: ___
Tool calls (in order):
  1. <tool_name>(<input_summary>) → <hit_count or result summary>
  2. ...
Final answer:
  <quoted>
```

## Comparison axes

### 1. Setup & auth
- **REST:** 1 API token from id.atlassian.com, never expires unless revoked.
- **MCP:** Register OAuth app, paste client id + secret, run the helper script, browser dance, paste token, *do it again in an hour*. Even setting up the helper script is more code than the entire REST credential path.
- *Finding:* (pending real run)

### 2. Tool surface
- **REST:** 3 tools, focused, schema written by us.
- **MCP:** Whatever the official server publishes. Expected to include Jira tools and write tools (create-page, delete) we don't want exposed for a Q&A task. The system prompt asks Claude to avoid them; the MCP Connector also supports an explicit `default_config.enabled: false` + per-tool allowlist for hard enforcement.
- Every request includes all available tool schemas → input-token cost grows with the surface.
- *Finding:* (pending real run — record the input-token count on a small question and the tools Claude actually called)

### 3. Search quality
- **REST:** We saw CQL search return 0 for a real page ("Cat") because the index hadn't caught up. The system handled it because we exposed `browse_page_titles` as a fallback.
- **MCP:** Likely uses the same CQL internally; whether it has a non-search escape hatch is the key question.
- *Finding:* (pending real run on question #1 — does MCP recover, and how?)

### 4. Output processing
- **REST:** HTML stripped to plain text via BeautifulSoup, truncated to 4000 chars per page before sending to Claude.
- **MCP:** Returns whatever the official server returns. If it's Confluence Storage Format XHTML, that wastes tokens and bleeds quality into the answer.
- *Finding:* (pending real run — log the first 500 chars of a `mcp_tool_result` content block)

### 5. Latency
- **REST:** Multiple round trips from our process (1 Anthropic call → N tool calls → 1 final Anthropic call), all visible in our logs.
- **MCP:** From our side, one Anthropic call. But Anthropic still has to talk to mcp.atlassian.com internally, which means upstream round trips we can't see or tune.
- *Finding:* (pending real run — compare `elapsed_ms` field across the four test questions)

### 6. Token cost
- **REST:** Three small tool schemas. Page bodies truncated by us before they hit context.
- **MCP:** Large tool list embedded on every request. Raw tool outputs that may include XHTML markup.
- *Finding:* (pending real run — compare `usage.input_tokens` from a single-question response on both backends)

### 7. Customizability & control
- **REST:** We own the tool surface end-to-end. To add features (e.g. "search only within a specific space") we just add code.
- **MCP:** We accept what the server exposes. Configuration is limited to allowlist/denylist + per-tool toggles.

### 8. Failure modes
| Failure | REST | MCP |
|---|---|---|
| Bad credentials | 401 from Confluence on the next REST call; ours to handle | 401 from Anthropic relaying upstream; we map it to "expired token, rerun helper" |
| Token expired | N/A (long-lived) | Every ~1 hour |
| Search returns 0 | Agent falls back to `browse_page_titles` | Depends entirely on what the MCP server offers |
| MCP server outage | N/A | Whole flow is dead; nothing to fall back on |

## Where we expect the official MCP server to fall short

Hypotheses to confirm with real runs:

1. **No exposed "list-all-pages" / browse-by-title path.** REST's `browse_page_titles` is the only reason "What's on the Cat page?" worked when CQL search had indexing lag. If MCP doesn't ship an equivalent, MCP will simply fail that question.
2. **Raw output without truncation.** Each `mcp_tool_result` is whatever the server emits. With many long pages, context fills up fast.
3. **Brittle auth.** 1-hour token + OAuth-app registration + helper script is much more user-hostile than a long-lived API token.
4. **Tool sprawl.** A general-purpose Atlassian MCP server has to expose Jira + Confluence + writes. For a focused Q&A use case, that's noise the model has to ignore and tokens we pay for every request.

## Where MCP wins

To stay honest:

1. **Less code for new server integrations.** Adding Jira read support to MCP is "Claude already has the tools"; in REST it'd be another `jira.py` of our own.
2. **Tool discovery.** The model gets to see what's available without us hand-maintaining a tool list.
3. **One vendor's auth.** OAuth is messier than an API token, but if you're already using OAuth for other Atlassian access, no extra credential to manage.

## Conclusion

(filled in after real-run findings — but the working hypothesis is that for a narrow, end-user-grade Confluence Q&A use case, the custom REST integration produces measurably better answers because we own retrieval-quality decisions like the search→browse fallback and HTML stripping. The official MCP server is a faster start for broad Atlassian integration, but its tool surface and output shape are tuned for a different audience.)
