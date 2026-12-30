const test = require("node:test");
const assert = require("node:assert/strict");

const math = require("../../src/oms_hub/web/static/grade_math.js");
const { effectText, neededText, readScore, showNeeded, syllabusState, targetsFor } = require("../../src/oms_hub/web/static/grades.js");

let nextId = 1;
const item = (category, points, earned = null, extra = {}) => ({
  id: nextId++, category, name: `${category} ${nextId}`, points, earned, counts: true, date: null, counted_points: null, dropped_right: null, ...extra,
});
const course = (items, rules = {}) => ({
  overall_gate: 70, exam_gate: 70, practical_gate: null, quizzes_dropped: 0, items, ...rules,
});
const close = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-6, `${actual} is not ${expected}`);

test("the grade counts points, and the exam average counts exams only", () => {
  const result = math.current(course([item("exam", 40, 30), item("quiz", 10, 10), item("exam", 60)]));
  close(result.grade, 80);
  close(result.examAverage, 75);
  assert.equal(result.points, 50);
  assert.deepEqual(result.problems, []);
});

test("a class without scores has no grade and no problems", () => {
  const result = math.current(course([item("exam", 40)]));
  assert.equal(result.grade, null);
  assert.equal(result.examAverage, null);
  assert.deepEqual(result.problems, []);
});

test("a passing class grade still reports a failing exam average", () => {
  const result = math.current(course([item("exam", 40, 27), item("quiz", 20, 20)]));
  assert.deepEqual(result.problems, ["Exam average is below 70%"]);
});

test("exactly the passing score passes", () => {
  assert.deepEqual(math.current(course([item("exam", 33, 23.1)])).problems, []);
});

test("the lowest quizzes are dropped, by percent", () => {
  const low = item("quiz", 10, 5);
  const result = math.current(course([item("quiz", 2, 2), low, item("quiz", 4, 3)], { quizzes_dropped: 1 }));
  assert.deepEqual(result.droppedIds, [low.id]);
  close(result.grade, (100 * 5) / 6);
});

test("a pass/fail practical stays out of the grade but has its own minimum", () => {
  const practical = item("practical", 100, 75, { counts: false, name: "Lab Practical 1" });
  const result = math.current(course([item("exam", 40, 36), practical], { practical_gate: 80 }));
  close(result.grade, 90);
  assert.deepEqual(result.problems, ["Lab Practical 1 is below 80%"]);
});

test("what-if scores join the real ones without changing them", () => {
  const second = item("exam", 50);
  const value = course([item("exam", 50, 35), second, item("exam", 50)]);
  close(math.whatIf(value, [{ id: second.id, percent: 90, points: 50 }]).grade, 80);
  assert.equal(second.earned, null);
  close(math.current(value).grade, 70);
});

test("the next exam is the earliest one without a score", () => {
  const later = item("exam", 10, null, { date: "2027-03-01" });
  const sooner = item("exam", 10, null, { date: "2027-02-01" });
  const value = course([item("exam", 10, 9, { date: "2027-01-10" }), later, sooner, item("exam", 10)]);
  assert.equal(math.nextExam(value).id, sooner.id);
});

test("the score needed on the next exam reaches the target right after it", () => {
  const value = course([item("exam", 50, 35), item("exam", 50), item("exam", 100)]);
  close(math.neededOnNextExam(value, 80).score, 90);
  assert.equal(math.neededOnNextExam(value, 90).state, "impossible");
});

test("a target also needs a passing exam average", () => {
  const value = course([item("exam", 50, 30), item("quiz", 100, 100), item("exam", 50)]);
  close(math.neededOnNextExam(value, 70).score, 80);
});

test("the score needed on everything left accounts for quiz drops", () => {
  const value = course([item("exam", 80, 60), item("quiz", 10, 0), item("quiz", 10)], { quizzes_dropped: 1 });
  close(math.neededOnRest(value, 75).score, 75);
  close(math.neededOnRest(course([item("exam", 50, 40), item("exam", 50)]), 85).score, 90);
});

test("needed scores say when they cannot be worked out", () => {
  assert.equal(math.neededOnNextExam(course([item("exam", null)]), 80).state, "points");
  assert.equal(math.neededOnRest(course([item("exam", 10), item("quiz", null)]), 80).state, "points");
  assert.equal(math.neededOnNextExam(course([item("exam", 10, 9)]), 80).state, "none");
  assert.equal(neededText({ state: "score", score: 0 }), "Already there");
});

test("the average class grade leaves out classes without scores", () => {
  const result = math.semester([course([item("exam", 100, 90)]), course([item("exam", 50, 30)]), course([item("exam", 40)])]);
  close(result.average, 75);
  assert.equal(result.graded, 2);
  assert.equal(result.attention, 1);
});

test("scores are read as points or percent", () => {
  assert.equal(readScore("31.5", null), 31.5);
  assert.equal(readScore("90%", 40), 36);
  assert.equal(readScore(" ", 40), null);
  assert.ok(Number.isNaN(readScore("90%", null)));
  assert.ok(Number.isNaN(readScore("-4", 40)));
});

test("needed scores are rounded up", () => {
  assert.equal(showNeeded(81.21), "81.3%");
  assert.equal(showNeeded(90.0000000001), "90%");
  assert.deepEqual(targetsFor(course([])), [70, 80, 90]);
});

const dropped = (earned, right) => item("exam", 40, earned, { counted_points: 38, dropped_right: right });

test("an exam with drops is graded out of the points that still count", () => {
  const result = math.current(course([dropped(30, null)]));
  close(result.grade, (100 * 30) / 38);
  close(result.examAverage, (100 * 30) / 38);
  assert.equal(result.points, 38);
  assert.equal(math.droppedFrom(dropped(30, null)), 2);
});

test("a what-if score uses the calculator's points, not the counted ones", () => {
  const exam = item("exam", 40, null, { counted_points: 38 });
  assert.equal(math.whatIf(course([exam]), [{ id: exam.id, percent: 50, points: 20 }]).points, 20);
});

test("drops hurt when more of the dropped questions were right than the exam as a whole", () => {
  const hurt = math.dropEffect(dropped(30, 2));
  close(hurt.without, 80);
  close(hurt.change, (100 * 30) / 38 - 80);
  assert.equal(effectText(hurt.change), "Hurt by 1.1%");
  assert.equal(effectText(math.dropEffect(dropped(30, 1)).change), "Helped by 1.4%");
  assert.equal(effectText(math.dropEffect(dropped(38, 2)).change), "No real change");
});

test("the drop effect waits for a score, a drop and the exam report", () => {
  assert.equal(math.dropEffect(dropped(30, null)), null);
  assert.equal(math.dropEffect(dropped(null, 1)), null);
  assert.equal(math.dropEffect(item("exam", 40, 30, { counted_points: 40, dropped_right: 0 })), null);
  assert.equal(math.droppedFrom(item("exam", 40, 30)), null);
  assert.equal(math.droppedFrom(item("exam", 40, 30, { counted_points: 42 })), null);
});

test("the drop report covers every class", () => {
  const report = math.dropReport([course([dropped(30, 2), item("exam", 40, 30)]), course([dropped(30, 1), dropped(30, null)])]);
  assert.deepEqual(
    [report.dropped, report.known, report.knownDropped, report.right, report.helped, report.hurt],
    [6, 2, 4, 3, 1, 1],
  );
  close(report.average, ((100 * 30) / 38 - 80 + (100 * 30) / 38 - 77.5) / 2);
});

test("a syllabus waits for a day, then asks to be uploaded again", () => {
  const uploaded = Date.parse("2027-01-04T12:00:00+00:00");
  const syllabus = { uploaded_at: "2027-01-04T12:00:00+00:00", read_at: null };
  assert.equal(syllabusState(null), "none");
  assert.equal(syllabusState(syllabus, uploaded + 3600e3), "waiting");
  assert.equal(syllabusState(syllabus, uploaded + 25 * 3600e3), "stuck");
  assert.equal(syllabusState({ ...syllabus, read_at: syllabus.uploaded_at }, uploaded + 25 * 3600e3), "read");
});
