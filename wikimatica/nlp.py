"""Language work: sentence boundaries, and the structure a fact carries.

ONE dependency serves both jobs, and that is not a coincidence worth losing:
the parser that finds sentence boundaries is the same one that derives
subject/predicate/object. So the numbering a citation points at and the fields
duplicate detection compares are always in step, and `SPLITTER_VERSION`
(db_next) is a single thing to record and invalidate on.

The model loads lazily. Importing this module must stay cheap, because the app
imports far more than it uses on any given request.
"""
import re
import unicodedata
from hashlib import blake2s

_NLP = None
MODEL = "en_core_web_sm"


def nlp():
    """The parser, loaded once. ~1s on first call, free afterwards."""
    global _NLP
    if _NLP is None:
        import spacy
        _NLP = spacy.load(MODEL)
    return _NLP


# --------------------------------------------------------------------------
# Sentences
# --------------------------------------------------------------------------
# MEASURED 2026-08-29, which changed the rule this implements.
#
# spaCy already keeps a quote WITH its attribution:
#   '"Who are you?" said the Caterpillar.'          -> one sentence
#   '"I hardly know, sir," Alice replied shyly.'    -> one sentence
# so the merge rule the plan called for is unnecessary for that case.
#
# What it gets WRONG is a quote in the MIDDLE of a sentence:
#   'The Queen shouted "Off with her head!" and everyone fell silent.'
#     -> 'The Queen shouted "Off with her head!"'
#     -> 'and everyone fell silent.'
# The second piece is not a sentence, and a fact citing it could never be
# verified. So the rule is: a fragment whose first letter is LOWERCASE is a
# continuation, and belongs to the sentence before it.
#
# This is deliberately narrow. Prose almost never opens a sentence in lower
# case, so it cannot run away and swallow a chapter; and where it fires, the
# alternative was an uncitable fragment.

_WS = re.compile(r"\s+")


def _is_continuation(text: str) -> bool:
    for ch in text:
        if ch.isalpha():
            return ch.islower()
        if ch.isdigit():
            return False
    return False        # punctuation only: leave it alone


def split(text: str) -> list[tuple[int, int]]:
    """Sentence spans as (start, end) character offsets into `text`.

    Offsets, not strings: the prose already exists once in the database, and a
    sentence is an index into it. Trailing whitespace is trimmed off each span
    so a citation never points at a blank tail.
    """
    if not (text or "").strip():
        return []
    doc = nlp()(text)
    spans: list[list[int]] = []
    for sent in doc.sents:
        s, e = sent.start_char, sent.end_char
        while e > s and text[e - 1].isspace():
            e -= 1
        while s < e and text[s].isspace():
            s += 1
        if s >= e:
            continue
        if spans and _is_continuation(text[s:e]):
            spans[-1][1] = e        # glue the fragment back on
        else:
            spans.append([s, e])
    return [(s, e) for s, e in spans]


# --------------------------------------------------------------------------
# Hashing, for re-anchoring after an edit
# --------------------------------------------------------------------------
# The hash decides whether a sentence "is still the same sentence" after the
# author edits a chapter. Too loose and a rewritten line silently keeps its
# citations; too tight and reformatting breaks every anchor in the book.
#
# So: fold the things a REFORMAT changes and a rewrite does not - whitespace,
# smart quotes, dash flavour, unicode composition, case. Keep everything that
# carries meaning, including punctuation: "Alice fell." and "Alice fell?" must
# not hash alike.
_QUOTES = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"',
    "–": "-", "—": "-", "―": "-", "−": "-",
    " ": " ",
})


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    return _WS.sub(" ", text.translate(_QUOTES)).strip().lower()


def sentence_hash(text: str) -> str:
    return blake2s(normalise(text).encode("utf-8"), digest_size=12).hexdigest()


# --------------------------------------------------------------------------
# Fact structure
# --------------------------------------------------------------------------
# subj / pred / obj exist for ONE job: so duplicate detection compares like
# with like. "Utarou has a sword" and "Utarou has a scar" share a subject and a
# predicate and differ in the OBJECT - twenty facts sharing a frame, not one
# fact restated twenty times. Comparing the whole statement cannot tell those
# apart; comparing the object can.
#
# The predicate is a verb LEMMA, then folded through the map below, so
# has/had/having collapse together and so do obvious equivalents. The map is
# small and conservative on purpose: a wrong grouping silently merges facts
# that differ, which is worse than missing a duplicate. It moves into the
# database later, the way `banned_phrases` already works, so a bad grouping is
# fixable without a code change.
PREDICATE_SYNONYMS = {
    "own": "have", "possess": "have", "carry": "have", "hold": "have",
    "reside": "live", "dwell": "live", "inhabit": "live",
    "recognise": "know", "recognize": "know",
    "wed": "marry",
    "decease": "die", "perish": "die",
    "originate": "come",
    "fabricate": "make", "construct": "make", "build": "make",
    "converse": "talk", "speak": "talk",
}

_SUBJ_DEPS = {"nsubj", "nsubjpass", "csubj", "expl"}
_OBJ_DEPS = {"dobj", "obj", "attr", "acomp", "dative", "oprd", "xcomp"}


def _phrase(token) -> str:
    return normalise("".join(t.text_with_ws for t in token.subtree))


def structure(statement: str, entity_name: str = "") -> tuple[str, str, str]:
    """(subject, predicate, object) for a fact statement.

    Everything is normalised, because these are matching keys rather than
    display text - the readable sentence stays in `statement`.

    A derived subject that does NOT match the entity this fact was filed
    against is a free misfiling signal, which is the second reason `subj` is
    stored rather than assumed from the entity.
    """
    doc = nlp()(statement or "")
    if not len(doc):
        return "", "", ""
    root = None
    for sent in doc.sents:
        root = sent.root
        break
    if root is None:
        return normalise(entity_name), "", normalise(statement)

    subj = pred = obj = ""

    # The predicate: the root when it is a verb, otherwise the copula holding
    # the root up ("Alice is a girl" parses with `is` as root in this model,
    # but a participle root can leave the verb as a child).
    verb = root if root.pos_ in ("VERB", "AUX") else next(
        (c for c in root.children if c.pos_ in ("VERB", "AUX")), None)
    if verb is not None:
        pred = PREDICATE_SYNONYMS.get(verb.lemma_.lower(), verb.lemma_.lower())

    head = verb if verb is not None else root
    for child in head.children:
        if not subj and child.dep_ in _SUBJ_DEPS:
            subj = _phrase(child)
        elif not obj and child.dep_ in _OBJ_DEPS:
            obj = _phrase(child)
    if not obj:
        # `prep` AND `prt`. spaCy labels the same word either way depending on
        # the verb - "fell DOWN the hole" parses `down` as a preposition,
        # "tumbled DOWN the hole" as a particle - with the identical noun
        # hanging beneath it both times. Taking only `prep` made the object of
        # one empty and the other full, so two phrasings of one fact stopped
        # matching. This is parser variance, not a distinction worth keeping.
        for child in head.children:
            if child.dep_ in ("prep", "prt"):
                obj = _phrase(child)
                break
    if not obj and root is not head:
        obj = _phrase(root)

    if not subj:
        subj = normalise(entity_name)
    return subj, pred, obj


# --------------------------------------------------------------------------
# Sketches, so a sentence can be recognised after it has been rewritten
# --------------------------------------------------------------------------
# Re-anchoring after an edit can match a MOVED sentence by hash, because the
# text is identical. It cannot match a REWRITTEN one that way, and the original
# words are gone - the source now holds the new text and all that was kept was
# a hash. Without something else stored, a lightly edited sentence is
# indistinguishable from a deleted one.
#
# A bottom-k MinHash sketch fixes that for ~70 bytes a sentence: keep the k
# smallest word-hashes of the sentence's content words, and Jaccard similarity
# between two sketches estimates how much of the sentence survived. No new
# dependency, deterministic, and small enough that storing it per sentence is
# not a decision anyone has to defend.
SKETCH_K = 12

# Function words carry no content, and counting them DILUTES every overlap
# measure built on this - verification, duplicate detection and the sketch
# alike. Two phrasings of the same question scored 0.375 rather than 0.6
# because "there", "any" and "does" were being treated as things the sentences
# were about.
#
# NEGATION IS NOT A FUNCTION WORD HERE. "not", "no" and "never" stay in the
# content set on purpose: "there are no mice" and "there are mice" must not
# look alike, and this is the one lexical defence against an inverted claim
# that costs nothing.
#
# Directional prepositions also stay - "fell DOWN the hole" is about the down.
STOP = {
    "a", "an", "the", "is", "was", "were", "are", "am", "be", "been", "being",
    "of", "to", "in", "on", "at", "and", "or", "but", "nor", "for", "with",
    "that", "this", "these", "those", "there", "here", "it", "its", "as", "by",
    "from", "has", "have", "had", "do", "does", "did", "will", "would", "can",
    "could", "shall", "should", "he", "she", "they", "her", "his", "their",
    "them", "him", "we", "us", "our", "you", "your", "i", "me", "my",
    "any", "some", "all", "each", "both", "more", "most", "other", "such",
    "only", "own", "same", "so", "than", "too", "very", "just", "now", "then",
    "when", "where", "who", "whom", "whose", "which", "what", "why", "how",
    "if", "because", "while", "about", "again", "once", "ever", "still",
    "s", "t",
}
_PUNCT = ".,;:!?\"'()[]_"


def content_words(text: str) -> set[str]:
    """The words that carry meaning, normalised. Shared by sketching and by
    citation verification so the two always agree on what a word is."""
    out = set()
    # HYPHENS SPLIT. A manuscript writes "the 30 year old salaryman" and a
    # model reports "a 30-year-old salaryman"; keeping the compound whole made
    # those share nothing but the noun, and a fact was re-anchored to a weaker
    # sentence that merely happened to name the person and the country. The
    # em/en dashes go the same way - they join words in prose too.
    for raw in (normalise(text).replace("'", " ")
                .replace("-", " ").replace("–", " ")
                .replace("—", " ").split()):
        w = raw.strip(_PUNCT)
        if w and w not in STOP:
            out.add(w)
    return out


# The scaffolding a plot question carries and a fact never does: the
# interrogative opening, and the intensifiers a model reaches for when it is
# padding a question into something that sounds specific. Both are shared
# noise between UNRELATED threads, so they make two different questions look
# alike and two recordings of one question look less alike than they are.
_QUESTION_OPENER = re.compile(
    r"^(?:how|what|why|when|where|who|whom|whose|will|would|does|do|did|is|"
    r"are|was|were|can|could|should)\b\s*", re.I)
_QUESTION_FILLER = re.compile(
    r"\b(?:specific|specifically|exactly|precisely|especially|actually|"
    r"really|truly|ultimately|eventually|inevitable|inevitably|successfully|"
    r"long[- ]term|grand|master|overall|further|more)\b", re.I)


def question_core(text: str) -> str:
    """A question with its scaffolding stripped, for comparing two of them.

    Deliberately crude and deliberately NOT stored: this is a comparison key,
    not a rewriting of what the author sees. The thread keeps its own wording
    on the record; only the sameness test reads this.
    """
    out = _QUESTION_FILLER.sub(" ", (text or "").strip())
    out = _QUESTION_OPENER.sub("", out.strip())
    return " ".join(out.split())


def sketch(text: str) -> str:
    words = content_words(text)
    if not words:
        return ""
    hs = sorted(int.from_bytes(blake2s(w.encode("utf-8"), digest_size=4).digest(),
                               "big") for w in words)
    return ",".join(f"{h:08x}" for h in hs[:SKETCH_K])


def similarity(a: str, b: str) -> float:
    """Estimated Jaccard overlap of two sketches, 0.0 - 1.0.

    Bottom-k estimator: compare on the k smallest hashes of the UNION, which is
    what makes two independently-taken sketches comparable at all.
    """
    if not a or not b:
        return 0.0
    A, B = set(a.split(",")), set(b.split(","))
    union = sorted(A | B)[:SKETCH_K]
    if not union:
        return 0.0
    return len(set(union) & A & B) / len(union)


def fingerprint(entity_id: int, pred: str, obj: str) -> str:
    """The key a rejection is remembered under, and the coarse dedup bucket."""
    return f"{entity_id}|{normalise(pred)}|{normalise(obj)}"


# --------------------------------------------------------------------------
# Durability cues: does a "fact" read like a moment?
# --------------------------------------------------------------------------
# A fact is what stays true after the scene ends; an event happens at a moment.
# The facts call gets that distinction wrong more than anything else it does
# ("Utarou is naked" filed beside "Utarou has perfect immortality"), and until
# 2026-09-04 the only defence was the prompt asking nicely.
#
# EVERY ONE OF THESE IS A CUE, NEVER A VERDICT - his standing rule. A cue
# nominates the claim for one small question and the model rules; with no
# model bought, an unavailable check is an ABSENT check and the claim enters
# exactly as it always did. That is also why the cues can afford to be greedy:
# a false nomination costs a share of one batched question, not a row.
#
# MEASURED 2026-09-04 on his record (725 model-made facts): progressive 73,
# past-tense root 109, scene words 27, transient states 17 - and the samples
# are the rows he reported, "Henrek knocked Joelson out cold with a chair"
# and "Barney exited a building" filed as standing truths.

# Words that pin a claim to the story's NOW. "Still" is included: "X is still
# alive" is contingent on the scene in a way no lasting truth is.
_DEIXIS = re.compile(
    r"\b(?:now|currently|at (?:the|this) moment|at present|tonight|today|"
    r"this (?:morning|afternoon|evening|night)|right now|for now|suddenly|"
    r"momentarily|still)\b", re.I)

# States prose treats as scene-bound. Participles and adjectives a narrator
# uses for what somebody is DOING or UNDERGOING, not what they are. A word
# here only ever nominates, so a character who really is "always wearing red"
# loses nothing - the model is asked, and rules it lasting.
TRANSIENT_STATES = frozenset({
    "naked", "nude", "undressed", "asleep", "sleeping", "awake",
    "unconscious", "injured", "wounded", "hurt", "bleeding", "drunk",
    "tired", "exhausted", "angry", "furious", "afraid", "scared",
    "terrified", "crying", "weeping", "sitting", "standing", "kneeling",
    "lying", "holding", "carrying", "wearing", "hungry", "starving",
    "thirsty", "silent", "alone", "absent", "missing", "captured",
    "imprisoned", "trapped", "embarrassed", "blushing", "smiling",
    "laughing", "shocked", "surprised", "confused", "panicking",
    "hiding", "waiting", "watching", "running", "fleeing",
})


def durability_cues(statement: str) -> list[str]:
    """Why this claim might be a moment rather than a lasting truth.

    Returns the reasons, in words fit for a log line; empty means nothing
    here doubts it. The caller adds the one cue this function cannot see -
    whether the chapter already recorded the same thing as an EVENT - because
    that needs the record and this needs only the sentence.
    """
    cues: list[str] = []
    text = statement or ""
    doc = nlp()(text)
    root = next((s.root for s in doc.sents), None)
    verb = None
    if root is not None:
        verb = root if root.pos_ in ("VERB", "AUX") else next(
            (c for c in root.children if c.pos_ in ("VERB", "AUX")), None)
    if verb is not None:
        # "is holding", "are hunting": a present-progressive main verb
        # describes what is happening, which is an event's grammar. The
        # be-auxiliary requirement keeps a bare gerund subject ("Running is
        # forbidden") from firing.
        if verb.tag_ == "VBG" and any(
                c.dep_ in ("aux", "auxpass") or c.pos_ == "AUX"
                for c in verb.children):
            cues.append("written as something happening")
        # "knocked him out with a chair": a simple-past root narrates an
        # action. Weak on its own - "was born in Kyoto" is durable - which is
        # exactly why it nominates rather than rules.
        elif verb.tag_ == "VBD" and "Past" in verb.morph.get("Tense"):
            cues.append("told in the past tense, like an action")
    if _DEIXIS.search(text):
        cues.append("pinned to the story's now")
    # ONLY WHERE THE STATE IS THE PREDICATE. "Utarou is naked" and "Barney is
    # holding an apple" are about the state; "The Church forbids its priests
    # from carrying steel" merely contains one of these words inside a
    # clause, and firing there would nominate half the record's rules.
    # By token INDEX, not identity: spaCy hands out fresh Token views, so
    # `t.head is verb` is False even when both are the same word.
    if verb is not None and any(
            t.lower_ in TRANSIENT_STATES
            and (t.i == verb.i or t.head.i == verb.i)
            for t in doc):
        cues.append("names a passing state")
    return cues
