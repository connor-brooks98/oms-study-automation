"""A deck built end to end, with stand-ins for Claude, Anki and the local models."""

import json
import re
from datetime import timedelta
from io import BytesIO

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation

from oms_hub.boards.clock import utc_now
from oms_hub.ingestion.domain import UploadKind
from oms_hub.lecture_cards import service
from oms_hub.lecture_cards.claude_cli import ClaudeError
from oms_hub.lecture_cards.clips import Clip, ClipError
from oms_hub.lecture_cards.facts import Check, FactList, Mark, Objective, Picks, SearchAgain
from oms_hub.lecture_cards.models import (
    LectureCardFeedbackModel,
    LectureCardReviewModel,
    LectureDeckModel,
)
from oms_hub.lecture_cards.service import (
    INTERRUPTED,
    DeckNotReady,
    LectureCardService,
    card_html,
)
from oms_hub.lecture_cards.service import lecture_card_search as card_search
from oms_hub.models import LectureModel
from tests.boards.fake_models import FakeModels
from tests.boards.test_card_search import CollectionAnki
from tests.lecture_cards.fake_anki import DeckAnki
from tests.lecture_cards.test_deck import choice, fact
from tests.v2.test_combined_lectures import _app, _filed

TRANSCRIPT = b"Pericarditis follows MI. Know this for the boards."
FOUND = FactList(
    objectives=[Objective(id="1", text="Explain pericarditis"), Objective(id="2", text="Murmurs")],
    facts=[
        fact("f1", spoken="Know this for the boards", objective="1", direct=True),
        fact("f2", spoken="never said"),
        fact("f3", mark=Mark(kind="RED", text="never red")),
    ],
    conflicts=["The transcript says low, the slides say high."],
)
CHECK = Check(
    corrected=[],
    missed=[fact("x1", spoken="Pericarditis follows MI")],
    search_again=[SearchAgain(id="x1", queries=["Cardio / again"])],
)
PICKS = Picks(
    choices=[
        choice("f1", 1),
        choice("x1").model_copy(
            update={"front": "<b>X</b> <script>{{c1::y}}", "back": ["<i>z</i>"], "image_note": 2}
        ),
    ]
)


class FakeClaude:
    def __init__(self):
        self.answers = {FactList: FOUND, Check: CHECK, Picks: PICKS}
        self.asked = []
        self.systems = []
        self.error = None

    def ask(self, model, system, prompt, answer, pictures=()):
        if self.error:
            raise self.error
        self.asked.append((model, prompt, pictures))
        self.systems.append(system)
        return self.answers[answer]


@pytest.fixture
def hub(tmp_path):
    app, groups, ids = _app(tmp_path)
    app.state.groups = groups
    slides = _filed(app, ids[0], UploadKind.SLIDES, tmp_path / "s.pdf", b"slides")
    _filed(app, ids[0], UploadKind.TRANSCRIPTS, tmp_path / "t.txt", TRANSCRIPT)
    _real_slides(app, slides)
    anki, models = CollectionAnki(), FakeModels()
    anki.add(1, "Pericarditis after {{c1::MI}} is {{c2::fibrinous}}", [11, 12])
    anki.add(2, "Digoxin inhibits {{c1::Na/K ATPase}}", [21])
    models.score_of("Pericarditis", 0.8)
    search = card_search(app.state.settings)
    search.refresh(anki.client(), models.client(), utc_now)
    claude, jobs, deck_anki = FakeClaude(), [], DeckAnki()
    app.state.lecture_cards = LectureCardService(
        app.state.database,
        app.state.settings,
        search,
        models.client(),
        claude,
        utc_now,
        jobs.append,
        deck_anki.client(),
        wait=lambda anki: 0,
        wait_job=lambda anki: 0,
    )
    app.state.deck_anki = deck_anki
    return app, ids, claude, jobs


def _real_slides(app, revision_id):
    """Replace the placeholder files with ones that can be opened, and their recorded hashes."""
    import hashlib
    from pathlib import Path

    from oms_hub.models import StudyRevisionModel

    with app.state.database.session() as session:
        row = session.get(StudyRevisionModel, revision_id)
        show = Presentation()
        slide = show.slides.add_slide(show.slide_layouts[5])
        slide.shapes.title.text = "Pericarditis"
        show.save(row.immutable_source_path)
        with pymupdf.open() as document:
            document.new_page(width=720, height=405).insert_text((50, 50), "Pericarditis")
            payload = document.tobytes()
        for path in (row.immutable_derived_path, row.canonical_derived_path):
            Path(path).write_bytes(payload)
        row.derived_sha256 = hashlib.sha256(payload).hexdigest()
        row.source_sha256 = hashlib.sha256(Path(row.immutable_source_path).read_bytes()).hexdigest()


def _shown(page):
    """The deck that the page hands to its editor."""
    found = re.search(r'id="deck-review-data">(.*?)</script>', page.text, re.DOTALL)
    return json.loads(found[1])


def _build(hub, lecture_id=None):
    app, ids, _, jobs = hub
    app.state.lecture_cards.start(lecture_id or ids[0])
    jobs.pop()()
    return app.state.lecture_cards.state(lecture_id or ids[0])


def test_a_deck_is_built_from_the_lecture_and_the_card_copy(hub):
    state = _build(hub)
    assert (state.status, state.error, state.outdated) == ("ready", None, False)
    deck = state.deck
    assert (deck.anking_cards, deck.custom_cards) == (2, 1)
    assert [card.note_id for card in deck.kept] == [1, None]
    assert deck.customs[0].image == "No picture found in AnKing note 2"
    assert deck.nid_search == "nid:1,2"
    assert deck.objectives_without_card == ["Murmurs"]
    assert deck.conflicts == FOUND.conflicts

    claude = hub[2]
    assert [model for model, _, _ in claude.asked] == [
        "claude-sonnet-5-6",
        "claude-opus-5-6",
        "claude-opus-5-6",
    ]
    assert all(len(pictures) == 1 for _, _, pictures in claude.asked)
    first, _, last = (prompt for _, prompt, _ in claude.asked)
    assert "## Slide 1\nPericarditis" in first and TRANSCRIPT.decode() in first
    assert "Fact f1 (spoken, objective 1)" in last and "- note 1 (2 cards)" in last
    # Made-up cues and marks do not reach the final choice.
    assert "Fact f2" not in last and "Fact f3" not in last


def test_a_failure_is_kept_with_the_last_good_deck(hub):
    _build(hub)
    hub[2].error = ClaudeError("Claude could not answer: usage limit reached")
    state = _build(hub)
    assert (state.status, state.error) == ("failed", "Claude could not answer: usage limit reached")
    assert state.deck is not None


def test_an_interrupted_build_can_be_started_again(hub):
    app, ids, _, _ = hub
    with app.state.database.session() as session:
        session.add(
            LectureDeckModel(
                lecture_id=ids[0], status="building", started_at="2027-01-01T00:00:00Z", sources=""
            )
        )
    assert app.state.lecture_cards.state(ids[0]).error == INTERRUPTED
    assert _build(hub).status == "ready"


def test_a_combined_lecture_needs_and_uses_both_transcripts(hub, tmp_path):
    app, ids, claude, _ = hub
    app.state.groups.combine_next(ids[0])
    assert app.state.lecture_cards.problem(ids[0]) == "Upload the transcript first."
    _filed(app, ids[1], UploadKind.TRANSCRIPTS, tmp_path / "t2.txt", b"The second hour.")
    state = _build(hub)
    assert "The second hour." in claude.asked[0][1]
    assert (state.deck.soft_limit, state.deck.hard_limit) == (120, 150)


@pytest.mark.parametrize("course", ["OPP", "Epc Iv"])
def test_opp_and_epc_decks_are_written_without_anking(hub, monkeypatch, course):
    app, ids, claude, _ = hub
    with app.state.database.session() as session:
        session.get(LectureModel, ids[0]).subject = course
    monkeypatch.setattr(app.state.lecture_cards, "_search", None)
    monkeypatch.setattr(service, "make_clips", lambda *args: [])
    with pytest.raises(DeckNotReady, match="Save the prelab video in .*Lecture"):
        app.state.lecture_cards.start(ids[0])
    assert claude.asked == [] and app.state.lecture_cards.state(ids[0]) is None
    _save_video(app, ids[0], "prelab.mp4")
    drafts = [
        choice("f1").model_copy(update={"clip": "Rib raising", "image_note": 2}),
        choice("x1", 1),
    ]
    claude.answers[Picks] = Picks(choices=drafts)
    state = _build(hub)
    assert (state.status, state.deck.anking_cards, state.deck.custom_cards) == ("ready", 0, 1)
    assert (state.deck.customs[0].clip, state.deck.customs[0].image) == ("Rib raising", "")
    assert "- note" not in claude.asked[-1][1]


@pytest.mark.parametrize(("lecturer", "first"), [("Dr. Zeller", True), ("Dr. A", False)])
def test_a_professor_who_tests_the_objectives_gets_them_first(hub, lecturer, first):
    app, ids, claude, _ = hub
    with app.state.database.session() as session:
        session.get(LectureModel, ids[0]).lecturer = lecturer
    loose = fact("f4", objective="2")
    claude.answers[FactList] = FOUND.model_copy(update={"facts": [*FOUND.facts, loose]})
    claude.answers[Picks] = Picks(choices=[choice("x1"), choice("f4")])
    kept = [card.facts for card in _build(hub).deck.kept]
    assert kept == ([["fact f4"], ["fact x1"]] if first else [["fact x1"]])
    assert ["from the learning objectives" in system for system in claude.systems] == [first] * 3


@pytest.fixture
def cut(hub, monkeypatch):
    """An OPP deck whose card asks for a clip; clips are cut by a stand-in."""
    app, ids, claude, _ = hub
    with app.state.database.session() as session:
        session.get(LectureModel, ids[0]).subject = "OPP IV"
    draft = choice("f1").model_copy(update={"clip": "Rib raising"})
    claude.answers[Picks] = Picks(choices=[draft])
    asked = []

    def make(video, wanted, claude, folder, name):
        asked.append((video.name, list(wanted), name))
        if video.name == "bad.mp4":
            raise ClipError("The video could not be read.")
        folder.mkdir(parents=True, exist_ok=True)
        file = f"{name}_{len(asked)}.gif"
        (folder / file).write_bytes(b"GIF89a")
        return [Clip(clip=text, file=file, start=1, end=5, reason="seen") for text in wanted]

    monkeypatch.setattr(service, "make_clips", make)
    return asked


def _save_video(app, lecture_id, name):
    folder = app.state.lecture_cards.video_folder(lecture_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(b"video")


def test_a_saved_prelab_video_becomes_gifs_on_the_page(hub, cut):
    app, ids, claude, jobs = hub
    client = TestClient(app, base_url="http://127.0.0.1")
    page, api = f"/lectures/{ids[0]}/cards", f"/api/lectures/{ids[0]}/clips"
    assert "Save the prelab video in" in client.get(page).text
    headers = {"X-CSRF-Token": client.cookies["study_hub_csrf"]}
    assert client.post(api).status_code == 403
    assert client.post(api, headers=headers).status_code == 409
    assert cut == []

    _save_video(app, ids[0], "Any name.MP4")
    _build(hub)
    calls = len(claude.asked)
    cut.clear()
    assert client.post(api, headers=headers).status_code == 202
    jobs.pop()()
    assert len(claude.asked) == calls
    assert len(cut) == 1 and cut[0][:2] == ("Any name.MP4", ["Rib raising"])
    assert cut[0][2].startswith("lmu_opp_iv_exam")
    [made] = app.state.lecture_cards.state(ids[0]).deck.clips
    url = f"/lectures/{ids[0]}/media/{made.file}"
    [card] = _shown(client.get(page))["cards"]
    assert f'<img src="{made.file}"' in card["extra"] and card["clip"] == ""
    answer = client.get(url)
    assert (answer.content, answer.headers["content-type"]) == (b"GIF89a", "image/gif")
    assert client.get(f"/lectures/{ids[0]}/media/other.gif").status_code == 404
    assert not app.state.lecture_cards.state(ids[0]).outdated

    # Building again uses the video by itself and drops the GIF it replaces.
    [again] = _build(hub).deck.clips
    folder = app.state.settings.data_dir / "lecture-clips" / str(ids[0])
    assert [path.name for path in folder.iterdir()] == [again.file] != [made.file]


def test_the_owner_can_build_a_lecture_that_has_no_prelab_video(hub, cut):
    app, ids, _, jobs = hub
    client = TestClient(app, base_url="http://127.0.0.1")
    page, api = f"/lectures/{ids[0]}/cards", f"/api/lectures/{ids[0]}/cards"
    assert "data-build-without-video" in client.get(page).text
    headers = {"X-CSRF-Token": client.cookies["study_hub_csrf"]}
    assert client.post(api, headers=headers).status_code == 409
    assert client.post(f"{api}?without_video=true", headers=headers).status_code == 202
    jobs.pop()()
    state = app.state.lecture_cards.state(ids[0])
    assert (state.status, state.deck.custom_cards, cut) == ("ready", 1, [])
    # The choice covers one build, and only a missing video.
    assert client.post(api, headers=headers).status_code == 409
    assert "data-build-without-video" not in client.get(f"/lectures/{ids[1]}/cards").text
    refused = client.post(f"/api/lectures/{ids[1]}/cards?without_video=true", headers=headers)
    assert refused.status_code == 409


def test_an_unreadable_video_keeps_the_deck_and_the_next_video_is_tried(hub, cut):
    app, ids, _, _ = hub
    _save_video(app, ids[0], "bad.mp4")
    state = _build(hub)
    assert (state.status, state.deck.custom_cards, state.deck.clips) == ("ready", 1, [])
    assert state.deck.clips_error == "bad.mp4: The video could not be read."
    _save_video(app, ids[0], "good.mp4")
    assert len(_build(hub).deck.clips) == 1


def test_a_new_transcript_marks_the_deck_outdated(hub):
    from oms_hub.models import StudyRevisionModel

    app, ids, _, _ = hub
    _build(hub)
    with app.state.database.session() as session:
        row = session.query(StudyRevisionModel).filter_by(kind="transcripts").one()
        row.current, row.state = False, "superseded"
    assert app.state.lecture_cards.state(ids[0]).outdated


def test_the_page_builds_and_shows_the_deck_safely(hub):
    app, ids, _, jobs = hub
    client = TestClient(app, base_url="http://127.0.0.1")
    url, api = f"/lectures/{ids[0]}/cards", f"/api/lectures/{ids[0]}/cards"
    assert f'href="{url}"' in client.get(f"/lectures/{ids[0]}").text
    assert "Build deck" in client.get(url).text
    assert client.get(api).status_code == 404
    assert client.post(api).status_code == 403

    headers = {"X-CSRF-Token": client.cookies["study_hub_csrf"]}
    assert client.post(api, headers=headers).json() == {"status": "building"}
    assert client.post(api, headers=headers).status_code == 202
    assert len(jobs) == 1
    assert "Working on the deck" in client.get(url).text
    jobs.pop()()

    assert client.get(api).json() == {"status": "ready"}
    answer = client.get(url)
    page = answer.text
    assert "2 cards from AnKing and 1 custom" in page
    assert "<script>{{" not in page
    anking, custom = _shown(answer)["cards"]
    assert (anking["key"], anking["kind"], anking["cards"]) == ("nid:1", "anking", 2)
    assert custom["text"] == "<b>X</b> &lt;script&gt;{{c1::y}}"
    assert "No card for: Murmurs" in page


def test_the_lecture_page_has_a_button_to_its_deck(hub):
    app, ids, _, jobs = hub
    client = TestClient(app, base_url="http://127.0.0.1")

    def button(lecture_id):
        text = client.get(f"/lectures/{lecture_id}").text
        link = f'<a class="btn-primary" href="/lectures/{lecture_id}/cards">'
        assert text.count(link) == 1
        return text.split(link)[1].split("<")[0].strip()

    assert button(ids[0]) == "Build Anki deck"
    assert button(ids[1]) == "Open Anki deck"
    assert "No deck yet. Upload the slides first." in client.get(f"/lectures/{ids[1]}").text
    app.state.lecture_cards.start(ids[0])
    assert "working on this deck" in client.get(f"/lectures/{ids[0]}").text
    jobs.pop()()
    assert button(ids[0]) == "Review Anki cards"
    assert "3 cards are ready" in client.get(f"/lectures/{ids[0]}").text


def test_a_lecture_without_files_says_what_is_missing(hub):
    app, ids, _, _ = hub
    client = TestClient(app, base_url="http://127.0.0.1")
    assert "Upload the slides first." in client.get(f"/lectures/{ids[1]}/cards").text
    headers = {"X-CSRF-Token": client.cookies["study_hub_csrf"]}
    answer = client.post(f"/api/lectures/{ids[1]}/cards", headers=headers)
    assert (answer.status_code, answer.json()["detail"]) == (409, "Upload the slides first.")
    assert client.get("/lectures/999/cards").status_code == 404


def test_an_approved_deck_goes_into_anki_once(hub):
    app, ids, claude, jobs = hub
    anki = app.state.deck_anki
    picture = anki.add("AnKing two", extra='<img src="heart.png">')
    anki.media["heart.png"] = b"png"
    anki.notes[2] = anki.notes.pop(picture) | {"noteId": 2}
    anki.notes[1] = anki.notes[2] | {"noteId": 1, "tags": []}
    good = PICKS.choices[1].model_copy(update={"front": "<b>X</b> is {{c1::y}}"})
    slide = choice("f1").model_copy(update={"front": "Z is {{c1::z}}", "image_slide": 1})
    claude.answers[Picks] = Picks(choices=[PICKS.choices[0], good, slide])
    client = TestClient(app, base_url="http://127.0.0.1")
    page, api = f"/lectures/{ids[0]}/cards", f"/api/lectures/{ids[0]}/anki"
    client.get(page)
    headers = {"X-CSRF-Token": client.cookies["study_hub_csrf"]}
    state = _build(hub)
    assert [card.image for card in state.deck.customs] == ["Picture from AnKing note 2", "Slide 1"]
    for card in state.deck.customs:
        assert client.get(f"/lectures/{ids[0]}/media/{card.picture}").status_code == 200

    where = app.state.lecture_cards.anki_target(ids[0])
    text = client.get(page).text
    assert "Approve and add to Anki" in text and where.deck in text and where.anking_tag in text
    approval = {
        "version": state.started_at,
        "deck": where.deck,
        "tag": where.anking_tag,
        "draft": {},
    }
    assert client.post(api, json=approval).status_code == 403
    stale = client.post(api, json=approval | {"version": "older"}, headers=headers)
    assert stale.status_code == 409 and "changed" in stale.json()["detail"]
    assert not any(action == "addNote" for action, _ in anki.calls)

    assert client.post(api, json=approval, headers=headers).status_code == 202
    jobs.pop()()
    state = app.state.lecture_cards.state(ids[0])
    assert (state.status, state.error) == ("ready", None)
    receipt = state.deck.anki
    assert receipt.done and receipt.synced and receipt.tagged == 1 and len(receipt.added) == 2
    backs = [anki.notes[note]["fields"]["Extra"]["value"] for note in receipt.added.values()]
    assert backs[0].startswith('<i>z</i><br><br><img src="heart.png"')
    assert "_s01_" in backs[1] and len(anki.media) == 2
    done = client.get(page)
    assert "Tag for your lecture scheduler" in done.text and _shown(done)["closed"]
    assert "3 notes are in Anki." in client.get(f"/lectures/{ids[0]}").text
    again = client.post(api, json=approval | {"version": state.started_at}, headers=headers)
    assert again.status_code == 409


def test_a_deck_that_anki_can_not_take_can_be_tried_again(hub):
    app, ids, _, jobs = hub
    state = _build(hub)
    cards, anki = app.state.lecture_cards, app.state.deck_anki
    where = cards.anki_target(ids[0])

    def add():
        cards.start_adding(ids[0], cards.state(ids[0]).started_at, where.deck, where.anking_tag)
        jobs.pop()()
        return cards.state(ids[0])

    anki.closed = True
    assert cards.anki_target(ids[0]) == where
    cards._wait_job = lambda anki: None
    state = add()
    assert (state.status, state.deck.anki) == ("failed", None)
    assert "Nothing was added" in state.error
    anki.closed, cards._wait_job = False, lambda anki: 0
    state = add()
    assert "Not everything was added" in state.error
    assert "AnKing note 1 (no longer in Anki)" in state.deck.anki.failed
    page = TestClient(app, base_url="http://127.0.0.1").get(f"/lectures/{ids[0]}/cards").text
    assert "Trying again adds only what is missing" in page


@pytest.fixture
def review(hub):
    """A built deck of one AnKing note and two custom cards, open on its page."""
    app, ids, claude, jobs = hub
    anki = app.state.deck_anki
    note = anki.add("Pericarditis after {{c1::MI}}", extra='<span style="color:red">raw</span>')
    anki.notes[1] = anki.notes.pop(note) | {"noteId": 1}
    good = PICKS.choices[1].model_copy(update={"front": "X is {{c1::y}}", "image_note": None})
    other = choice("f1").model_copy(update={"front": "Z is {{c1::z}}", "back": ["zed"]})
    claude.answers[Picks] = Picks(choices=[PICKS.choices[0], good, other])
    _build(hub)
    client = TestClient(app, base_url="http://127.0.0.1")
    client.get("/")
    client.headers["X-CSRF-Token"] = client.cookies["study_hub_csrf"]
    api = f"/api/lectures/{ids[0]}"

    def shown():
        return _shown(client.get(f"/lectures/{ids[0]}/cards"))

    def approve(draft):
        page = shown()
        body = {key: page[key] for key in ("version", "deck", "tag")} | {"draft": draft}
        answer = client.post(f"{api}/anki", json=body)
        if answer.status_code == 202:
            jobs.pop()()
        return answer

    return client, api, shown, approve


def _rows(app, model):
    with app.state.database.session() as session:
        rows = session.query(model).all()
        return [
            {column.name: getattr(row, column.name) for column in model.__table__.columns}
            for row in rows
        ]


def test_choices_are_kept_until_the_deck_is_built_again(hub, review):
    client, api, shown, _ = review
    page = shown()
    keys = [card["key"] for card in page["cards"]]
    assert keys == ["nid:1", "custom:1", "custom:2"] and page["draft"] == {}
    draft = {
        "cards": {
            "nid:1": {"off": True, "reason": "duplicate"},
            "custom:1": {"text": "X <script>is</script><i onclick=a>{{c1::y}}</i>"},
        },
        "added": ["new:a1"],
    }
    saved = {"version": page["version"], "draft": draft}
    assert client.put(f"{api}/cards/draft", json=saved).json() == {"saved": True}
    draft["cards"]["custom:1"]["text"] = "X <i>{{c1::y}}</i>"
    assert shown()["draft"] == draft

    stale = client.put(f"{api}/cards/draft", json=saved | {"version": "older"})
    assert stale.status_code == 409 and "changed" in stale.json()["detail"]
    unsigned = client.put(f"{api}/cards/draft", json=saved, headers={"X-CSRF-Token": "no"})
    assert unsigned.status_code == 403
    for wrong in ({"cards": {"id": {}}}, {"cards": {"nid:1": {"reason": "bored"}}}):
        assert client.put(f"{api}/cards/draft", json=saved | {"draft": wrong}).status_code == 422

    claude = hub[2]
    claude.error = ClaudeError("usage limit reached")
    _build(hub)
    assert shown()["draft"] == draft
    claude.error = None
    _build(hub)
    assert shown()["draft"] == {}


def test_only_the_chosen_and_edited_cards_go_into_anki(hub, review):
    client, _, _, approve = review
    app, anki = hub[0], hub[0].state.deck_anki
    version = app.state.lecture_cards.state(hub[1][0]).started_at
    answer = approve(
        {
            "cards": {
                "nid:1": {"text": "Pericarditis after {{c1::a heart attack}}"},
                "custom:1": {"off": True, "reason": "other", "note": " Too obvious "},
                "custom:2": {"extra": "<b>zed</b>"},
                "new:a": {"text": "Mine is {{c1::new}}", "extra": "back"},
            },
            "added": ["new:a"],
        }
    )
    assert answer.status_code == 202
    receipt = app.state.lecture_cards.state(hub[1][0]).deck.anki
    assert receipt.done and receipt.tagged == 0
    added = [anki.notes[note]["fields"] for note in receipt.added.values()]
    assert [(note["Text"]["value"], note["Extra"]["value"]) for note in added] == [
        ("Pericarditis after {{c1::a heart attack}}", '<span style="color:red">raw</span>'),
        ("Z is {{c1::z}}", "<b>zed</b>"),
        ("Mine is {{c1::new}}", "back"),
    ]
    # The edited AnKing note itself is left alone.
    assert anki.notes[1]["tags"] == []
    assert anki.notes[1]["fields"]["Text"]["value"] == "Pericarditis after {{c1::MI}}"

    rows = {row["card_key"]: row for row in _rows(app, LectureCardFeedbackModel)}
    assert {key: (row["kind"], row["action"]) for key, row in rows.items()} == {
        "nid:1": ("anking", "edited"),
        "custom:1": ("custom", "rejected"),
        "custom:2": ("custom", "edited"),
        "new:a": ("custom", "added"),
    }
    assert rows["nid:1"]["text_before"] == "Pericarditis after {{c1::MI}}"
    assert (rows["nid:1"]["extra_after"], rows["nid:1"]["fact"]) == (None, "fact f1")
    assert (rows["custom:1"]["reason"], rows["custom:1"]["note"]) == ("other", "Too obvious")
    assert (rows["custom:2"]["extra_before"], rows["custom:2"]["text_after"]) == ("zed", None)
    [counts] = _rows(app, LectureCardReviewModel)
    assert counts.pop("decided_at") and counts == {
        "lecture_id": hub[1][0],
        "deck_version": version,
        "anking_shown": 1,
        "anking_kept": 1,
        "custom_shown": 2,
        "custom_kept": 1,
    }


def test_a_deck_that_anki_would_refuse_is_not_sent(hub, review):
    _, _, _, approve = review
    cards = ("nid:1", "custom:1", "custom:2")
    for draft, problem in (
        ({"cards": {key: {"off": True} for key in cards}}, "Select at least one card"),
        ({"cards": {"custom:1": {"text": "No blank"}}}, "needs a working cloze: No blank"),
        ({"cards": {"custom:1": {"text": "{{c1::a}} {{c2::b"}}}, "needs a working cloze"),
        ({"cards": {"custom:1": {"text": "Z is {{c1::z}}"}}}, "Two cards have the same front"),
    ):
        answer = approve(draft)
        assert answer.status_code == 409 and problem in answer.json()["detail"]
    assert hub[3] == [] and _rows(hub[0], LectureCardFeedbackModel) == []


def test_after_a_partial_import_only_the_missing_cards_can_change(hub, review):
    client, api, shown, approve = review
    app, anki = hub[0], hub[0].state.deck_anki
    anki.add("Z is {{c1::z}}")  # The owner has this card already, so Anki refuses it.
    assert approve({}).status_code == 202
    page = shown()
    assert (page["closed"], page["inAnki"]) == (False, ["custom:1", "nid:1"])
    page_text = client.get(f"/lectures/{hub[1][0]}").text
    assert "Only part of this deck is in Anki." in page_text
    taken_back = {"version": page["version"], "draft": {"cards": {"custom:1": {"off": True}}}}
    assert client.put(f"{api}/cards/draft", json=taken_back).status_code == 409

    assert approve({"cards": {"custom:2": {"off": True, "reason": "duplicate"}}}).status_code == 202
    state = app.state.lecture_cards.state(hub[1][0])
    assert (state.status, state.deck.anki.done, len(state.deck.anki.added)) == ("ready", True, 1)
    # The second approval of the same deck replaces what the first one saved.
    [row] = _rows(app, LectureCardFeedbackModel)
    assert (row["card_key"], row["reason"]) == ("custom:2", "duplicate")
    assert len(_rows(app, LectureCardReviewModel)) == 1


def test_a_picture_put_on_a_card_reaches_anki(hub, review):
    client, api, shown, approve = review
    anki = hub[0].state.deck_anki
    picture = BytesIO()
    Image.new("RGB", (4, 4), "red").save(picture, "PNG")
    assert client.post(f"{api}/cards/pictures", content=b"<svg/>").status_code == 409
    name = client.post(f"{api}/cards/pictures", content=picture.getvalue()).json()["name"]
    assert name.startswith("lmu_") and name.endswith(".png")
    shown_picture = client.get(f"/lectures/{hub[1][0]}/media/{name}")
    assert shown_picture.content == picture.getvalue()
    assert shown_picture.headers["content-type"] == "image/png"

    back = f'zed<br><img src="{name}" style="width:30%;max-width:100%;height:auto;">'
    assert approve({"cards": {"custom:2": {"extra": back}}}).status_code == 202
    assert anki.media == {name: picture.getvalue()}
    assert back in [note["fields"]["Extra"]["value"] for note in anki.notes.values()]


def test_the_page_gets_clozes_styles_and_pictures_from_anki(hub, review):
    client, api, _, _ = review
    anki = hub[0].state.deck_anki
    anki.media["a b.png"] = b"png"
    found = client.get(f"{api}/cards/anking").json()
    assert found["notes"] == {
        "nid:1": {
            "text": "Pericarditis after {{c1::MI}}",
            "extra": '<span style="color:red">raw</span>',
            "note_type": "AnKingOverhaul",
        }
    }
    assert list(found["styles"].values()) == [".cloze { color: blue; }"]
    media = f"/lectures/{hub[1][0]}/media"
    assert client.get(f"{media}/a%20b.png").content == b"png"
    assert client.get(f"{media}/collection.anki2").status_code == 404
    hub[0].state.lecture_cards._wait = lambda anki: None
    refused = client.get(f"{api}/cards/anking")
    assert refused.status_code == 503 and "didn't open" in refused.json()["detail"]


def test_found_notes_go_into_the_owners_list(hub, tmp_path):
    app, ids, _, _ = hub
    app.state.settings.note_id_folder = tmp_path / "vault"
    deck = _build(hub).deck
    assert deck.note_ids_file == "" and "Not saved in" in deck.note_ids_error
    (tmp_path / "vault").mkdir()
    deck = _build(hub).deck
    [file] = (tmp_path / "vault").rglob("*.md")
    assert deck.note_ids_file == str(file) and deck.note_ids_error == ""
    assert file.read_text().endswith(":\nnid:1,2\n\n")


def test_only_plain_formatting_survives():
    assert card_html('<u>a</u><br><img src=x onerror=y> <b class="z">') == (
        '<u>a</u><br>&lt;img src=x onerror=y&gt; &lt;b class="z"&gt;'
    )


def test_a_deck_can_be_built_and_added_after_an_idle_anki_closed(hub, review):
    """Anki may close between steps, however long they take: each step opens it again."""
    app, ids, claude, _ = hub
    _, _, _, approve = review
    cards, anki = app.state.lecture_cards, app.state.deck_anki
    opened = []

    def reopen(_):
        opened.append(anki.closed)
        anki.closed = False
        return 0

    cards._wait_job = reopen
    note = anki.add("Y", extra='<img src="b.png">')
    anki.notes[2] = anki.notes.pop(note) | {"noteId": 2}
    anki.media["b.png"] = b"png"
    claude.answers[Picks] = PICKS
    anki.closed = True
    deck = _build(hub).deck
    assert opened == [True] and [card.picture for card in deck.kept if card.picture]

    anki.closed = True
    edited = {"text": "Pericarditis after {{c1::a heart attack}}", "extra": "mine"}
    draft = {"cards": {"nid:1": edited}}
    page = {"version": cards.state(ids[0]).started_at}
    where = cards.anki_target(ids[0])
    cards.start_adding(
        ids[0], page["version"], where.deck, where.anking_tag, service.Draft.model_validate(draft)
    )
    hub[3].pop()()
    assert opened == [True, True]
    assert cards.state(ids[0]).deck.anki.done
    [row] = _rows(app, LectureCardFeedbackModel)
    # The original with its clozes, not the plain text that the Hub has without Anki.
    assert (row["text_before"], row["extra_before"]) == ("Pericarditis after {{c1::MI}}", "raw")


def test_a_review_is_kept_when_anki_does_not_open(hub, review):
    """Without Anki as plain text, so a rebuild can't lose it. The next try replaces that."""
    client, api, shown, approve = review
    app, ids, _, _ = hub
    cards, anki = app.state.lecture_cards, app.state.deck_anki
    anki.closed, cards._wait_job = True, lambda anki: None
    draft = {
        "cards": {
            "nid:1": {"text": "Pericarditis after {{c1::a heart attack}}", "extra": "mine"},
            "custom:1": {"off": True, "reason": "wrong"},
        }
    }
    assert approve(draft).status_code == 202
    state = cards.state(ids[0])
    assert state.status == "failed" and "didn't open" in state.error
    assert "Nothing was added, and your choices are saved" in state.error
    assert "extra" in shown()["draft"]["cards"]["nid:1"]
    rows = {row["kind"]: row for row in _rows(app, LectureCardFeedbackModel)}
    assert rows["anking"]["text_before"] == "Pericarditis after MI is fibrinous"
    assert len(rows) == 2

    anki.closed, cards._wait_job = False, lambda anki: 0
    assert approve(draft).status_code == 202
    after = _rows(app, LectureCardFeedbackModel)
    assert len(after) == 2
    assert "Pericarditis after {{c1::MI}}" in [row["text_before"] for row in after]


def test_a_review_survives_a_rebuild_after_anki_did_not_open(hub, review):
    _, _, shown, approve = review
    app = hub[0]
    app.state.deck_anki.closed = True
    app.state.lecture_cards._wait_job = lambda anki: None
    approve({"cards": {"custom:1": {"off": True, "reason": "wrong"}}})
    _build(hub)
    assert shown()["draft"] == {}
    assert [row["reason"] for row in _rows(app, LectureCardFeedbackModel)] == ["wrong"]


@pytest.mark.parametrize(
    "drop_on", [("notesInfo", 0), ("deckNames", 0), ("addNote", 0), ("addNote", 1)]
)
def test_anki_that_stops_answering_is_said_plainly(hub, review, drop_on):
    app, ids, _, _ = hub
    _, _, shown, approve = review
    cards, anki = app.state.lecture_cards, app.state.deck_anki
    draft = {"cards": {"nid:1": {"text": "Pericarditis after {{c1::a heart attack}}"}}}
    where = cards.anki_target(ids[0])
    version = cards.state(ids[0]).started_at
    choices = service.Draft.model_validate(draft)
    cards.start_adding(ids[0], version, where.deck, where.anking_tag, choices)
    anki.drop_on = drop_on
    hub[3].pop()()
    state = cards.state(ids[0])
    assert state.status == "failed" and state.error == service.STOPPED_ANSWERING
    assert "AnkiConnect" not in state.error and "Some cards may not" in state.error
    assert shown()["draft"]["cards"]["nid:1"]
    assert len(_rows(app, LectureCardFeedbackModel)) == 1
    anki.closed, anki.drop_on = False, None
    assert approve(draft).status_code == 202
    texts = [note["fields"]["Text"]["value"] for note in anki.notes.values()]
    assert len(texts) == len(set(texts))


def test_an_old_card_copy_is_said_on_the_lecture_page(hub, monkeypatch):
    app, ids, _, _ = hub
    client = TestClient(app, base_url="http://127.0.0.1")
    page, cards = f"/lectures/{ids[0]}/cards", app.state.lecture_cards
    assert "copy of your AnKing cards is out of date" not in client.get(page).text
    monkeypatch.setattr(cards, "_clock", lambda: utc_now() + timedelta(hours=31))
    assert "copy of your AnKing cards is out of date" in client.get(page).text
    monkeypatch.setattr(service, "CUSTOM_COURSES", re.compile(""))
    assert not cards.cards_stale(ids[0])


def test_the_page_learns_the_decks_names_once_anki_is_open(hub, review):
    client, api, shown, _ = review
    cards, anki = hub[0].state.lecture_cards, hub[0].state.deck_anki
    where = cards.anki_target(hub[1][0])
    own = where.deck.rsplit("::", 1)[0] + "::Lecture_" + where.deck.rsplit("Lecture_")[1][:2]
    anki.decks.add(own + "_Own_name")
    anki.closed = True
    assert shown()["deck"] == where.deck
    anki.closed = False
    found = client.get(f"{api}/cards/anking").json()["where"]
    assert found["deck"] == own + "_Own_name"
    assert set(found) == {"deck", "custom_tags", "anking_tag"}


def test_a_page_in_use_keeps_anki_open(hub, review):
    client, api, _, _ = review
    asked = []
    hub[0].state.lecture_cards._wait = lambda anki: asked.append(1)
    assert client.post(f"{api}/cards/anking").json() == {"open": False}
    assert asked == [1]
    unsigned = client.post(f"{api}/cards/anking", headers={"X-CSRF-Token": "no"})
    assert unsigned.status_code == 403
    missing = client.get(f"/lectures/{hub[1][0]}/media/gone.png")
    assert (missing.status_code, missing.headers["cache-control"]) == (404, "private, no-store")
