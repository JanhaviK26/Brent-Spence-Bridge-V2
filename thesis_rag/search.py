"""Finds the thesis chunks that answer a question.

Vector search and keyword search each pick 20 chunks, reciprocal rank fusion
merges them, and a small cross-encoder orders the top 20. If the cross-encoder
cannot load, the vector order is used.
"""
from __future__ import annotations

import json
import logging
import os
import re
from functools import lru_cache
from typing import Any, Dict, List

os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

import chromadb
from llama_index.embeddings.ollama import OllamaEmbedding
from rank_bm25 import BM25Okapi

from config import CHROMA_DIR, COLLECTION_NAME, EMBED_MODEL, OLLAMA_BASE_URL, PARENT_STORE_PATH, RERANK_MODEL

logger = logging.getLogger("bridgebot")
POOL = 20
_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "by",
    "is", "are", "was", "were", "be", "this", "that", "it", "as", "at", "from",
    "about", "what", "how", "does", "do", "did", "into", "than", "then", "its",
    "their", "using", "used", "between", "which", "when", "where", "who",
}


def _tokenize(text: str) -> List[str]:
    return [tok for tok in _TOKEN.findall(text.lower()) if tok not in _STOP and len(tok) > 1]


def _rows(documents, metadatas) -> List[Dict[str, str]]:
    return [{"child_id": meta["child_id"], "parent_id": meta["parent_id"], "text": doc} for doc, meta in zip(documents, metadatas)]


@lru_cache(maxsize=1)
def _index():
    """The vector store, every chunk, the keyword index and the section headings."""
    collection = chromadb.PersistentClient(path=str(CHROMA_DIR)).get_collection(COLLECTION_NAME)
    stored = collection.get(include=["documents", "metadatas"])
    chunks = _rows(stored["documents"], stored["metadatas"])
    sections = json.loads(PARENT_STORE_PATH.read_text(encoding="utf-8"))
    return collection, chunks, BM25Okapi([_tokenize(c["text"]) for c in chunks]), sections


@lru_cache(maxsize=1)
def _reranker():
    try:
        from sentence_transformers import CrossEncoder

        return CrossEncoder(RERANK_MODEL)
    except Exception as exc:
        logger.warning("Reranker did not load (%s). Using vector search only.", exc)
        return None


def _by_meaning(query: str) -> List[Dict[str, str]]:
    vector = OllamaEmbedding(model_name=EMBED_MODEL, base_url=OLLAMA_BASE_URL).get_query_embedding(query)
    found = _index()[0].query(query_embeddings=[vector], n_results=POOL, include=["documents", "metadatas"])
    return _rows(found["documents"][0], found["metadatas"][0])


def _by_keyword(query: str) -> List[Dict[str, str]]:
    _, chunks, bm25, _ = _index()
    scores = bm25.get_scores(_tokenize(query))
    order = sorted(range(len(chunks)), key=lambda i: float(scores[i]), reverse=True)
    return [chunks[i] for i in order[:POOL] if scores[i] > 0]


def _merge(*rankings) -> List[Dict[str, str]]:
    """Reciprocal rank fusion: each list adds 1 / (60 + rank)."""
    scores: Dict[str, float] = {}
    rows: Dict[str, Dict[str, str]] = {}
    for ranking in rankings:
        for rank, row in enumerate(ranking, start=1):
            scores[row["child_id"]] = scores.get(row["child_id"], 0.0) + 1.0 / (60 + rank)
            rows.setdefault(row["child_id"], row)
    return [rows[cid] for cid in sorted(scores, key=scores.get, reverse=True)]


def search(query: str, k: int = 5) -> List[Dict[str, Any]]:
    """The best chunk from each of the k best thesis sections."""
    hits = _by_meaning(query)
    reranker = _reranker()
    if reranker is not None:
        hits = _merge(hits, _by_keyword(query))[:POOL]
        scores = reranker.predict([(query, hit["text"][:2000]) for hit in hits])
        hits = [hit for _, hit in sorted(zip(scores, hits), key=lambda pair: float(pair[0]), reverse=True)]
    sections = _index()[3]
    passages: Dict[str, Dict[str, Any]] = {}
    for hit in hits:
        if len(passages) >= k:
            break
        if hit["parent_id"] not in passages:
            section = sections.get(hit["parent_id"], {})
            heading = " › ".join(section[name] for name in ("chapter", "section", "subsection") if section.get(name))
            passages[hit["parent_id"]] = {"child_id": hit["child_id"], "heading": heading, "text": hit["text"]}
    return list(passages.values())
