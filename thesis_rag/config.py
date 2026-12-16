"""Bridgebot settings. Every model runs in the local Ollama; there are no cloud keys."""
from __future__ import annotations

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent

# The thesis PDF that ingest.py indexes. Absolute, or relative to the repo root.
THESIS_PDF = os.environ.get("THESIS_PDF", "").strip()

STORAGE_DIR = Path(os.environ.get("THESIS_RAG_STORAGE", PACKAGE_DIR / "storage"))
CHROMA_DIR = STORAGE_DIR / "chroma"
PARENT_STORE_PATH = STORAGE_DIR / "parents.json"
COLLECTION_NAME = "thesis_children"

# The 3B model plans. The 7B writes thesis explanations: on the eight
# development questions it got 8 right, the 3B got 5.
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
AGENT_MODEL = os.environ.get("AGENT_MODEL", "").strip() or "llama3.2:3b"
WRITER_MODEL = os.environ.get("WRITER_MODEL", "").strip() or "qwen2.5:7b"
EMBED_MODEL = "nomic-embed-text"
RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
AGENT_NUM_CTX = int(os.environ.get("AGENT_NUM_CTX", "8192"))

# Thesis chunks, in words.
CHUNK_SIZE_WORDS = 300
CHUNK_OVERLAP_WORDS = 60
# Small batches, so a laptop does not run out of memory.
EMBED_BATCH_SIZE = 8

# Chapters left out of the index.
SKIP_CHAPTER_SUBSTRINGS = (
    "bibliography",
    "references",
    "acknowledgement",
    "acknowledgment",
    "table of contents",
    "list of figures",
    "list of tables",
)
# Whole-line headings where a chapter is cut. Not matched inside a paragraph.
EXCLUDED_SECTION_TITLES = (
    "references",
    "bibliography",
    "chapter a",
    "crbasic data-acquisition program",
)

# Rule-based risk score. Each weight is applied to a 0–1 component.
# ratio: min(peak_test_mse / threshold, 3) / 3
# persistence: min(flagged windows, 4) / 4
# neighbors: min(other B27 sensors with a flagged window overlapping the requested dates, 3) / 3
# construction: 1 when a chart event overlaps those dates and at least one window is flagged, else 0
# A missing component is reported as "insufficient data" and dropped from the average.
RISK_WEIGHTS = {
    "ratio": 0.40,
    "persistence": 0.25,
    "neighbors": 0.20,
    "construction": 0.15,
}
RISK_HIGH = 0.66
RISK_MEDIUM = 0.33
