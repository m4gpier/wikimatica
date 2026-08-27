"""Manuscript ingestion: .docx/.txt/.md parsing, chapter splitting, hashing,
paragraph diffing.

Nothing here touches the AI. The diff gate lives at chapter level (content hash)
and paragraph level (changed paragraphs + context; cosmetic edits skip extraction).
"""
import difflib
import hashlib
import re
import sqlite3
import string
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document

CHAPTER_HEADING = re.compile(
    r"^\s*(chapter|ch\.?|part)\s+(\d+|[ivxlc]+)\b([.:—–\s-]*)(.*)$", re.I)
MD_HEADING = re.compile(r"^(#{1,3})\s+(.*)$")  # ATX levels 1-3 split chapters; deeper stays in-body


def chapter_heading_title(line: str) -> str | None:
    """The chapter title if this line is a real heading, else None.

    Guards against prose that merely begins with a chapter reference
    ("Chapter 3 had been kind to her..."): a title with no punctuation
    separator after the number must be short and not end mid-sentence.
    """
    m = CHAPTER_HEADING.match(line)
    if not m:
        return None
    title = m.group(4).strip()
    if not title:
        return line.strip()
    if any(c in m.group(3) for c in ".:—–-"):
        return title
    if len(title.split()) <= 4 and not title.endswith((",", ";")):
        return title
    return None

MANUSCRIPT_EXTS = (".docx", ".txt", ".md")


class IngestError(RuntimeError):
    """A source file could not be parsed (bad format, unreadable, unsupported)."""


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_cosmetic(text: str) -> str:
    """Strip everything a cosmetic edit could change: whitespace runs, punctuation,
    case. If two versions normalize identically, the change is cosmetic."""
    text = text.lower()
    text = text.translate(str.maketrans("", "", string.punctuation + "—–‘’“”"))
    return " ".join(text.split())


# A paragraph that IS an ellipsis (possibly spaced/repeated) is a scene break:
# "...", "....", ". . .", "…", "……" — whitespace allowed anywhere.
SCENE_BREAK = re.compile(r"^[\s.…]+$")


def is_scene_break(paragraph: str) -> bool:
    p = paragraph.strip()
    if not p or not SCENE_BREAK.fullmatch(p):
        return False
    return p.count(".") >= 3 or "…" in p


def split_scenes(chapter_text: str) -> list[str]:
    """Split a chapter into scenes on ellipsis-only paragraphs."""
    scenes: list[list[str]] = [[]]
    for para in chapter_text.split("\n\n"):
        if is_scene_break(para):
            if scenes[-1]:
                scenes.append([])
        else:
            scenes[-1].append(para)
    return ["\n\n".join(s) for s in scenes if s]


@dataclass
class ParsedChapter:
    ordinal: int
    title: str
    paragraphs: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(self.paragraphs)

    @property
    def content_hash(self) -> str:
        return _hash(self.text)


def parse_docx(path: Path) -> list[ParsedChapter]:
    """Split a manuscript into chapters on Heading styles or 'Chapter N' lines.
    A document with no recognizable chapter headings becomes one chapter."""
    doc = Document(str(path))
    chapters: list[ParsedChapter] = []
    current: ParsedChapter | None = None
    ordinal = 0
    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = (para.style.name or "").lower() if para.style else ""
        regex_title = chapter_heading_title(text)
        if style.startswith("heading") or regex_title is not None:
            ordinal += 1
            current = ParsedChapter(ordinal=ordinal,
                                    title=regex_title if regex_title is not None else text)
            chapters.append(current)
            continue
        if current is None:
            ordinal += 1
            current = ParsedChapter(ordinal=ordinal, title="")
            chapters.append(current)
        current.paragraphs.append(text)
    return chapters


def _read_text_file(path: Path) -> str:
    """UTF-8 first (BOM tolerated); Windows-1252 as the pragmatic fallback."""
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _block_paragraphs(block_lines: list[str]) -> list[str]:
    """One blank-line-separated block -> its paragraph text (wrapped lines joined)."""
    joined = " ".join(line.strip() for line in block_lines if line.strip())
    return [joined] if joined else []


def _parse_plaintext(path: Path, headings: str) -> list[ParsedChapter]:
    """Shared .txt/.md parser. headings: 'chapter' (CHAPTER_HEADING lines),
    'md' (ATX #/##/### or CHAPTER_HEADING lines), or 'none' (whole file is one
    chapter — used for notes files)."""
    text = _read_text_file(path)
    lines = text.split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    # Single-spaced manuscript (many lines, no blank separators anywhere):
    # treat every line as its own paragraph so diffing, scene detection, and
    # heading recognition keep working instead of collapsing into one blob.
    if len(lines) > 5 and all(ln.strip() for ln in lines):
        spaced: list[str] = []
        for ln in lines:
            spaced.extend((ln, ""))
        lines = spaced

    def heading_title(line: str) -> str | None:
        if headings == "none":
            return None
        if headings == "md":
            m = MD_HEADING.match(line)
            if m:
                inner = m.group(2).strip()
                return chapter_heading_title(inner) or inner
        return chapter_heading_title(line)

    chapters: list[ParsedChapter] = []
    current: ParsedChapter | None = None
    ordinal = 0
    block: list[str] = []

    def flush_block() -> None:
        nonlocal current, ordinal
        for para in _block_paragraphs(block):
            if current is None:
                ordinal += 1
                current = ParsedChapter(ordinal=ordinal, title="")
                chapters.append(current)
            current.paragraphs.append(para)
        block.clear()

    for line in lines:
        if not line.strip():
            flush_block()
            continue
        # Only a line that STARTS a paragraph can be a heading; prose wrapped
        # onto a line beginning "Chapter 3 had been kind..." stays body text.
        title = heading_title(line) if not block else None
        if title is not None:
            flush_block()
            ordinal += 1
            current = ParsedChapter(ordinal=ordinal, title=title)
            chapters.append(current)
            continue
        block.append(line)
    flush_block()
    return chapters


def parse_manuscript(path: Path) -> list[ParsedChapter]:
    """Extension-dispatched parsing. Files inside a `_notes` folder are always
    one chapter regardless of headings (a note category is a single unit)."""
    ext = path.suffix.lower()
    is_notes = path.parent.name.lower() == "_notes"
    try:
        if ext == ".docx":
            return parse_docx(path)
        if ext == ".md":
            return _parse_plaintext(path, "none" if is_notes else "md")
        if ext == ".txt":
            return _parse_plaintext(path, "none" if is_notes else "chapter")
    except IngestError:
        raise
    except Exception as e:  # noqa: BLE001 - parser errors become one user-facing type
        raise IngestError(f"could not parse {path.name}: {e}") from e
    raise IngestError(f"unsupported manuscript format: {path.name} "
                      f"(supported: {', '.join(MANUSCRIPT_EXTS)})")


@dataclass
class ChapterDelta:
    """What changed in one chapter, and the minimal text the AI needs to see."""
    kind: str            # 'new' | 'changed' | 'cosmetic' | 'unchanged'
    excerpt: str = ""    # changed paragraphs + context ('' unless kind == 'changed')

    @property
    def needs_claude(self) -> bool:
        return self.kind in ("new", "changed")


def diff_chapter(old_text: str, new_text: str, context: int = 2) -> ChapterDelta:
    """Paragraph-level diff. Returns the smallest excerpt worth sending."""
    if old_text == new_text:
        return ChapterDelta("unchanged")
    if not old_text:
        return ChapterDelta("new")
    if _normalize_cosmetic(old_text) == _normalize_cosmetic(new_text):
        return ChapterDelta("cosmetic")

    old_paras = old_text.split("\n\n")
    new_paras = new_text.split("\n\n")
    sm = difflib.SequenceMatcher(a=old_paras, b=new_paras, autojunk=False)
    keep: set[int] = set()
    for tag, _i1, _i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        for j in range(max(0, j1 - context), min(len(new_paras), j2 + context)):
            keep.add(j)
    if not keep:
        return ChapterDelta("cosmetic")
    # More than ~70% of the chapter changed: just send the chapter.
    if len(keep) >= 0.7 * len(new_paras):
        return ChapterDelta("new")

    parts: list[str] = []
    prev = None
    for j in sorted(keep):
        if prev is not None and j > prev + 1:
            parts.append("[...]")
        parts.append(new_paras[j])
        prev = j
    return ChapterDelta("changed", excerpt="\n\n".join(parts))


def _helper_file(p: Path) -> bool:
    """Documentation that lives beside manuscripts but must never register as
    a work: README.* and the 'DROP YOUR ... FILES HERE' folder markers."""
    return p.stem.lower() == "readme" or p.name.lower().startswith("drop your")


def _manuscript_files(folder: Path) -> list[Path]:
    """Registerable manuscripts in one folder: .docx/.txt/.md, skipping Word
    lock files (~$), anything underscore/dot-prefixed (placeholders, notes),
    and helper files (README, drop-here markers)."""
    return sorted(
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in MANUSCRIPT_EXTS
        and not p.name.startswith(("~$", "_", "."))
        and not _helper_file(p))


ORDER_PREFIX = re.compile(r"^(\d+)([A-Za-z]?)\s*[-_.]\s*(.+)$")
SUPPLEMENT_PREFIX = re.compile(r"^([A-Za-z])\s*[-_.]\s*(.+)$")


def _split_order(name: str, default_ord: int) -> tuple[int, str]:
    """'01 - Main Story' -> (1, 'Main Story'); no prefix -> (default, name)."""
    m = ORDER_PREFIX.match(name)
    if m:
        return int(m.group(1)), m.group(3).strip()
    return default_ord, name.strip()


def parse_story_prefix(name: str, default_ord: int) -> dict:
    """Story folder naming convention:
      '01 - Name'  -> mainline, timeline position 1
      '1A - Name'  -> side story anchored around position 1 (after mainline 1)
      'A - Name'   -> supplemental, no position in the timeline
    Returns {ord, sub, timeline, name}. sub orders side stories within an anchor
    ('' sorts before 'A', so mainline comes first)."""
    m = ORDER_PREFIX.match(name)
    if m:
        letter = m.group(2).upper()
        return {"ord": int(m.group(1)), "sub": letter,
                "timeline": "side" if letter else "main", "name": m.group(3).strip()}
    m = SUPPLEMENT_PREFIX.match(name)
    if m:
        return {"ord": 0, "sub": m.group(1).upper(),
                "timeline": "supplemental", "name": m.group(2).strip()}
    return {"ord": default_ord, "sub": "", "timeline": "main", "name": name.strip()}


NOTES_DIRNAME = "_notes"
NOTES_STORY = {"ord": 0, "sub": "", "timeline": "supplemental", "name": "Notes"}


def discover_world(con, world_id: int, folder: Path) -> list[str]:
    """Auto-register stories and works from the world folder's layout:

        <world folder>/<NN - Story Name>/<NN - Work Title>.docx|.txt|.md

    Subfolders become stories, manuscript files become works; NN prefixes set
    the order. Loose files directly in the world folder land in a 'Main' story.
    Files in `_notes/` become note categories under a supplemental 'Notes'
    story (outside the reading order). Already-registered stories/works are
    matched by name and left alone.
    Returns human-readable log lines of what was added.
    """
    added: list[str] = []
    if not folder.is_dir():
        return added

    def ensure_story(spec: dict) -> int:
        row = con.execute(
            "SELECT id FROM stories WHERE world_id=? AND name=? COLLATE NOCASE",
            (world_id, spec["name"])).fetchone()
        if row:
            con.execute("UPDATE stories SET ord=?, sub=?, timeline=? WHERE id=?",
                        (spec["ord"], spec["sub"], spec["timeline"], row["id"]))
            return row["id"]
        cur = con.execute(
            "INSERT INTO stories (world_id, name, ord, sub, timeline) VALUES (?, ?, ?, ?, ?)",
            (world_id, spec["name"], spec["ord"], spec["sub"], spec["timeline"]))
        added.append(f"story: {spec['name']} ({spec['timeline']})")
        return cur.lastrowid

    def ensure_work(story_id: int, title: str, ord_: int, path: Path) -> None:
        row = con.execute(
            "SELECT id, source_path FROM works WHERE story_id=? AND title=? COLLATE NOCASE",
            (story_id, title)).fetchone()
        if row:
            if row["source_path"] != str(path):
                con.execute("UPDATE works SET source_path=? WHERE id=?",
                            (str(path), row["id"]))
            return
        con.execute(
            "INSERT INTO works (story_id, title, source_path, ord) VALUES (?, ?, ?, ?)",
            (story_id, title, str(path), ord_))
        added.append(f"work: {title}")

    loose = _manuscript_files(folder)
    if loose:
        sid = ensure_story({"ord": 0, "sub": "", "timeline": "main", "name": "Main"})
        for i, p in enumerate(loose):
            ord_, title = _split_order(p.stem, i)
            ensure_work(sid, title, ord_, p)

    subdirs = sorted(d for d in folder.iterdir()
                     if d.is_dir() and not d.name.startswith(("_", ".")))
    for i, d in enumerate(subdirs):
        spec = parse_story_prefix(d.name, i)
        docs = _manuscript_files(d)
        if not docs:
            continue
        sid = ensure_story(spec)
        for j, p in enumerate(docs):
            ord_, title = _split_order(p.stem, j)
            ensure_work(sid, title, ord_, p)

    notes_dir = folder / NOTES_DIRNAME
    if notes_dir.is_dir():
        notes = sorted(
            p for p in notes_dir.iterdir()
            if p.is_file() and p.suffix.lower() in (".md", ".txt")
            and not p.name.startswith(("~$", ".")) and not _helper_file(p))
        if notes:
            sid = ensure_story(dict(NOTES_STORY))
            for j, p in enumerate(notes):
                ensure_work(sid, p.stem, j, p)

    # Multi-format ingestion once registered helper files (README, the
    # drop-here markers) as works. Unregister any that were never scanned
    # and carry no data; the filters above keep them from coming back.
    for w in con.execute(
        "SELECT w.id, w.title, w.source_path FROM works w "
        "JOIN stories s ON w.story_id=s.id WHERE s.world_id=? "
        "AND w.source_path IS NOT NULL", (world_id,)).fetchall():
        if not _helper_file(Path(w["source_path"])):
            continue
        busy = con.execute(
            "SELECT 1 FROM chapters c LEFT JOIN facts f ON f.chapter_id=c.id "
            "WHERE c.work_id=? AND (c.last_extracted_hash IS NOT NULL "
            "OR f.id IS NOT NULL) LIMIT 1", (w["id"],)).fetchone()
        if busy:
            continue  # the author actually scanned it; leave it alone
        try:
            ch_ids = [r["id"] for r in con.execute(
                "SELECT id FROM chapters WHERE work_id=?", (w["id"],)).fetchall()]
            if ch_ids:
                q = ",".join("?" * len(ch_ids))
                con.execute(f"DELETE FROM mentions WHERE chapter_id IN ({q})", ch_ids)
                con.execute(f"DELETE FROM events WHERE chapter_id IN ({q})", ch_ids)
                con.execute(f"DELETE FROM chapters WHERE id IN ({q})", ch_ids)
            con.execute("DELETE FROM works WHERE id=?", (w["id"],))
            added.append(f"unregistered helper file: {w['title']}")
        except sqlite3.Error:
            pass  # something still references it; leaving it registered is safe

    con.commit()
    return added


def sync_work(con, work_id: int, path: Path) -> list[dict]:
    """Re-parse one work; upsert chapters; return per-chapter deltas.

    Each returned dict: {chapter_id, ordinal, title, delta: ChapterDelta}.
    Chapters are matched by content hash first (survives renumbering), ordinal second.
    Raises IngestError when the file cannot be parsed.
    """
    parsed = parse_manuscript(path)
    existing = {
        r["id"]: r
        for r in con.execute(
            "SELECT id, ordinal, title, text, content_hash FROM chapters WHERE work_id=?",
            (work_id,),
        ).fetchall()
    }
    by_hash = {r["content_hash"]: rid for rid, r in existing.items()}
    by_ordinal = {r["ordinal"]: rid for rid, r in existing.items()}

    results = []
    claimed: set[int] = set()
    for ch in parsed:
        h = ch.content_hash
        rid = by_hash.get(h)
        if rid is not None and rid not in claimed:
            # Identical content, possibly moved: update position only.
            claimed.add(rid)
            con.execute(
                "UPDATE chapters SET ordinal=?, title=? WHERE id=?",
                (ch.ordinal, ch.title, rid),
            )
            results.append({"chapter_id": rid, "ordinal": ch.ordinal, "title": ch.title,
                            "delta": ChapterDelta("unchanged")})
            continue
        rid = by_ordinal.get(ch.ordinal)
        if rid is not None and rid not in claimed:
            claimed.add(rid)
            old = existing[rid]
            delta = diff_chapter(old["text"], ch.text)
            con.execute(
                "UPDATE chapters SET title=?, text=?, content_hash=? WHERE id=?",
                (ch.title, ch.text, h, rid),
            )
            results.append({"chapter_id": rid, "ordinal": ch.ordinal, "title": ch.title,
                            "delta": delta})
            continue
        cur = con.execute(
            "INSERT INTO chapters (work_id, ordinal, title, text, content_hash) "
            "VALUES (?, ?, ?, ?, ?)",
            (work_id, ch.ordinal, ch.title, ch.text, h),
        )
        results.append({"chapter_id": cur.lastrowid, "ordinal": ch.ordinal,
                        "title": ch.title, "delta": ChapterDelta("new")})

    con.execute("UPDATE works SET content_hash=? WHERE id=?",
                (_hash("".join(c.content_hash for c in parsed)), work_id))
    con.commit()
    return results


SAFE_NAME = re.compile(r"[^\w \-']+")


def safe_filename(name: str, default: str) -> str:
    """A folder/file-safe version of a user-supplied name."""
    cleaned = " ".join(SAFE_NAME.sub("", name).split()).strip(". ")
    return cleaned or default


def note_path(world_folder: Path, category: str) -> Path:
    """Where a note category's file lives. One place, so reading, appending
    and rewriting can never disagree about it."""
    return (world_folder / NOTES_DIRNAME
            / (safe_filename(category, "General") + ".md"))


def read_notes(world_folder: Path, category: str) -> list[str]:
    """A category file split back into the notes that were filed into it.
    append_note joins them with a blank line, so a blank line is the seam —
    which also gives a sane reading of a file the author dropped in by hand."""
    path = note_path(world_folder, category)
    if not path.is_file():
        return []
    return [b.strip() for b in _read_text_file(path).split("\n\n") if b.strip()]


def write_notes(world_folder: Path, category: str, notes: list[str]) -> Path:
    """Rewrite a category file from its notes. The file is left in place when
    the last note goes: an orphaned work row pointing at a deleted source is
    worse than an empty file."""
    path = note_path(world_folder, category)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n\n".join(n.strip() for n in notes if n.strip())
    path.write_text(body + "\n" if body else "", encoding="utf-8")
    return path


def append_note(world_folder: Path, category: str, body: str) -> Path:
    """Append one captured note to its category file under `_notes/`,
    creating folder and file as needed. Returns the file path; the caller
    re-runs discover_world so a new category registers as a work."""
    notes_dir = world_folder / NOTES_DIRNAME
    notes_dir.mkdir(parents=True, exist_ok=True)
    path = notes_dir / (safe_filename(category, "General") + ".md")
    note = body.strip()
    if path.exists() and path.stat().st_size > 0:
        existing = _read_text_file(path).rstrip("\n")
        path.write_text(existing + "\n\n" + note + "\n", encoding="utf-8")
    else:
        path.write_text(note + "\n", encoding="utf-8")
    return path
