"""Turn an uploaded document (PDF, Word, Markdown or plain text) into a Knowledge Base policy draft.

The result is NOT saved: the Knowledge Base page opens it in the policy editor so a Compliance
Officer can check the text, fix section headings and add the source URL before clicking
"Create and index". Each "## " heading becomes one searchable section for the Policy Research Agent.

How sections are found:
- Word: paragraphs styled as headings become "## " sections; the Title style becomes the title.
- Markdown: "#"/"##"/"###" headings become "## " sections.
- PDF and text: short heading-like lines (Title Case or ALL CAPS, no closing punctuation) become
  sections. If none are found, or a section is very long, the text is split into parts of about
  1,200 characters at paragraph breaks, so retrieval returns focused excerpts.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

from app.guard import screen

MAX_BYTES = 5 * 1024 * 1024       # 5 MB upload limit
MAX_BODY = 50_000                 # same limit as the policy editor
TARGET_SECTION = 1200             # characters per section when splitting long text
MAX_SECTION = 2500                # longer sections are split into parts
EXTENSIONS = {".pdf", ".docx", ".md", ".markdown", ".txt"}


class ExtractError(ValueError):
    """The file could not be turned into text (wrong type, too large, scanned PDF...)."""


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"-\n(?=[a-z])", "", text)          # re-join words hyphenated across lines
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _looks_like_heading(line: str) -> bool:
    s = line.strip()
    if not 3 <= len(s) <= 80 or s.endswith((".", ",", ";", ":")) or s.startswith(("-", "•", "*")):
        return False
    words = re.findall(r"[A-Za-z][A-Za-z'’]*", s)
    if not words or len(words) > 12:
        return False
    if s.isupper():
        return True
    numbered = re.match(r"^(\d+(\.\d+)*|[IVX]+\.|§\s*\d+)", s)
    small = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "with"}
    titled = all(w[0].isupper() or w.lower() in small for w in words)
    return titled and (numbered is not None or len(words) <= 8)


def _split_long(heading: str, text: str) -> list[tuple[str, str]]:
    """Split text into ~TARGET_SECTION-character parts at paragraph (then sentence) breaks."""
    if len(text) <= MAX_SECTION:
        return [(heading, text)]
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    pieces: list[str] = []
    for p in paras:  # very long paragraphs are split at sentence ends
        while len(p) > MAX_SECTION:
            cut = p.rfind(". ", 0, TARGET_SECTION) + 1 or TARGET_SECTION
            pieces.append(p[:cut].strip())
            p = p[cut:].strip()
        pieces.append(p)
    parts, buf = [], ""
    for p in pieces:
        if buf and len(buf) + len(p) > TARGET_SECTION:
            parts.append(buf)
            buf = p
        else:
            buf = f"{buf}\n\n{p}" if buf else p
    if buf:
        parts.append(buf)
    if len(parts) == 1:
        return [(heading, parts[0])]
    return [(f"{heading} (part {i})", part) for i, part in enumerate(parts, start=1)]


def _sections_from_plain(text: str, default_heading: str) -> list[tuple[str, str]]:
    sections, head, buf = [], default_heading, []
    lines = text.split("\n")
    for i, line in enumerate(lines):
        nxt = next((x for x in lines[i + 1:] if x.strip()), "")
        if _looks_like_heading(line) and nxt and not _looks_like_heading(nxt):
            if "\n".join(buf).strip():
                sections.append((head, "\n".join(buf).strip()))
            head, buf = line.strip().rstrip(":"), []
        else:
            buf.append(line)
    if "\n".join(buf).strip():
        sections.append((head, "\n".join(buf).strip()))
    return sections


def _from_markdown(text: str) -> tuple[str | None, list[tuple[str, str]]]:
    text = re.sub(r"^---\n.*?\n---\n", "", text, flags=re.DOTALL)  # drop any front matter
    title, sections, head, buf = None, [], "Overview", []
    for line in text.split("\n"):
        m = re.match(r"^(#{1,4})\s+(.*)$", line)
        if m and m.group(1) == "#" and title is None and not "".join(buf).strip():
            title = m.group(2).strip()
        elif m:
            if "\n".join(buf).strip():
                sections.append((head, "\n".join(buf).strip()))
            head, buf = m.group(2).strip(), []
        else:
            buf.append(line)
    if "\n".join(buf).strip():
        sections.append((head, "\n".join(buf).strip()))
    return title, sections


def _from_docx(data: bytes) -> tuple[str | None, list[tuple[str, str]]]:
    from docx import Document

    doc = Document(io.BytesIO(data))
    title, sections, head, buf = None, [], "Overview", []
    for block in doc.element.body.iterchildren():
        tag = block.tag.rsplit("}", 1)[-1]
        if tag == "p":
            from docx.text.paragraph import Paragraph

            p = Paragraph(block, doc)
            text, style = p.text.strip(), (p.style.name if p.style is not None else "") or ""
            if not text:
                buf.append("")
            elif style == "Title" and title is None:
                title = text
            elif style.startswith("Heading"):
                if "\n".join(buf).strip():
                    sections.append((head, "\n".join(buf).strip()))
                head, buf = text, []
            else:
                bullet = "- " if "List" in style else ""
                buf.append(bullet + text)
        elif tag == "tbl":
            from docx.table import Table

            for row in Table(block, doc).rows:
                cells = [c.text.strip() for c in row.cells]
                buf.append(" | ".join(dict.fromkeys(c for c in cells if c)))  # merged cells repeat
            buf.append("")
    if "\n".join(buf).strip():
        sections.append((head, "\n".join(buf).strip()))
    return title, sections


def _from_pdf(data: bytes) -> tuple[str | None, str, int]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            reader.decrypt("")
        pages = [page.extract_text() or "" for page in reader.pages]
    except Exception as exc:  # noqa: BLE001 - pypdf raises many types for damaged files
        raise ExtractError(f"Could not read this PDF ({exc.__class__.__name__}).") from exc
    meta_title = None
    try:
        meta_title = (reader.metadata or {}).get("/Title")
    except Exception:  # noqa: BLE001
        pass
    return (str(meta_title).strip() or None) if meta_title else None, "\n\n".join(pages), len(pages)


def _title_from_filename(name: str) -> str:
    stem = re.sub(r"[_\-]+", " ", Path(name).stem).strip()
    return stem[:1].upper() + stem[1:] if stem else "Uploaded policy"


def extract(filename: str, data: bytes) -> dict:
    """Return {title, body, sections, pages, chars, source, warnings, injection} for the editor."""
    ext = Path(filename or "").suffix.lower()
    if ext not in EXTENSIONS:
        raise ExtractError("Upload a PDF, Word (.docx), Markdown (.md) or text (.txt) file.")
    if len(data) > MAX_BYTES:
        raise ExtractError("The file is larger than 5 MB. Split it or upload the relevant chapter.")
    if not data:
        raise ExtractError("The file is empty.")

    warnings: list[str] = []
    pages = None
    title = None
    if ext == ".pdf":
        title, raw, pages = _from_pdf(data)
        raw = _clean(raw)
        if len(raw) < 50 * max(1, pages):
            raise ExtractError("Almost no text could be read from this PDF. It may be a scanned image; "
                               "use a text-based PDF or paste the text into a new policy.")
        sections = _sections_from_plain(raw, "Overview")
    elif ext == ".docx":
        try:
            title, sections = _from_docx(data)
        except Exception as exc:  # noqa: BLE001
            raise ExtractError("Could not read this Word file. Save it as .docx and try again.") from exc
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("latin-1")
        text = _clean(text)
        if ext in (".md", ".markdown"):
            title, sections = _from_markdown(text)
        else:
            sections = _sections_from_plain(text, "Overview")

    sections = [(h, _clean(t)) for h, t in sections if _clean(t)]
    if not sections:
        raise ExtractError("No text was found in this file.")
    if len(sections) == 1:
        warnings.append("No headings were found, so the text was split into parts. Rename the "
                        "\"## \" headings so each describes its topic: that improves retrieval.")
    split: list[tuple[str, str]] = []
    for h, t in sections:
        split.extend(_split_long(h, t))
    title = (title or _title_from_filename(filename))[:200]

    body = "\n\n".join(f"## {h}\n{t}" for h, t in split)
    if len(body) > MAX_BODY:
        cut = body.rfind("\n## ", 0, MAX_BODY)
        body = body[: cut if cut > 0 else MAX_BODY].rstrip()
        warnings.append("The document is longer than the 50,000-character limit; only the first part "
                        "was kept. Upload the rest as a separate policy.")
    injection = screen(body)
    if injection.get("detected"):
        warnings.append("This document contains text that looks like instructions to an AI. Remove it "
                        "before saving: retrieved policy text is shown to the drafting model.")
    return {
        "title": title,
        "body": body,
        "sections": body.count("## "),
        "pages": pages,
        "chars": len(body),
        "source": filename,
        "warnings": warnings,
        "injection": injection,
    }
