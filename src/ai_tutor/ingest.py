"""Library scan: turn textbook PDFs into searchable, chapter-tagged chunks.

Layout under the library dir, the same for every grade (subject folder names are the keys in curriculum.yaml):
    Class4/math/*.pdf, Class4/evs/*.pdf, ...     NCERT books, one chapter per PDF
    Class9/advanced/math/*.pdf, ...              another book series for that grade (CBSE Advanced Level)

A whole-book PDF can sit next to `<name>.chapters.yaml` listing the 1-based PDF
page where each chapter starts; it is then split into one entry per chapter.
NCERT prelims files (`*ps.pdf`) are skipped.
"""

import hashlib
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pymupdf
import yaml
from pymupdf import pymupdf4llm

from . import content, db, llm
from .config import config

log = logging.getLogger(__name__)

LEGACY_GRADE = 9  # books at the top level of the library, from before there was more than one child
CHUNK_CHARS = 1400
CHUNK_OVERLAP = 200

# The Advanced Level PDFs use the Adobe Symbol font, whose glyphs extract as
# private-use code points (U+F000 + Symbol code). Map the common ones back.
_SYMBOL = {
    0x22: "∀", 0x24: "∃", 0x27: "∋", 0x2A: "∗", 0x2D: "−", 0x3D: "=", 0x40: "≅",
    0x44: "Δ", 0x46: "Φ", 0x47: "Γ", 0x4C: "Λ", 0x50: "Π", 0x51: "Θ", 0x53: "Σ",
    0x57: "Ω", 0x5E: "⊥", 0x61: "α", 0x62: "β", 0x63: "χ", 0x64: "δ", 0x65: "ε",
    0x66: "φ", 0x67: "γ", 0x68: "η", 0x69: "ι", 0x6B: "κ", 0x6C: "λ", 0x6D: "μ",
    0x6E: "ν", 0x70: "π", 0x71: "θ", 0x72: "ρ", 0x73: "σ", 0x74: "τ", 0x77: "ω",
    0x78: "ξ", 0x79: "ψ", 0x7A: "ζ", 0xA3: "≤", 0xA5: "∞", 0xAE: "→", 0xB0: "°",
    0xB1: "±", 0xB3: "≥", 0xB4: "×", 0xB5: "∝", 0xB6: "∂", 0xB7: "•", 0xB8: "÷",
    0xB9: "≠", 0xBA: "≡", 0xBB: "≈", 0xC6: "∅", 0xC7: "∩", 0xC8: "∪", 0xC9: "⊃",
    0xCA: "⊇", 0xCB: "⊄", 0xCC: "⊂", 0xCD: "⊆", 0xCE: "∈", 0xCF: "∉", 0xD0: "∠",
    0xD6: "√", 0xD7: "⋅", 0xD8: "¬", 0xD9: "∧", 0xDA: "∨", 0xDB: "⇔", 0xDE: "⇒",
    0xF2: "∫",
}
_SYMBOL_TABLE = {0xF000 + k: v for k, v in _SYMBOL.items()} | {0xF020: " "}


@dataclass
class Chapter:
    path: Path
    grade: int
    subject: str
    track: str
    chapter_no: int | None
    title: str
    pages: range  # 0-based PDF page indices
    key: str  # unique id for this chapter within the library


def clean(md: str) -> str:
    md = md.translate(_SYMBOL_TABLE)
    md = re.sub(r"<sup>(.*?)</sup>", r"^\1", md)
    md = re.sub(r"<sub>(.*?)</sub>", r"_\1", md)
    md = re.sub(r"<!--.*?-->", "", md, flags=re.S)
    md = md.replace("<br>", "\n")
    md = re.sub(r"(?<![\w*])_(\w{1,3})_(?![\w*])", r"\1", md)  # italic single variables
    md = re.sub(r"[ \t]+", " ", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


def _subjects() -> list[str]:
    return list(content.data("curriculum")["subjects"])


def _grade_dirs(root: Path) -> list[tuple[int, Path]]:
    dirs = []
    for d in sorted(root.glob("[Cc]lass*")):
        m = re.fullmatch(r"class\s*(\d{1,2})", d.name.lower())
        if d.is_dir() and m:
            dirs.append((int(m.group(1)), d))
    return dirs


def legacy_folders(root: Path | None = None) -> list[Path]:
    """Subject folders at the top of the library, from the first version (Grade 9 only)."""
    root = root or config.library_dir
    return [d for d in (*(root / s for s in _subjects()), root / "advanced") if d.is_dir()]


def migrate_library(root: Path | None = None) -> list[str]:
    """Move the first version's top-level Grade 9 folders into Class9/ and repoint their database rows.
    Conversations, worksheets and approvals keep working because the book ids don't change."""
    root = root or config.library_dir
    target = root / f"Class{LEGACY_GRADE}"
    moved = []
    for old in legacy_folders(root):
        new = target / old.name
        if new.exists():
            raise FileExistsError(f"{new} already exists; move the files from {old} by hand")
        new.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old), str(new))
        with db.tx() as conn:
            conn.execute(
                "UPDATE books SET path = ? || substr(path, ?) WHERE substr(path, 1, ?) = ?",
                (f"{new}/", len(f"{old}/") + 1, len(f"{old}/"), f"{old}/"),
            )
        moved.append(f"{old.relative_to(root)} -> {new.relative_to(root)}")
    return moved


def discover() -> list[Chapter]:
    found: list[Chapter] = []
    for grade, root in _grade_dirs(config.library_dir):
        for track, base in (("standard", root), ("advanced", root / "advanced")):
            for subject in _subjects():
                for pdf in sorted((base / subject).glob("*.pdf")):
                    if pdf.stem.endswith("ps"):
                        continue
                    found.extend(_chapters_of(pdf, grade, subject, track))
    return found


def unsorted_pdfs() -> list[str]:
    """PDFs sitting directly in a Class<N> folder: they need moving into a subject folder to be scanned."""
    return [str(p.relative_to(config.library_dir)) for g, d in _grade_dirs(config.library_dir) for p in sorted(d.glob("*.pdf"))]


def _chapters_of(pdf: Path, grade: int, subject: str, track: str) -> list[Chapter]:
    sidecar = pdf.with_suffix(".chapters.yaml")
    with pymupdf.open(pdf) as doc:
        n_pages = doc.page_count
        title = _title_from_page(doc[0]) if n_pages else ""
    if sidecar.exists():
        spec = yaml.safe_load(sidecar.read_text())["chapters"]
        out = []
        for i, ch in enumerate(spec):
            start = ch["start"] - 1
            end = spec[i + 1]["start"] - 1 if i + 1 < len(spec) else n_pages
            out.append(
                Chapter(pdf, grade, subject, track, ch["number"], ch["title"], range(start, end), f"{pdf}#{ch["number"]}")
            )
        return out
    # NCERT naming: iemh104.pdf -> chapter 4.
    m = re.search(r"(\d{2})$", pdf.stem)
    chapter_no = int(m.group(1)) if m else None
    return [Chapter(pdf, grade, subject, track, chapter_no, (title or pdf.stem)[:120], range(n_pages), str(pdf))]


def _title_from_page(page) -> str:
    """The chapter title is the largest text on the opening page, ignoring the big chapter number."""
    lines = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = "".join(s["text"] for s in line["spans"]).strip()
            if len(text) > 1 and not text.replace(".", "").isdigit() and "chapter" not in text.lower():
                lines.append((max(s["size"] for s in line["spans"]), text))
    if not lines:
        return ""
    biggest = max(size for size, _ in lines)
    parts: list[str] = []
    for size, text in lines:
        text = re.sub(r"^\d{1,2}\s+", "", text)  # drop a leading chapter number
        # Some books print the title twice (a shadow layer), so each line appears twice.
        if size >= biggest * 0.9 and text not in parts:
            parts.append(text)
    return " ".join(parts)


def _printed_page(page, index: int) -> int:
    """The page number printed in the book (NCERT PDFs carry it as a page label)."""
    label = page.get_label()
    return int(label) if label.isdigit() else index + 1


def _sha(path: Path, pages: range) -> str:
    h = hashlib.sha256(path.read_bytes())
    h.update(f"{pages.start}:{pages.stop}".encode())
    return h.hexdigest()


def _split(text: str) -> list[str]:
    paras = [p for p in text.split("\n\n") if p.strip()]
    chunks: list[str] = []
    cur = ""
    for p in paras:
        if cur and len(cur) + len(p) > CHUNK_CHARS:
            chunks.append(cur)
            cur = cur[-CHUNK_OVERLAP:] + "\n\n" + p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur.strip():
        chunks.append(cur)
    return chunks


def ingest_chapter(ch: Chapter) -> int:
    """(Re)index one chapter. New chapters land as 'pending' until a parent approves them."""
    digest = _sha(ch.path, ch.pages)
    with db.tx() as conn:
        row = conn.execute("SELECT id, sha256, status FROM books WHERE path = ?", (ch.key,)).fetchone()
    if row and row["sha256"] == digest:
        with db.tx() as conn:
            conn.execute("UPDATE books SET title = ? WHERE id = ?", (ch.title, row["id"]))
        return 0

    md_pages = pymupdf4llm.to_markdown(str(ch.path), pages=list(ch.pages), page_chunks=True, show_progress=False)
    book = "Advanced" if ch.track == "advanced" else "NCERT"
    subject = content.data("curriculum").get("labels", {}).get(ch.subject, ch.subject.replace("_", " ").title())
    header = f"[{book} Grade {ch.grade} {subject} — Ch {ch.chapter_no}: {ch.title}]"
    with pymupdf.open(ch.path) as doc:
        printed = [_printed_page(doc[i], i) for i in ch.pages]
    records: list[tuple[int, str]] = []
    for page_md, page_no in zip(md_pages, printed):
        for piece in _split(clean(page_md["text"])):
            if len(piece) > 80:
                records.append((page_no, f"{header} (p. {page_no})\n{piece}"))

    vectors = np.concatenate([llm.embed([t for _, t in records[i : i + 32]]) for i in range(0, len(records), 32)])

    with db.tx() as conn:
        if row:
            conn.execute("DELETE FROM chunks WHERE book_id = ?", (row["id"],))
            conn.execute(
                "UPDATE books SET sha256 = ?, title = ?, chapter_no = ?, ingested_at = ? WHERE id = ?",
                (digest, ch.title, ch.chapter_no, db.now(), row["id"]),
            )
            book_id = row["id"]
        else:
            book_id = conn.execute(
                "INSERT INTO books (path, sha256, grade, subject, track, chapter_no, title, ingested_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ch.key, digest, ch.grade, ch.subject, ch.track, ch.chapter_no, ch.title, db.now()),
            ).lastrowid
        conn.executemany(
            "INSERT INTO chunks (book_id, page, text, embedding) VALUES (?, ?, ?, ?)",
            [(book_id, page, text, vec.tobytes()) for (page, text), vec in zip(records, vectors)],
        )
    log.info("indexed grade %s %s ch%s %s: %d chunks", ch.grade, ch.subject, ch.chapter_no, ch.title, len(records))
    return len(records)


def scan() -> dict:
    """Index new or changed chapters. Returns counts for the dashboard."""
    chapters = discover()
    changed = 0
    for ch in chapters:
        if ingest_chapter(ch):
            changed += 1
    result: dict = {"chapters": len(chapters), "changed": changed}
    if unsorted := unsorted_pdfs():
        result["not scanned (move into a subject folder)"] = unsorted
    if legacy := legacy_folders():
        result["old Grade 9 layout, not scanned (run: uv run ai-tutor migrate-library)"] = [
            str(d.relative_to(config.library_dir)) for d in legacy]
    return result
