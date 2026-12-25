"""Obsidian vault export: entity articles as Markdown notes with [[wikilinks]],
YAML frontmatter, and per-category folders. A vault is just a folder of .md
files — point Obsidian at the output directory and the graph view mirrors the
wiki's link structure.

The generated article HTML is a closed set of tags (h2 h3 p ul li b strong em
i small br plus linkified <a>), so conversion is a small HTMLParser rather
than a dependency.
"""
import functools
import json
import re
from html.parser import HTMLParser

_j = functools.partial(json.dumps, ensure_ascii=False)

TYPE_LABELS = {"character": "Characters", "location": "Locations",
               "faction": "Organisations", "concept": "Concepts & Lore",
               "item": "Objects"}

_ENTITY_HREF = re.compile(r"^/world/\d+/entity/(\d+)$")
_BAD_FILE = re.compile(r'[\\/:*?"<>|#^\[\]]')


def note_names(entities) -> dict[int, str]:
    """Filesystem- and wikilink-safe note name per entity id, unique across
    the vault (Obsidian resolves [[links]] by note name, folder-independent)."""
    names: dict[int, str] = {}
    taken: set[str] = set()
    from .web import display_name
    for e in entities:
        # THE NOTE NAME IS THE LINK TARGET, so the casing has to happen
        # HERE and nowhere else: case the [[link]] without casing the
        # file and every connection in the vault breaks.
        shown = display_name(e["name"])
        base = _BAD_FILE.sub("", shown).strip().rstrip(".") or f"entity-{e['id']}"
        name = base if base.lower() not in taken else f"{base} ({e['id']})"
        taken.add(name.lower())
        names[e["id"]] = name
    return names


class _HTML2MD(HTMLParser):
    """Converts the wiki's constrained article HTML to Markdown. Entity links
    become wikilinks via the resolver; other links flatten to their text."""

    def __init__(self, wikilink):
        super().__init__()
        self.wikilink = wikilink
        self.parts: list[str] = []
        self.a_entity: int | None = None
        self.a_buf: list[str] | None = None

    def _emit(self, s: str) -> None:
        (self.a_buf if self.a_buf is not None else self.parts).append(s)

    def handle_starttag(self, tag, attrs):
        if tag in ("h2", "h3"):
            self._emit("\n\n" + ("## " if tag == "h2" else "### "))
        elif tag == "p":
            self._emit("\n\n")
        elif tag == "ul":
            self._emit("\n")
        elif tag == "li":
            self._emit("\n- ")
        elif tag in ("b", "strong"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag == "br":
            self._emit("\n")
        elif tag == "a":
            m = _ENTITY_HREF.match(dict(attrs).get("href") or "")
            self.a_entity = int(m.group(1)) if m else None
            self.a_buf = []

    def handle_endtag(self, tag):
        if tag in ("h2", "h3"):
            self._emit("\n")
        elif tag in ("b", "strong"):
            self._emit("**")
        elif tag in ("em", "i"):
            self._emit("*")
        elif tag == "a":
            text = "".join(self.a_buf or []).strip()
            eid, self.a_entity, self.a_buf = self.a_entity, None, None
            self.parts.append(self.wikilink(eid, text) if eid else text)

    def handle_data(self, data):
        self._emit(data)


def to_markdown(html_str: str, wikilink) -> str:
    p = _HTML2MD(wikilink)
    p.feed(html_str)
    p.close()
    md = "".join(p.parts)
    md = re.sub(r"[ \t]+\n", "\n", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


def make_wikilink(names: dict[int, str]):
    """Resolver: [[Note]] when the text is the note name, [[Note|text]]
    otherwise, plain text for entities outside the vault."""
    def wikilink(eid: int, text: str) -> str:
        name = names.get(eid)
        if not name:
            return text
        clean = text.replace("|", "/").replace("[", "").replace("]", "").strip()
        if not clean or clean.lower() == name.lower():
            return f"[[{name}]]"
        return f"[[{name}|{clean}]]"
    return wikilink


def entity_note(view: dict, names: dict[int, str], world_name: str,
                portrait_ref: str | None, asof) -> str:
    """One entity as a full Obsidian note: frontmatter, portrait embed,
    article body, connections (wikilinked), appearances, fact appendix."""
    e = view["entity"]
    wikilink = make_wikilink(names)
    fm = ["---"]
    if view["aliases"]:
        fm.append("aliases: [" + ", ".join(_j(a) for a in view["aliases"]) + "]")
    fm.append(f"type: {e['type']}")
    fm.append(f"world: {_j(world_name)}")
    fm.append(f"tags: [{e['type']}]")
    if not asof and e["narrative_status"]:
        fm.append(f"status: {_j(e['narrative_status'])}")
    fm.append(f"mentions: {view['total_mentions']}")
    fm.append(f"chapters: {view['chapters_present']}")
    if view["first_seen"]:
        fm.append(f"first_appearance: {_j(view['first_seen'])}")
    if view["last_seen"]:
        fm.append(f"last_appearance: {_j(view['last_seen'])}")
    if asof:
        fm.append(f"as_of: {_j(asof['label'])}")
    fm.append("---")

    parts = ["\n".join(fm)]
    if portrait_ref:
        parts.append(f"![[{portrait_ref}]]")
    parts.append(to_markdown(view["page_html"], wikilink))

    if view["rel_groups"]:
        lines = ["## Connections"]
        for g in view["rel_groups"]:
            lines.append(f"### {g['category']}")
            for r in g["rels"]:
                line = "- " + wikilink(r["other_id"], r["other_name"])
                if r["type"]:
                    line += f" — {r['type']}"
                    if r["note"]:
                        line += f" ({r['note']})"
                if r["overview"]:
                    line += f" — {r['overview']}"
                    if r["as_of_chapter"]:
                        line += f" *(as of Ch {r['as_of_chapter']})*"
                lines.append(line)
        parts.append("\n".join(lines))

    if view["appearances"]:
        lines = ["## Appearances"]
        for a in view["appearances"]:
            lines.append(f"- Ch {a['ordinal']} · {a['title'] or a['work_title']}"
                         f" — {a['count']} mention{'s' if a['count'] != 1 else ''}")
        parts.append("\n".join(lines))

    if view["fact_appendix"]:
        lines = ["## Recorded facts"]
        for g in view["fact_appendix"]:
            lines.append(f"### {g['category']}")
            for f in g["facts"]:
                line = "- " + to_markdown(f["html"], wikilink)
                if f["ordinal"]:
                    line += f" *(Ch {f['ordinal']})*"
                lines.append(line)
        parts.append("\n".join(lines))

    return "\n\n".join(parts) + "\n"


def home_note(world_name: str, sections, names: dict[int, str],
              generated: str, asof) -> str:
    """The vault's index note: every article, grouped by category."""
    total = sum(len(s["entries"]) for s in sections)
    parts = [f"# {world_name}",
             f"*{total} articles · exported {generated}"
             + (f" · as of {asof['label']}" if asof else "") + "*"]
    for s in sections:
        if not s["entries"]:
            continue
        lines = [f"## {s['label']}"]
        for e in s["entries"]:
            line = f"- [[{names[e['id']]}]]"
            if e["summary"] and not asof:
                line += f" — {e['summary']}"
            lines.append(line)
        parts.append("\n".join(lines))
    return "\n\n".join(parts) + "\n"
