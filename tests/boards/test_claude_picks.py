import json
import logging
import subprocess

import pytest

from oms_hub.boards.claude_picks import (
    BATCH,
    PICK_SYSTEM,
    ClaudePicks,
    claude_picks,
)
from oms_hub.config import Settings
from oms_hub.lecture_cards.claude_cli import ClaudeCli, ClaudeError
from tests.boards.test_report_match import ROWS, TOPIC, _page, _upload
from tests.boards.test_report_match import models as models
from tests.boards.test_report_match import reports as reports
from tests.boards.truelearn_pdf import report_pdf


class FakeClaude:
    """Answers each prompt with ``reply``, which gets ``{topic number: {card ID: card text}}``."""

    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    def ask(self, model, system, prompt, answer, pictures=()):
        assert (model, system, tuple(pictures)) == ("claude-sonnet-5-6", PICK_SYSTEM, ())
        self.prompts.append(prompt)
        topics = {}
        for number, block in enumerate(prompt.split("\n\n"), start=1):
            lines = block.splitlines()[1:]
            topics[number] = dict(line.split(". ", 1) for line in lines)
        return answer.model_validate({"topics": self.reply(topics)})


def _id(cards, word):
    return next(name for name, text in cards.items() if word in text)


def _picking(sure=(), unsure=()):
    def reply(topics):
        return [
            {
                "topic": number,
                "picks": [_id(cards, word) for word in sure],
                "unsure": [_id(cards, word) for word in unsure],
            }
            for number, cards in topics.items()
        ]

    return reply


QUESTION = ("Gout / Crystals", [("red", ""), ("green", "why"), ("blue", "")])


def _one(topics):
    return claude_picks(FakeClaude(lambda _: topics), [QUESTION])


def test_picks_come_back_as_positions_best_first():
    claude = FakeClaude(_picking(["blue", "red"], ["green", "red"]))
    assert claude_picks(claude, [QUESTION]) == [ClaudePicks((2, 0), (1,))]
    assert "[Extra: why]" in claude.prompts[0]
    # The same question is always shown in the same order.
    claude_picks(claude, [QUESTION])
    assert claude.prompts[0] == claude.prompts[1]


def test_no_fitting_card_is_an_answer():
    assert _one([{"topic": 1, "picks": [], "unsure": []}]) == [ClaudePicks((), ())]


def test_invented_ids_are_dropped_and_only_counted_in_the_log(caplog):
    with caplog.at_level(logging.WARNING):
        [picks] = _one([{"topic": 1, "picks": ["1Z", "2A", "1A"], "unsure": ["the green card"]}])
    assert len(picks.sure) == 1 and picks.unsure == ()
    assert "Dropped 3 card IDs" in caplog.text
    assert "green card" not in caplog.text and "1Z" not in caplog.text


@pytest.mark.parametrize(
    "topics",
    [
        [],
        [{"topic": 2, "picks": ["1A"], "unsure": []}],
        [{"topic": 1, "picks": ["1Z"], "unsure": []}],
        [{"topic": 1, "picks": ["1A"], "unsure": []}, {"topic": 1, "picks": [], "unsure": []}],
    ],
    ids=["empty", "other topic", "only invented", "twice"],
)
def test_an_unusable_answer_leaves_the_question_to_gemma(topics):
    assert _one(topics) == [None]


def test_a_failed_batch_leaves_only_its_own_questions():
    questions = [
        (f"Gout / Point {n}", [(f"red {BATCH <= n < 2 * BATCH and 'second'}", "")])
        for n in range(2 * BATCH + 1)
    ]
    claude = FakeClaude(_picking(["red"]))
    answer = claude.reply

    def reply(topics):
        if any("second" in text for text in topics[1].values()):
            raise ClaudeError("Claude took too long to answer.")
        return answer(topics)

    claude.reply = reply
    picks = claude_picks(claude, questions)
    assert len(claude.prompts) == 3
    assert [pick is None for pick in picks] == [False] * BATCH + [True] * BATCH + [False]


def _use(reports, claude):
    reports.reports._claude = claude


def _matched(reports, rows=ROWS):
    report_id = _upload(reports, report_pdf(rows)).json()["id"]
    return report_id, reports.reports.detail(report_id)


def test_sonnet_gets_only_the_topic_and_card_text_and_gemma_does_not_start(reports, models):
    claude = FakeClaude(_picking(["rub"], ["gout"]))
    _use(reports, claude)
    report_id, report = _matched(reports)

    [miss] = report.misses
    assert [match.note_id for match in miss.level("green")] == [2]
    assert miss.picked_by == "sonnet" and models.asked == []
    assert reports.anki.suspended == {11, 31, 32, 33, 41}
    [unsure] = [match for match in miss.level("orange") if match.note_id == 4]
    assert unsure.reason == "Sonnet was not sure about this one"
    [prompt] = claude.prompts
    head, *cards = prompt.splitlines()
    assert head == f"## 1. TOPIC: {TOPIC}"
    assert sorted(line.split(". ", 1)[1] for line in cards) == sorted(
        f"{note.preview} [Extra: extra words]" for note in miss.matches
    )
    text = _page(reports, f"/boards/reports/{report_id}").text()
    assert "Cards picked by Sonnet for 1 question." in text and "Picked by Sonnet" in text


def test_unsure_cards_are_offered_and_never_sent(reports):
    _use(reports, FakeClaude(_picking([], ["rub"])))
    report_id, report = _matched(reports)
    assert reports.sent == [] and report.misses[0].level("green") == []
    [row] = _page(reports, f"/boards/reports/{report_id}").css(".l1-review")
    assert "rub" in row.text()


def test_sonnet_keeps_to_the_card_limits_and_the_score(reports):
    _use(reports, FakeClaude(_picking(["many", "sharp", "rub", "gout"])))
    _, report = _matched(reports)
    # The best note's three cards fill the question; the last one scores too low anyway.
    assert [match.note_id for match in report.misses[0].level("green")] == [3]
    assert reports.anki.suspended == {11, 21, 41}


def test_two_cards_at_most_from_several_notes(reports):
    _use(reports, FakeClaude(_picking(["sharp", "rub", "many"])))
    _, report = _matched(reports)
    assert [match.note_id for match in report.misses[0].level("green")] == [1, 2]
    assert len(report.misses[0].level("orange")) == 1


def test_a_low_score_or_a_broad_topic_is_never_green_from_sonnet(reports):
    _use(reports, FakeClaude(_picking(["gout"])))
    _, report = _matched(reports, [("Incorrect", f"{TOPIC} / Diagnose")])
    assert report.misses[0].level("green") == []
    assert report.misses[0].level("orange")[0].note_id == 4
    _use(reports, FakeClaude(_picking(["sharp"])))
    _, report = _matched(reports, [("Incorrect", "Pericarditis / Other")])
    assert report.misses[0].level("green") == []


def test_gemma_picks_only_what_sonnet_left_out(reports, models):
    rows = [("Incorrect", f"{TOPIC} / Diagnose"), ("Incorrect", "Pericarditis / Exam / Diagnose")]
    _use(reports, FakeClaude(lambda topics: _picking(["many"])({1: topics[1]})))
    report_id, report = _matched(reports, rows)
    assert [miss.picked_by for miss in report.misses] == ["sonnet", "gemma"]
    assert [match.note_id for match in report.misses[0].level("green")] == [3]
    assert [match.note_id for match in report.misses[1].level("green")] == [1, 2]
    assert models.asked and all("Topic: Pericarditis / Exam" in text for text in models.compared)
    text = _page(reports, f"/boards/reports/{report_id}").text()
    assert "Cards picked by Sonnet for 1 question and Gemma for 1 question." in text


def test_when_both_fail_sonnets_part_is_kept_and_the_rest_can_be_retried(reports, models):
    rows = [("Incorrect", f"{TOPIC} / Diagnose"), ("Incorrect", "Pericarditis / Exam / Diagnose")]
    claude = FakeClaude(lambda topics: _picking(["many"])({1: topics[1]}))
    _use(reports, claude)
    models.down = {18932}
    report_id, report = _matched(reports, rows)
    assert report.status == "failed" and "Gemma is not running" in report.error
    assert [miss.matched for miss in report.misses] == [True, False]
    assert reports.sent == []

    claude.reply = _picking(["rub"])
    reports.reports.retry(report_id)
    report = reports.reports.detail(report_id)
    assert report.status == "ready" and len(claude.prompts) == 2
    assert reports.anki.suspended == {11, 41}


def _cli(tmp_path, run):
    path = tmp_path / "claude"
    path.touch()
    return ClaudeCli(path, run, timeout=7)


def _timeout(args, **options):
    assert options["timeout"] == 7
    raise subprocess.TimeoutExpired(args, 7)


def _says(**result):
    line = json.dumps({"type": "result", **result})
    return lambda args, **options: subprocess.CompletedProcess(args, 0, line, "")


@pytest.mark.parametrize(
    "run",
    [
        _timeout,
        _says(is_error=True, result="Please run /login"),
        _says(result="1A"),
        _says(structured_output={"topics": "1A"}),
        _says(structured_output={"topics": []}),
    ],
    ids=["timeout", "signed out", "no form", "wrong form", "empty"],
)
def test_the_whole_report_falls_back_to_gemma(reports, models, tmp_path, run):
    _use(reports, _cli(tmp_path, run))
    _, report = _matched(reports)
    assert report.status == "ready" and report.misses[0].picked_by == "gemma"
    assert [match.note_id for match in report.misses[0].level("green")] == [1, 2]


def test_a_missing_claude_command_falls_back_to_gemma(reports):
    _use(reports, ClaudeCli(None))
    assert _matched(reports)[1].misses[0].picked_by == "gemma"


def test_gemma_is_the_default_and_the_setting_turns_sonnet_on(boards, tmp_path, monkeypatch):
    from oms_hub.app import create_app

    assert boards.app.state.report_service._claude is None
    monkeypatch.setenv("OMS_HUB_REPORT_PICKER", "sonnet")
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "other",
        database_url=f"sqlite:///{tmp_path / 'other.db'}",
        study_root=tmp_path / "OMS-II",
    )
    app = create_app(settings)
    assert isinstance(app.state.report_service._claude, ClaudeCli)
    app.state.database.close()
    monkeypatch.setenv("OMS_HUB_REPORT_PICKER", "opus")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_the_waiting_text_fits_the_model_in_use(reports):
    reports.reports._submit = lambda work: None
    report_id = _upload(reports, report_pdf(ROWS)).json()["id"]
    path = f"/boards/reports/{report_id}"
    gemma = _page(reports, path).css_first("[role=status]").text()
    assert "take about 7 minutes" in gemma and "Sonnet" not in gemma
    _use(reports, FakeClaude(_picking()))
    sonnet = _page(reports, path).css_first("[role=status]").text()
    assert "with Sonnet" in sonnet and "Gemma takes over" in sonnet
