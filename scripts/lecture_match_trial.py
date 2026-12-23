"""Trial of matching a lecture's facts to AnKing notes. Reads Anki; never changes it.

    lecture_match_trial.py refresh
    lecture_match_trial.py customs OUT --query 'deck:LMU_OMS_II::Renal::Exam_3::*' [--limit 200]
    lecture_match_trial.py match FACTS OUT [--kept-tag TAG]

``refresh`` builds the lectures' own search copy, with AnKing's Step 1 and Step 2 notes:
professors also teach what AnKing files under Step 2. ``customs`` turns existing custom notes into facts, to see which ones AnKing already
covers. ``match`` searches and picks for a facts file: a list of
``{"id", "fact", "emphasis", "queries": ["Renal / ...", ...]}``, where every query is a
different wording of the same fact and the first is the one Gemma reads.
"""

import argparse
import json
from pathlib import Path
from typing import Any

from oms_hub.boards.anki_sync import SafeAnkiConnect
from oms_hub.boards.card_search import CARDS_QUERY, CardSearch, SearchNote, clean_field
from oms_hub.boards.clock import utc_now
from oms_hub.boards.local_models import PICK_LIMIT, local_models
from oms_hub.boards.report_match import ALWAYS_LISTED, CLOSE_SCORE, GREEN_SCORE
from oms_hub.config import Settings

DEPTH = 50
# Shown to the final reviewer for each fact, besides Gemma's picks.
SHOWN = 8


def lecture_copy(settings: Settings) -> CardSearch:
    return CardSearch(
        settings.data_dir / "anking-lecture-search.db", f"{CARDS_QUERY} OR tag:#AK_Step2_v12::*"
    )


def refresh(args: argparse.Namespace) -> None:
    settings = Settings()
    print(lecture_copy(settings).refresh(SafeAnkiConnect(), local_models(settings), utc_now))


def customs(args: argparse.Namespace) -> None:
    anki = SafeAnkiConnect()
    ids = sorted(int(note) for note in anki.invoke("findNotes", query=f"{args.query} -tag:#AK_*"))
    step = max(1, len(ids) // args.limit)
    facts = []
    for note in anki.invoke("notesInfo", notes=ids[::step][: args.limit]):
        home = next((tag for tag in note["tags"] if "::Lecture_" in tag), "")
        if not home:
            continue
        course = home.split("::")[2]
        text = clean_field(note["fields"]["Text"]["value"])
        facts.append(
            {"id": note["noteId"], "lecture": home, "fact": text, "queries": [f"{course} / {text}"]}
        )
    args.out.write_text(json.dumps(facts, indent=1, ensure_ascii=False))
    print(f"custom notes found={len(ids)} written={len(facts)}")


def match(args: argparse.Namespace) -> None:
    facts = json.loads(args.facts.read_text())
    settings = Settings()
    models = local_models(settings)
    search = lecture_copy(settings)
    queries = [(number, query) for number, fact in enumerate(facts) for query in fact["queries"]]
    with models.embedding_server():
        vectors = models.embed_queries([query for _, query in queries])
        found = search.nearest(vectors, models.embedding_name(), DEPTH)
    merged: list[dict[int, tuple[SearchNote, float]]] = [{} for _ in facts]
    for (number, _), notes in zip(queries, found, strict=True):
        for note, score in notes:
            best = merged[number].get(note.note_id)
            if best is None or score > best[1]:
                merged[number][note.note_id] = (note, score)
    ranked = [sorted(notes.values(), key=lambda pair: -pair[1]) for notes in merged]
    offered = [
        [
            pair
            for rank, pair in enumerate(notes[:PICK_LIMIT])
            if rank < ALWAYS_LISTED or pair[1] >= CLOSE_SCORE
        ]
        for notes in ranked
    ]
    with models.judge_server():
        answers = models.pick_cards(
            [
                (fact["queries"][0], [(note.text, note.extra) for note, _ in notes])
                for fact, notes in zip(facts, offered, strict=True)
            ]
        )
    rows = []
    for fact, notes, listed, picks in zip(facts, ranked, offered, answers, strict=True):
        rows.append(
            {
                **fact,
                "picks": [_card(*listed[pick]) for pick in picks or []],
                "closest": [_card(*pair) for pair in notes[:SHOWN]],
                "nearest": [note.note_id for note, _ in notes[:DEPTH]],
            }
        )
    args.out.write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    _report(rows, _kept(args.kept_tag))


def _card(note: SearchNote, score: float) -> dict[str, Any]:
    return {
        "note": note.note_id,
        "score": round(score, 3),
        "cards": len(note.cards),
        "text": note.text,
    }


def _kept(tag: str | None) -> set[int]:
    if not tag:
        return set()
    found = SafeAnkiConnect().invoke("findNotes", query=f'"tag:{tag}" tag:#AK_*')
    return {int(note) for note in found}


def _report(rows: list[dict[str, Any]], kept: set[int]) -> None:
    green = [row for row in rows if any(card["score"] >= GREEN_SCORE for card in row["picks"])]
    chosen = {
        card["note"] for row in rows for card in row["picks"] if card["score"] >= GREEN_SCORE
    }
    print(f"facts={len(rows)} with a confident note={len(green)} notes chosen={len(chosen)}")
    if kept:
        for depth in (8, 20, DEPTH):
            near = {note for row in rows for note in row["nearest"][:depth]}
            print(f"kept notes within the closest {depth}: {len(kept & near)}/{len(kept)}", end="")
            print(f" (of {len(near)} listed)")
        print(f"kept notes chosen: {len(kept & chosen)}/{len(kept)}")
        print("kept but not chosen:", *sorted(kept - chosen))
    print("chosen:", *sorted(chosen))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    commands.add_parser("refresh").set_defaults(run=refresh)
    one = commands.add_parser("customs")
    one.add_argument("out", type=Path)
    one.add_argument("--query", required=True)
    one.add_argument("--limit", type=int, default=200)
    one.set_defaults(run=customs)
    two = commands.add_parser("match")
    two.add_argument("facts", type=Path)
    two.add_argument("out", type=Path)
    two.add_argument("--kept-tag")
    two.set_defaults(run=match)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
