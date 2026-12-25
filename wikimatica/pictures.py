"""Pictures inside an article: a portrait shown beside the text it belongs to.

An entity's portraits live in its infobox (`infobox.py`). One the author has
placed is shown in the article instead, beside a paragraph of the section he
named. Where the article has no such section it goes to a Gallery at the end,
so a rewrite that renames a heading loses no picture. The stored article never
holds one: they are put in when the page is read, like the citation marks.

A picture's size comes from its own file header, so a page keeps room for it
before it loads.
"""
from __future__ import annotations

import html
import re
import struct
import zlib
from pathlib import Path

GALLERY = "Gallery"
WIDE = 1.9                      # wider than this: the full width of the text
TALL = 0.87                     # narrower than this: a slimmer column

_HEADING = re.compile(r"(?is)<h([23])\b[^>]*>(.*?)</h\1>")
_CHAPTERS = re.compile(r"\s*\([^()]*\bCh\b[^()]*\)$")
_FIGURE = re.compile(r'(?is)<figure class="pic\b.*?</figure>')
_JPEG_SIZES = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def section_name(heading: str) -> str:
    """A heading as the author knows it, without its markup or its chapters:
    "Escape and Tall Tales (Ch 3-6)" is Escape and Tall Tales."""
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", heading or "")).split())
    return _CHAPTERS.sub("", text) or text


def sections(body: str) -> list[str]:
    """The sections of an article a picture can stand beside, in order."""
    out = []
    for m in _HEADING.finditer(body or ""):
        name = section_name(m[2])
        if name and name not in out:
            out.append(name)
    return out


def _key(name: str) -> str:
    return section_name(name).replace("\u2019", "'").casefold()


def look(path: Path) -> dict:
    """`{w, h, cut}` read from the file itself: its size, and whether it is
    cut out of its background. Zeros where the format is not understood."""
    try:
        b = Path(path).read_bytes()
        w, h, cut = _header(b)
    except (OSError, struct.error, IndexError, TypeError):
        w, h, cut = 0, 0, False
    return {"w": w, "h": h, "cut": cut}


def _header(b: bytes) -> tuple[int, int, bool]:
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return (*struct.unpack(">II", b[16:24]), _clear_corner(b))
    if b[:4] == b"GIF8":
        return (*struct.unpack("<HH", b[6:10]), False)
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        kind = b[12:16]
        if kind == b"VP8X":
            return (1 + int.from_bytes(b[24:27], "little"),
                    1 + int.from_bytes(b[27:30], "little"), bool(b[20] & 0x10))
        if kind == b"VP8L":
            n = int.from_bytes(b[21:25], "little")
            return (n & 0x3FFF) + 1, (n >> 14 & 0x3FFF) + 1, bool(n >> 28 & 1)
        w, h = struct.unpack("<HH", b[26:30])
        return w & 0x3FFF, h & 0x3FFF, False
    if b[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(b):
            if b[i] != 0xFF:
                i += 1
            elif b[i + 1] in _JPEG_SIZES:
                h, w = struct.unpack(">HH", b[i + 5:i + 9])
                return w, h, False
            elif b[i + 1] == 0xFF:
                i += 1
            else:
                i += 2 + struct.unpack(">H", b[i + 2:i + 4])[0]
    return 0, 0, False


def _clear_corner(b: bytes) -> bool:
    """Whether a PNG's first pixel is see-through. A finished painting is often
    saved with an alpha channel it never uses; a cut-out's corner is empty."""
    depth, kind, data = b[24], b[25], b.find(b"IDAT")
    try:
        size = struct.unpack(">I", b[data - 4:data])[0]
        first = zlib.decompressobj().decompress(b[data + 4:data + 4 + size], 12)
        if kind in (4, 6):
            return first[1 + depth // 8 * (3 if kind == 6 else 1)] < 16
        clear = b.find(b"tRNS", 0, data)
        if kind == 3 and clear > 0:
            n = struct.unpack(">I", b[clear - 4:clear])[0]
            index = first[1] >> (8 - depth)
            return index < n and b[clear + 4 + index] < 16
    except (struct.error, zlib.error, IndexError):
        pass
    return False


def attributes(p: dict) -> str:
    """The size and cut-out class of a picture, as `<img>` attributes."""
    size = f' width="{p["w"]}" height="{p["h"]}"' if p.get("w") and p.get("h") else ""
    return size + (' class="cut"' if p.get("cut") else "")


def figure(p: dict) -> str:
    """One picture with its caption. Pressing it opens the file."""
    w, h = p.get("w") or 0, p.get("h") or 0
    shape = "" if not (w and h) else " wide" if w >= WIDE * h else " tall" if w <= TALL * h else ""
    caption, src = html.escape(p.get("caption") or ""), html.escape(p["src"])
    return (f'<figure class="pic{shape}"><a href="{src}"><img src="{src}" alt="{caption}"'
            f'{attributes(p)} loading="lazy"></a>'
            + (f"<figcaption>{caption}</figcaption>" if caption else "") + "</figure>")


def place(body: str, pictures: list[dict]) -> tuple[str, str]:
    """`(article, gallery)`: each picture before the paragraph it was placed
    at, and the ones with no section left to stand in as a Gallery.

    A picture is `{src, caption, section, paragraph, w, h, cut}`."""
    heads = [(m.start(), m.end(), _key(m[2])) for m in _HEADING.finditer(body)]
    spots, rest = [], []
    for order, p in enumerate(pictures):
        at = next((i for i, x in enumerate(heads) if x[2] == _key(p["section"])), None)
        if at is None:
            rest.append(p)
            continue
        start = heads[at][1]
        stop = heads[at + 1][0] if at + 1 < len(heads) else len(body)
        paras = [start + m.start() for m in re.finditer(r"<p\b", body[start:stop])]
        n = min(max(int(p.get("paragraph") or 1), 1), len(paras) or 1)
        spots.append((paras[n - 1] if paras else start, order, figure(p)))
    for where, _order, html_ in sorted(spots, reverse=True):
        body = body[:where] + html_ + body[where:]
    gallery = "".join(figure(p) for p in rest)
    return body, f'<h2>{GALLERY}</h2><div class="gallery">{gallery}</div>' if gallery else ""


def strip(fragment: str) -> str:
    """An article fragment without its pictures, for saving an edit."""
    return _FIGURE.sub("", fragment or "")
