"""Assessments API: manual clearance, score ranges, breakdown validation and the banner."""

URL = "/api/boards/assessments"


def _by_name(client, name):
    return next(row for row in client.get(URL).json()["assessments"] if row["name"] == name)


def _new(**overrides):
    payload = {
        "name": "Practice COMSAE",
        "exam_type": "comsae",
        "exam_date": "2027-03-01",
        "score_unit": "comsae_3digit",
        "target_threshold": 450,
    }
    payload.update(overrides)
    return payload


def test_seeded_assessments_list_in_date_order(boards):
    rows = boards.get(URL).json()["assessments"]

    assert [row["name"] for row in rows] == [
        "TrueLearn Midterm",
        "Baseline COMSAE",
        "Benchmark COMSAE #1",
    ]
    assert [row["exam_date"] for row in rows] == sorted(row["exam_date"] for row in rows)
    assert rows[0]["breakdown"] is None


def test_score_455_leaves_clearance_pending(boards):
    benchmark = _by_name(boards, "Benchmark COMSAE #1")
    assert benchmark["clearance_status"] == "pending"

    response = boards.patch(f"{URL}/{benchmark['id']}", json={"score_value": 455})

    assert response.status_code == 200
    assert response.json()["score_value"] == 455
    assert response.json()["clearance_status"] == "pending"
    created = boards.post(URL, json=_new(score_value=455))
    assert created.status_code in (200, 201)
    assert created.json()["clearance_status"] == "pending"


def test_cleared_requires_confirmation(boards):
    benchmark = _by_name(boards, "Benchmark COMSAE #1")
    url = f"{URL}/{benchmark['id']}"

    assert boards.patch(url, json={"clearance_status": "cleared"}).status_code == 422
    assert _by_name(boards, "Benchmark COMSAE #1")["clearance_status"] == "pending"
    ok = boards.patch(
        url, json={"clearance_status": "cleared", "confirm_school_authorization": True}
    )
    assert ok.status_code == 200
    assert ok.json()["clearance_status"] == "cleared"
    assert boards.post(URL, json=_new(clearance_status="cleared")).status_code == 422
    assert boards.post(
        URL, json=_new(clearance_status="cleared", confirm_school_authorization=True)
    ).status_code in (200, 201)
    assert boards.post(URL, json=_new(clearance_status="remediation")).status_code in (200, 201)


def test_breakdown_rejects_unknown_codes_and_ratings(boards):
    benchmark = _by_name(boards, "Benchmark COMSAE #1")
    url = f"{URL}/{benchmark['id']}"
    good = {"dim1": {"opp_omt": "low"}, "dim2": {"msk": "high", "neuro_psych": "borderline"}}

    for bad in (
        {"dim1": {"nope": "low"}},
        {"dim2": {"msk": "great"}},
        {"dim1": {"msk": "low"}},
        {"dim3": {}},
    ):
        assert boards.patch(url, json={"breakdown": bad}).status_code == 422

    response = boards.patch(url, json={"breakdown": good})
    assert response.status_code == 200
    assert response.json()["breakdown"] == good
    assert _by_name(boards, "Benchmark COMSAE #1")["breakdown"] == good
    assert boards.patch(url, json={"breakdown": {}}).json()["breakdown"] == {}


def test_score_range_depends_on_unit(boards):
    assert boards.post(URL, json=_new(score_value=801)).status_code == 422
    assert boards.post(URL, json=_new(score_value=199)).status_code == 422
    assert boards.post(URL, json=_new(score_unit="percent", score_value=101)).status_code == 422
    assert boards.post(
        URL, json=_new(score_unit="percent", score_value=82.5, target_threshold=50)
    ).status_code in (200, 201)
    midterm = _by_name(boards, "TrueLearn Midterm")
    assert boards.patch(f"{URL}/{midterm['id']}", json={"score_value": 455}).status_code == 422
    assert boards.patch(f"{URL}/{midterm['id']}", json={"score_value": 61}).status_code == 200
    assert (
        boards.patch(
            f"{URL}/{midterm['id']}", json={"score_unit": "comsae_3digit", "score_value": 455}
        ).status_code
        == 200
    )


def test_banner_uses_latest_cleared_or_remediation_row(boards):
    banner = boards.get(f"{URL}/banner").json()
    assert banner["status"] == "pending"
    assert banner["source_name"] is None
    assert banner["preferred_exam_date"] == "2027-06-05"
    assert banner["booked_exam_date"] is None

    midterm = _by_name(boards, "TrueLearn Midterm")
    boards.patch(
        f"{URL}/{midterm['id']}",
        json={"clearance_status": "cleared", "confirm_school_authorization": True},
    )
    banner = boards.get(f"{URL}/banner").json()
    assert (banner["status"], banner["source_name"]) == ("cleared", "TrueLearn Midterm")

    baseline = _by_name(boards, "Baseline COMSAE")
    boards.patch(f"{URL}/{baseline['id']}", json={"clearance_status": "remediation"})
    banner = boards.get(f"{URL}/banner").json()
    assert (banner["status"], banner["source_name"]) == ("remediation", "Baseline COMSAE")


def test_booked_exam_date_round_trips_through_settings(boards):
    assert boards.get("/api/boards/settings").json()["booked_exam_date"] is None

    response = boards.patch("/api/boards/settings", json={"booked_exam_date": "2027-06-10"})

    assert response.status_code == 200
    assert response.json()["booked_exam_date"] == "2027-06-10"
    assert boards.get("/api/boards/settings").json()["booked_exam_date"] == "2027-06-10"
    assert boards.get(f"{URL}/banner").json()["booked_exam_date"] == "2027-06-10"


def test_delete_and_unknown_ids(boards):
    midterm = _by_name(boards, "TrueLearn Midterm")

    assert boards.delete(f"{URL}/{midterm['id']}").status_code == 204
    assert len(boards.get(URL).json()["assessments"]) == 2
    assert boards.delete(f"{URL}/{midterm['id']}").status_code == 404
    assert boards.patch(f"{URL}/nope", json={"notes": "x"}).status_code == 404


def test_notes_limit_and_csrf(boards):
    benchmark = _by_name(boards, "Benchmark COMSAE #1")
    assert boards.patch(f"{URL}/{benchmark['id']}", json={"notes": "x" * 1001}).status_code == 422
    headers = {"X-CSRF-Token": "wrong"}
    assert boards.post(URL, json=_new(), headers=headers).status_code in (400, 403)
    assert boards.patch(
        f"{URL}/{benchmark['id']}", json={"notes": "n"}, headers=headers
    ).status_code in (400, 403)
