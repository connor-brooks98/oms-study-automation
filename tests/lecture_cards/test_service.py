"""A deck built end to end, with stand-ins for Claude, Anki and the local models."""

import pymupdf
import pytest
from fastapi.testclient import TestClient
from pptx import Presentation

from oms_hub.boards.clock import utc_now
from oms_hub.ingestion.domain import UploadKind
from oms_hub.lecture_cards import service
from oms_hub.lecture_cards.claude_cli import ClaudeError
from oms_hub.lecture_cards.clips import Clip, ClipError
from oms_hub.lecture_cards.facts import Check, FactList, Mark, Objective, Picks, SearchAgain
from oms_hub.lecture_cards.models import LectureDeckModel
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
        self.error = None

    def ask(self, model, system, prompt, answer, pictures=()):
        if self.error:
            raise self.error
        self.asked.append((model, prompt, pictures))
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
    claude, jobs = FakeClaude(), []
    app.state.lecture_cards = LectureCardService(
        app.state.database,
        app.state.settings,
        search,
        models.client(),
        claude,
        utc_now,
        jobs.append,
    )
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
    assert deck.customs[0].image == "Picture from AnKing note 2"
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
    url = f"/lectures/{ids[0]}/clips/{made.file}"
    assert f'src="{url}"' in client.get(page).text
    answer = client.get(url)
    assert (answer.content, answer.headers["content-type"]) == (b"GIF89a", "image/gif")
    assert client.get(f"/lectures/{ids[0]}/clips/other.gif").status_code == 404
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
    page = client.get(url).text
    assert "3 cards" in page and "2 from AnKing and 1 custom" in page
    assert "<b>X</b> &lt;script&gt;{{c1::y}}" in page
    assert "No card for: Murmurs" in page


def test_a_lecture_without_files_says_what_is_missing(hub):
    app, ids, _, _ = hub
    client = TestClient(app, base_url="http://127.0.0.1")
    assert "Upload the slides first." in client.get(f"/lectures/{ids[1]}/cards").text
    headers = {"X-CSRF-Token": client.cookies["study_hub_csrf"]}
    answer = client.post(f"/api/lectures/{ids[1]}/cards", headers=headers)
    assert (answer.status_code, answer.json()["detail"]) == (409, "Upload the slides first.")
    assert client.get("/lectures/999/cards").status_code == 404


def test_only_plain_formatting_survives():
    assert card_html('<u>a</u><br><img src=x onerror=y> <b class="z">') == (
        '<u>a</u><br>&lt;img src=x onerror=y&gt; &lt;b class="z"&gt;'
    )
