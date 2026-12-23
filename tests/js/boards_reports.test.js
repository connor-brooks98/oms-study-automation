const test = require("node:test");
const assert = require("node:assert/strict");

const reports = require("../../src/oms_hub/web/static/boards_reports.js");

const reply = (body, status = 200) => ({ ok: status < 400, status, json: async () => body });
const page = { cookie: "a=1; study_hub_csrf=tok%3D" };

test("chosenCards counts a card listed twice once, and skips sent cards", () => {
  const boxes = [
    { checked: true, disabled: false, value: "11" },
    { checked: true, disabled: false, value: "11" },
    { checked: true, disabled: true, value: "12" },
    { checked: false, disabled: false, value: "13" },
  ];
  assert.deepEqual(reports.chosenCards(boxes), [11]);
});

test("sendLabel names the number of cards", () => {
  assert.equal(reports.sendLabel(0), "Send to Anki");
  assert.equal(reports.sendLabel(1), "Send 1 card to Anki");
  assert.equal(reports.sendLabel(3), "Send 3 cards to Anki");
});

test("sendCards queues the choice, then sends exactly those queue items", async () => {
  const calls = [];
  const fetchImpl = async (url, options) => {
    calls.push([options.method, url, JSON.parse(options.body), options.headers["X-CSRF-Token"]]);
    return url.endsWith("/queue") ? reply({ item_ids: ["a", "b"] }) : reply({ message: "Done", waiting: 0 });
  };
  const result = await reports.sendCards(page, fetchImpl, "r1", [11, 32]);
  assert.equal(result.message, "Done");
  assert.deepEqual(calls, [
    ["POST", "/api/boards/reports/r1/queue", { card_ids: [11, 32] }, "tok="],
    ["POST", "/api/boards/queue/send", { item_ids: ["a", "b"] }, "tok="],
  ]);
});

test("sendCards sends nothing when every card is already in Anki", async () => {
  let calls = 0;
  const result = await reports.sendCards(page, async () => { calls += 1; return reply({ item_ids: [] }); }, "r1", [11]);
  assert.equal(calls, 1);
  assert.match(result.message, /already in Anki/);
});

test("a refused request keeps the Hub's own explanation", async () => {
  await assert.rejects(
    reports.sendCards(page, async () => reply({ detail: "Reload." }, 409), "r1", [11]), /Reload\./,
  );
});

test("saveDecision sends the verdict, or null to take it back", async () => {
  const calls = [];
  const fetchImpl = async (url, options) => { calls.push([url, JSON.parse(options.body)]); return reply({}); };
  await reports.saveDecision(page, fetchImpl, "m1", "bad");
  await reports.saveDecision(page, fetchImpl, "m1", null);
  assert.deepEqual(calls, [
    ["/api/boards/report-matches/m1/decision", { decision: "bad" }],
    ["/api/boards/report-matches/m1/decision", { decision: null }],
  ]);
});
