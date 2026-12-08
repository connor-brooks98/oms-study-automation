"""Level 1 Hub pages render live data inside the shell (plan B8)."""

from datetime import date

from selectolax.parser import HTMLParser

from oms_hub.boards.schemas import AnkingIndexRow
from tests.boards.conftest import block_payload


def _page(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    assert "no-store" in response.headers["cache-control"]
    return HTMLParser(response.text)


def _title(page):
    return page.css_first(".topbar h1").text(strip=True)


def _seed(boards):
    boards.service.upsert_anking_index(
        [
            AnkingIndexRow(
                provider="truelearn",
                raw_qid="0101",
                note_id=9001,
                card_preview="Digoxin inhibits Na/K ATPase",
                source_tag="#AK_Step1_v12::#COMBANK::0101",
                snapshot_date=date(2027, 1, 1),
            )
        ]
    )
    block = boards.post(
        "/api/boards/blocks", json=block_payload(attempted=40, correct=37, block_topic="Cardio")
    ).json()["block"]
    boards.post(
        f"/api/boards/blocks/{block['id']}/qids",
        json={"provider": "truelearn", "raw_text": "0101, 0102"},
    )
    boards.post(
        "/api/boards/events",
        json={"title": "Renal exam", "event_date": "2027-01-21", "capacity_flag": "exam"},
    )
    return block["id"]


def test_pages_are_in_the_shell_with_their_headings(boards):
    for path, heading in (
        ("/boards", "Today / Overview"),
        ("/boards/log", "Block Logger & Review"),
        ("/boards/queue", "Anki Remediation Queue"),
        ("/boards/plan", "Schedule & Settings"),
    ):
        page = _page(boards, path)
        assert _title(page) == heading
        assert page.css_first(".app .sidebar") is not None
        assert page.css_first('link[href^="/static/boards.css"]') is not None
        assert page.css_first('script[src^="/static/boards.js"]') is not None
    assert boards.get("/boards/strengths").status_code == 404


def test_empty_pages_say_what_to_do_next(boards):
    log = _page(boards, "/boards/log").text()
    queue = _page(boards, "/boards/queue").text()
    plan = _page(boards, "/boards/plan").text()
    today = _page(boards, "/boards").text()

    assert "No blocks yet. Log your first block above." in log
    assert "No cards waiting." in queue
    assert "oms-hub boards anki-export" in queue
    assert "No exams entered yet." in plan
    assert "No OMS-2 exams entered." in today
    assert "sample" not in (log + queue + plan + today).lower()
    assert "demo" not in (log + queue + plan + today).lower()


def test_today_shows_week_progress_countdowns_and_exam(boards):
    _seed(boards)

    page = _page(boards, "/boards")
    text = page.text()

    assert "DOSYS 790 · Week 1" in text
    assert "Provisional rules" in text
    assert "40 / 40 Qs" in text
    assert "Renal exam" in text
    assert "COMSAE #1" in text
    assert page.css_first('[data-l1-checklist="2027-01-07"]') is not None
    assert page.css_first('input[data-l1-video="2027-W01"]') is not None
    assert "1 card waiting" in text


def test_today_before_dosys_names_week_one(boards, clock):
    clock.set("2026-12-20T12:00:00-05:00")

    text = _page(boards, "/boards").text()

    assert "Week 1 starts Tuesday, Jan 5, 2027" in text


def test_log_page_prefills_week_mode_and_shows_selected_block(boards):
    block_id = _seed(boards)

    page = _page(boards, f"/boards/log?block={block_id}")

    form = page.css_first("#l1-block-form")
    assert form.css_first('[name="date"]').attributes["value"] == "2027-01-07"
    pressed = form.css_first('[data-seg="timing_mode"] [aria-pressed="true"]')
    assert pressed.attributes["data-value"] == "untimed"  # week 1 is untimed
    qid_form = page.css_first("#l1-qid-form")
    assert qid_form.attributes["data-missed"] == "3"
    rows = page.css("form[data-l1-missed]")
    assert [row.css_first("strong").text() for row in rows] == ["QID 0101", "QID 0102"]
    assert "Digoxin inhibits Na/K ATPase" in rows[0].text()
    assert "No AnKing match" in rows[1].text()
    history = page.css("tbody tr")
    assert len(history) == 1
    assert "Cardio" in history[0].text()
    assert "l1-selected" in history[0].attributes["class"]


def test_log_page_filters_and_undone_note(boards):
    block_id = _seed(boards)

    filtered = _page(boards, "/boards/log?provider=uworld")
    assert "No blocks match these filters." in filtered.text()

    boards.delete(f"/api/boards/blocks/{block_id}")
    undone = _page(boards, f"/boards/log?undone={block_id}")
    assert undone.css_first(f'[data-l1-restore="{block_id}"]') is not None
    assert _page(boards, "/boards/log?block=missing").css_first("#l1-qid-form") is None


def test_log_page_offers_amboss_and_says_it_cannot_match_anking(boards):
    page = _page(boards, "/boards/log")
    banks = [button.attributes["data-value"] for button in page.css("[data-seg='provider'] button")]
    assert banks == ["truelearn", "uworld", "amboss"]
    options = [
        option.attributes.get("value") or ""
        for option in page.css(".l1-filters [name='provider'] option")
    ]
    assert options == ["", "truelearn", "uworld", "amboss"]

    block = boards.post(
        "/api/boards/blocks", json=block_payload(provider="amboss", attempted=40, correct=30)
    ).json()["block"]
    selected = _page(boards, f"/boards/log?block={block['id']}")
    assert "paste from AMBOSS" in selected.text()
    assert "AnKing has no AMBOSS question tags" in selected.text()
    assert "AMBOSS" in _page(boards, "/boards/log?provider=amboss").css_first(".l1-table").text()


def test_queue_page_lists_unticked_cards_and_pause_banner(boards):
    _seed(boards)
    boards.patch("/api/boards/settings", json={"overdue_pause_threshold": 0})

    page = _page(boards, "/boards/queue")

    boxes = page.css("input[data-l1-card]")
    assert len(boxes) == 1
    assert "checked" not in boxes[0].attributes
    assert "QID 0101" in page.text()
    assert "Anki backlog pause active" in page.text()
    assert "0 / 10" in page.text()


def test_plan_page_has_fifteen_editable_weeks_settings_and_export(boards):
    _seed(boards)

    page = _page(boards, "/boards/plan")

    assert len(page.css("form[data-l1-week]")) == 15
    assert "15 provisional" in page.text()
    assert page.css_first('#l1-settings-form [name="daily_card_cap"]').attributes["value"] == "10"
    assert "Renal exam" in page.text()
    hrefs = [link.attributes["href"] for link in page.css(".topbar a")]
    assert "/api/boards/export?format=json" in hrefs
    assert "/api/boards/export?format=csv" in hrefs


def test_dashboard_level1_card_reads_the_today_summary(boards):
    _seed(boards)

    card = _page(boards, "/").css_first(".card-ai")

    assert "DOSYS week 1" in card.text()
    assert "40 / 40 questions this week" in card.text()
    assert "1 AnKing card waiting" in card.text()
