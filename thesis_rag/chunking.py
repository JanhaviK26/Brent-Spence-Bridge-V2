"""Splits each thesis section into overlapping chunks of about 300 words."""
from __future__ import annotations

import hashlib
import re
from typing import List

from config import CHUNK_OVERLAP_WORDS, CHUNK_SIZE_WORDS


def join_pdf_breaks(text: str) -> str:
    """Make a PDF line break read as one phrase.

    A hyphen at the end of a line is a broken word ("in-\\njected" → "injected").
    Any other break becomes a space.
    """
    raw = re.sub(r"-\s*\n\s*(?=[a-z])", "", text.replace("­", ""))
    return " ".join(raw.split())


def _windows(words: List[str]) -> List[str]:
    chunks = []
    for start in range(0, len(words), CHUNK_SIZE_WORDS - CHUNK_OVERLAP_WORDS):
        chunks.append(" ".join(words[start : start + CHUNK_SIZE_WORDS]))
        if start + CHUNK_SIZE_WORDS >= len(words):
            break
    return chunks


def chunks_from_section(unit: dict) -> List[dict]:
    text = join_pdf_breaks(unit["text"])
    headings = {name: unit[name] for name in ("chapter", "section", "subsection", "source_file")}
    key = "|".join([unit["chapter"], unit["section"], unit["subsection"], text[:400]])
    parent_id = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return [
        {"child_id": f"{parent_id}:{i}", "parent_id": parent_id, "text": chunk, "parent_text": text, **headings, "child_index": i}
        for i, chunk in enumerate(_windows(text.split()))
    ]
