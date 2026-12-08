const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const boards = require("../../src/oms_hub/web/static/boards.js");

const { cases } = JSON.parse(
  fs.readFileSync(path.join(__dirname, "..", "fixtures", "boards_qid_cases.json"), "utf8"),
);

test("parseQids matches the Python parser on every shared case", () => {
  for (const item of cases) {
    if (item.error) {
      assert.throws(() => boards.parseQids(item.raw), (error) => error.token === item.error, item.raw);
    } else {
      assert.deepEqual(boards.parseQids(item.raw), item.expected, item.raw);
    }
  }
});

test("formatPct shows a dash for no data", () => {
  assert.equal(boards.formatPct(null), "—");
  assert.equal(boards.formatPct(undefined), "—");
  assert.equal(boards.formatPct(0.5), "50%");
  assert.equal(boards.formatPct(0.875), "88%");
});

test("complianceTone follows the week status", () => {
  assert.equal(boards.complianceTone(null), "blue");
  assert.equal(boards.complianceTone({ status: "met" }), "green");
  assert.equal(boards.complianceTone({ status: "deficit" }), "red");
  assert.equal(boards.complianceTone({ status: "upcoming" }), "blue");
  assert.equal(boards.complianceTone({ status: "in_progress", timing_warning: true, truelearn_share: 1, truelearn_ok: true }), "amber");
  assert.equal(boards.complianceTone({ status: "in_progress", timing_warning: false, truelearn_share: 0.4, truelearn_ok: false }), "amber");
  assert.equal(boards.complianceTone({ status: "in_progress", timing_warning: false, truelearn_share: null, truelearn_ok: false }), "blue");
});

test("newBlockId is a version 4 UUID, with or without randomUUID", () => {
  const pattern = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
  assert.match(boards.newBlockId(), pattern);
  const fallback = { getRandomValues: (bytes) => bytes.fill(255) };
  assert.match(boards.newBlockId(fallback), pattern);
});

test("newBlockId is stable across a failed-save retry", () => {
  const form = { dataset: {} };
  let made = 0;
  const cryptoRef = { randomUUID: () => `id-${++made}` };

  const first = boards.blockIdFor(form, cryptoRef);
  const retry = boards.blockIdFor(form, cryptoRef);

  assert.equal(first, "id-1");
  assert.equal(retry, first);
  assert.equal(made, 1);
});

test("a failed-save retry resends the same completion time", () => {
  const form = { dataset: {} };
  const first = boards.completedAtForForm(form, "2027-01-07", new Date(2027, 0, 7, 21, 30, 0));
  const retry = boards.completedAtForForm(form, "2027-01-07", new Date(2027, 0, 7, 21, 30, 5));
  const otherDay = boards.completedAtForForm(form, "2027-01-06", new Date(2027, 0, 7, 21, 30, 9));

  assert.equal(retry, first);
  assert.equal(otherDay, new Date(2027, 0, 6, 12, 0, 0).toISOString());
});

test("completedAtFor keeps today's time and logs earlier days at local noon", () => {
  const now = new Date(2027, 0, 7, 21, 30, 0);
  assert.equal(boards.completedAtFor("2027-01-07", now), now.toISOString());
  assert.equal(boards.completedAtFor("", now), now.toISOString());
  assert.equal(boards.completedAtFor("2027-01-05", now), new Date(2027, 0, 5, 12, 0, 0).toISOString());
});

test("errorText reads FastAPI details", () => {
  assert.equal(boards.errorText({ detail: "Busy" }, "x"), "Busy");
  assert.equal(boards.errorText({ detail: [{ msg: "Value error, correct cannot be more than attempted" }] }, "x"), "correct cannot be more than attempted");
  assert.equal(boards.errorText(null, "fallback"), "fallback");
});

test("checklist keys are per day", () => {
  assert.equal(boards.checklistKey("2027-01-07"), "study-hub:l1-checklist:2027-01-07");
});

test("navigate reloads when only the hash would change", () => {
  const calls = [];
  const location = {
    href: "http://hub/boards/log?block=a",
    pathname: "/boards/log",
    search: "?block=a",
    hash: "",
    assign: (url) => calls.push(["assign", url]),
    reload: () => calls.push(["reload"]),
  };

  boards.navigate(location, "/boards/log?block=a#review");
  boards.navigate(location, "/boards/log?block=b#review");
  boards.navigate(location);

  assert.deepEqual(calls, [["reload"], ["assign", "http://hub/boards/log?block=b#review"], ["reload"]]);
  assert.equal(location.hash, "#review");
});
