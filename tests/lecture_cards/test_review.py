"""Card text is cleaned the same way for the page, for the comparison and for Anki."""

import pytest

from oms_hub.lecture_cards.review import Choice, Draft, Proposed, clean, decide

PICTURE = '<img src="a &amp; b.png" style="max-width:100%;height:auto;">'


@pytest.mark.parametrize(
    ("text", "cleaned"),
    [
        ("<b>a</b> &lt; b<br />c", "<b>a</b> &lt; b<br>c"),
        ("<strong>a</strong><em>b</em><font color=red>c</font>", "<b>a</b><i>b</i>c"),
        ("a<script>alert(1)</script><style>b{}</style><i onclick=x>d</i>", "a<i>d</i>"),
        ("<ul><li>a</li></ul>&nbsp;", "<ul><li>a</li></ul>"),
        ('<img src="a &amp; b.png" onerror="x">', PICTURE),
        ('<img src="https://x/a.png"><img src="../a.png"><img src="data:image/png,x">', ""),
        (
            '<img width="300" src="a.png">',
            '<img src="a.png" style="width:300px;max-width:100%;height:auto;">',
        ),
        (
            '<img src="a.png" style="max-width: 9px; width: 30%">',
            '<img src="a.png" style="width:30%;max-width:100%;height:auto;">',
        ),
    ],
)
def test_only_plain_formatting_and_named_pictures_survive(text, cleaned):
    assert clean(text) == cleaned == clean(cleaned)


def test_an_edit_that_changes_nothing_is_not_an_edit():
    card = Proposed("custom:0", "A {{c1::b}}", PICTURE, 1)
    same = Draft(cards={"custom:0": Choice(text="A {{c1::b}}", extra=PICTURE)})
    decision = decide([card], same)
    assert decision.feedback == [] and decision.customs["custom:0"].extra == PICTURE


def test_a_card_edited_and_then_rejected_counts_as_rejected():
    card = Proposed("nid:5", "A b", "", 1, "the fact", note_id=5)
    decision = decide([card], Draft(cards={"nid:5": Choice(off=True, text="A {{c1::c}}")}))
    [row] = decision.feedback
    assert (row.action, row.text_after, row.fact) == ("rejected", "A {{c1::c}}", "the fact")
    assert (decision.anking, decision.customs) == ([], {})
    assert (decision.anking_shown, decision.anking_kept) == (1, 0)
