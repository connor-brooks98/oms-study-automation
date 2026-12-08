"""Analytics API: facts loaded from rows, filtered by summarize (no caching, no pooling)."""

from tests.boards.conftest import block_payload

BLOCK_A = "6f1c1f0e-8f5b-4c62-9a55-0d6c0b8f0c11"
BLOCK_B = "7a2d2f1f-9a6c-4d73-8b66-1e7d1c9a1d22"


def _block_with_misses(client, block_id, qids, **overrides):
    client.post("/api/boards/blocks", json=block_payload(id=block_id, **overrides))
    response = client.post(
        f"/api/boards/blocks/{block_id}/qids",
        json={"provider": overrides.get("provider", "truelearn"), "raw_qids": qids},
    )
    assert response.status_code in (200, 201)
    for item in response.json()["items"]:
        client.patch(f"/api/boards/missed/{item['id']}", json={"system_tag": "Cardio"})


def _misses_total(summary):
    return sum(cell["misses"] for cell in summary["grid"])


def test_summary_defaults_to_first_pass_timed_mixed(boards):
    _block_with_misses(boards, BLOCK_A, ["1001", "1002"])
    _block_with_misses(boards, BLOCK_B, ["2001"], pass_type="repeat")

    summary = boards.get("/api/boards/analytics/summary")

    assert summary.status_code == 200
    assert summary.headers["cache-control"] == "private, no-store"
    body = summary.json()
    assert [row["correct"] for row in body["accuracy_trend"]] == [31]
    assert _misses_total(body) == 2
    repeat = boards.get("/api/boards/analytics/summary?pass_type=repeat").json()
    assert _misses_total(repeat) == 1


def test_undone_block_misses_never_count(boards):
    _block_with_misses(boards, BLOCK_A, ["1001", "1002"])
    _block_with_misses(boards, BLOCK_B, ["2001"])
    assert boards.delete(f"/api/boards/blocks/{BLOCK_B}").status_code == 200

    body = boards.get("/api/boards/analytics/summary?pass_type=all").json()

    assert _misses_total(body) == 2
    assert sum(row["attempted"] for row in body["accuracy_trend"]) == 40


def test_block_not_counted_toward_dosys_is_included(boards):
    _block_with_misses(boards, BLOCK_A, ["1001"], counts_toward_dosys=False)

    body = boards.get("/api/boards/analytics/summary").json()

    assert _misses_total(body) == 1


def test_bad_filter_value_is_422(boards):
    for query in (
        "provider=chegg",
        "selection_mode=random",
        "timing_mode=fast",
        "pass_type=third",
        "days=7",
    ):
        assert boards.get(f"/api/boards/analytics/summary?{query}").status_code == 422, query
        assert boards.get(f"/api/boards/analytics/blueprint?{query}").status_code == 422, query


def test_blueprint_endpoint_reports_version_and_two_tables(boards):
    _block_with_misses(boards, BLOCK_A, ["1001"])

    response = boards.get("/api/boards/analytics/blueprint")

    assert response.status_code == 200
    body = response.json()
    assert body["blueprint_version"] == "2025-02"
    assert len(body["dim1_table"]) > 0
    assert len(body["dim2_table"]) > 0
    assert body == {
        **body,
        "dim1_table": boards.get("/api/boards/analytics/summary").json()["dim1_table"],
        "dim2_table": boards.get("/api/boards/analytics/summary").json()["dim2_table"],
    }

