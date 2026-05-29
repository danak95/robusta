import logging
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv(Path(__file__).resolve().parent / ".env", override=True)

from claude_client import answer_question as answer_question_rest
from claude_client_mcp import answer_question as answer_question_mcp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("confluence-agent")

app = Flask(__name__)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/ask", methods=["POST"])
def ask():
    body = request.get_json(silent=True) or {}
    question = (body.get("question") or "").strip()
    backend = (body.get("backend") or "rest").strip().lower()
    if not question:
        return jsonify({"error": "Missing 'question' in request body."}), 400
    if backend not in ("rest", "mcp"):
        return jsonify({"error": f"Unknown backend {backend!r}; expected 'rest' or 'mcp'."}), 400

    log.info("/ask backend=%s question=%s", backend, question[:80])
    started = time.monotonic()

    try:
        if backend == "mcp":
            answer, pages = answer_question_mcp(question)
        else:
            answer, pages = answer_question_rest(question)
    except Exception as e:
        log.exception("ask failed")
        return jsonify({"error": str(e), "backend": backend}), 500

    elapsed_ms = int((time.monotonic() - started) * 1000)
    log.info("backend=%s retrieved=%d elapsed=%dms", backend, len(pages), elapsed_ms)
    sources = [{"title": p["title"], "url": p["url"]} for p in pages]
    return jsonify({
        "answer": answer,
        "sources": sources,
        "backend": backend,
        "elapsed_ms": elapsed_ms,
    })


if __name__ == "__main__":
    for var in ("CONFLUENCE_BASE_URL", "CONFLUENCE_EMAIL", "CONFLUENCE_API_TOKEN", "ANTHROPIC_API_KEY"):
        if not os.environ.get(var):
            log.warning("env var %s is not set — requests will fail", var)
    app.run(host="127.0.0.1", port=5000, debug=True)
