"""Reads the thesis PDF and splits it on its chapter and section headings.

Skips acknowledgements, the contents pages and the references.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional, Tuple

from config import (
    EXCLUDED_SECTION_TITLES,
    REPO_ROOT,
    SKIP_CHAPTER_SUBSTRINGS,
    THESIS_PDF,
)

_CHAPTER_LINE = re.compile(
    r"(?m)^(?:Chapter\s+(\d+)\s*\n([^\n]+)|(\d+)\s+([A-Z][A-Z0-9 ,/\-]{6,})\s*$)"
)
_SECTION_LINE = re.compile(
    r"(?m)^(\d+\.\d+(?:\.\d+)?)\s+([A-Z][^\n]{2,90})$"
)
_SKIP_HEAD = re.compile(r"^(Figure|Table|Contents|Abstract)\b", re.I)
_CAPTION_OR_TOC = re.compile(r"(?i)\b(figure|table)\b|\.{4,}")


def _skip_title(title: str) -> bool:
    t = (title or "").strip().lower()
    return any(s in t for s in SKIP_CHAPTER_SUBSTRINGS)


def find_thesis_pdf() -> Optional[Path]:
    """The file THESIS_PDF points to, or None."""
    if not THESIS_PDF:
        return None
    path = REPO_ROOT / Path(THESIS_PDF).expanduser()
    return path if path.is_file() else None


def _full_text(reader) -> str:
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            pages.append("")
    text = "\n".join(pages)
    text = text.replace("\u00ad", "")  # soft hyphen
    return text


def _chapter_spans(text: str) -> List[Tuple[int, str, str]]:
    """(start_index, chapter_number_or_empty, title)."""
    found: List[Tuple[int, str, str]] = []
    for match in _CHAPTER_LINE.finditer(text):
        num = match.group(1) or match.group(3) or ""
        title = (match.group(2) or match.group(4) or "").strip()
        if _SKIP_HEAD.match(title):
            continue
        found.append((match.start(), num, title))
    if len(found) >= 2:
        # The first 8% of the file is front matter and the contents pages.
        cutoff = int(len(text) * 0.08)
        found = [h for h in found if h[0] >= cutoff] or found
    return found


def _section_spans(chapter_text: str) -> List[Tuple[int, str, str, str]]:
    """(start, number, title, kind section|subsection)."""
    spans = []
    for match in _SECTION_LINE.finditer(chapter_text):
        number, title = match.group(1), match.group(2).strip()
        # Captions ("Figure 4.10", "Table 4.3") and TOC leaders (".... 54")
        # share the numbering pattern of real sections.
        if _SKIP_HEAD.match(title) or _CAPTION_OR_TOC.search(match.group(0)):
            continue
        # A list-of-figures entry wraps onto the next line ("docu-" / "mented ... 56").
        nxt = ""
        for line in chapter_text[match.end():].splitlines()[1:4]:
            if line.strip():
                nxt = line.strip()
                break
        wrapped = title.endswith("-") or (nxt[:1].islower() if nxt else False)
        page_leader = bool(re.search(r"(?:\.\s*){3,}\d+\s*$", nxt))
        if wrapped or page_leader:
            continue
        kind = "subsection" if number.count(".") >= 2 else "section"
        spans.append((match.start(), number, title, kind))
    return spans


def _is_excluded_heading(line: str) -> bool:
    """True when the line is an excluded title, not a sentence that mentions it."""
    if "...." in line or "…" in line:
        return False
    cleaned = " ".join(line.split()).lower()
    cleaned = re.sub(r"^a\s+", "", cleaned)
    cleaned = re.sub(r"\s+\d+$", "", cleaned).strip(" .")
    if not cleaned or len(cleaned) > 80:
        return False
    return cleaned in EXCLUDED_SECTION_TITLES


def _trim_excluded(text: str) -> str:
    """Cut a chapter at the first References / Bibliography / code-listing heading."""
    for match in re.finditer(r"(?m)^([^\n]*)$", text):
        if _is_excluded_heading(match.group(1)):
            return text[: match.start()].rstrip()
    return text


def load_pdf_units(path: Path) -> List[dict]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    text = _full_text(reader)
    chapters = _chapter_spans(text)
    units: List[dict] = []
    if not chapters:
        units.append(
            {
                "chapter": "Thesis",
                "section": "",
                "subsection": "",
                "text": text,
                "source_file": path.name,
            }
        )
        return units

    for i, (start, num, title) in enumerate(chapters):
        end = chapters[i + 1][0] if i + 1 < len(chapters) else len(text)
        heading = f"{num} {title}".strip() if num else title
        if _skip_title(heading) or _skip_title(title):
            continue
        body = _trim_excluded(text[start:end]).strip()
        if _is_excluded_heading(heading) or _is_excluded_heading(title):
            continue
        sec_hits = _section_spans(body)
        if not sec_hits:
            units.append(
                {
                    "chapter": heading,
                    "section": "",
                    "subsection": "",
                    "text": body,
                    "source_file": path.name,
                }
            )
            continue
        if sec_hits[0][0] > 40:
            units.append(
                {
                    "chapter": heading,
                    "section": "",
                    "subsection": "",
                    "text": body[: sec_hits[0][0]].strip(),
                    "source_file": path.name,
                }
            )
        for j, (s_start, s_num, s_title, kind) in enumerate(sec_hits):
            s_end = sec_hits[j + 1][0] if j + 1 < len(sec_hits) else len(body)
            label = f"{s_num} {s_title}".strip()
            if _is_excluded_heading(s_title) or _is_excluded_heading(label):
                continue
            units.append(
                {
                    "chapter": heading,
                    "section": label if kind == "section" else _parent_section(sec_hits, j),
                    "subsection": label if kind == "subsection" else "",
                    "text": body[s_start:s_end].strip(),
                    "source_file": path.name,
                }
            )
    return [u for u in units if len((u.get("text") or "").split()) >= 20]


def _parent_section(sec_hits: List[tuple], j: int) -> str:
    """For a subsection, use the nearest preceding section heading."""
    number, title, kind = sec_hits[j][1], sec_hits[j][2], sec_hits[j][3]
    if kind == "section":
        return f"{number} {title}".strip()
    prefix = ".".join(number.split(".")[:2])
    for k in range(j, -1, -1):
        n, t, kd = sec_hits[k][1], sec_hits[k][2], sec_hits[k][3]
        if kd == "section" and (n == prefix or n.startswith(prefix)):
            return f"{n} {t}".strip()
    return f"{number} {title}".strip()
