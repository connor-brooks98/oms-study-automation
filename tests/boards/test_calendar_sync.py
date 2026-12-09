"""Calendar sync rules, Keep / Dismiss suggestions and staleness (Level 1 MVP 3, B2)."""

from datetime import date

from selectolax.parser import HTMLParser
from sqlalchemy import select

from oms_hub.boards.ics import CalendarEvent, parse_feed
from oms_hub.boards.models import SchoolEventModel
from oms_hub.boards.service import SyncResult

WINDOW = date(2027, 1, 7)


def _event(external_id, title, day, flag="normal"):
    return CalendarEvent(
        external_id=external_id, title=title, event_date=date.fromisoformat(day), capacity_flag=flag
    )


def _row(boards, external_id):
    with boards.database.session() as session:
        row = session.get(SchoolEventModel, external_id)
        assert row is not None
        session.expunge(row)
        return row


def _listed(boards):
    return [event["external_id"] for event in boards.get("/api/boards/events").json()["events"]]


def test_sync_twice_adds_nothing_the_second_time(boards):
    feed = [
        _event("a", "Renal exam", "2027-01-12", "exam"),
        _event("b", "Anatomy lab", "2027-01-13", "heavy"),
        _event("c", "Lecture", "2027-01-14"),
    ]
    assert boards.service.sync_calendar(feed, WINDOW) == SyncResult(
        added=3, updated=0, removed=0, kept=0
    )
    assert boards.service.sync_calendar(feed, WINDOW) == SyncResult(
        added=0, updated=0, removed=0, kept=0
    )
    row = _row(boards, "a")
    assert (row.source, row.manual_override, row.title) == ("ics", False, "Renal exam")
    events = boards.get("/api/boards/events").json()["events"]
    assert [event["suggested"] for event in events] == [True, True, True]


def test_kept_event_is_never_changed(boards, clock):
    boards.service.sync_calendar([_event("a", "Renal exam", "2027-01-12", "exam")], WINDOW)
    kept = boards.post("/api/boards/events/a/keep")
    assert kept.status_code == 200
    assert kept.json()["manual_override"] is True
    assert kept.json()["suggested"] is False
    clock.set("2027-01-08T12:00:00-05:00")
    result = boards.service.sync_calendar(
        [_event("a", "Renal exam (moved)", "2027-01-19", "normal")], WINDOW
    )
    assert result == SyncResult(added=0, updated=0, removed=0, kept=1)
    row = _row(boards, "a")
    assert (row.title, row.event_date, row.capacity_flag) == ("Renal exam", "2027-01-12", "exam")
    assert row.last_seen_at == "2027-01-08T17:00:00Z"


def test_dismissed_event_never_returns_and_does_not_count(boards):
    exam = _event("a", "Renal exam", "2027-01-07", "exam")
    boards.service.sync_calendar([exam], WINDOW)
    assert boards.get("/api/boards/today").json()["today_capacity"] == "exam"
    dismissed = boards.post("/api/boards/events/a/dismiss")
    assert dismissed.status_code == 200
    assert dismissed.json()["external_id"] == "a"
    result = boards.service.sync_calendar([exam], WINDOW)
    assert result == SyncResult(added=0, updated=0, removed=0, kept=1)
    today = boards.get("/api/boards/today").json()
    assert today["today_capacity"] == "normal"
    assert today["next_exam"] is None
    assert _listed(boards) == []
    assert _row(boards, "a").removed_at is None


def test_event_missing_from_feed_is_removed_then_restored(boards, clock):
    a = _event("a", "Renal exam", "2027-01-12", "exam")
    b = _event("b", "Anatomy lab", "2027-01-13", "heavy")
    boards.service.sync_calendar([a, b], WINDOW)
    clock.set("2027-01-07T13:00:00-05:00")
    assert boards.service.sync_calendar([a], WINDOW) == SyncResult(
        added=0, updated=0, removed=1, kept=0
    )
    assert _row(boards, "b").removed_at == "2027-01-07T18:00:00Z"
    assert _listed(boards) == ["a"]
    result = boards.service.sync_calendar([a, b], WINDOW)
    assert (result.added, result.removed) == (0, 0)
    assert _row(boards, "b").removed_at is None
    assert _listed(boards) == ["a", "b"]


def test_removal_sweep_window_is_half_open(boards):
    inside = _event("first", "Day one", "2027-01-07")
    last = _event("last", "Last day", "2027-01-27")
    after = _event("after", "Outside", "2027-01-28")
    before = _event("before", "Earlier", "2027-01-06")
    boards.service.sync_calendar([inside, last, after, before], WINDOW)
    result = boards.service.sync_calendar([], WINDOW, days=21)
    assert result.removed == 2
    assert _row(boards, "first").removed_at is not None
    assert _row(boards, "last").removed_at is not None
    assert _row(boards, "after").removed_at is None
    assert _row(boards, "before").removed_at is None


def test_manual_events_untouched_by_sync(boards):
    created = boards.post(
        "/api/boards/events",
        json={"title": "OMM practical", "event_date": "2027-01-10", "capacity_flag": "exam"},
    ).json()
    with boards.database.session() as session:
        before = [
            (row.external_id, row.title, row.event_date, row.last_seen_at, row.removed_at)
            for row in session.scalars(select(SchoolEventModel))
        ]
    boards.service.sync_calendar([_event("a", "Lecture", "2027-01-10")], WINDOW)
    boards.service.sync_calendar([], WINDOW)
    row = _row(boards, created["external_id"])
    assert [(row.external_id, row.title, row.event_date, row.last_seen_at, row.removed_at)] == (
        before
    )
    assert created["suggested"] is False
    assert created["external_id"] in _listed(boards)


def test_editing_a_synced_event_keeps_it(boards):
    boards.service.sync_calendar([_event("a", "Renal exam", "2027-01-12", "exam")], WINDOW)
    patched = boards.patch("/api/boards/events/a", json={"capacity_flag": "heavy"})
    assert patched.status_code == 200
    assert (patched.json()["manual_override"], patched.json()["suggested"]) == (True, False)
    result = boards.service.sync_calendar([_event("a", "Renal exam", "2027-01-12", "exam")], WINDOW)
    assert result.kept == 1
    assert _row(boards, "a").capacity_flag == "heavy"


def test_deleted_kept_event_does_not_come_back(boards):
    feed = [_event("a", "Renal exam", "2027-01-12", "exam")]
    boards.service.sync_calendar(feed, WINDOW)
    assert boards.post("/api/boards/events/a/keep").status_code == 200
    edited = boards.patch("/api/boards/events/a", json={"title": "Renal exam (mine)"})
    assert edited.status_code == 200
    assert boards.delete("/api/boards/events/a").status_code == 204
    assert _listed(boards) == []
    result = boards.service.sync_calendar(feed, WINDOW)
    assert result.added == 0
    assert _listed(boards) == []
    row = _row(boards, "a")
    assert row.dismissed_at is not None
    assert row.title == "Renal exam (mine)"


def test_deleted_suggested_event_does_not_come_back(boards):
    feed = [_event("a", "Renal exam", "2027-01-12", "exam")]
    boards.service.sync_calendar(feed, WINDOW)
    assert boards.delete("/api/boards/events/a").status_code == 204
    assert _listed(boards) == []
    result = boards.service.sync_calendar(feed, WINDOW)
    assert (result.added, result.kept) == (0, 1)
    assert _listed(boards) == []
    assert boards.get("/api/boards/today").json()["next_exam"] is None


def test_deleting_a_manual_event_removes_the_row(boards):
    created = boards.post(
        "/api/boards/events", json={"title": "OMM practical", "event_date": "2027-01-10"}
    ).json()
    assert boards.delete(f"/api/boards/events/{created['external_id']}").status_code == 204
    with boards.database.session() as session:
        assert session.get(SchoolEventModel, created["external_id"]) is None


def test_keep_and_dismiss_unknown_event_is_404(boards):
    assert boards.post("/api/boards/events/nope/keep").status_code == 404
    assert boards.post("/api/boards/events/nope/dismiss").status_code == 404


def test_keep_and_dismiss_need_csrf(boards):
    boards.service.sync_calendar([_event("a", "Renal exam", "2027-01-12", "exam")], WINDOW)
    token = boards.headers.pop("X-CSRF-Token")
    try:
        assert boards.post("/api/boards/events/a/keep").status_code == 403
        assert boards.post("/api/boards/events/a/dismiss").status_code == 403
    finally:
        boards.headers["X-CSRF-Token"] = token
    assert _row(boards, "a").manual_override is False


def test_exam_event_becomes_plan_exam_day(boards):
    boards.service.sync_calendar(
        [_event("boards-exam", "Cardio exam", "2027-05-05", "exam")], date(2027, 5, 1)
    )
    plan = boards.get("/api/boards/plan").json()
    day = next(item for item in plan["days"] if item["plan_date"] == "2027-05-05")
    assert (day["capacity_flag"], day["planned_questions"]) == ("exam", 0)


def test_calendar_status_and_banner(boards, clock):
    status = boards.get("/api/boards/calendar/status").json()
    assert status == {"last_calendar_sync_at": None, "is_stale": True, "never_synced": True}
    page = boards.get("/boards/plan").text
    assert "Not set up yet" in page
    assert "Stale calendar" not in page

    boards.service.sync_calendar([_event("a", "Lecture", "2027-01-08")], WINDOW)
    clock.set("2027-01-07T15:00:00-05:00")
    fresh = boards.get("/api/boards/calendar/status").json()
    assert fresh == {
        "last_calendar_sync_at": "2027-01-07T17:00:00Z",
        "is_stale": False,
        "never_synced": False,
    }
    page = boards.get("/boards/plan").text
    assert "Last synced: 3 hours ago" in page
    assert "Stale calendar" not in page

    clock.set("2027-01-09T13:00:00-05:00")
    stale = boards.get("/api/boards/calendar/status").json()
    assert (stale["is_stale"], stale["never_synced"]) == (True, False)
    page = HTMLParser(boards.get("/boards/plan").text)
    banner = page.css_first("#calendar .l1-stale")
    assert banner is not None
    assert banner.text(strip=True) == (
        "Stale calendar — the Mac mini hasn't synced in over 48 hours. Planning still works."
    )
    assert "Last synced: 49 hours ago" in page.css_first("#calendar").text()
    recalculated = boards.post("/api/boards/plan/recalculate", json={"dedicated_q_target": 1600})
    assert recalculated.status_code == 200


def test_suggested_events_show_keep_and_dismiss(boards):
    boards.service.sync_calendar([_event("a", "Renal exam", "2027-01-12", "exam")], WINDOW)
    boards.post(
        "/api/boards/events",
        json={"title": "OMM practical", "event_date": "2027-01-10", "capacity_flag": "exam"},
    )
    page = HTMLParser(boards.get("/boards/plan").text)
    rows = page.css("#events .l1-kv")
    assert len(rows) == 2
    manual, suggested = rows
    assert manual.css_first(".l1-badge.suggested") is None
    assert manual.css_first("[data-l1-keep-event]") is None
    assert suggested.css_first(".l1-badge.suggested").text(strip=True) == "Suggested"
    assert suggested.css_first("[data-l1-keep-event]").attributes["data-l1-keep-event"] == "a"
    assert suggested.css_first("[data-l1-dismiss-event]").attributes["data-l1-dismiss-event"] == "a"


def test_suggested_title_is_escaped_on_plan_page(boards):
    boards.service.sync_calendar([_event("a", "<b>x</b>", "2027-01-12")], WINDOW)
    page = boards.get("/boards/plan").text
    assert "<b>x</b>" not in page
    assert "&lt;b&gt;x&lt;/b&gt;" in page


def _main_rows(page):
    return [
        row for row in page.css("#events .l1-kv") if row.parent.tag != "details"
    ]


def test_plan_page_hides_past_calendar_events(boards, clock):
    boards.service.sync_calendar(
        [_event("a", "Renal exam", "2027-01-08", "exam"), _event("b", "Lecture", "2027-01-09")],
        WINDOW,
    )
    boards.post(
        "/api/boards/events",
        json={"title": "OMM practical", "event_date": "2027-01-08", "capacity_flag": "exam"},
    )
    clock.set("2027-01-10T12:00:00-05:00")

    page = HTMLParser(boards.get("/boards/plan").text)
    text = page.css_first("#events").text()
    assert "Renal exam" not in text
    assert "Lecture" not in text
    assert "OMM practical" in text
    assert page.css_first("#events details.l1-other-events") is None
    # Storage and the API are unchanged: only the page list hides them.
    assert sorted(_listed(boards))[:2] == ["a", "b"]


def test_plan_page_collapses_normal_calendar_events(boards):
    boards.service.sync_calendar(
        [
            _event("a", "Renal exam", "2027-01-12", "exam"),
            _event("b", "Lab practical", "2027-01-13", "heavy"),
            _event("c", "Lecture", "2027-01-12"),
            _event("d", "Small group", "2027-01-14"),
        ],
        WINDOW,
    )
    boards.post(
        "/api/boards/events",
        json={"title": "Study group", "event_date": "2027-01-11", "capacity_flag": "normal"},
    )

    html = boards.get("/boards/plan").text
    page = HTMLParser(html)
    main = [row.text() for row in _main_rows(page)]
    assert len(main) == 3
    assert "Study group" in main[0]
    assert "Renal exam" in main[1]
    assert "Lab practical" in main[2]

    other = page.css_first("#events details.l1-other-events")
    assert other is not None
    assert "open" not in other.attributes
    assert other.css_first("summary").text(strip=True) == "Other calendar events (2)"
    rows = other.css(".l1-kv")
    assert ["Lecture" in rows[0].text(), "Small group" in rows[1].text()] == [True, True]
    for row, external_id in zip(rows, ("c", "d"), strict=True):
        assert row.css_first(".l1-badge.suggested").text(strip=True) == "Suggested"
        assert row.css_first("[data-l1-keep-event]").attributes["data-l1-keep-event"] == external_id
        assert (
            row.css_first("[data-l1-dismiss-event]").attributes["data-l1-dismiss-event"]
            == external_id
        )
    assert html.index("Lab practical") < html.index("Other calendar events")


def test_kept_or_dismissed_event_missing_from_feed_is_left_alone(boards, clock):
    boards.service.sync_calendar(
        [
            _event("a", "Renal exam", "2027-01-12", "exam"),
            _event("b", "Lab", "2027-01-13", "heavy"),
        ],
        WINDOW,
    )
    assert boards.post("/api/boards/events/a/keep").status_code == 200
    assert boards.post("/api/boards/events/b/dismiss").status_code == 200
    clock.set("2027-01-08T12:00:00-05:00")
    assert boards.service.sync_calendar([], WINDOW) == SyncResult(
        added=0, updated=0, removed=0, kept=0
    )
    kept, dismissed = _row(boards, "a"), _row(boards, "b")
    assert (kept.removed_at, kept.title, kept.manual_override) == (None, "Renal exam", True)
    assert (dismissed.removed_at, dismissed.dismissed_at is not None) == (None, True)
    assert _listed(boards) == ["a"]


def test_duplicate_feed_ids_in_one_read_count_once(boards):
    feed = [
        _event("a", "Renal exam", "2027-01-12", "exam"),
        _event("a", "Renal exam (copy)", "2027-01-13", "heavy"),
    ]
    assert boards.service.sync_calendar(feed, WINDOW) == SyncResult(
        added=1, updated=0, removed=0, kept=0
    )
    assert boards.service.sync_calendar(feed, WINDOW) == SyncResult(
        added=0, updated=0, removed=0, kept=0
    )
    row = _row(boards, "a")
    assert (row.title, row.event_date) == ("Renal exam", "2027-01-12")


def test_keep_and_dismiss_refuse_manual_events(boards):
    manual = boards.post(
        "/api/boards/events",
        json={"title": "OMM practical", "event_date": "2027-01-10", "capacity_flag": "exam"},
    ).json()["external_id"]
    for action in ("keep", "dismiss"):
        response = boards.post(f"/api/boards/events/{manual}/{action}")
        assert response.status_code == 422
        assert response.json()["detail"] == "Only calendar events can be kept or dismissed."
    assert manual in _listed(boards)


def test_empty_edit_leaves_a_suggested_event_suggested(boards):
    boards.service.sync_calendar([_event("a", "Renal exam", "2027-01-12", "exam")], WINDOW)
    response = boards.patch("/api/boards/events/a", json={})
    assert response.status_code == 200
    assert response.json()["suggested"] is True
    assert _row(boards, "a").manual_override is False


def test_last_synced_reads_naturally_in_the_first_hour(boards, clock):
    boards.service.sync_calendar([_event("a", "Lecture", "2027-01-08")], WINDOW)
    page = boards.get("/boards/plan").text
    assert "Last synced: less than an hour ago" in page
    assert "0 hours ago" not in page
    clock.set("2027-01-07T13:30:00-05:00")
    assert "Last synced: 1 hour ago" in boards.get("/boards/plan").text


def test_events_card_empty_message_with_only_other_events(boards):
    boards.service.sync_calendar([_event("c", "Lecture", "2027-01-12")], WINDOW)
    text = HTMLParser(boards.get("/boards/plan").text).css_first("#events").text()
    assert "No exams entered yet." not in text
    assert "No exams or busy days yet." in text
    assert "Other calendar events (1)" in text


def test_kept_calendar_event_offers_dismiss_not_delete(boards):
    boards.service.sync_calendar([_event("a", "Renal exam", "2027-01-12", "exam")], WINDOW)
    boards.post("/api/boards/events/a/keep")
    boards.post(
        "/api/boards/events",
        json={"title": "OMM practical", "event_date": "2027-01-10", "capacity_flag": "exam"},
    )
    rows = HTMLParser(boards.get("/boards/plan").text).css("#events .l1-kv")
    manual, kept = rows
    assert manual.css_first("[data-l1-delete-event]").text(strip=True) == "Delete"
    button = kept.css_first("[data-l1-delete-event]")
    assert button.text(strip=True) == "Dismiss"
    assert button.attributes["aria-label"] == "Dismiss Renal exam"


def _feed(day: str) -> bytes:
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\nBEGIN:VEVENT\r\nUID:exam-1\r\n"
        f"DTSTART:{day}T140000Z\r\nSUMMARY:Renal exam\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()


def test_rescheduled_feed_event_moves_in_place(boards):
    boards.service.sync_calendar(parse_feed(_feed("20270112"), WINDOW), WINDOW)
    result = boards.service.sync_calendar(parse_feed(_feed("20270114"), WINDOW), WINDOW)
    assert result == SyncResult(added=0, updated=1, removed=0, kept=0)
    events = boards.get("/api/boards/events").json()["events"]
    assert [event["event_date"] for event in events] == ["2027-01-14"]


def test_rescheduled_dismissed_event_stays_dismissed(boards):
    (event,) = parse_feed(_feed("20270112"), WINDOW)
    boards.service.sync_calendar([event], WINDOW)
    assert boards.post(f"/api/boards/events/{event.external_id}/dismiss").status_code == 200
    result = boards.service.sync_calendar(parse_feed(_feed("20270114"), WINDOW), WINDOW)
    assert result == SyncResult(added=0, updated=0, removed=0, kept=1)
    assert _listed(boards) == []
