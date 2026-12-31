from datetime import timedelta

import pytest
from selectolax.parser import HTMLParser
from sqlalchemy import select

from oms_hub.boards.anki_sync import AnkiSender
from oms_hub.boards.card_search import CardSearch, SearchCard, SearchNote
from oms_hub.boards.models import AnkiQueueItemModel
from oms_hub.boards.report_match import (
    Candidate,
    MatchOut,
    MissOut,
    ReportOut,
    ReportService,
    choose,
)
from oms_hub.boards.report_models import TrueLearnReportModel
from tests.boards.fake_models import FakeModels
from tests.boards.test_card_search import NOW, CollectionAnki
from tests.boards.truelearn_pdf import report_pdf

TOPIC = "Pericarditis / Pain After MI"
ROWS = [("Correct", "Gout / Crystals / Other"), ("Incorrect", f"{TOPIC} / Diagnose")]


def _candidate(note_id, score, pick=None, cards=1, active=False, checked=True, votes=None):
    note = SearchNote(
        note_id,
        f"note {note_id}",
        "",
        tuple(SearchCard(note_id * 10 + n, "x", not active) for n in range(cards)),
    )
    if votes is None:
        votes = 0 if pick is None else 5
    return Candidate(note, score, pick, votes, checked)


def _levels(query, candidates, listed=None):
    return [
        (choice.candidate.note.note_id, choice.level)
        for choice in choose(query, candidates, listed)
    ]


def test_green_needs_both_the_score_and_gemma():
    assert _levels(
        TOPIC,
        [
            _candidate(1, 0.9),
            _candidate(2, 0.59),
            _candidate(3, 0.5, pick=0),
            _candidate(4, 0.499, pick=1),
        ],
    ) == [(3, "green"), (4, "orange"), (1, "orange"), (2, "red")]
    [unchecked] = choose(TOPIC, [_candidate(1, 0.9, checked=False)])
    assert unchecked.reason == "Close match that Gemma could not check"


def test_green_needs_the_thinking_pass_and_two_quick_ones():
    assert _levels(
        TOPIC,
        [
            _candidate(1, 0.9, votes=5),
            _candidate(2, 0.5, votes=1),
            _candidate(3, 0.8, pick=0, votes=1),
            _candidate(4, 0.7, pick=1, votes=2),
        ],
    ) == [(4, "green"), (3, "orange"), (1, "orange"), (2, "orange")]


def test_a_missed_question_gets_two_green_cards_or_one_best_note_of_three():
    def levels(first, second):
        pair = [_candidate(1, 0.9, pick=0, cards=first), _candidate(2, 0.8, pick=1, cards=second)]
        return [level for _, level in _levels(TOPIC, pair)]

    assert levels(1, 1) == ["green", "green"]
    assert levels(1, 2) == ["green", "orange"]
    assert levels(3, 1) == ["green", "orange"]
    # The best note is too big, so a lesser one does not take its place.
    assert levels(4, 1) == ["orange", "orange"]


def test_broad_topics_and_repeats_are_never_green():
    assert _levels("Atherosclerosis", [_candidate(1, 0.9, pick=0)]) == [(1, "orange")]
    [repeat] = choose(TOPIC, [_candidate(1, 0.9, pick=0)], {1: 4})
    assert (repeat.level, repeat.reason) == ("orange", "Already listed under question 4")


def test_active_notes_use_no_room_and_poor_active_matches_are_left_out():
    choices = choose(
        TOPIC,
        [
            _candidate(1, 0.9, pick=0, active=True),
            _candidate(2, 0.8, active=True),
            _candidate(3, 0.7, pick=1, cards=3),
        ],
    )
    assert [(c.candidate.note.note_id, c.level) for c in choices] == [(1, "green"), (3, "green")]
    assert choices[0].reason == "Already active in Anki"


@pytest.fixture
def models():
    fake = FakeModels()
    for keyword, score in (("sharp", 0.8), ("rub", 0.7), ("many", 0.65), ("gout", 0.1)):
        fake.score_of(keyword, score)
    return fake


@pytest.fixture
def reports(boards, models, tmp_path):
    """The Hub with a built card copy; matching runs at once instead of in the background."""
    anki = CollectionAnki()
    anki.add(1, "Pain is {{c1::sharp}}", [11])
    anki.add(2, "Listen for a {{c1::rub}}", [21])
    anki.add(3, "many {{c1::a}} {{c2::b}} {{c3::c}}", [31, 32, 33])
    anki.add(4, "gout {{c1::crystals}}", [41])
    anki.cards = {1: [11], 2: [21], 3: [31, 32, 33], 4: [41]}
    search = CardSearch(tmp_path / "copy.db")
    search.refresh(anki.client(), models.client(), lambda: NOW)
    boards.sent = []

    def send(item_ids):
        boards.sent.append(list(item_ids))
        return AnkiSender(anki.client()).send(boards.service, item_ids)

    boards.reports = ReportService(
        boards.service, search, models.client(), send, submit=lambda work: work()
    )
    boards.app.state.report_service = boards.reports
    boards.anki = anki
    return boards


def _upload(client, data):
    return client.post("/api/boards/reports", files={"report": ("r.pdf", data, "application/pdf")})


def _page(client, path):
    response = client.get(path)
    assert response.status_code == 200, response.text
    return HTMLParser(response.text)


def _queue(client):
    with client.database.session() as session:
        return [
            (row.note_id, row.card_id, row.status)
            for row in session.scalars(
                select(AnkiQueueItemModel).order_by(AnkiQueueItemModel.card_id)
            )
        ]


def test_upload_to_approval_page(reports):
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]

    page = _page(reports, f"/boards/reports/{report_id}")
    boxes = [
        (box.attributes["data-l1-report-card"], box.attributes["value"])
        for box in page.css("input[data-l1-report-card]")
    ]
    assert boxes == [
        ("green", "11"),
        ("green", "21"),
        ("orange", "31"),
        ("orange", "32"),
        ("orange", "33"),
        ("red", "41"),
    ]
    assert not page.css("input[checked]")
    assert TOPIC in page.text() and "Gout / Crystals" not in page.text()
    assert "SECRET" not in page.text()
    assert "Cardio path quiz" in _page(reports, "/boards/reports").text()
    # The same test again is the same report, not a second copy.
    again = _upload(reports, report_pdf(ROWS, generated="Jan 9, 2027, 1:00 PM"))
    assert again.json()["id"] == report_id


def test_greens_are_added_without_asking_and_nothing_else_is(reports):
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    assert reports.anki.suspended == {31, 32, 33, 41}
    assert _queue(reports) == [(1, 11, "synced"), (2, 21, "synced")]
    page = _page(reports, f"/boards/reports/{report_id}").text()
    assert "2 cards unsuspended" in page and "Nothing to check" in page
    # The same report again, or a retry, adds nothing more.
    _upload(reports, report_pdf(ROWS))
    reports.post(f"/api/boards/reports/{report_id}/retry")
    assert len(reports.sent) == 1


def test_greens_wait_in_the_queue_when_anki_cannot_be_reached(reports, monkeypatch):
    def fail(item_ids):
        raise RuntimeError("boom")

    monkeypatch.setattr(reports.reports, "_send", fail)
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    report = reports.reports.detail(report_id)
    assert report.status == "ready" and "could not be sent" in report.sent_note
    assert [state for _, _, state in _queue(reports)] == ["pending_approval"] * 2


def test_a_question_without_a_green_asks_about_its_best_note(reports, models):
    models.pick = lambda prompt: "none"
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    assert reports.sent == []
    page = _page(reports, f"/boards/reports/{report_id}")
    [row] = page.css(".l1-review")
    assert "sharp" in row.text()

    match_id = row.attributes["data-l1-match"]
    assert reports.post(f"/api/boards/report-matches/{match_id}/skip").status_code == 200
    assert not _page(reports, f"/boards/reports/{report_id}").css(".l1-review")
    assert reports.post("/api/boards/report-matches/nope/skip").status_code == 404


def test_at_most_ten_notes_are_offered_closest_first():
    def miss(number, level, score):
        match = MatchOut(str(number), number, "p", score, level, "r", (), skipped=False)
        return MissOut(str(number), number, "t", "q", None, True, (match,))

    misses = [miss(1, "green", 0.9), miss(2, "red", 0.9)]
    misses += [miss(number, "orange", number / 100) for number in range(50, 65)]
    report = ReportOut("r", "t", None, 17, 17, "ready", None, "", None, tuple(misses))
    assert [miss.number for miss, _ in report.review] == list(range(64, 54, -1))


def test_chosen_cards_join_the_queue_once(reports):
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    url = f"/api/boards/reports/{report_id}/queue"

    first = reports.post(url, json={"card_ids": [11, 32]}).json()["item_ids"]
    again = reports.post(url, json={"card_ids": [11, 32, 32]}).json()["item_ids"]

    # Card 11 is green, so it is already in Anki.
    assert first == again and len(first) == 1
    assert _queue(reports)[-1] == (3, 32, "pending_approval")
    assert reports.post(url, json={"card_ids": [999]}).status_code == 409


def test_sending_unsuspends_exactly_the_chosen_cards(reports):
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    reports.app.state.boards_sender = AnkiSender(reports.anki.client())
    url = f"/api/boards/reports/{report_id}/queue"
    items = reports.post(url, json={"card_ids": [32]}).json()["item_ids"]
    response = reports.post("/api/boards/queue/send", json={"item_ids": items})

    assert response.status_code == 200, response.text
    assert reports.anki.suspended == {31, 33, 41}
    page = _page(reports, f"/boards/reports/{report_id}")
    sent = [box.attributes["value"] for box in page.css("input[data-l1-report-card][disabled]")]
    assert sent == ["11", "21", "32"]


def test_a_second_question_does_not_repeat_a_green_card(reports):
    rows = [("Incorrect", f"{TOPIC} / Diagnose"), ("Incorrect", "Pericarditis / Exam / Diagnose")]
    report_id = _upload(reports, report_pdf(rows)).json()["id"]
    first, second = reports.reports.detail(report_id).misses
    assert [match.note_id for match in first.level("green")] == [1, 2]
    assert second.level("green") == []
    added = reports.reports.detail(report_id).added
    assert [(miss.number, match.note_id) for miss, match in added] == [(1, 1), (1, 2)]
    assert second.matches[0].reason == "Already listed under question 1"


def test_rewording_a_broad_topic_searches_again(reports):
    report_id = _upload(reports, report_pdf([("Incorrect", "Pericarditis / Other")])).json()["id"]
    [miss] = reports.reports.detail(report_id).misses
    assert miss.level("green") == [] and miss.query == "Pericarditis"

    url = f"/api/boards/report-misses/{miss.id}/search"
    assert reports.post(url, json={"query": " Pericarditis / friction  rub "}).status_code == 200

    [miss] = reports.reports.detail(report_id).misses
    assert miss.query == "Pericarditis / friction rub"
    assert len(miss.level("green")) == 2
    assert reports.post(url, json={"query": "   "}).status_code == 422


def test_a_model_failure_is_shown_and_can_be_retried(reports, models):
    models.down = {18932}
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    page = _page(reports, f"/boards/reports/{report_id}")
    assert "Gemma is not running" in page.css_first("[role=alert]").text()
    assert page.css_first("[data-l1-report-retry]") is not None

    models.down = set()
    assert reports.post(f"/api/boards/reports/{report_id}/retry").status_code == 200
    assert reports.get(f"/api/boards/reports/{report_id}").json() == {"status": "ready"}
    assert reports.reports.detail(report_id).misses[0].level("green")


def test_a_failed_reword_keeps_the_earlier_matches(reports, models):
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    [miss] = reports.reports.detail(report_id).misses
    models.down = {18932}
    reports.post(f"/api/boards/report-misses/{miss.id}/search", json={"query": "new words"})
    report = reports.reports.detail(report_id)
    assert report.status == "ready" and "Gemma" in report.error
    assert report.misses == (miss,)


def test_a_report_left_matching_by_a_restart_can_be_retried(reports):
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    with reports.database.session() as session:
        session.get(TrueLearnReportModel, report_id).status = "matching"
    assert reports.reports.detail(report_id).status == "failed"
    reports.reports.retry(report_id)
    assert reports.reports.status(report_id) == "ready"


def test_a_report_being_matched_cannot_be_started_twice(reports):
    waiting = []
    reports.reports._submit = waiting.append
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    assert reports.get(f"/api/boards/reports/{report_id}").json() == {"status": "matching"}
    assert reports.post(f"/api/boards/reports/{report_id}/retry").status_code == 422
    waiting[0]()
    assert reports.reports.status(report_id) == "ready"


def test_a_perfect_test_has_nothing_to_match(reports):
    report_id = _upload(reports, report_pdf([("Correct", "Gout / Crystals / Other")])).json()["id"]
    assert reports.reports.status(report_id) == "ready"
    assert "didn't miss any" in _page(reports, f"/boards/reports/{report_id}").text()


def test_bad_uploads_and_missing_csrf_are_refused(reports):
    refused = _upload(reports, b"not a pdf")
    assert (refused.status_code, refused.json()["detail"]) == (422, "That file is not a PDF.")
    assert _upload(reports, b"%PDF-" + b"0" * (10 * 1024 * 1024)).status_code == 413
    assert reports.get("/boards/reports/nope").status_code == 404
    del reports.headers["X-CSRF-Token"]
    assert _upload(reports, report_pdf(ROWS)).status_code == 403


def test_without_a_card_copy_the_report_says_so(boards, models, tmp_path):
    boards.app.state.report_service = ReportService(
        boards.service,
        CardSearch(tmp_path / "none.db"),
        models.client(),
        lambda item_ids: pytest.fail("nothing to send"),
        submit=lambda w: w(),
    )
    report_id = _upload(boards, report_pdf(ROWS)).json()["id"]
    page = _page(boards, f"/boards/reports/{report_id}")
    assert "has not been built yet" in page.css_first("[role=alert]").text()


def test_the_reports_page_says_when_a_nightly_copy_was_missed(reports, clock):
    copied = reports.reports.cards_refreshed_at()
    clock.set(copied)
    assert "out of date" not in reports.get("/boards/reports").text
    clock.now += timedelta(hours=31)
    assert "out of date" in reports.get("/boards/reports").text
