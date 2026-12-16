#!/usr/bin/env python3
"""Bridgebot service. Runs in the chatbot's own Python environment, on this
machine only. The website's Flask app forwards questions here.

  cd thesis_rag && .venv/bin/python bridgebot_server.py
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent.planner import run_planner  # noqa: E402
from config import AGENT_MODEL, OLLAMA_BASE_URL, WRITER_MODEL  # noqa: E402
from search import search  # noqa: E402

logger = logging.getLogger("bridgebot")
logging.getLogger("chromadb").setLevel(logging.CRITICAL)
PORT = int(os.environ.get("BRIDGEBOT_PORT", "8770"))
MAX_QUESTION = 500
WAIT_S = 60
LOG = Path(__file__).resolve().parent / "agent" / "run_log.jsonl"
_ONE_AT_A_TIME = threading.Lock()


def model_ready() -> bool:
    try:
        with urllib.request.urlopen(OLLAMA_BASE_URL.rstrip("/") + "/api/tags", timeout=3) as r:
            return {AGENT_MODEL, WRITER_MODEL} <= {m.get("name") for m in json.loads(r.read()).get("models", [])}
    except Exception:
        return False


def clean_history(raw) -> list:
    turns = []
    for turn in raw if isinstance(raw, list) else []:
        if isinstance(turn, dict) and turn.get("role") in {"user", "assistant"} and isinstance(turn.get("content"), str):
            turns.append({"role": turn["role"], "content": turn["content"][:MAX_QUESTION]})
    return turns[-4:]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        logger.info(fmt, *args)

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path != "/health":
            return self._send(404, {"error": "not found"})
        ready = model_ready()
        self._send(200 if ready else 503, {"ready": ready, "planner": AGENT_MODEL, "writer": WRITER_MODEL})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/ask":
            return self._send(404, {"error": "not found"})
        size = int(self.headers.get("Content-Length") or 0)
        if size > 20000:
            return self._send(413, {"error": "Request is too large."})
        try:
            payload = json.loads(self.rfile.read(size) or b"{}")
            question = payload["question"].strip()
        except Exception:
            return self._send(400, {"error": "Send a question."})
        if not question or len(question) > MAX_QUESTION:
            return self._send(400, {"error": f"Questions must be 1 to {MAX_QUESTION} characters."})
        if not _ONE_AT_A_TIME.acquire(timeout=WAIT_S):
            return self._send(503, {"error": "Bridgebot is busy. Try again in a minute."})
        try:
            result = run_planner(question, clean_history(payload.get("history")))
        except Exception:
            logger.exception("question failed")
            return self._send(500, {"error": "Bridgebot could not answer that."})
        finally:
            _ONE_AT_A_TIME.release()
        # Speed, tokens, tools and errors for each question.
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(result, default=str) + "\n")
        if result["error"]:
            logger.error("%s", result["error"])
            return self._send(502, {"error": "The language model did not respond. Try again."})
        self._send(200, {"answer": result["answer"], "sources": result["sources"], "seconds": result["latency_s"]})


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        search("strain gauge", 1)  # load the index and reranker before the first question
    except Exception:
        logger.exception("thesis search did not load")
    logger.info("Bridgebot on 127.0.0.1:%s planning with %s, writing with %s", PORT, AGENT_MODEL, WRITER_MODEL)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
