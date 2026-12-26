/* Grade arithmetic for the Grades pages. Percentages are 0 to 100. */
((root, factory) => {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.GradeMath = api;
})(globalThis, () => {
  "use strict";

  const EPSILON = 1e-9;
  const sum = (items, key) => items.reduce((total, item) => total + item[key], 0);
  const percent = (items) => {
    const points = sum(items, "points");
    return points ? (100 * sum(items, "earned")) / points : null;
  };
  const scoreOf = (item) => (100 * item.earned) / item.points;
  const below = (value, gate) => value !== null && gate !== null && value < gate - EPSILON;
  const isGraded = (item) => item.earned !== null;

  /* The class with exactly these scored items. The lowest quizzes are dropped as soon as they
     are scored, like the owner's fall spreadsheet. */
  const tally = (course, scored) => {
    const quizzes = scored.filter((item) => item.category === "quiz" && item.counts);
    const dropped = quizzes
      .sort((a, b) => scoreOf(a) - scoreOf(b))
      .slice(0, course.quizzes_dropped);
    const counted = scored.filter((item) => item.counts && !dropped.includes(item));
    const exams = scored.filter((item) => item.category === "exam");
    const grade = percent(counted);
    const examAverage = percent(exams);
    const problems = [];
    if (below(examAverage, course.exam_gate)) problems.push(`Exam average is below ${course.exam_gate}%`);
    if (below(grade, course.overall_gate)) problems.push(`Class grade is below ${course.overall_gate}%`);
    for (const item of scored) {
      if (item.category === "practical" && below(scoreOf(item), course.practical_gate)) {
        problems.push(`${item.name} is below ${course.practical_gate}%`);
      }
    }
    return {
      grade,
      examAverage,
      earned: sum(counted, "earned"),
      points: sum(counted, "points"),
      droppedIds: dropped.map((item) => item.id),
      problems,
    };
  };

  const current = (course) => tally(course, course.items.filter(isGraded));

  /* Adds imagined scores ([{id, percent, points}]) to the real ones. */
  const whatIf = (course, guesses) => {
    const byId = new Map(guesses.map((guess) => [guess.id, guess]));
    const scored = course.items.flatMap((item) => {
      if (isGraded(item)) return [item];
      const guess = byId.get(item.id);
      return guess ? [{ ...item, points: guess.points, earned: (guess.points * guess.percent) / 100 }] : [];
    });
    return tally(course, scored);
  };

  const pending = (course) => course.items.filter((item) => !isGraded(item));

  const nextExam = (course) => {
    const exams = pending(course).filter((item) => item.category === "exam");
    return exams.sort((a, b) => (a.date || "9999").localeCompare(b.date || "9999") || a.id - b.id)[0] || null;
  };

  /* Lowest score from 0 to 100 that passes the test, or null if 100 does not. */
  const lowestScore = (passes) => {
    if (passes(0)) return 0;
    if (!passes(100)) return null;
    let low = 0;
    let high = 100;
    for (let step = 0; step < 50; step += 1) {
      const middle = (low + high) / 2;
      if (passes(middle)) high = middle;
      else low = middle;
    }
    return high;
  };

  /* A target is met when the class grade reaches it and the exam average still passes. */
  const meets = (course, result, target) =>
    !below(result.grade, target) && !below(result.examAverage, course.exam_gate);

  /* Score needed on the next exam for the class to stand at the target right after it. */
  const neededOnNextExam = (course, target) => {
    const exam = nextExam(course);
    if (!exam) return { state: "none" };
    if (!exam.points) return { state: "points", exam };
    const score = lowestScore((value) =>
      meets(course, whatIf(course, [{ id: exam.id, percent: value, points: exam.points }]), target));
    return score === null ? { state: "impossible", exam } : { state: "score", exam, score };
  };

  /* The same score on everything left, for the class to finish at the target. */
  const neededOnRest = (course, target) => {
    const left = pending(course).filter((item) => item.counts);
    if (!left.length) return { state: "none" };
    if (left.some((item) => !item.points)) return { state: "points" };
    const score = lowestScore((value) =>
      meets(course, whatIf(course, left.map((item) => ({ id: item.id, percent: value, points: item.points }))), target));
    return score === null ? { state: "impossible" } : { state: "score", score };
  };

  /* All classes together, by points, and the plain average of the class grades. */
  const semester = (courses) => {
    const results = courses.map(current).filter((result) => result.grade !== null);
    return {
      graded: results.length,
      grade: percent(results),
      average: results.length ? sum(results, "grade") / results.length : null,
      attention: courses.filter((course) => current(course).problems.length).length,
    };
  };

  return { current, neededOnNextExam, neededOnRest, nextExam, pending, scoreOf, semester, whatIf };
});
