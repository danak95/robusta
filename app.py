import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv(Path(__file__).resolve().parent / ".env", override=True)

from claude_client import answer_question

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
    if not question:
        return jsonify({"error": "Missing 'question' in request body."}), 400

    try:
        answer, pages = answer_question(question)
        log.info("agent retrieved %d unique pages for question: %s", len(pages), question[:80])
        sources = [{"title": p["title"], "url": p["url"]} for p in pages]
        return jsonify({"answer": answer, "sources": sources})
    except Exception as e:
        log.exception("ask failed")
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    for var in ("CONFLUENCE_BASE_URL", "CONFLUENCE_EMAIL", "CONFLUENCE_API_TOKEN", "ANTHROPIC_API_KEY"):
        if not os.environ.get(var):
            log.warning("env var %s is not set — requests will fail", var)
    app.run(host="127.0.0.1", port=5000, debug=True)
