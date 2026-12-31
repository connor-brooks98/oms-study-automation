const test = require("node:test");
const assert = require("node:assert/strict");
const { cardFace, clozeNumbers, draftOf, imageTag, isBroken, onUse, plain } = require("../../src/oms_hub/web/static/deck_editor.js");

test("clozes are counted by card, and an unfinished one is noticed", () => {
  assert.deepEqual(clozeNumbers("{{c2::b}} {{c1::a}} {{c2::c}}"), [1, 2]);
  assert.equal(isBroken("{{c1::a}} {{c2::b"), true);
  assert.equal(isBroken("{{c1::a}}"), false);
});

test("a card face hides only its own blank", () => {
  const text = "{{c1::Iron::metal}} and {{c2::zinc}}";
  assert.equal(cardFace(text, 1, false), '<span class="cloze">[metal]</span> and zinc');
  assert.equal(cardFace(text, 2, false), 'Iron and <span class="cloze">[...]</span>');
  assert.equal(cardFace(text, 2, true), 'Iron and <span class="cloze">zinc</span>');
});

test("plain text has no clozes, tags or entities", () => {
  assert.equal(plain("<b>A</b><br>&lt; {{c1::b::hint}} &amp;lt;"), "A < b &lt;");
});

test("a picture is written as the Hub writes it", () => {
  assert.equal(imageTag('a & "b".png'), '<img src="a &amp; &quot;b&quot;.png" style="max-width:100%;height:auto;">');
  assert.equal(imageTag("a.gif", "30%"), '<img src="a.gif" style="width:30%;max-width:100%;height:auto;">');
});

test("only real changes are saved, and an edited AnKing card brings its front", () => {
  const cards = [
    { key: "nid:1", kind: "anking", text: "A {{c1::b}}", extra: "x" },
    { key: "nid:2", kind: "anking", text: "C", extra: "" },
    { key: "custom:2", kind: "custom", text: "D", extra: "d" },
    { key: "new:a", kind: "new", text: "", extra: "" },
  ];
  const state = {
    added: ["new:a"],
    cards: {
      "nid:1": { extra: "y" },
      "nid:2": { off: true, reason: "wrong", note: "left over" },
      "custom:2": { off: false, reason: "", text: "D", extra: "d" },
      "new:a": { text: "E" },
    },
  };
  assert.deepEqual(draftOf(cards, state), {
    added: ["new:a"],
    cards: { "nid:1": { text: "A {{c1::b}}", extra: "y" }, "nid:2": { off: true, reason: "wrong" }, "new:a": { text: "E" } },
  });
});

test("using or scrolling the page tells Anki at most once in five minutes", () => {
  const [view, page] = [new EventTarget(), new EventTarget()];
  let [now, told] = [0, 0];
  onUse(view, page, () => { told += 1; }, () => now);
  const minutes = (count) => { now += count * 60 * 1000; };
  view.dispatchEvent(new Event("scroll"));
  assert.equal(told, 0);
  minutes(5);
  for (let turn = 0; turn < 50; turn += 1) view.dispatchEvent(new Event("scroll"));
  page.dispatchEvent(new Event("click"));
  assert.equal(told, 1);
  minutes(4);
  page.dispatchEvent(new Event("keydown"));
  assert.equal(told, 1);
  minutes(1);
  page.dispatchEvent(new Event("input"));
  assert.equal(told, 2);
});
