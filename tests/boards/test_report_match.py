import pytest
from selectolax.parser import HTMLParser
from sqlalchemy import select

from oms_hub.boards.card_search import CardSearch, SearchCard, SearchNote
from oms_hub.boards.models import AnkiQueueItemModel
from oms_hub.boards.practice_topics import PRACTICE_TOPICS
from oms_hub.boards.report_match import Candidate, ReportService, choose
from oms_hub.boards.report_models import MatchDecisionModel, TrueLearnReportModel
from tests.boards.fake_models import FakeModels
from tests.boards.test_card_search import NOW, CollectionAnki
from tests.boards.truelearn_pdf import report_pdf

TOPIC = "Pericarditis / Pain After MI"
ROWS = [("Correct", "Gout / Crystals / Other"), ("Incorrect", f"{TOPIC} / Diagnose")]


def _candidate(note_id, score, verdict="directly_teaches", cards=1, active=False):
    note = SearchNote(
        note_id,
        f"note {note_id}",
        "",
        tuple(SearchCard(note_id * 10 + n, "x", not active) for n in range(cards)),
    )
    return Candidate(note, score, verdict)


def _levels(query, candidates, listed=None):
    return [choice.level for choice in choose(query, candidates, listed)]


def test_green_needs_both_the_score_and_gemma():
    assert _levels(
        TOPIC,
        [
            _candidate(1, 0.60),
            _candidate(2, 0.599),
            _candidate(3, 0.7, "related"),
            _candidate(4, 0.7, None),
            _candidate(5, 0.7, "off_topic"),
            _candidate(6, 0.5, "related"),
        ],
    ) == ["green", "orange", "orange", "orange", "red", "red"]


def test_a_missed_question_gets_two_green_cards_or_one_best_note_of_three():
    assert (
        _levels(TOPIC, [_candidate(n, 0.9) for n in range(1, 6)]) == ["green"] * 2 + ["orange"] * 3
    )
    # The best note may bring three cards, and is then the only one.
    assert _levels(TOPIC, [_candidate(1, 0.9, cards=3), _candidate(2, 0.8)]) == ["green", "orange"]
    # A second note may not go past two, and four cards never fit; a later single card still does.
    assert _levels(TOPIC, [_candidate(1, 0.9), _candidate(2, 0.8, cards=2)]) == ["green", "orange"]
    assert _levels(TOPIC, [_candidate(1, 0.9, cards=4), _candidate(2, 0.8)]) == ["orange", "green"]


def test_broad_topics_and_repeats_are_never_green():
    assert _levels("Atherosclerosis", [_candidate(1, 0.9)]) == ["orange"]
    [repeat] = choose(TOPIC, [_candidate(1, 0.9)], {1: 4})
    assert (repeat.level, repeat.reason) == ("orange", "Already listed under question 4")


def test_active_notes_use_no_room_and_poor_active_matches_are_left_out():
    choices = choose(
        TOPIC,
        [
            _candidate(1, 0.9, active=True),
            _candidate(2, 0.8, "related", active=True),
            _candidate(3, 0.7),
            _candidate(4, 0.65),
        ],
    )
    assert [(c.candidate.note.note_id, c.level) for c in choices] == [
        (1, "green"),
        (3, "green"),
        (4, "green"),
    ]
    assert choices[0].reason == "Already active in Anki"


@pytest.fixture
def models():
    fake = FakeModels()
    for keyword, score in (("sharp", 0.8), ("rub", 0.7), ("many", 0.65), ("gout", 0.1)):
        fake.score_of(keyword, score)
    fake.verdict = lambda prompt: "off_topic" if "gout" in prompt else "directly_teaches"
    return fake


@pytest.fixture
def reports(boards, models, tmp_path):
    """The Hub with a built card copy; matching runs at once instead of in the background."""
    anki = CollectionAnki()
    anki.add(1, "Pain is {{c1::sharp}}", [11])
    anki.add(2, "Listen for a {{c1::rub}}", [21])
    anki.add(3, "many {{c1::a}} {{c2::b}} {{c3::c}}", [31, 32, 33])
    anki.add(4, "gout {{c1::crystals}}", [41])
    search = CardSearch(tmp_path / "copy.db")
    search.refresh(anki.client(), models.client(), lambda: NOW)
    boards.reports = ReportService(
        boards.service, search, models.client(), submit=lambda work: work()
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


def test_nothing_reaches_anki_or_the_queue_before_approval(reports):
    before = len(reports.anki.calls)
    _upload(reports, report_pdf(ROWS))
    assert len(reports.anki.calls) == before
    assert _queue(reports) == []


def test_chosen_cards_join_the_queue_once(reports):
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    url = f"/api/boards/reports/{report_id}/queue"

    first = reports.post(url, json={"card_ids": [11, 32]}).json()["item_ids"]
    again = reports.post(url, json={"card_ids": [11, 32, 32]}).json()["item_ids"]

    assert first == again and len(first) == 2
    assert _queue(reports) == [(1, 11, "pending_approval"), (3, 32, "pending_approval")]
    assert reports.post(url, json={"card_ids": [999]}).status_code == 409


def test_sending_unsuspends_exactly_the_chosen_cards(reports):
    from oms_hub.boards.anki_sync import pull_approved_queue

    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    url = f"/api/boards/reports/{report_id}/queue"
    items = reports.post(url, json={"card_ids": [11, 32]}).json()["item_ids"]
    reports.anki.cards = {1: [11], 3: [31, 32, 33]}

    class Sender:
        def send(self, service, item_ids):
            assert item_ids == items
            with reports.database.session() as session:
                for item_id in item_ids:
                    session.get(AnkiQueueItemModel, item_id).status = "approved"
            return pull_approved_queue(service, reports.anki.client())

    reports.app.state.boards_sender = Sender()
    response = reports.post("/api/boards/queue/send", json={"item_ids": items})

    assert response.status_code == 200, response.text
    assert reports.anki.suspended == {21, 31, 33, 41}
    page = _page(reports, f"/boards/reports/{report_id}")
    sent = [box.attributes["value"] for box in page.css("input[data-l1-report-card][disabled]")]
    assert sent == ["11", "32"]
    assert reports.post(url, json={"card_ids": [11]}).json()["item_ids"] == []


def _decisions(client):
    with client.database.session() as session:
        return [
            (row.kind, row.topic, row.note_id, row.decision)
            for row in session.scalars(
                select(MatchDecisionModel).order_by(MatchDecisionModel.note_id)
            )
        ]


def _decide(client, match, decision):
    return client.post(
        f"/api/boards/report-matches/{match.id}/decision", json={"decision": decision}
    )


def test_sending_and_rejecting_are_both_saved_and_survive_a_new_search(reports):
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    reports.post(f"/api/boards/reports/{report_id}/queue", json={"card_ids": [11]})
    [miss] = reports.reports.detail(report_id).misses
    assert _decide(reports, miss.matches[1], "bad").status_code == 200
    saved = [("truelearn", TOPIC, 1, "good"), ("truelearn", TOPIC, 2, "bad")]
    assert _decisions(reports) == saved

    reports.reports.reword(miss.id, TOPIC)
    [miss] = reports.reports.detail(report_id).misses
    assert [match.decision for match in miss.matches] == ["good", "bad", None, None]
    pressed = _page(reports, f"/boards/reports/{report_id}").css("[aria-pressed=true]")
    assert [button.text() for button in pressed] == ["Not a match"]

    _decide(reports, miss.matches[1], None)
    assert _decisions(reports) == saved[:1]
    assert _decide(reports, miss.matches[1], "maybe").status_code == 422
    assert (
        reports.post(
            "/api/boards/report-matches/nope/decision", json={"decision": "good"}
        ).status_code
        == 404
    )


def test_a_card_under_two_questions_is_not_saved_as_good_for_either(reports):
    rows = [("Incorrect", f"{TOPIC} / Diagnose"), ("Incorrect", "Pericarditis / Exam / Diagnose")]
    report_id = _upload(reports, report_pdf(rows)).json()["id"]
    reports.post(f"/api/boards/reports/{report_id}/queue", json={"card_ids": [11]})
    assert _decisions(reports) == []


def test_practice_topics_are_judged_apart_and_never_sent(reports):
    report_id = reports.post("/api/boards/practice-topics").json()["id"]
    assert reports.post("/api/boards/practice-topics").json()["id"] == report_id
    report = reports.reports.detail(report_id)
    assert [miss.query for miss in report.misses] == list(PRACTICE_TOPICS)

    page = _page(reports, f"/boards/reports/{report_id}")
    assert not page.css("input[data-l1-report-card], [data-l1-report-send]")
    assert "Practice topics" in _page(reports, "/boards/reports").text()
    refused = reports.post(f"/api/boards/reports/{report_id}/queue", json={"card_ids": [11]})
    assert refused.status_code == 409 and _queue(reports) == []

    _decide(reports, report.misses[0].matches[0], "good")
    assert _decisions(reports) == [("practice", PRACTICE_TOPICS[0], 1, "good")]


def test_a_second_question_does_not_repeat_a_green_card(reports):
    rows = [("Incorrect", f"{TOPIC} / Diagnose"), ("Incorrect", "Pericarditis / Exam / Diagnose")]
    report_id = _upload(reports, report_pdf(rows)).json()["id"]
    first, second = reports.reports.detail(report_id).misses
    assert [match.note_id for match in first.level("green")] == [1, 2]
    assert second.level("green") == []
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
        boards.service, CardSearch(tmp_path / "none.db"), models.client(), submit=lambda w: w()
    )
    report_id = _upload(boards, report_pdf(ROWS)).json()["id"]
    page = _page(boards, f"/boards/reports/{report_id}")
    assert "has not been built yet" in page.css_first("[role=alert]").text()
