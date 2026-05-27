# Confluence Q&A Agent

Simple Flask web app that answers natural-language questions using content from a Confluence workspace, with Claude Sonnet 4.6 as the LLM.

## How it works

1. Browser POSTs a question to `/ask`.
2. App calls Confluence's CQL search API for the top 5 matching pages.
3. App fetches each page's HTML body and strips it to plain text.
4. App sends the question + page excerpts to Claude with a system prompt that constrains the model to answer only from the provided content.
5. App returns Claude's answer plus the source page list to the browser.

No vector store, no pre-indexing — search happens at query time against live Confluence content.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# edit .env and fill in:
#   CONFLUENCE_BASE_URL  e.g. https://yourcompany.atlassian.net/wiki
#   CONFLUENCE_EMAIL     account email used to mint the API token
#   CONFLUENCE_API_TOKEN https://id.atlassian.com/manage-profile/security/api-tokens
#   ANTHROPIC_API_KEY    https://console.anthropic.com/

python app.py
# open http://127.0.0.1:5000
```

## Files

- `app.py` — Flask app (`/` serves UI, `/ask` handles Q&A).
- `confluence.py` — Confluence REST client (search + fetch + HTML→text).
- `claude_client.py` — Builds the prompt and calls Claude Sonnet 4.6.
- `templates/index.html` — Single-page UI (vanilla JS, no build step).
- `requirements.txt` — Python deps.
- `.env` — The app env vars.

## Limitations

- **Local-dev only.** No auth, debug mode on. Don't expose to the internet as written.
- **No conversation memory.** Each `/ask` is independent.
- **Retrieval quality is bounded by Confluence's `siteSearch` operator.** If answers feel off, the upgrade path is pre-indexing pages with embeddings.
- **Page bodies are truncated to ~4000 chars each** before being sent to Claude. Long pages may lose detail toward the end.
