#!/usr/bin/env python3
"""Builds Bridgebot's thesis index. Run once, and again if the thesis changes.

  cd thesis_rag && THESIS_PDF=/path/to/thesis.pdf .venv/bin/python ingest.py
"""
from __future__ import annotations

import json
import os

os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

import chromadb
from llama_index.core import Document, StorageContext, VectorStoreIndex
from llama_index.embeddings.ollama import OllamaEmbedding
from llama_index.vector_stores.chroma import ChromaVectorStore

from chunking import chunks_from_section
from config import CHROMA_DIR, COLLECTION_NAME, EMBED_BATCH_SIZE, EMBED_MODEL, OLLAMA_BASE_URL, PARENT_STORE_PATH
from pdf_parse import find_thesis_pdf, load_pdf_units

_METADATA = ("child_id", "parent_id", "chapter", "section", "subsection", "source_file", "child_index")


def save_sections(chunks: list) -> int:
    sections = {}
    for chunk in chunks:
        sections.setdefault(
            chunk["parent_id"],
            {"text": chunk["parent_text"], **{name: chunk[name] for name in ("chapter", "section", "subsection", "source_file")}},
        )
    PARENT_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    PARENT_STORE_PATH.write_text(json.dumps(sections, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(sections)


def save_vectors(chunks: list) -> None:
    embed = OllamaEmbedding(model_name=EMBED_MODEL, base_url=OLLAMA_BASE_URL, embed_batch_size=EMBED_BATCH_SIZE)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    if COLLECTION_NAME in [getattr(c, "name", c) for c in client.list_collections()]:
        client.delete_collection(COLLECTION_NAME)
    collection = client.create_collection(COLLECTION_NAME, metadata={"hnsw:space": "cosine"})
    documents = [
        Document(text=chunk["text"], metadata={name: chunk[name] for name in _METADATA}, excluded_embed_metadata_keys=list(_METADATA))
        for chunk in chunks
    ]
    storage = StorageContext.from_defaults(vector_store=ChromaVectorStore(chroma_collection=collection))
    VectorStoreIndex.from_documents(documents, storage_context=storage, embed_model=embed, show_progress=True)


def main() -> None:
    pdf = find_thesis_pdf()
    if pdf is None:
        raise SystemExit("Set THESIS_PDF to the thesis file, then run ingest.py again.")
    chunks = [chunk for unit in load_pdf_units(pdf) for chunk in chunks_from_section(unit)]
    if not chunks:
        raise SystemExit(f"No text found in {pdf.name}.")
    # Vectors first: if Ollama is down this stops before the section file changes.
    save_vectors(chunks)
    print(f"{pdf.name}: {save_sections(chunks)} sections, {len(chunks)} chunks indexed")


if __name__ == "__main__":
    main()
