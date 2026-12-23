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

// A stand-in for the assessment <form>: named fields plus the rating selects.
const fakeAssessmentForm = (fields, ratings = []) => ({
  querySelector: (selector) => {
    const name = /\[name='([^']+)'\]/.exec(selector)?.[1];
    return name && name in fields ? fields[name] : null;
  },
  querySelectorAll: (selector) => (selector.includes("data-l1-rating") ? ratings : []),
});
const rating = (key, value) => ({ dataset: { l1Rating: key }, value });

test("assessmentPayload builds the breakdown from the rating selects", () => {
  const form = fakeAssessmentForm(
    {
      name: { value: "  Baseline COMSAE " },
      exam_type: { value: "comsae" },
      exam_date: { value: "2027-04-26" },
      score_value: { value: "432" },
      score_unit: { value: "comsae_3digit" },
      target_threshold: { value: "400" },
      notes: { value: "" },
      clearance_status: { value: "not_applicable" },
      confirm_school_authorization: { checked: true },
    },
    [rating("dim1:opp_omt", "low"), rating("dim1:patient_care", ""), rating("dim2:msk", "high")],
  );

  assert.deepEqual(boards.assessmentPayload(form), {
    name: "Baseline COMSAE",
    exam_type: "comsae",
    exam_date: "2027-04-26",
    score_value: 432,
    score_unit: "comsae_3digit",
    target_threshold: 400,
    notes: null,
    clearance_status: "not_applicable",
    breakdown: { dim1: { opp_omt: "low" }, dim2: { msk: "high" } },
  });
});

test("assessmentPayload confirms school authorization only when ticked and cleared", () => {
  const fields = (status, ticked) => ({
    name: { value: "Benchmark COMSAE #1" },
    exam_type: { value: "comsae" },
    exam_date: { value: "2027-05-24" },
    score_value: { value: "" },
    score_unit: { value: "comsae_3digit" },
    target_threshold: { value: "450" },
    notes: { value: "Dean signed off" },
    clearance_status: { value: status },
    confirm_school_authorization: { checked: ticked },
  });

  const cleared = boards.assessmentPayload(fakeAssessmentForm(fields("cleared", true)));
  assert.equal(cleared.confirm_school_authorization, true);
  assert.equal(cleared.score_value, null);
  assert.equal(cleared.breakdown, null);
  assert.equal(cleared.notes, "Dean signed off");

  const unticked = boards.assessmentPayload(fakeAssessmentForm(fields("cleared", false)));
  assert.equal("confirm_school_authorization" in unticked, false);
  const pending = boards.assessmentPayload(fakeAssessmentForm(fields("pending", true)));
  assert.equal("confirm_school_authorization" in pending, false);
});

test("missedBlueprint sends null for Auto so the override is cleared", () => {
  const form = fakeAssessmentForm({ dim1_competency: { value: "" }, dim2_presentation: { value: "msk" } });
  assert.deepEqual(boards.missedBlueprint(form), { dim1_competency: null, dim2_presentation: "msk" });
  assert.deepEqual(boards.missedBlueprint(fakeAssessmentForm({})), {});
});

test("unitForType picks the score unit for an assessment type", () => {
  assert.equal(boards.unitForType("truelearn_midterm"), "percent");
  assert.equal(boards.unitForType("uworld_sa"), "percent");
  assert.equal(boards.unitForType("comsae"), "comsae_3digit");
  assert.equal(boards.unitForType("other"), null);
  assert.equal(boards.unitForType(""), null);
});

test("pacingPayload leaves out empty fields and sends numbers", () => {
  const form = fakeAssessmentForm({
    target_exam_date: { value: "" },
    dedicated_q_target: { value: "1600" },
    review_min_per_q: { value: "2.5" },
  });
  assert.deepEqual(boards.pacingPayload(form), { dedicated_q_target: 1600, review_min_per_q: 2.5 });

  const dated = fakeAssessmentForm({
    target_exam_date: { value: "2027-06-18" },
    dedicated_q_target: { value: " " },
    review_min_per_q: { value: "" },
  });
  assert.deepEqual(boards.pacingPayload(dated), { target_exam_date: "2027-06-18" });
});

test("overridePayload sends the four typed fields", () => {
  const form = (checked) => fakeAssessmentForm({
    capacity_flag: { value: "light" },
    available_minutes: { value: "240" },
    planned_questions: { value: "80" },
    is_stamina_day: { checked },
  });
  assert.deepEqual(boards.overridePayload(form(true)), {
    capacity_flag: "light", available_minutes: 240, planned_questions: 80, is_stamina_day: true,
  });
  assert.equal(boards.overridePayload(form(false)).is_stamina_day, false);
});

test("failureText keeps the Hub's answer and explains a network failure", () => {
  const answered = Object.assign(new Error("Only calendar events can be kept or dismissed."), { status: 422 });
  assert.equal(boards.failureText(answered, "Not saved"), "Only calendar events can be kept or dismissed.");
  assert.equal(
    boards.failureText(new TypeError("Failed to fetch"), "Not saved"),
    "Not saved: the Hub could not be reached. Try again.",
  );
  assert.equal(
    boards.failureText(new TypeError("Failed to fetch"), "Not removed"),
    "Not removed: the Hub could not be reached. Try again.",
  );
});

test("targetDateChanged compares the date field with the value the page loaded", () => {
  assert.equal(boards.targetDateChanged({ value: "2027-06-05", defaultValue: "2027-06-05" }), false);
  assert.equal(boards.targetDateChanged({ value: "2027-06-18", defaultValue: "2027-06-05" }), true);
  assert.equal(boards.targetDateChanged(null), false);
});

test("bookedDatePayload sends null for an empty date so a cancelled booking clears", () => {
  assert.deepEqual(boards.bookedDatePayload("2027-06-10"), { booked_exam_date: "2027-06-10" });
  assert.deepEqual(boards.bookedDatePayload(""), { booked_exam_date: null });
  assert.deepEqual(boards.bookedDatePayload("  "), { booked_exam_date: null });
});

// AnkiConnect double: answers by action, records every request.
const fakeAnki = (answers) => {
  const calls = [];
  const fetchImpl = async (url, options) => {
    const { action, params } = JSON.parse(options.body);
    calls.push({ url, action, params, options });
    const answer = typeof answers[action] === "function" ? answers[action](params) : answers[action];
    return { json: async () => (answer?.error ? { result: null, error: answer.error } : { result: answer, error: null }) };
  };
  return { calls, fetchImpl };
};
const granted = { permission: "granted", requireApikey: false, version: 6 };

test("sendToAnki opens the suspended cards in this computer's Anki and changes nothing", async () => {
  const anki = fakeAnki({ requestPermission: granted, guiBrowse: [1, 2] });

  const message = await boards.sendToAnki(anki.fetchImpl, ["11", "22", "11"]);

  assert.match(message, /^2 suspended cards open in Anki/);
  assert.deepEqual(anki.calls.map((call) => call.action), ["requestPermission", "guiBrowse"]);
  assert.equal(anki.calls[1].params.query, "nid:11,22 is:suspended");
  assert.equal(anki.calls[1].url, "http://127.0.0.1:8765");
  assert.equal(anki.calls[1].options.targetAddressSpace, "loopback");
  assert.equal(anki.calls[1].options.headers, undefined);
});

test("sendToAnki shows the cards when none is suspended", async () => {
  const anki = fakeAnki({ requestPermission: granted, guiBrowse: ({ query }) => (query.includes("is:suspended") ? [] : [1]) });

  assert.match(await boards.sendToAnki(anki.fetchImpl, ["11"]), /already active/);
  assert.equal(anki.calls.at(-1).params.query, "nid:11");
});

test("sendToAnki explains each way it can fail", async () => {
  const fails = (answers, pattern) => assert.rejects(boards.sendToAnki(fakeAnki(answers).fetchImpl, ["11"]), pattern);
  await assert.rejects(boards.sendToAnki(async () => { throw new TypeError("Failed to fetch"); }, ["11"]), /Open Anki/);
  await fails({ requestPermission: { permission: "denied" } }, /not given permission/);
  await fails({ requestPermission: { ...granted, requireApikey: true } }, /API key/);
  await fails({ requestPermission: granted, guiBrowse: { error: "collection is not available" } }, /collection is not available/);
  await fails({ requestPermission: granted, guiBrowse: [] }, /Sync Anki/);
});
