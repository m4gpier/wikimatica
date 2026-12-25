"""Worked confidence examples, on real prose, so the weights can be judged.

    python scripts/confidence_examples.py

Every case below is built from actual sentences of the Alice demo, cited the
way the extractor would cite them, and printed with the full arithmetic. The
point is to make the weights arguable: a number with no example behind it
cannot be judged, and these are the numbers phase 11 has to tune.

Writes to a throwaway database. Nothing real is touched.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(errors="replace")

from wikimatica import anchors, confidence, db_next as dn, nlp  # noqa: E402
from import_alice_next import DEMO, chapters  # noqa: E402

W = 78


def rule(ch="-"):
    print(ch * W)


def find(con, chapter, *words):
    """The first sentence of a chapter containing all these words."""
    for r in con.execute("SELECT id, idx FROM sentences WHERE "
                         "source_kind='chapter' AND source_id=? ORDER BY idx",
                         (chapter,)):
        t = anchors.text_of(con, r["id"]).lower()
        if all(w.lower() in t for w in words):
            return r["id"], r["idx"]
    raise SystemExit(f"no sentence in ch{chapter} with {words}")


def show(con, n, title, fid, note=""):
    row = con.execute("SELECT * FROM facts WHERE id=?", (fid,)).fetchone()
    value, breakdown = confidence.score(con, "fact", fid)
    if row["origin"] == "author":
        value = 1.0
    rule("=")
    print(f"CASE {n} - {title}")
    rule()
    print(f'  claim   "{row["statement"]}"')
    cites = con.execute("SELECT * FROM citations WHERE target_kind='fact' AND "
                        "target_id=? ORDER BY id", (fid,)).fetchall()
    if not cites:
        print("  cited   (nothing)")
    for c in cites:
        s = con.execute("SELECT idx, source_id, source_kind FROM sentences "
                        "WHERE id=?", (c["sentence_id"],)).fetchone()
        body = anchors.text_of(con, c["sentence_id"]).replace("\n", " ")
        tag = "" if c["anchor_state"] == "ok" else f"  [{c['anchor_state'].upper()}]"
        where = ("ch" if s["source_kind"] == "chapter" else "note ") + \
                f'{s["source_id"]} s{s["idx"]}'
        print(f'  cited   {where}{tag}')
        print(f'          "{body[:66]}{"..." if len(body) > 66 else ""}"')
    print()
    print(f"  SCORE   {value:.2f}   band {confidence.band(value).upper()}")
    if breakdown and row["origin"] != "author":
        for name, b in sorted(breakdown.items(),
                              key=lambda kv: -kv[1]["contributed"]):
            bar = "#" * round(b["contributed"] * 40)
            print(f'    {name:<15}{b["value"]:>5.2f} x {b["weight"]:.2f} = '
                  f'{b["contributed"]:.3f}  {bar}')
    if note:
        print()
        for line in note.strip().splitlines():
            print(f"  >> {line.strip()}")
    print()


def main() -> int:
    path = Path(tempfile.mkdtemp()) / "examples.db"
    dn.init(path)
    con = dn.connect(path)
    con.execute("INSERT INTO worlds (id, name) VALUES (1,'Wonderland')")
    con.execute("INSERT INTO stories (id, world_id, name) VALUES (1,1,'Alice')")
    con.execute("INSERT INTO works (id, story_id, title) VALUES (1,1,'Alice')")
    con.execute("INSERT INTO entities (id, world_id, name) VALUES (1,1,'Alice')")
    for ordinal, (title, body) in enumerate(
            chapters(DEMO.read_text(encoding="utf-8")), start=1):
        con.execute("INSERT INTO chapters (work_id, ordinal, title, text) "
                    "VALUES (1,?,?,?)", (ordinal, title, body))
    con.commit()
    for ch in range(1, 6):
        anchors.build(con, "chapter", ch)

    def fact(fid, statement, stated=1, origin="ai", derive=True):
        subj, pred, obj = nlp.structure(statement, "Alice") if derive else ("", "", "")
        con.execute("INSERT INTO facts (id, entity_id, statement, subj, pred, "
                    "obj, stated, origin) VALUES (?,1,?,?,?,?,?,?)",
                    (fid, statement, subj, pred, obj, stated, origin))
        con.commit()

    print()
    print("  CONFIDENCE, WORKED THROUGH - every citation is real Alice text")
    print(f"  weights: " + "  ".join(f"{k} {v}" for k, v in
                                     confidence.WEIGHTS.items()))
    print(f"  bands:   high >= {confidence.BANDS[0][1]}, "
          f"medium >= {confidence.BANDS[1][1]}")
    print()

    down1, _ = find(con, 1, "down went Alice")

    # The second source is a NOTE, not another chapter. Two reasons: it has to
    # genuinely back the claim (picking a bad second citation is what exposed
    # the monotonicity bug), and it demonstrates support counting ACROSS KINDS,
    # which must read "1 chapter + 1 note" rather than flattening to "2".
    con.execute("INSERT INTO notes (id, world_id, type, body, created_at) "
                "VALUES (1, 1, 'intent', ?, 0)",
                ("Alice went down after the White Rabbit, following it into "
                 "the hole.",))
    con.commit()
    anchors.build(con, "note", 1)
    rabbit2 = con.execute("SELECT id FROM sentences WHERE source_kind='note' "
                          "AND idx=1").fetchone()["id"]

    # 1 - the good case
    fact(1, "Alice went down after the White Rabbit.")
    anchors.cite(con, "fact", 1, down1, primary=True)
    anchors.cite(con, "fact", 1, rabbit2)
    show(con, 1, "WELL ATTESTED - stated, a chapter AND a note agree", 1,
         "Two sources of different KINDS. Support counts them separately and\n"
         "never flattens '1 chapter + 1 note' into '2'.")

    # 2 - single source
    fact(2, "Alice went down after the White Rabbit.")
    anchors.cite(con, "fact", 2, down1, primary=True)
    show(con, 2, "SAME FACT, ONE SOURCE", 2,
         "Only `support` changed. Is a second, independent source really\n"
         "worth only 0.07? That is the support weight talking, and it is the\n"
         "weight most likely to be wrong.")

    # 2b / 2c - the rest of the corroboration curve
    for i, body in enumerate((
            "Alice pursued the White Rabbit down into the hole.",
            "The White Rabbit went down the hole and Alice went down after it."),
            start=2):
        con.execute("INSERT INTO notes (id, world_id, type, body, created_at) "
                    "VALUES (?, 1, 'intent', ?, 0)", (i, body))
        con.commit()
        anchors.build(con, "note", i)

    extra = [con.execute("SELECT id FROM sentences WHERE source_kind='note' "
                         "AND source_id=? AND idx=1", (i,)).fetchone()["id"]
             for i in (2, 3)]

    fact(11, "Alice went down after the White Rabbit.")
    for sid in (down1, rabbit2, extra[0]):
        anchors.cite(con, "fact", 11, sid)
    show(con, 11, "THREE SOURCES", 11)

    fact(12, "Alice went down after the White Rabbit.")
    for sid in (down1, rabbit2, *extra):
        anchors.cite(con, "fact", 12, sid)
    show(con, 12, "FOUR SOURCES - the machine ceiling", 12,
         "Support saturates here. 1.0 is reserved for facts you typed\n"
         "yourself, so no amount of corroboration reaches it.")

    # 3 - inference
    fact(3, "Alice is a curious child.", stated=0)
    anchors.cite(con, "fact", 3, down1, primary=True)
    show(con, 3, "INFERRED, not stated", 3,
         "The model concluded this rather than read it. Honest, and marked.")

    # 4 - the dangerous one
    inv, _ = find(con, 1, "Latitude")
    fact(4, "Alice knew what Latitude and Longitude meant.")
    anchors.cite(con, "fact", 4, inv, primary=True)
    show(con, 4, "INVERTED - the source says the OPPOSITE", 4,
         "THE CASE CONFIDENCE CANNOT CATCH, and the reason semantic support\n"
         "stays a paid check. The sentence says Alice had NO idea; the claim\n"
         "says she knew. They share every content word, so every free signal\n"
         "is satisfied. Nothing mechanical will ever catch this one.")

    # 5 - cited to something irrelevant
    hookah, _ = find(con, 5, "Caterpillar")
    fact(5, "Alice owns a castle in France.")
    anchors.cite(con, "fact", 5, hookah, primary=True)
    show(con, 5, "MIS-CITED - the sentence is about something else", 5,
         "This is the one you asked about. Is this low enough?")

    # 6 - nothing at all
    fact(6, "Alice is the rightful Queen of Wonderland.")
    show(con, 6, "FABRICATED - no citation at all", 6)

    # 7 / 8 - the source moved under it
    fact(7, "Alice went down after the White Rabbit.")
    anchors.cite(con, "fact", 7, down1, primary=True)
    anchors.cite(con, "fact", 7, rabbit2)
    con.execute("UPDATE citations SET anchor_state='drifted' WHERE "
                "target_id=7 AND sentence_id=?", (rabbit2,))
    con.commit()
    show(con, 7, "A SOURCE DRIFTED - the chapter was edited", 7)

    fact(8, "Alice went down after the White Rabbit.")
    anchors.cite(con, "fact", 8, down1, primary=True)
    anchors.cite(con, "fact", 8, rabbit2)
    con.execute("UPDATE citations SET anchor_state='broken' WHERE "
                "target_id=8 AND sentence_id=?", (rabbit2,))
    con.commit()
    show(con, 8, "A SOURCE BROKE - the sentence was deleted", 8)

    # 9 - structure could not be derived
    fact(9, "Alice - down the hole, hurriedly.", derive=False)
    anchors.cite(con, "fact", 9, down1, primary=True)
    anchors.cite(con, "fact", 9, rabbit2)
    show(con, 9, "NO STRUCTURE - S/P/O derivation fell back", 9,
         "Costs only 0.025. It is a dedup-quality signal, not a truth signal.")

    # 10 - his own
    fact(10, "Alice is the protagonist and I will not be told otherwise.",
         origin="author")
    show(con, 10, "YOURS - typed by the author, uncited", 10,
         "Scores 1.0 by your ruling. `origin=author` is the only thing that\n"
         "distinguishes it from an earned 1.0.")

    rule("=")
    print("  THE ORDERING, worst to best")
    rule()
    rows = con.execute("SELECT id, statement, origin FROM facts ORDER BY id"
                       ).fetchall()
    scored = []
    for r in rows:
        v = 1.0 if r["origin"] == "author" else confidence.score(
            con, "fact", r["id"])[0]
        scored.append((v, r["id"], r["statement"]))
    for v, fid, st in sorted(scored):
        print(f"  {v:.2f}  {confidence.band(v):<7} case {fid:<3} {st[:44]}")
    print()
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
