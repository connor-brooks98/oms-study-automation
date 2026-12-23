"""Level 1 Hub pages render live data inside the shell (plan B8)."""

from datetime import date

from selectolax.parser import HTMLParser

from oms_hub.boards.models import RelatedSuggestionModel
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


# -- MVP 2 pages (Task A7) ---------------------------------------------------


def _misses(boards, block_id, qids, provider="truelearn", **tags):
    items = boards.post(
        f"/api/boards/blocks/{block_id}/qids", json={"provider": provider, "raw_qids": qids}
    ).json()["items"]
    items = [item for item in items if item["raw_qid"] in qids]
    for item in items:
        if tags:
            assert boards.patch(f"/api/boards/missed/{item['id']}", json=tags).status_code == 200
    return items


def test_level1_nav_links_both_mvp2_pages(boards):
    subnav = _page(boards, "/boards").css_first("#l1Subnav")

    assert [link.attributes["href"] for link in subnav.css("a")] == [
        "/boards",
        "/boards/log",
        "/boards/queue",
        "/boards/analytics",
        "/boards/assessments",
        "/boards/plan",
    ]
    assert subnav.css('[aria-disabled="true"]') == []
    assert "MVP 2" not in subnav.text()
    for path, heading in (
        ("/boards/analytics", "Strengths & Blueprint"),
        ("/boards/assessments", "Assessments & Clearance"),
    ):
        response = boards.get(path)
        page = _page(boards, path)
        assert _title(page) == heading
        assert page.css_first(f'#l1Subnav a[href="{path}"]').attributes["aria-current"] == "page"
        assert page.css_first('link[href^="/static/boards.css"]') is not None
        assert page.css_first('script[src^="/static/boards.js"]') is not None
        assert "style=" not in response.text
        assert "<script>" not in response.text
        for banned in ("predicted", "probability", "chance of passing"):
            assert banned not in response.text.lower()


def test_analytics_page_shows_default_filters_and_empty_states(boards):
    page = _page(boards, "/boards/analytics")
    text = page.text()

    active = {
        group.attributes["aria-label"]: group.css_first('a[aria-current="true"]').text(strip=True)
        for group in page.css("nav.l1-chips")
    }
    assert active == {"Bank": "All", "Mode": "Timed mixed", "Timeframe": "All"}
    assert "Showing first-pass, timed, mixed blocks from all banks, all time." in text
    assert "Misses logged: —" in page.css_first("[data-l1-coverage]").text()
    assert "No data yet" in page.css_first("[data-l1-top]").text()
    assert page.css("[data-l1-top] .l1-topic") == []
    assert page.css("svg.chart-svg") == []
    assert text.count("No data yet") >= 4
    omm = page.css_first("[data-l1-omm]")
    assert "No OMM misses logged yet" in omm.text()
    assert "0 missed" not in omm.text()
    assert omm.css(".l1-badge") == []
    tables = page.css("table.l1-blueprint")
    assert len(tables) == 2
    assert all("minimum %" in table.css_first("caption").text() for table in tables)
    assert "Musculoskeletal" in tables[1].text()


def test_analytics_filter_chips_keep_other_groups_and_bad_values_fall_back(boards):
    page = _page(boards, "/boards/analytics?provider=uworld&days=14")

    def chip(group, label):
        nav = page.css_first(f'nav.l1-chips[aria-label="{group}"]')
        return next(a for a in nav.css("a") if a.text(strip=True) == label)

    assert chip("Bank", "UWorld").attributes["aria-current"] == "true"
    assert chip("Timeframe", "14d").attributes["aria-current"] == "true"
    targeted = chip("Mode", "Targeted").attributes["href"]
    assert "provider=uworld" in targeted and "days=14" in targeted
    assert "selection_mode=targeted" in targeted and "timing_mode=all" in targeted
    all_modes = chip("Mode", "All modes").attributes["href"]
    for part in ("selection_mode=all", "timing_mode=all", "pass_type=all"):
        assert part in all_modes
    amboss = chip("Bank", "AMBOSS").attributes["href"]
    assert "provider=amboss" in amboss and "days=14" in amboss
    assert "from UWorld, last 14 days" in page.text()

    fallback = _page(boards, "/boards/analytics?provider=chegg&days=7&timing_mode=fast")
    assert "Showing first-pass, timed, mixed blocks from all banks, all time." in fallback.text()


def test_analytics_low_n_cells_are_badged(boards):
    block = boards.post("/api/boards/blocks", json=block_payload(attempted=40, correct=20)).json()[
        "block"
    ]
    other = boards.post(
        "/api/boards/blocks",
        json=block_payload(attempted=40, correct=30, completed_at="2027-01-05T10:00:00-05:00"),
    ).json()["block"]
    _misses(boards, block["id"], [str(1000 + n) for n in range(8)], system_tag="Cardio")
    _misses(boards, other["id"], [str(2000 + n) for n in range(4)], system_tag="Cardio")
    _misses(boards, block["id"], ["3001", "3002"], system_tag="Renal", discipline_tag="Pharm")

    page = _page(boards, "/boards/analytics")

    low = page.css(".l1-cell--low_n")
    assert low and all("Low N" in cell.text() for cell in low)
    assert any("2" in cell.text() for cell in low)
    provisional = page.css(".l1-cell--provisional")
    assert len(provisional) == 1
    assert "12" in provisional[0].text() and "Provisional" in provisional[0].text()
    topics = page.css("[data-l1-top] .l1-topic")
    assert len(topics) == 1
    assert "Cardio" in topics[0].text()
    link = topics[0].css_first("a")
    assert link.text(strip=True) == "Search AMBOSS"
    assert link.attributes["href"].startswith("https://next.amboss.com/us/search?q=")
    assert link.attributes["target"] == "_blank"
    assert "noopener" in link.attributes["rel"]
    assert "Misses logged: 100% of blocks" in page.css_first("[data-l1-coverage]").text()
    omm = page.css_first("[data-l1-omm]").text()
    assert "No OMM misses logged yet" in omm
    assert page.css_first("svg.chart-svg") is not None


def test_assessments_page_lists_seeded_cards_and_pending_banner(boards):
    page = _page(boards, "/boards/assessments")

    banner = page.css_first("[data-l1-clearance]").text()
    assert "Pending" in banner
    cards = page.css("details.l1-assessment")
    assert [card.css_first("summary strong").text(strip=True) for card in cards] == [
        "TrueLearn Midterm",
        "Baseline COMSAE",
        "Benchmark COMSAE #1",
    ]
    form = cards[2].css_first("form[data-l1-assessment]")
    assert form.css_first('[name="clearance_status"] option[selected]').attributes["value"] == (
        "pending"
    )
    labels = [label.text(strip=True) for label in form.css("label")]
    assert "My school has authorized me to sit for Level 1" in labels
    ratings = form.css("select[data-l1-rating]")
    assert len(ratings) == 17
    assert [o.attributes.get("value") or "" for o in ratings[0].css("option")] == [
        "",
        "low",
        "borderline",
        "high",
    ]
    assert "No data yet" in page.css_first("[data-l1-comsae]").text()
    new = page.css_first("form[data-l1-assessment-new]")
    assert new.css_first('[name="exam_type"] option[selected]').attributes["value"] == "comsae"
    assert new.css_first('[name="score_unit"] option[selected]').attributes["value"] == (
        "comsae_3digit"
    )
    assert new.css("[data-l1-delete-assessment]") == []
    for card in cards:
        delete = card.css_first("button[data-l1-delete-assessment]")
        assert (
            delete.attributes["data-l1-delete-assessment"]
            == (card.css_first("form").attributes["data-l1-assessment"])
        )
        assert delete.attributes["data-l1-name"] == card.css_first("summary strong").text()
    booked = page.css_first("form[data-l1-booked]")
    assert booked.css_first('input[name="booked_exam_date"]').attributes["type"] == "date"
    assert "Save" in booked.css_first("button[type=submit]").text()


def test_assessments_booked_date_and_delete_round_trip(boards):
    assert (
        boards.patch("/api/boards/settings", json={"booked_exam_date": "2027-06-10"}).status_code
        == 200
    )
    rows = boards.get("/api/boards/assessments").json()["assessments"]
    assert boards.delete(f"/api/boards/assessments/{rows[0]['id']}").status_code == 204

    page = _page(boards, "/boards/assessments")

    assert "Thu, Jun 10, 2027" in page.css_first("[data-l1-clearance]").text()
    assert page.css_first('input[name="booked_exam_date"]').attributes["value"] == "2027-06-10"
    assert len(page.css("details.l1-assessment")) == 2


def test_assessments_chart_plots_only_comsae_scores(boards):
    rows = {row["name"]: row for row in boards.get("/api/boards/assessments").json()["assessments"]}
    boards.patch(
        f"/api/boards/assessments/{rows['TrueLearn Midterm']['id']}", json={"score_value": 62}
    )
    boards.patch(
        f"/api/boards/assessments/{rows['Baseline COMSAE']['id']}", json={"score_value": 432}
    )
    boards.patch(
        f"/api/boards/assessments/{rows['Benchmark COMSAE #1']['id']}",
        json={"clearance_status": "cleared", "confirm_school_authorization": True},
    )

    page = _page(boards, "/boards/assessments")

    chart = page.css_first("[data-l1-comsae]")
    assert len(chart.css("circle.chart-point")) == 1
    assert "432" in chart.text()
    assert "62" not in chart.text()
    assert "62%" in page.css_first("[data-l1-percent-scores]").text()
    assert "Cleared" in page.css_first("[data-l1-clearance]").text()
    assert "Benchmark COMSAE #1" in page.css_first("[data-l1-clearance]").text()
    benchmark = page.css("details.l1-assessment")[2]
    assert "checked" in benchmark.css_first('[name="confirm_school_authorization"]').attributes


def test_blueprint_selects_on_missed_row(boards):
    block_id = _seed(boards)
    missed = boards.get(f"/api/boards/blocks/{block_id}/qids").json()["items"][0]
    boards.patch(f"/api/boards/missed/{missed['id']}", json={"dim2_presentation": "msk"})

    page = _page(boards, f"/boards/log?block={block_id}")

    rows = page.css("form[data-l1-missed]")
    blueprint = rows[0].css_first("details.l1-blueprint")
    assert blueprint.css_first("summary").text(strip=True) == "Blueprint"
    dim1 = blueprint.css_first('select[name="dim1_competency"]')
    dim2 = blueprint.css_first('select[name="dim2_presentation"]')
    assert [o.attributes.get("value") or "" for o in dim1.css("option")][:2] == ["", "opp_omt"]
    assert len(dim1.css("option")) == 8
    assert len(dim2.css("option")) == 11
    assert dim2.css_first("option[selected]").attributes["value"] == "msk"
    assert dim1.css_first("option[selected]") is None
    assert "open" in blueprint.attributes
    assert "open" not in rows[1].css_first("details.l1-blueprint").attributes


def test_log_page_labels_related_cards(boards):
    block_id = _seed(boards)
    missed = boards.get(f"/api/boards/blocks/{block_id}/qids").json()["items"][0]
    with boards.database.session() as session:
        session.add_all(
            [
                RelatedSuggestionModel(
                    id="s1",
                    missed_q_id=missed["id"],
                    note_id=1,
                    card_preview="<b>Loop</b> diuretics",
                    search_text="loop",
                    status="suggested",
                    created_at="2027-01-07T00:00:00Z",
                ),
                RelatedSuggestionModel(
                    id="s2",
                    missed_q_id=missed["id"],
                    note_id=2,
                    card_preview="Hidden card",
                    search_text="loop",
                    status="dismissed",
                    created_at="2027-01-07T00:00:00Z",
                ),
            ]
        )

    page = _page(boards, f"/boards/log?block={block_id}")

    related = page.css("[data-l1-related]")
    assert [n.attributes["data-l1-related"] for n in related] == ["s1"]
    row = related[0].parent
    assert "Related, not a QID match" in row.text()
    assert "<b>Loop</b> diuretics" in related[0].text()
    assert related[0].css_first("b") is None
    labels = [b.text(strip=True) for b in related[0].css("button")]
    assert labels == ["Add to queue", "Dismiss"]
    assert "Hidden card" not in page.html


def test_analytics_default_view_says_how_many_blocks_the_mode_filter_hides(boards):
    for day in ("05", "06", "07"):
        boards.post(
            "/api/boards/blocks",
            json=block_payload(timing_mode="untimed", completed_at=f"2027-01-{day}T10:00:00-05:00"),
        )

    page = _page(boards, "/boards/analytics")

    hidden = "3 logged blocks are hidden by this filter. Try another mode."
    assert hidden in page.css_first("[data-l1-top]").text()
    assert page.css("svg.chart-svg") == []
    nav = page.css_first('nav.l1-chips[aria-label="Mode"]')
    untimed = next(a for a in nav.css("a") if a.text(strip=True) == "Untimed mixed")
    href = untimed.attributes["href"]
    assert "timing_mode=untimed" in href
    assert "selection_mode" not in href and "pass_type" not in href

    shown = _page(boards, href)
    assert "hidden by this filter" not in shown.text()
    mode = shown.css_first('nav.l1-chips[aria-label="Mode"] a[aria-current="true"]')
    assert mode.text(strip=True) == "Untimed mixed"
    assert shown.css_first("svg.chart-svg") is not None
    assert "Showing first-pass, untimed, mixed blocks" in shown.text()


def test_analytics_hidden_count_is_singular_for_one_block(boards):
    boards.post("/api/boards/blocks", json=block_payload(timing_mode="untimed"))

    text = _page(boards, "/boards/analytics").text()

    assert "1 logged block is hidden by this filter. Try another mode." in text


def test_assessments_chart_skips_a_three_digit_uworld_self_assessment(boards):
    created = boards.post(
        "/api/boards/assessments",
        json={
            "name": "UWorld SA 1",
            "exam_type": "uworld_sa",
            "exam_date": "2027-02-01",
            "score_value": 517,
            "score_unit": "comsae_3digit",
            "target_threshold": 450,
        },
    )
    assert created.status_code == 201

    chart = _page(boards, "/boards/assessments").css_first("[data-l1-comsae]")

    assert chart.css("circle.chart-point") == []
    assert "517" not in chart.text()


def test_queue_page_shows_related_cards_with_their_preview_and_a_marker(boards):
    block_id = _seed(boards)
    boards.service.upsert_anking_index(
        [
            AnkingIndexRow(
                provider="uworld",
                raw_qid="7777",
                note_id=4242,
                card_preview="Another QID's preview",
                source_tag="#AK_Step1_v12::#UWorld::7777",
                snapshot_date=date(2027, 1, 1),
            )
        ]
    )
    items = boards.get(f"/api/boards/blocks/{block_id}/qids").json()["items"]
    unmatched = next(item for item in items if item["raw_qid"] == "0102")
    with boards.database.session() as session:
        session.add_all(
            [
                RelatedSuggestionModel(
                    id="r1",
                    missed_q_id=unmatched["id"],
                    note_id=4242,
                    card_preview="<b>Loop</b> diuretics",
                    search_text="loop",
                    status="suggested",
                    created_at="2027-01-07T00:00:00Z",
                ),
                RelatedSuggestionModel(
                    id="r2",
                    missed_q_id=unmatched["id"],
                    note_id=5151,
                    card_preview="Thiazides",
                    search_text="loop",
                    status="suggested",
                    created_at="2027-01-07T00:00:00Z",
                ),
            ]
        )
    assert boards.post("/api/boards/related/r1/queue").status_code == 200
    assert boards.post("/api/boards/related/r2/queue").status_code == 200

    response = boards.get("/boards/queue")
    page = HTMLParser(response.text)

    rows = {
        row.css_first("input").attributes["data-l1-card"]: row for row in page.css(".l1-card-row")
    }
    assert len(rows) == 3
    by_text = {row.text(): row for row in rows.values()}
    exact = next(row for text, row in by_text.items() if "Digoxin" in text)
    loop = next(row for text, row in by_text.items() if "diuretics" in text)
    thiazide = next(row for text, row in by_text.items() if "Thiazides" in text)
    assert exact.css("[data-l1-related-marker]") == []
    assert "#COMBANK::0101" in exact.text()
    for row in (loop, thiazide):
        assert row.css_first("[data-l1-related-marker]").text(strip=True) == (
            "Related, not a QID match"
        )
    assert "<b>Loop</b> diuretics" in loop.text()
    assert loop.css_first("b") is None
    assert "Another QID's preview" not in response.text
    assert "7777" not in response.text
    assert "(no preview)" not in response.text
    assert "style=" not in loop.html
    cards = [c for g in boards.get("/api/boards/queue").json()["groups"] for c in g["items"]]
    assert sorted((c["note_id"], c["related"]) for c in cards) == [
        (4242, True),
        (5151, True),
        (9001, False),
    ]


# -- MVP 3: dedicated plan ------------------------------------------------------


def test_plan_page_shows_dedicated_grid_and_form(boards):
    response = boards.get("/boards/plan")
    assert response.status_code == 200
    page = HTMLParser(response.text)
    section = page.css_first("#dedicated")

    assert section.css_first("h2").text(strip=True) == "Dedicated plan"
    form = section.css_first("#l1-pacing-form")
    assert form.css_first('[name="target_exam_date"]').attributes["value"] == "2027-06-05"
    assert form.css_first('[name="dedicated_q_target"]').attributes["value"] == "1600"
    assert form.css_first('[name="review_min_per_q"]').attributes["value"] == "3.0"
    assert form.css_first('button[type="submit"]').text(strip=True) == "Recalculate"
    assert "Sitting depends on clearing Benchmark COMSAE #1." in section.text()
    assert section.css_first(".l1-conflict") is None

    first = section.css_first('details[data-day="2027-04-13"]')
    exam = section.css_first('details[data-day="2027-06-05"]')
    assert first is not None and exam is not None
    assert exam.css_first(".l1-day-flag").text(strip=True) == "Exam"
    assert exam.css_first("summary") is not None
    day_form = first.css_first("form[data-l1-plan-day]")
    assert day_form.attributes["data-l1-plan-day"] == "2027-04-13"
    for name in ("capacity_flag", "available_minutes", "planned_questions", "is_stamina_day"):
        assert day_form.css_first(f'[name="{name}"]') is not None, name
    # Under R2 the override checkbox only adds a badge; say so next to it.
    stamina_hint = day_form.css_first('label:has([name="is_stamina_day"]) + .l1-hint')
    assert stamina_hint is not None
    assert stamina_hint.text(strip=True) == "Badge only. This day's review stays on this day."

    # Weeks run Monday to Sunday: Apr 13, 2027 is a Tuesday, so Monday is padding.
    first_week = section.css_first(".l1-plan-week")
    cells = list(first_week.iter())
    assert len(cells) == 7
    assert "l1-day-pad" in cells[0].attributes["class"]
    assert cells[1].attributes["data-day"] == "2027-04-13"
    assert len(section.css(".l1-plan-week")) == 8

    plan = boards.get("/api/boards/plan").json()
    day = plan["days"][0]
    hours = (day["est_q_minutes"] + day["est_review_minutes"]) / 60
    assert f"{day['planned_questions']} Qs" in first.css_first("summary").text()
    assert f"{hours:.1f} h" in first.css_first("summary").text()
    stamina = [item["plan_date"] for item in plan["days"] if item["is_stamina_day"]]
    assert stamina
    for iso in stamina:
        cell = section.css_first(f'details[data-day="{iso}"]')
        assert "Stamina" in cell.css_first("summary").text()
    assert section.css_first(".l1-badge.manual") is None
    assert "<script>" not in response.text
    assert "style=" not in section.html


def test_plan_page_shows_conflict_banner(boards):
    url = "/api/boards/plan/day/2027-05-04"
    assert (
        boards.patch(
            url, json={"capacity_flag": "normal", "available_minutes": 120, "planned_questions": 80}
        ).status_code
        == 200
    )
    message = boards.get("/api/boards/plan").json()["conflict"]["message"]

    page = _page(boards, "/boards/plan")
    section = page.css_first("#dedicated")

    banner = section.css_first(".l1-conflict")
    assert "Short by" in banner.text()
    assert banner.text(strip=True) == message
    cell = section.css_first('details[data-day="2027-05-04"]')
    summary = cell.css_first("summary").text()
    assert "Conflict" in summary
    assert "Manual" in summary
    assert cell.css_first('[name="available_minutes"]').attributes["value"] == "120"
    assert cell.css_first("[data-l1-plan-reset]").attributes["data-l1-plan-reset"] == "2027-05-04"
    assert section.css_first('details[data-day="2027-04-13"] [data-l1-plan-reset]') is None


def test_today_shows_dedicated_card_and_dosys_week_on_apr13(boards, clock):
    clock.set("2027-04-12T12:00:00-04:00")
    before = _page(boards, "/boards")
    assert "DOSYS 790 · Week 15" in before.text()
    assert before.css_first(".l1-dedicated-today") is None

    clock.set("2027-04-13T12:00:00-04:00")
    day = boards.get("/api/boards/plan").json()["days"][0]
    assert day["plan_date"] == "2027-04-13"
    response = boards.get("/boards")
    page = HTMLParser(response.text)
    card = page.css_first(".l1-dedicated-today")

    assert card.css_first("h2").text(strip=True) == "Dedicated · today"
    assert f"{day['planned_questions']} Qs" in card.text()
    assert f"{day['est_q_minutes'] / 60:.1f} h" in card.text()
    assert f"{day['est_review_minutes'] / 60:.1f} h" in card.text()
    # R11: DOSYS week 15 (Apr 12-18) still covers today, so its strip and the
    # weekly video toggle stay alongside the dedicated card.
    strip = page.css_first(".l1-overview-strip")
    assert strip is not None
    assert "DOSYS 790 · Week 15" in strip.text()
    assert strip.css_first("[data-l1-video]") is not None
    assert "<script>" not in response.text
    assert "style=" not in card.html

    clock.set("2027-04-19T12:00:00-04:00")
    later = _page(boards, "/boards")
    assert later.css_first(".l1-dedicated-today") is not None
    assert "DOSYS 790 · Week" not in later.text()
    assert "No DOSYS week covers today." not in later.text()
    assert later.css_first("[data-l1-video]") is None


def test_today_dedicated_card_shows_stamina_and_conflict(boards, clock):
    clock.set("2027-04-13T12:00:00-04:00")
    boards.patch(
        "/api/boards/plan/day/2027-04-13",
        json={
            "capacity_flag": "normal",
            "available_minutes": 60,
            "planned_questions": 80,
            "is_stamina_day": True,
        },
    )

    card = _page(boards, "/boards").css_first(".l1-dedicated-today")

    assert "80 Qs" in card.text()
    assert "Stamina" in card.text()
    assert "Short by" in card.css_first(".l1-note").text()


def test_comsae_date_is_edited_on_assessments_not_settings(boards):
    plan = _page(boards, "/boards/plan")
    settings = plan.css_first("#l1-settings-form")
    assert settings.css_first('[name="comsa1_date"]') is None
    link = settings.css_first('a[href="/boards/assessments"]')
    assert link is not None and "Assessments" in link.text()
    today = _page(boards, "/boards")
    assert "Benchmark COMSAE #1" in today.text()


def test_booked_date_can_be_left_empty_to_clear_it(boards):
    page = _page(boards, "/boards/assessments")
    booked = page.css_first("form[data-l1-booked]")
    assert "required" not in booked.css_first('input[name="booked_exam_date"]').attributes
    assert "Leave it empty to clear a cancelled booking." in booked.text()


def test_log_and_queue_pages_offer_the_matched_notes_to_anki(boards):
    page = _page(boards, "/boards/log")
    assert page.css_first("#l1-anki-send") is None
    block_id = _seed(boards)
    boards.service.upsert_anking_index(
        [
            AnkingIndexRow(
                provider="truelearn",
                raw_qid=qid,
                note_id=note_id,
                card_preview=None,
                source_tag=f"#AK_Step1_v12::#COMBANK::{qid}",
                snapshot_date=date(2027, 1, 1),
            )
            for qid, note_id in (("0102", 9001), ("0102", 9002))
        ]
    )

    log = _page(boards, f"/boards/log?block={block_id}")
    queue = _page(boards, "/boards/queue")

    assert log.css_first("#l1-anki-send").attributes["data-l1-note-ids"] == "9001,9002"
    assert log.css_first("[data-l1-anki-send]") is not None
    assert queue.css_first("[data-l1-card]").attributes["data-l1-note"] == "9001"
    assert "disabled" not in queue.css_first("[data-l1-queue-anki]").attributes


def test_pages_may_only_reach_the_hub_and_local_anki(boards):
    policy = boards.get("/boards/log").headers["content-security-policy"]
    assert "connect-src 'self' http://127.0.0.1:8765; " in policy
