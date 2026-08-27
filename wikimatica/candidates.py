"""Python-first categorization heuristics. No tokens spent here.

v1 ships new-entity candidate detection (used to focus extraction prompts);
co-occurrence, dialogue, POV, and date heuristics land with the tools they feed.
"""
import re
from collections import Counter

WORD = re.compile(r"[A-Za-z][A-Za-z'’-]+")
SENTENCE_START = re.compile(r"(?:^|[.!?]\s+|[\"“]\s*)([A-Z][A-Za-z'’-]+)")

# Small function-word list; capitalized versions of these are never entity candidates.
COMMON = frozenset("""
the a an and but or nor for yet so of in on at by to from with without into onto
over under again then than that this these those there here when where while as
if because before after during he she it they we you i his her its their our your
my me him them us was were is are be been being had has have do does did not no
said says asked replied chapter part one two three four five six seven eight nine
ten what who whom why how all any each every some such only own same just now
""".split())


def new_entity_candidates(text: str, known_aliases: set[str], min_count: int = 3) -> list[str]:
    """Recurring capitalized tokens that start inside sentences, aren't function
    words, rarely appear lowercase, and match no known alias."""
    known_lower = {a.lower() for a in known_aliases}
    words = WORD.findall(text)
    lower_counts = Counter(w.lower() for w in words if w[0].islower())
    starters = set(SENTENCE_START.findall(text))

    caps = Counter()
    for w in words:
        if not w[0].isupper():
            continue
        lw = w.lower()
        if lw in COMMON or lw in known_lower:
            continue
        caps[w] += 1

    out = []
    for w, n in caps.most_common():
        if n < min_count:
            break
        # Appears mostly capitalized (a name), not a word that also runs lowercase.
        if lower_counts.get(w.lower(), 0) > n:
            continue
        # Seen only at sentence starts and rarely: probably ordinary sentence case.
        if w in starters and n < min_count + 2 and caps[w] == n:
            mid_sentence = len(re.findall(r"[a-z,;]\s+" + re.escape(w) + r"\b", text))
            if mid_sentence == 0:
                continue
        out.append(w)
    return out


def guess_entity_type(name: str, text: str) -> str:
    """Cheap pre-fill for the approval queue's type dropdown. Reviewed by a human."""
    esc = re.escape(name)
    if re.search(r"\b(?:Lord|Lady|Captain|King|Queen|Sir|Doctor|Dr\.|Master|Sister|Brother|General)\s+" + esc, text):
        return "character"
    if re.search(r"\b(?:in|at|to|from|near|outside|inside)\s+" + esc + r"\b", text) and \
       not re.search(esc + r"\s+(?:said|asked|replied|smiled|walked|looked)", text):
        return "location"
    if re.search(r"\bthe\s+" + esc + r"\b", text, re.I) and name[0].isupper():
        return "faction"
    if re.search(esc + r"\s+(?:said|asked|replied|whispered|shouted|thought)", text):
        return "character"
    return "character"
