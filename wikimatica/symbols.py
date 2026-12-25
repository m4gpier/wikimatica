"""The universal symbols: one mark per kind of thing, app and website alike.

His rulings of 2026-12-15 (the Codex design session):

- a universal set of symbols that stands in for any missing image, with a
  base set recognisable throughout the UI;
- simple marks at the logographic complexity of the Wikimatica icon;
- the character symbol is a token with a half-opacity centre dot, because a
  character is not always a person;
- no decorative underlines. Every element of a symbol helps recognise it; a
  half-opacity element is optional;
- nine general-purpose symbols of very different shapes, for categories
  nobody thought of.

Forty symbols. Each is the inner markup of a 24x24 SVG drawn with
`currentColor`, so a symbol takes the colour of whatever it sits in and one
set serves every theme.
"""
from __future__ import annotations

import html


def _line(d: str, alpha: float = 1) -> str:
    return f'<path d="{d}"' + (f' opacity="{alpha}"' if alpha != 1 else "") + "/>"


def _solid(d: str, alpha: float = 1) -> str:
    return (f'<path d="{d}" stroke="none" fill="currentColor"'
            + (f' opacity="{alpha}"' if alpha != 1 else "") + "/>")


def _dot(x: float, y: float, r: float, alpha: float = 1) -> str:
    return (f'<circle cx="{x}" cy="{y}" r="{r}" fill="currentColor" stroke="none"'
            + (f' opacity="{alpha}"' if alpha != 1 else "") + "/>")


def _ring(x: float, y: float, r: float, alpha: float = 1) -> str:
    return (f'<circle cx="{x}" cy="{y}" r="{r}"'
            + (f' opacity="{alpha}"' if alpha != 1 else "") + "/>")


SHAPES: dict[str, str] = {
    # --- the default entity types ---
    "characters": _line("M12 2.5 21 12 12 21.5 3 12Z") + _dot(12, 12, 3, .5),
    "locations": ('<path opacity=".47" d="m12 18 5-8 5 8"/>'
                  '<path d="m2 18 7-12 7 12Z"/>' + _dot(17.5, 5, 2.45)),
    "factions": _line("M4.5 21V3") + _solid("M4.5 4H21l-3.5 5 3.5 5H4.5Z"),
    "items": ('<path d="m3.5 7.5 8.5-4.6 8.5 4.6v9L12 21l-8.5-4.5Z"/>'
              '<path d="M3.7 7.5 12 12l8.3-4.5M12 12v8.4" opacity=".52"/>'),
    "concepts": (_ring(12, 14.2, 7.1) + _dot(12, 14.2, 2.6, .5)
                 + _line("M12 1.6v1.9M3.5 4.7l1.4 1.4m15.6-1.4-1.4 1.4", .5)),
    # --- optional categories ---
    "species": ('<path d="M5 18Q2 5 20 4q0 17-15 14Z"/>'
                '<path opacity=".52" d="m3 21 11-11"/>'),
    "skills": _solid("M14 1 4 14h7l-1 9 10-14h-7Z") + _dot(5, 5, 2, .45),
    "vehicles": (_ring(12, 12, 8.4) + _line("m5 8 7 4 7-4m-7 4v8", .55)
                 + _dot(12, 12, 2.7)),
    "ships": (_solid("M2.5 16.2h19l-3.5 4H6z") + _line("M11 3v10H3.5Z")
              + _solid("m14 3 7 10h-7z", .5)),
    "technology": (_line("M4 6h7v12h9M4 18h3m8-12h5") + _dot(4, 6, 2.8)
                   + _dot(20, 18, 2.8, .5) + _dot(20, 6, 2, .55)),
    "magic": (_solid("M9 3.5Q10.5 12 17 13.5 10.5 15 9 23 7.5 15 1 13.5 "
                     "7.5 12 9 3.5Z")
              + _solid("M18 1Q19 5.5 23 6.5 19 7.5 18 12 17 7.5 13 6.5 "
                       "17 5.5 18 1Z", .5)),
    "titles": _line("M3 6.5 8 12l4-8 4 8 5-5.5L19 19H5Z"),
    "buildings": (_line("M3 11 12 3l9 8M5 9v11h14V9")
                  + _solid("M10 13h4v7h-4Z", .55)),
    "settlements": (_solid("M2 9h5v11H2zm15 3h5v8h-5Z", .5)
                    + _solid("M9 3h6v17H9Z")),
    "regions": (_line("M3 6l6-3 6 3 6-3v15l-6 3-6-3-6 3Z")
                + _line("M9 3v15m6-12v15", .5)),
    "worlds": (_ring(12, 12, 7.7)
               + _line("M4 12C-4 21 14 17 20 11Q24 7 19 7", .63)),
    "languages": ('<g stroke-width="1.95">'
                  + _line("M2 5.5h12M8 2.5v3M12 6q-1.7 6.2-9 9.5M5.3 8.6Q7 12 11 14")
                  + _line("M12 21 17 9.5 22 21m-8.3-3.7h6.6", .68) + "</g>"),
    "cultures": (_line("M3 8q5 0 9-5 4 5 9 5M3 16q5 0 9 5 4-5 9-5")
                 + _solid("M12 7 17 12 12 17 7 12Z", .52)),
    "religions": (_line("M12 2v4M4 6l3 3m13-3-3 3M2 14h4m12 0h4")
                  + _solid("M6 20a6 6 0 0 1 12 0Z", .65)),
    "materials": (_line("M3 18 6 8l6-5 6 5 3 10-9 3Z")
                  + _line("m6 8 6 4 6-4m-6 4v9", .5)),
    "food": (_line("M3 10h18q-1 10-9 10T3 10Z")
             + _line("m9 6 1-3m4 3 1-3", .55)),
    "currency": (_ring(12, 12, 10, .5)
                 + _line("M15.2 8.3C14.5 6.6 8.8 6.6 8.8 9.6c0 3.1 6.4 1.7 "
                         "6.4 4.8 0 3-5.7 3-6.4 1.3M12 5v14")),
    "documents": (_line("M5 3h10l4 4v14H5Z") + _line("M9 10h6m-6 5h4", .55)),
    # --- general purpose, for any custom category ---
    "voice": (_line("M3 10a9 7 0 1 1 8 7l-6 4 1-6q-3-2-3-5Z")
              + _dot(12, 10, 2.6, .5)),
    "star": (_solid("M12 1.5 15 9l7.5 3-7.5 3-3 7.5L9 15l-7.5-3L9 9Z")
             + _dot(19, 5, 2.35, .5)),
    "hex": (_line("M12 2.5 20.3 7v10L12 21.5 3.7 17V7Z")
            + _solid("M12 3v18l8-4V7Z", .5)),
    "spiral": (_line("M12 12c0-3 5-3 5 1 0 6-10 6-10-1 0-10 14-10 14 0 0 6-4.5 9-9 9")
               + _line("M12 21c-6 0-10-4-10-9 0-3 1.5-6 4-8", .5)),
    "waves": (_line("M2.5 9c6-9 13 9 19 0") + _line("M2.5 16c6-9 13 9 19 0", .5)),
    "bloom": (_solid("M12 11C1-1 23-1 12 11M12 13C1 25 23 25 12 13")
              + _solid("M11 12C-1 1-1 23 11 12M13 12C25 1 25 23 13 12", .5)),
    "eye": _line("M2 12Q12-2 22 12 12 26 2 12Z") + _dot(12, 12, 3.5, .5),
    "shards": (_solid("M2 20 9 4h6L8 20Z") + _solid("M11 20 18 4h4l-7 16Z", .5)),
    "loop": (_line("M12 12C-1-6-1 30 12 12")
             + _line("M12 12C25-6 25 30 12 12", .55)),
    # --- wiki and author tools ---
    "works": (_line("M5 18V5q0-2 3-2h11v18H8q-6-2 0-5h11")
              + _line("M10 3v7l2-2 2 2V3", .5)),
    "chapters": ('<path d="M12 7 3 4v13l9 3Z"/>'
                 '<path d="m12 7 9-3v13l-9 3" opacity=".52"/>'),
    "events": ('<path opacity=".48" d="M2 12h20"/>' + _dot(6, 12, 2.8)
               + _solid("m16 6 5 6-5 6-5-6Z")),
    "groups": _dot(12, 5.5, 3.7) + _dot(6, 16.5, 3.7, .53) + _dot(18, 16.5, 3.7, .53),
    "relationships": (_line("M6 15 18 9", .65) + _dot(5.5, 15.5, 4)
                      + _dot(18.5, 8.5, 4, .6)),
    "threads": (_line("M4 5h12a3.5 3.5 0 0 1 0 7H8a3.5 3.5 0 0 0 0 7h12")
                + _dot(4, 5, 2.6) + _dot(20, 19, 2.8, .5)),
    "timeline": (_line("M3 12h18M7 5v7m10 0v7") + _dot(7, 5, 2.6)
                 + _dot(17, 19, 2.6, .5)),
    "all": ('<path d="M9 5h12M9 12h12M9 19h8"/>'
            '<g opacity=".55" stroke="none" fill="currentColor">'
            '<circle cx="3" cy="5" r="2.1"/><circle cx="3" cy="12" r="2.1"/>'
            '<circle cx="3" cy="19" r="2.1"/></g>'),
}

LABELS: dict[str, str] = {
    "characters": "Characters", "locations": "Locations",
    "factions": "Organisations", "items": "Objects",
    "concepts": "Concepts & Lore", "species": "Species", "skills": "Skills",
    "vehicles": "Vehicles", "ships": "Ships", "technology": "Technology",
    "magic": "Magic", "titles": "Titles", "buildings": "Buildings",
    "settlements": "Settlements", "regions": "Regions", "worlds": "Worlds",
    "languages": "Languages", "cultures": "Cultures",
    "religions": "Religions", "materials": "Materials",
    "food": "Food & drink", "currency": "Currency", "documents": "Documents",
    "voice": "Voice", "star": "Star", "hex": "Hex", "spiral": "Spiral",
    "waves": "Waves", "bloom": "Bloom", "eye": "Eye", "shards": "Shards",
    "loop": "Loop", "works": "Works", "chapters": "Chapters",
    "events": "Events", "groups": "Groups", "relationships": "Relationships",
    "threads": "Plot threads", "timeline": "Timeline", "all": "All articles",
}

DEFAULT_TYPES = ("characters", "locations", "factions", "items", "concepts")
GENERAL = ("voice", "star", "hex", "spiral", "waves", "bloom", "eye",
           "shards", "loop")
TOOLS = ("works", "chapters", "events", "groups", "relationships", "threads",
         "timeline", "all")
OPTIONAL = tuple(k for k in SHAPES
                 if k not in DEFAULT_TYPES + GENERAL + TOOLS)

# An entity type KEY to its symbol. The keys are the record's own
# (`character`, `faction`, `item`); a world's custom key that matches a
# symbol's name, singular or plural, takes that symbol.
TYPE_SYMBOL = {
    "character": "characters", "location": "locations",
    "faction": "factions", "organisation": "factions",
    "item": "items", "object": "items", "concept": "concepts",
    "species": "species", "skill": "skills", "vehicle": "vehicles",
    "ship": "ships", "title": "titles", "building": "buildings",
    "settlement": "settlements", "region": "regions", "world": "worlds",
    "language": "languages", "culture": "cultures", "religion": "religions",
    "material": "materials", "document": "documents", "event": "events",
    "spell": "magic",
}

# The Wikimatica mark itself, for the bookmark and the footer credit.
MARK = ('<svg viewBox="4 4 56 56" fill="none" stroke="currentColor" '
        'stroke-width="5" stroke-linecap="round" role="img" '
        'aria-label="Wikimatica"><path d="M14 12V52M14 24H32M14 40H28"/>'
        '<circle cx="38" cy="24" r="6" fill="currentColor" stroke="none"/>'
        '<g opacity=".48"><path d="M28 40H40"/><circle cx="46" cy="40" r="6" '
        'fill="currentColor" stroke="none"/></g></svg>')


def for_type(key: str, chosen: str | None = None) -> str:
    """The symbol name an entity type draws with.

    `chosen` is the author's own pick for the category and wins when it names
    a real symbol. A custom type nobody assigned gets a general-purpose
    symbol picked from its key, so the same category keeps the same mark on
    every build."""
    if chosen and chosen in SHAPES:
        return chosen
    k = (key or "").strip().lower()
    if k in TYPE_SYMBOL:
        return TYPE_SYMBOL[k]
    if k in SHAPES:
        return k
    if k.endswith("s") and k[:-1] in TYPE_SYMBOL:
        return TYPE_SYMBOL[k[:-1]]
    if k + "s" in SHAPES:
        return k + "s"
    return GENERAL[sum(k.encode("utf-8")) % len(GENERAL)]


def svg(name: str, size: int | None = None, cls: str = "sym",
        title: str = "") -> str:
    """One symbol as inline SVG. An unknown name draws the Hex."""
    shape = SHAPES.get(name) or SHAPES["hex"]
    dims = f' width="{size}" height="{size}"' if size else ""
    label = (f' role="img" aria-label="{html.escape(title, quote=True)}"'
             if title else ' aria-hidden="true"')
    return (f'<svg class="{cls}" viewBox="0 0 24 24"{dims} fill="none" '
            f'stroke="currentColor" stroke-width="2.25" stroke-linecap="round" '
            f'stroke-linejoin="round"{label}>{shape}</svg>')


def type_svg(key: str, chosen: str | None = None, size: int | None = None,
             cls: str = "sym") -> str:
    return svg(for_type(key, chosen), size=size, cls=cls)
