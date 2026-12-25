"""Search synonyms: a concept, and the words a manuscript actually uses for it.

Plan 12.1, and open question 6 in section 15 — THE SHIPPED LIST IS HIS TO RULE.
What is settled is the mechanism; the words below are a first draft, measured
against his own record where his record had anything to say, and marked so he
can strike or extend any line.

WHY THIS EXISTS. A writer asks "how old is Timothy" and the record says
`Timothy is fourteen summers`. Nothing in the query appears in the fact. The
FTS index is a word-matcher and cannot bridge that on its own; a model can,
but a model is a call and this must work on Simple Search, which spends
nothing.

HOW IT IS APPLIED. A query word that names a concept, or that IS one of a
concept's words, expands to an OR of the whole group. Expansion is ADDITIVE
and never removes a term: the word he typed is always in the group, so a
search cannot get worse by knowing more words.

  age        ->  (age OR "years old" OR aged OR born OR birthday OR old)

`world_id` 0 is the shipped row and any world may override a concept by name;
a world row REPLACES the shipped words for that concept rather than adding to
them, because "no, in my book `home` means something narrower" has to be
sayable. Editing lives on the search page.
"""
import re
import sqlite3

# --------------------------------------------------------------------------
# THE SHIPPED DRAFT — his to rule (plan section 15, open question 6)
# --------------------------------------------------------------------------
# Grouped by what a writer goes looking for in a manuscript, not by grammar.
# Every word here is one that appears IN A FACT rather than in a question:
# expanding `age` to `how` would match half the record.
#
# Measured note, 2026-09-03: his own record's `pred` column is 39 `have` and
# 36 `be` out of 142 — the predicate carries almost no meaning on real prose,
# and the OBJECT carries it all. So these words are chosen to hit `obj` and
# the statement text, which is where "from another world" and "a peasant from
# Starton" actually live.
DEFAULTS: dict[str, tuple[str, ...]] = {
    # --- a person's own facts
    "age": ("age", "aged", "years old", "year old", "born", "birthday",
            "birth", "old", "young", "summers", "winters"),
    "height": ("height", "tall", "short", "feet", "inches", "towers",
               "stature"),
    "appearance": ("appearance", "hair", "eyes", "skin", "scar", "wears",
                   "dressed", "looks", "face", "build"),
    "name": ("name", "named", "called", "known as", "goes by", "styled"),
    "home": ("home", "from", "lives", "lived", "born in", "hails",
             "native", "raised", "resides", "village", "hometown"),
    "job": ("job", "work", "works", "trade", "profession", "occupation",
            "apprentice", "serves as", "employed"),
    "rank": ("rank", "title", "lord", "lady", "captain", "sir", "dame",
             "commands", "leads", "heir"),
    "species": ("species", "race", "kind", "breed", "human", "beast",
                "monster", "half"),
    # --- a person's ties
    "family": ("family", "father", "mother", "parent", "son", "daughter",
               "brother", "sister", "sibling", "uncle", "aunt", "cousin",
               "grandfather", "grandmother", "child", "kin"),
    "marriage": ("marriage", "married", "wife", "husband", "spouse",
                 "betrothed", "engaged", "wed", "widow"),
    "romance": ("romance", "loves", "in love", "courting", "lover",
                "affection", "kissed", "attracted"),
    "friendship": ("friendship", "friend", "ally", "companion", "trusts",
                   "confidant", "comrade"),
    "enmity": ("enmity", "enemy", "rival", "hates", "opposes", "betrayed",
               "feud", "nemesis"),
    "faction": ("faction", "member", "belongs to", "joined", "guild",
                "order", "house", "clan", "company", "watch"),
    # --- what happens
    "death": ("death", "died", "dead", "killed", "slain", "murdered",
              "perished", "buried", "grave"),
    "birth": ("birth", "born", "gave birth", "child of", "delivered"),
    "injury": ("injury", "wounded", "hurt", "injured", "bleeding", "broken",
               "scarred", "maimed"),
    "illness": ("illness", "ill", "sick", "disease", "fever", "poisoned",
                "cursed", "ailment"),
    "battle": ("battle", "fight", "fought", "duel", "war", "attacked",
               "ambush", "siege", "clash"),
    "travel": ("travel", "journey", "travelled", "rode", "sailed", "left for",
               "arrived", "departed", "road"),
    "meeting": ("meeting", "met", "meets", "encountered", "introduced",
                "first saw"),
    "promise": ("promise", "promised", "swore", "oath", "vowed", "pledged",
                "sworn"),
    "secret": ("secret", "hidden", "concealed", "lied", "unknown to",
               "kept from", "disguised"),
    # --- what a thing is
    "weapon": ("weapon", "sword", "blade", "bow", "axe", "spear", "dagger",
               "knife", "staff", "gun"),
    "magic": ("magic", "spell", "skill", "power", "enchanted", "curse",
              "ritual", "mana", "arcane"),
    "money": ("money", "coin", "gold", "silver", "paid", "cost", "price",
              "wealth", "poor", "rich", "debt"),
    "food": ("food", "ate", "eat", "meal", "hungry", "drink", "bread",
             "feast", "starving"),
    "clothing": ("clothing", "clothes", "wears", "robe", "cloak", "armour",
                 "boots", "dress", "uniform"),
    "building": ("building", "house", "keep", "castle", "tower", "inn",
                 "temple", "hall", "fort"),
    "place": ("place", "village", "town", "city", "kingdom", "realm",
              "region", "land", "country", "forest", "mountain"),
    # --- time
    "when": ("when", "before", "after", "during", "since", "until", "later",
             "earlier", "that night", "next day"),
    "season": ("season", "spring", "summer", "autumn", "winter", "harvest",
               "solstice"),
}

# Two number forms of the same value are the same search. A manuscript writes
# `seventeen` and a writer types `17`; neither should have to guess which the
# book chose.
_ONES = ("zero one two three four five six seven eight nine ten eleven twelve "
         "thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
         ).split()
_TENS = {20: "twenty", 30: "thirty", 40: "forty", 50: "fifty", 60: "sixty",
         70: "seventy", 80: "eighty", 90: "ninety"}


def _spell(n: int) -> str | None:
    """`17` -> `seventeen`. Whole numbers to a hundred, which is every age,
    every count of soldiers a scene names, and every year a chapter spans."""
    if n < 0:
        return None
    if n < 20:
        return _ONES[n]
    if n == 100:
        return "hundred"
    if n > 100:
        return None
    tens, ones = divmod(n, 10)
    word = _TENS.get(tens * 10)
    if word is None:
        return None
    return word if not ones else f"{word}-{_ONES[ones]}"


NUMBER_WORDS = {}
for _n in range(0, 101):
    _w = _spell(_n)
    if _w:
        NUMBER_WORDS[_w] = str(_n)
        # `twenty-one` is also written `twentyone` and `twenty one`; the FTS
        # tokenizer keeps the hyphen now, so offer the plain form too.
        if "-" in _w:
            NUMBER_WORDS[_w.replace("-", "")] = str(_n)


def number_forms(term: str) -> list[str]:
    """Every way this number could be written, or `[]` if it is not one."""
    t = term.strip().lower().replace(",", "")
    if t.isdigit():
        word = _spell(int(t))
        return [word] if word else []
    if t in NUMBER_WORDS:
        n = NUMBER_WORDS[t]
        out = [n]
        canonical = _spell(int(n))
        if canonical and canonical != t:
            out.append(canonical)
        return out
    return []


# --------------------------------------------------------------------------
# The table
# --------------------------------------------------------------------------

def seed(con: sqlite3.Connection) -> int:
    """Put the shipped list in as world 0. Idempotent, and it never overwrites:
    a concept already present is left exactly as it is, so a shipped list that
    GROWS adds its new concepts without undoing anything he has changed."""
    n = 0
    for concept, words in DEFAULTS.items():
        cur = con.execute(
            "INSERT OR IGNORE INTO search_terms (world_id, concept, words) "
            "VALUES (0, ?, ?)", (concept, "|".join(words)))
        n += cur.rowcount or 0
    con.commit()
    return n


def load(con: sqlite3.Connection, world_id: int) -> dict[str, list[str]]:
    """`{concept: [words]}` for this world — its own rows over the shipped ones.

    A world row REPLACES a concept rather than extending it: "in my book
    `home` means the estate, not the village" has to be sayable, and a system
    that could only add words could not say it.
    """
    out: dict[str, list[str]] = {}
    for row in con.execute(
            "SELECT concept, words, world_id FROM search_terms "
            "WHERE world_id IN (0, ?) ORDER BY world_id", (world_id,)):
        words = [w.strip() for w in (row["words"] or "").split("|") if w.strip()]
        if words:
            out[row["concept"]] = words
        else:
            # An emptied world row is how a concept is switched OFF here.
            out.pop(row["concept"], None)
    return out


# A WORD AND ITS ORDINARY INFLECTIONS ARE ONE WORD HERE (measured 2026-09-03).
# The first draft matched exact strings, and on his own record `what skills
# does Utarou have` expanded to NOTHING because the table said `skill`, and
# `where does Utarou live` to nothing because it said `lives`. A synonym table
# that a plural defeats is a synonym table nobody can maintain.
#
# Deliberately crude, and deliberately NOT spaCy: this runs on every keystroke
# of a live search, and loading a language model to decide that `skills` is
# `skill` would cost more than the whole search does. Over-stemming is safe in
# one direction only — a junk stem is a key nothing looks up — so the rules
# stop well short of a real stemmer.
def forms(word: str) -> list[str]:
    """The word, and the plain forms it might also be written in."""
    w = (word or "").strip().lower()
    if not w or " " in w:                 # a phrase is matched as it stands
        return [w] if w else []
    out = [w]

    def add(x):
        if x and len(x) > 1 and x not in out:
            out.append(x)

    if w.endswith("ies") and len(w) > 4:
        add(w[:-3] + "y")
    if w.endswith("es") and len(w) > 3:
        add(w[:-2])
    if w.endswith("s") and not w.endswith("ss") and len(w) > 2:
        add(w[:-1])
    if w.endswith("ed") and len(w) > 3:
        add(w[:-2])
        add(w[:-1])
    if w.endswith("ing") and len(w) > 4:
        add(w[:-3])
        add(w[:-3] + "e")
    return out


def index(table: dict[str, list[str]]) -> dict[str, list[str]]:
    """`{word: the whole group it belongs to}`, lowercased.

    Built from the table rather than queried per word: a search expands every
    term it has, and thirty concepts times a dozen words is one dict.

    A WORD IN TWO CONCEPTS GETS BOTH. `born` is in `age`, `home` and `birth`,
    and picking one of the three by dict order would make the order of this
    file into an answer about his book.
    """
    out: dict[str, list[str]] = {}
    for concept, words in table.items():
        group = [concept] + [w for w in words if w.lower() != concept.lower()]
        for w in group:
            for key in forms(w):
                have = out.setdefault(key, [])
                for g in group:
                    if g.lower() not in {h.lower() for h in have}:
                        have.append(g)
    return out


def expand(terms, table: dict[str, list[str]] | None = None) -> list[list[str]]:
    """The OR groups these terms earn. One per term that expands; a term that
    expands to nothing is left for the caller to use as it was.

    ADDITIVE AND ORDERED: the typed word is first in its own group, so a
    ranking that favours an earlier match still favours what he actually
    wrote.
    """
    idx = index(table or {})
    groups: list[list[str]] = []
    for term in terms:
        key = str(term).strip().lower()
        if not key:
            continue
        group: list[str] = []
        for form in forms(key):
            for w in idx.get(form, []):
                if w.lower() not in {g.lower() for g in group}:
                    group.append(w)
        for w in number_forms(key):
            if w.lower() not in {g.lower() for g in group}:
                group.append(w)
        if not group:
            continue
        # The typed word leads its own group.
        group = [term] + [w for w in group if w.lower() != key]
        groups.append(group)
    return groups


_WORD = re.compile(r"[^\W\d_]+|\d+", re.UNICODE)


def concepts_in(text: str, table: dict[str, list[str]]) -> list[str]:
    """Which concepts this text touches. Used to say WHY a hit ranked where it
    did, and by the search page to name the expansion it applied."""
    idx = index(table)
    seen: list[str] = []
    for w in _WORD.findall((text or "").lower()):
        for concept, words in table.items():
            if w in {x.lower() for x in [concept] + list(words)} \
                    and concept not in seen:
                seen.append(concept)
        if w in idx:
            continue
    return seen
