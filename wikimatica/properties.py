"""Hybrid facts: a natural-language fact, with a property and value where
one applies.

A fact is always its statement. Where the statement states a common property
("Elias has green eyes") Python reads the property and value out of the
wording, for free, and the infobox is built from them. Most facts carry no
property and need none.

NO MODEL CALL. The patterns below are the whole of the mechanical reading; a
property and value typed on a fact (`facts.property`, `facts.value`) override
it, and a property typed there that is not in the vocabulary becomes one of
the world's own.

THE INFOBOX OMITS WHAT IS AMBIGUOUS. A single-valued property stated two
different ways is left out and the article prose explains it; nothing here
picks a winner.
"""
from __future__ import annotations

import json
import re
import sqlite3

# (key, label, group). Order is the infobox's order.
VOCABULARY = (
    ("species", "Species", "Identity"),
    ("gender", "Gender", "Identity"),
    ("title", "Title", "Identity"),
    ("age", "Age", "Physical"),
    ("height", "Height", "Physical"),
    ("weight", "Weight", "Physical"),
    ("eye_colour", "Eye colour", "Physical"),
    ("hair_colour", "Hair colour", "Physical"),
    ("birth_date", "Born", "Biographical"),
    ("birthplace", "Birthplace", "Biographical"),
    ("occupation", "Occupation", "Biographical"),
    ("nationality", "Nationality", "Biographical"),
    ("rank", "Rank", "Social"),
    ("location", "Location", "Geographical"),
    ("population", "Population", "Geographical"),
    ("climate", "Climate", "Geographical"),
    ("capital", "Capital", "Geographical"),
    ("founder", "Founder", "Organisational"),
    ("leadership", "Leader", "Organisational"),
    ("headquarters", "Headquarters", "Organisational"),
    ("creator", "Creator", "Object"),
    ("owner", "Owner", "Object"),
    ("material", "Material", "Object"),
    ("established", "Established", "Historical"),
    ("destroyed", "Destroyed", "Historical"),
    ("status", "Status", "General"),
)
LABELS = {k: label for k, label, _ in VOCABULARY}
_ORDER = {k: i for i, (k, _, _) in enumerate(VOCABULARY)}

_V = r"(?P<v>[^.;]+?)"                       # a value: up to the clause's end
_END = r"(?:[.;]|,| and | but | who | which | that | when | while |$)"

# Each pattern is tried against the statement with its subject removed, so it
# opens on the verb. Both spellings are carried wherever a word has two.
_PATTERNS: tuple[tuple[str, str], ...] = (
    ("eye_colour", rf"^(?:has|have|had) {_V} eyes{_END}"),
    ("eye_colour", rf"^(?:his|her|their|its) eyes (?:are|were) {_V}{_END}"),
    ("hair_colour", rf"^(?:has|have|had) {_V} hair{_END}"),
    ("hair_colour", rf"^(?:his|her|their|its) hair (?:is|was) {_V}{_END}"),
    ("age", r"^(?:is|was) (?P<v>\d{1,4}|[a-z]+(?:-[a-z]+)?)(?: |-)years?(?: |-)old\b"),
    ("age", r"^(?:is|was) aged (?P<v>\d{1,4})\b"),
    ("height", rf"^(?:is|was|stands) {_V} tall{_END}"),
    ("weight", rf"^weighs {_V}{_END}"),
    ("birth_date", r"^was born (?:in|on) (?P<v>(?:the )?(?:year )?\d[^.;,]*)"),
    ("birthplace", rf"^was born (?:in|at|on) (?P<v>(?!the year)[A-Z][^.;,]*?){_END}"),
    ("occupation", rf"^(?:works|worked|serves|served) as (?:an? |the )?{_V}{_END}"),
    ("occupation", rf"^(?:is|was) (?:an? |the ){_V} by (?:trade|profession){_END}"),
    ("nationality", rf"^(?:is|was) a (?:citizen|subject|native) of {_V}{_END}"),
    ("rank", rf"^(?:holds|held) the rank of {_V}{_END}"),
    ("gender", r"^(?:is|was) (?:a |an )?(?P<v>male|female|man|woman|boy|girl|non-binary|nonbinary)\b"),
    ("species", rf"^(?:is|was) (?:an? )?{_V} by species{_END}"),
    ("population", rf"^has a population of {_V}{_END}"),
    ("climate", rf"^has an? {_V} climate{_END}"),
    ("capital", rf"^(?:its|the) capital (?:is|was) {_V}{_END}"),
    ("capital", rf"^has (?:its|a) capital (?:at|in) {_V}{_END}"),
    ("location", rf"^(?:is|was) (?:located|situated) (?:in|on|at|near) {_V}{_END}"),
    ("location", rf"^(?:lies|lay|stands|stood|sits|sat) (?:in|on|at|near|beneath|above) {_V}{_END}"),
    ("founder", rf"^was (?:founded|established) by {_V}{_END}"),
    ("established", r"^was (?:founded|established|built|formed) (?:in|on) (?P<v>[^.;,]+)"),
    ("destroyed", rf"^was (?:destroyed|razed|burned|burnt) (?:in|by|during) {_V}{_END}"),
    ("leadership", rf"^(?:is|was) (?:led|ruled|governed|commanded|headed) by {_V}{_END}"),
    ("headquarters", rf"^(?:is|was) (?:headquartered|based) (?:in|at) {_V}{_END}"),
    ("creator", rf"^was (?:created|forged|made|crafted|built|written|invented) by {_V}{_END}"),
    ("owner", rf"^(?:is|was) owned by {_V}{_END}"),
    ("owner", rf"^belongs to {_V}{_END}"),
    ("material", rf"^(?:is|was) (?:made|forged|carved|woven|built) (?:of|from|out of) {_V}{_END}"),
    # "is missing his left arm" is not a missing person, and "died before his
    # reincarnation" is not a dead one.
    ("status", r"^(?:is|was) (?P<v>dead|deceased|alive|extinct|destroyed|abandoned"
               r"|missing(?! (?:his|her|their|its|an?|the|one|two|some)\b))\b"),
    ("status", r"^(?P<v>died)\b(?!.*\breincarnat)"),
)
_COMPILED = tuple((k, re.compile(p, re.I)) for k, p in _PATTERNS)
_STATUS = {"died": "Deceased", "dead": "Deceased", "deceased": "Deceased"}
_GENDER = {"man": "Male", "boy": "Male", "woman": "Female", "girl": "Female",
           "nonbinary": "Non-binary"}
_SPLIT_KEY = re.compile(r"[^a-z0-9]+")


def key_of(text: str) -> str:
    """A property's key from whatever was typed: case, punctuation and a
    plural `s` do not make a second property. A label in the vocabulary maps
    to its key."""
    k = _SPLIT_KEY.sub("_", (text or "").lower()).strip("_")
    if not k:
        return ""
    for key, label in LABELS.items():
        if k in (key, _SPLIT_KEY.sub("_", label.lower())):
            return key
    k = k.replace("color", "colour")
    if k in LABELS:
        return k
    if k.endswith("s") and k[:-1] in LABELS:
        return k[:-1]
    return k


def label_of(key: str) -> str:
    return LABELS.get(key) or key.replace("_", " ").capitalize()


def _body(statement: str, names: list[str]) -> str:
    """The statement with its subject taken off the front."""
    s = (statement or "").strip()
    for name in sorted(names, key=len, reverse=True):
        if name and s.lower().startswith(name.lower() + "'s "):
            return "'s " + s[len(name) + 3:].strip()
        if name and s.lower().startswith(name.lower() + "\u2019s "):
            return "'s " + s[len(name) + 3:].strip()
        if name and s.lower().startswith(name.lower() + " "):
            return s[len(name):].strip()
    m = re.match(r"(?:he|she|they|it) ", s, re.I)
    return s[m.end():] if m else s


_COLOURS = re.compile(
    r"\b(?:red|crimson|scarlet|ginger|auburn|orange|amber|copper|bronze|gold|"
    r"golden|yellow|blond|blonde|brown|brunette|chestnut|hazel|green|emerald|"
    r"teal|turquoise|aqua|blue|azure|navy|indigo|violet|purple|lavender|pink|"
    r"magenta|white|silver|platinum|grey|gray|black|ebony|raven|rainbow|dark|"
    r"light|pale|fair|\w+-coloured|colou?rless)\b", re.I)
_MEASURE = re.compile(
    r"\b(?:feet|foot|ft|inch|inches|cm|mm|metres?|meters?|centimetres?|"
    r"centimeters?|m)\b", re.I)


def _sense(key: str, value: str) -> str:
    """The value, or '' where the wording fitted and the meaning did not:
    "has six eyes" is not an eye colour and "is exceptionally tall" is not a
    height."""
    if key in ("eye_colour", "hair_colour"):
        return value if _COLOURS.search(value) else ""
    if key == "height":
        value = re.split(r" (?:is|was|stands) ", value)[-1]
        return value if _MEASURE.search(value) else ""
    if key == "leadership":
        value = re.sub(r"(?i)^an? .*? (?:named|called) ", "", value)
        return "" if re.match(r"(?i)an? ", value) else value
    return value


def _tidy(key: str, value: str) -> str:
    v = re.sub(r"\s+", " ", value).strip(" ,.;:-")
    if key in ("eye_colour", "hair_colour"):
        # "long blonde hair, sharp features, and bright green eyes": the eyes
        # are the part after the last join, never the run before the noun.
        v = re.split(r",\s*(?:and )?| and | with ", v)[-1].strip()
    if key == "occupation":
        v = re.split(r" (?:in|at|for|under|with|near) ", v)[0]
    v = re.sub(r"^(?:a|an|the) ", "", v, flags=re.I) if key in (
        "occupation", "rank") else v
    low = v.lower()
    if key == "status":
        return _STATUS.get(low, v.capitalize())
    if key == "gender":
        return _GENDER.get(low, v.capitalize())
    return v[:1].upper() + v[1:] if v else ""


_HEDGED = re.compile(
    r"\b(?:not|never|no longer|may|might|perhaps|possibly|"
    r"claims?|claimed|believes?|believed|rumou?red|allegedly|"
    r"pretends?|pretended)\b", re.I)

# General nouns that appear in possessive/of constructions without being
# infobox properties ("his voice is quiet", "her hand was cold").
_STOP_KEYS = frozenset({
    "name", "names", "voice", "hand", "hands", "face", "body", "head",
    "mind", "heart", "soul", "life", "death", "way", "time", "day", "night",
    "year", "years", "place", "world", "story", "part", "side", "end",
    "thing", "things", "word", "words", "work", "job", "plan", "goal",
    "reason", "fact", "truth", "problem", "answer", "question", "choice",
    "mother", "father", "brother", "sister", "friend", "enemy", "wife",
    "husband", "son", "daughter", "family", "home", "room", "house",
    "group", "people", "person", "man", "woman", "child", "children",
    "feeling", "mood", "tone", "look", "manner", "habit", "memory",
    "past", "future", "role", "purpose", "strength", "weakness",
    "size", "shape", "colour", "color", "sound", "smell", "taste",
    "left", "right", "first", "last", "only", "real", "true", "own",
    "number", "amount", "level_of", "kind", "type", "sort", "form",
    "power", "powers", "ability", "abilities", "skill", "skills",
    "eyes", "hair",
})

_DISCOVER_PATTERNS = (
    re.compile(rf"^(?:his|her|their|its|'s) (?P<k>[a-z][a-z -]{{2,22}}) (?:is|was) {_V}{_END}", re.I),
    re.compile(rf"^(?:has|have|had|holds|held|carries|carried|wields|wielded) (?:a |an |the )?(?P<k>[a-z][a-z -]{{2,22}}) of {_V}{_END}", re.I),
    re.compile(rf"^(?P<k>[a-z][a-z -]{{2,20}}):\s*{_V}{_END}", re.I),
)


def _valid_value(value: str) -> bool:
    return bool(value) and len(value) <= 60 and len(value.split()) <= 6


def _read_custom(body: str, extra_keys: tuple[str, ...] | list[str]) -> list[tuple[str, str]]:
    """Read enabled world-specific properties from a stripped statement body."""
    out: list[tuple[str, str]] = []
    for key in extra_keys:
        phrase = re.escape(key.replace("_", " "))
        pats = (
            rf"^(?:his|her|their|its|'s) {phrase} (?:is|was) {_V}{_END}",
            rf"^(?:has|have|had|holds|held|carries|carried|wields|wielded) (?:a |an |the )?{phrase} of {_V}{_END}",
            rf"^(?:has|have|had|holds|held|possesses|possessed) (?:a |an |the )?{_V} {phrase}{_END}",
            rf"^{phrase}\s*:\s*{_V}{_END}",
        )
        for p in pats:
            m = re.search(p, body, re.I)
            if not m:
                continue
            value = _tidy(key, m.group("v"))
            if _valid_value(value):
                out.append((key, value))
                break
    return out


def read(statement: str, names: list[str],
         extra_keys: tuple[str, ...] | list[str] = ()) -> tuple[str, str]:
    """The first `(key, value)` the wording states, or `('', '')`."""
    found = read_all(statement, names, extra_keys=extra_keys)
    return found[0] if found else ("", "")


def read_all(statement: str, names: list[str],
             extra_keys: tuple[str, ...] | list[str] = ()) -> list[tuple[str, str]]:
    """Every `(key, value)` the wording states, one per property. A negated
    or hedged statement states none: "may have green eyes" is not a value."""
    body = _body(statement, names)
    if _HEDGED.search(body):
        return []
    out, seen = [], set()
    for key, pattern in _COMPILED:
        if key in seen:
            continue
        # "has long white hair and pale yellow eyes" states two properties,
        # so a `has` pattern is tried on each joined part as well.
        for part in [body] + [f"has {p}" for p in re.split(
                r",| and ", body[4:])] if body.lower().startswith("has ") \
                else [body]:
            m = pattern.search(part)
            if not m:
                continue
            value = _sense(key, _tidy(key, m.group("v")))
            if key == "location":          # "near a river" is not in one
                side = part[:m.start("v")].split()[-1].lower()
                if side in ("near", "beneath", "above"):
                    value = f"{side.capitalize()} {value[:1].lower()}{value[1:]}" \
                        if re.match(r"(?i)(?:an?|the) ", value) \
                        else f"{side.capitalize()} {value}"
            if _valid_value(value):
                out.append((key, value))
                seen.add(key)
                break
    if extra_keys:
        todo = [k for k in extra_keys if k and k not in seen]
        for key, value in _read_custom(body, todo):
            if key not in seen:
                out.append((key, value))
                seen.add(key)
    return out


def of_fact(row, names: list[str],
            extra_keys: tuple[str, ...] | list[str] = ()) -> list[tuple[str, str, str]]:
    """`[(key, value, by)]` for one fact row: what the author typed where
    they typed it (`by='author'`), otherwise every mechanical reading."""
    keys = row.keys() if hasattr(row, "keys") else row
    typed = (row["property"] or "").strip() if "property" in keys else ""
    if typed == "-":                         # the author said: no property
        return []
    if typed:
        return [(key_of(typed), (row["value"] or "").strip(), "author")]
    return [(k, v, "machine") for k, v in read_all(row["statement"], names,
                                                   extra_keys=extra_keys)]


def world_config(con: sqlite3.Connection, world_id: int) -> dict:
    """`{enabled: [...], dismissed: [...]}` for a world's discovered/custom
    properties, stored under settings key `props:<world_id>`."""
    row = con.execute("SELECT value FROM settings WHERE key=?",
                      (f"props:{world_id}",)).fetchone()
    if not row or not row["value"]:
        return {"enabled": [], "dismissed": []}
    try:
        data = json.loads(row["value"])
    except Exception:
        return {"enabled": [], "dismissed": []}
    en = [key_of(k) for k in data.get("enabled", []) if key_of(k) and key_of(k) not in LABELS]
    di = [key_of(k) for k in data.get("dismissed", []) if key_of(k) and key_of(k) not in LABELS]
    return {"enabled": list(dict.fromkeys(en)),
            "dismissed": list(dict.fromkeys(di))}


def _save_world_config(con: sqlite3.Connection, world_id: int, cfg: dict) -> None:
    con.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        (f"props:{world_id}", json.dumps({
            "enabled": list(dict.fromkeys(cfg.get("enabled", []))),
            "dismissed": list(dict.fromkeys(cfg.get("dismissed", []))),
        })))


def enable_property(con: sqlite3.Connection, world_id: int, name: str) -> str:
    """Enable a world-specific property by name or key. Returns its key, or ''
    if blank or already in the built-in vocabulary."""
    key = key_of(name)
    if not key or key in LABELS:
        return ""
    cfg = world_config(con, world_id)
    if key not in cfg["enabled"]:
        cfg["enabled"].append(key)
    cfg["dismissed"] = [k for k in cfg["dismissed"] if k != key]
    _save_world_config(con, world_id, cfg)
    return key


def disable_property(con: sqlite3.Connection, world_id: int, name: str) -> None:
    key = key_of(name)
    cfg = world_config(con, world_id)
    cfg["enabled"] = [k for k in cfg["enabled"] if k != key]
    _save_world_config(con, world_id, cfg)


def dismiss_property(con: sqlite3.Connection, world_id: int, name: str) -> None:
    key = key_of(name)
    if not key or key in LABELS:
        return
    cfg = world_config(con, world_id)
    cfg["enabled"] = [k for k in cfg["enabled"] if k != key]
    if key not in cfg["dismissed"]:
        cfg["dismissed"].append(key)
    _save_world_config(con, world_id, cfg)


def discover(con: sqlite3.Connection, world_id: int, *,
             min_entities: int = 2) -> list[dict]:
    """Scan a world's non-obsolete facts for recurring properties outside the
    built-in vocabulary. Zero LLM calls.

    Returns `[{key, label, count, entities, samples}]` for candidates stated on
    at least `min_entities` distinct entities and not already enabled or
    dismissed."""
    cfg = world_config(con, world_id)
    skip = set(LABELS) | set(cfg["enabled"]) | set(cfg["dismissed"])
    alias_map: dict[int, list[str]] = {}
    for r in con.execute(
            "SELECT a.entity_id, a.alias FROM aliases a JOIN entities e "
            "ON e.id=a.entity_id WHERE e.world_id=?", (world_id,)):
        alias_map.setdefault(r["entity_id"], []).append(r["alias"])

    buckets: dict[str, dict] = {}
    for f in con.execute(
            "SELECT f.entity_id, f.statement, f.property, e.name "
            "FROM facts f JOIN entities e ON e.id=f.entity_id "
            "WHERE e.world_id=? AND f.status != 'obsolete' "
            "AND e.status != 'obsolete'", (world_id,)):
        if (f["property"] or "").strip():
            continue
        names = [f["name"]] + alias_map.get(f["entity_id"], [])
        body = _body(f["statement"], names)
        if _HEDGED.search(body):
            continue
        for pat in _DISCOVER_PATTERNS:
            m = pat.search(body)
            if not m:
                continue
            raw_k = m.group("k").strip()
            if len(raw_k.split()) > 2:
                continue
            key = key_of(raw_k)
            if not key or key in skip or key in _STOP_KEYS or len(key) < 3:
                continue
            val = _tidy(key, m.group("v"))
            if not _valid_value(val):
                continue
            b = buckets.setdefault(key, {"count": 0, "eids": set(), "samples": []})
            b["count"] += 1
            b["eids"].add(f["entity_id"])
            if len(b["samples"]) < 4:
                b["samples"].append((f["name"], val))
            break

    out = []
    for key, b in buckets.items():
        if len(b["eids"]) < min_entities:
            continue
        out.append({
            "key": key, "label": label_of(key),
            "count": b["count"], "entities": len(b["eids"]),
            "samples": b["samples"],
        })
    out.sort(key=lambda x: (-x["entities"], -x["count"], x["label"]))
    return out


def infobox(con: sqlite3.Connection, entity_id: int,
            allowed: set[int] | None = None,
            statuses: tuple[str, ...] = ("canon", "provisional")) -> list[dict]:
    """`[{key, label, value, facts}]` for the infobox, vocabulary order then
    the world's own. A property with two different values is omitted; one the
    author typed beats any number read mechanically."""
    e = con.execute("SELECT name, type, world_id FROM entities WHERE id=?",
                    (entity_id,)).fetchone()
    if not e:
        return []
    # A PERSON IS NOT KEPT ANYWHERE. "Sits on a tall throne" is where he was
    # that minute, and "belongs to the slime race" is nobody's property.
    passing = ("location", "owner") if e["type"] == "character" else ()
    extra = world_config(con, e["world_id"])["enabled"]
    names = [e["name"]] + [r["alias"] for r in con.execute(
        "SELECT alias FROM aliases WHERE entity_id=?", (entity_id,))]
    marks = ",".join("?" * len(statuses))
    found: dict[str, dict] = {}
    for f in con.execute(
            f"SELECT * FROM facts WHERE entity_id=? AND status IN ({marks}) "
            f"ORDER BY id", (entity_id, *statuses)):
        if allowed is not None and f["chapter_id"] not in allowed:
            continue
        for key, value, by in of_fact(f, names, extra_keys=extra):
            if not key or not value or (by == "machine" and key in passing):
                continue
            slot = found.setdefault(key, {"author": {}, "machine": {}})
            slot[by].setdefault(value.lower(), {"value": value, "facts": []})[
                "facts"].append(f["id"])
    out = []
    for key, slot in found.items():
        values = slot["author"] or slot["machine"]
        if len(values) != 1:
            continue                         # ambiguous: left to the prose
        only = next(iter(values.values()))
        out.append({"key": key, "label": label_of(key),
                    "value": only["value"], "facts": only["facts"]})
    out.sort(key=lambda p: (_ORDER.get(p["key"], len(_ORDER)), p["label"]))
    return out


def world_properties(con: sqlite3.Connection, world_id: int) -> list[dict]:
    """Every property a picker should offer: the vocabulary, enabled world
    properties, and any typed on this world's facts."""
    out = [{"id": label, "label": label} for _, label, _ in VOCABULARY]
    seen = set(LABELS)
    for key in world_config(con, world_id)["enabled"]:
        if key and key not in seen:
            seen.add(key)
            out.append({"id": label_of(key), "label": label_of(key)})
    for r in con.execute(
            "SELECT DISTINCT f.property FROM facts f JOIN entities e "
            "ON e.id=f.entity_id WHERE e.world_id=? AND f.property != '' "
            "AND f.property != '-'", (world_id,)):
        key = key_of(r["property"])
        if key and key not in seen:
            seen.add(key)
            out.append({"id": label_of(key), "label": label_of(key)})
    return out
