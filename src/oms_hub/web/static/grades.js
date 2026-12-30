/* Grades pages: /grades lists the classes, /grades/<class> holds its scores and calculator. */
((root) => {
  "use strict";

  const math = root.GradeMath || (typeof require === "function" ? require("./grade_math.js") : null);
  const CATEGORIES = { exam: "Exams", practical: "Practicals and pass/fail", quiz: "Quizzes", other: "Other work" };
  const TARGET_KEY = "study_hub_grade_target";

  const showPercent = (value) => (value === null ? "—" : `${value.toFixed(1)}%`);
  /* Rounded up, so that the score shown is always enough. */
  const showNeeded = (value) => `${(Math.ceil(value * 10 - 1e-6) / 10).toFixed(1).replace(/\.0$/, "")}%`;
  const showPoints = (value) => String(Math.round(value * 100) / 100);
  const showDate = (value) => {
    const date = new Date(`${value}T12:00:00`);
    return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  };

  /* "31", or "93%" when the points are known. Empty means no score; NaN means not a number. */
  const readScore = (text, points) => {
    const value = String(text).trim();
    if (!value) return null;
    const match = /^(\d+(?:\.\d*)?|\.\d+)\s*(%?)$/.exec(value);
    if (!match || (match[2] && !points)) return NaN;
    return match[2] ? Math.round(Number(match[1]) * points * 100) / 10000 : Number(match[1]);
  };

  const neededText = (needed) => ({
    none: "Nothing left",
    points: "Add its points",
    impossible: "Not possible",
    score: needed.score === 0 ? "Already there" : needed.score === undefined ? "" : showNeeded(needed.score),
  })[needed.state];

  /* A change in percentage points, in words. */
  const effectText = (change) => {
    const size = Math.abs(change).toFixed(1);
    if (size === "0.0") return "No real change";
    return `${change > 0 ? "Helped" : "Hurt"} by ${size}%`;
  };
  const effectTag = (change) => (Math.abs(change).toFixed(1) === "0.0" ? "status-tag" : `status-tag ${change > 0 ? "converted" : "attention"}`);

  const targetsFor = (course) => [...new Set([course.overall_gate || 70, 80, 90])].sort((a, b) => a - b);

  const DAY = 24 * 60 * 60 * 1000;
  /* "none", "waiting", "stuck" (School Scout stops trying after a day) or "read". */
  const syllabusState = (syllabus, now = Date.now()) => {
    if (!syllabus) return "none";
    if (syllabus.read_at) return "read";
    return now - Date.parse(syllabus.uploaded_at) < DAY ? "waiting" : "stuck";
  };

  const initialize = (documentRef, fetchImpl) => {
    const page = documentRef.querySelector("[data-grades-page]");
    if (!page) return null;
    const courseId = Number(page.dataset.courseId) || null;
    const toast = (message, tone = "error") => root.StudyHubShell?.showToast?.(documentRef, message, tone, root);

    const h = (tag, attributes = {}, ...children) => {
      const element = documentRef.createElement(tag);
      for (const [name, value] of Object.entries(attributes)) {
        if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
        else if (value === true) element.setAttribute(name, "");
        else if (value !== false && value !== null && value !== undefined) element.setAttribute(name, value);
      }
      element.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
      return element;
    };

    const csrfToken = () => {
      const cookie = documentRef.cookie.split("; ").find((value) => value.startsWith("study_hub_csrf="));
      return cookie ? decodeURIComponent(cookie.slice("study_hub_csrf=".length)) : "";
    };

    const api = async (method, path, body) => {
      const isFile = body instanceof root.FormData;
      const response = await fetchImpl(`/api/grades${path}`, {
        method,
        cache: "no-store",
        headers: { ...(isFile ? {} : { "Content-Type": "application/json" }), "X-CSRF-Token": csrfToken() },
        body: body === undefined || isFile ? body : JSON.stringify(body),
      });
      if (response.status === 204) return null;
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(typeof payload.detail === "string" ? payload.detail : "That could not be saved. Check the numbers and try again.");
      }
      return payload;
    };

    /* Runs a change and reports a failure; answers whether it worked. */
    const attempt = async (work) => {
      try {
        await work();
        return true;
      } catch (error) {
        toast(error.message || "Study Hub could not be reached.");
        return false;
      }
    };

    const metric = (label, value, note) => h("div", { class: "metric" }, h("span", {}, label), h("strong", {}, value), h("span", {}, note));

    const statusTags = (course) => {
      const result = math.current(course);
      if (result.problems.length) {
        return result.problems.map((problem) => h("span", { class: "status-tag attention" }, problem));
      }
      const anyScore = course.items.some((item) => item.earned !== null);
      return [h("span", { class: anyScore ? "status-tag converted" : "status-tag" }, anyScore ? "On track" : "No scores yet")];
    };

    /* Whether dropped questions help or hurt, exam by exam. */
    const renderDrops = (drops) => h("section", { class: "card-white" },
      h("h2", { class: "card-title" }, "Do dropped questions hurt you?"),
      h("p", { class: "sub grades-verdict" }, drops.known
        ? `Drops helped on ${drops.helped} and hurt on ${drops.hurt} of ${drops.known} ${drops.known === 1 ? "exam" : "exams"}. On average they ${drops.average < 0 ? "cost" : "gave"} you ${Math.abs(drops.average).toFixed(1)}% per exam.`
        : "Enter how many of the dropped questions you had right, from your exam reports, to see."),
      h("table", { class: "grades-table grades-overview" },
        h("thead", {}, h("tr", {}, ["Exam", "Dropped", "You had right", "Your score", "Without drops", "Effect"].map((label) => h("th", { scope: "col" }, label)))),
        h("tbody", {}, drops.exams.map(({ course, item, dropped, effect }) => h("tr", {},
          h("th", { scope: "row" }, h("a", { href: `/grades/${course.slug}` }, `${course.name} · ${item.name}`)),
          h("td", { "data-label": "Dropped" }, showPoints(dropped)),
          h("td", { "data-label": "You had right" }, item.dropped_right === null ? "Not entered" : showPoints(item.dropped_right)),
          h("td", { "data-label": "Your score" }, item.earned === null ? "—" : showPercent(math.scoreOf(item))),
          h("td", { "data-label": "Without drops" }, effect ? showPercent(effect.without) : "—"),
          h("td", { "data-label": "Effect" }, effect ? h("span", { class: effectTag(effect.change) }, effectText(effect.change)) : "—"))))),
      h("p", { class: "hint" }, "“Without drops” puts the dropped questions back and gives you credit for the ones you had right."));

    /* ---- /grades ---- */
    const renderOverview = (data) => {
      const { courses, new_subjects: newSubjects } = data;
      const total = math.semester(courses);
      const drops = math.dropReport(courses);
      let target = 80;
      try { target = Number(root.localStorage.getItem(TARGET_KEY)) || 80; } catch (_) { /* Storage is optional. */ }

      const addFromTracker = newSubjects.length ? h("section", { class: "card-white grades-setup" },
        h("div", {},
          h("h2", { class: "card-title" }, courses.length ? "More classes in your tracker" : "Set up your classes"),
          h("p", { class: "sub" }, `Your exam tracker has ${newSubjects.join(", ")}. This adds each one with its exams. You then fill in the points from the syllabus.`)),
        h("button", { class: "sh-btn sh-btn--primary", type: "button", onclick: (event) => {
          event.currentTarget.disabled = true;
          attempt(async () => renderOverview(await api("POST", "/tracker-courses"))).then((ok) => { if (!ok) event.target.disabled = false; });
        } }, newSubjects.length === 1 ? "Add this class" : `Add these ${newSubjects.length} classes`)) : null;

      const nameInput = h("input", { class: "sh-input", id: "grades-new-class", maxlength: "100", required: true, placeholder: "Class name" });
      const addByHand = h("form", { class: "grades-add-class", onsubmit: (event) => {
        event.preventDefault();
        attempt(async () => {
          const course = await api("POST", "/courses", { name: nameInput.value });
          root.location.assign(`/grades/${course.slug}`);
        });
      } }, h("label", { class: "sr-only", for: "grades-new-class" }, "Class name"), nameInput, h("button", { class: "sh-btn sh-btn--secondary", type: "submit" }, "Add a class"));

      const body = h("tbody");
      const fill = () => body.replaceChildren(...courses.map((course) => {
        const result = math.current(course);
        const exam = math.nextExam(course);
        return h("tr", {},
          h("th", { scope: "row" }, h("a", { href: `/grades/${course.slug}` }, course.name)),
          h("td", { "data-label": "Class grade", class: "grades-big" }, showPercent(result.grade)),
          h("td", { "data-label": "Exam average" }, showPercent(result.examAverage)),
          h("td", { "data-label": "Next exam" }, exam ? `${exam.name}${exam.date ? ` · ${showDate(exam.date)}` : ""}` : "None left"),
          h("td", { "data-label": "Needed on it" }, exam ? neededText(math.neededOnNextExam(course, target)) : "—"),
          h("td", { "data-label": "Status" }, h("div", { class: "grades-tags" }, statusTags(course))));
      }));
      const select = h("select", { class: "sh-select", id: "grades-target", onchange: (event) => {
        target = Number(event.target.value);
        try { root.localStorage.setItem(TARGET_KEY, String(target)); } catch (_) { /* Storage is optional. */ }
        fill();
      } }, [70, 75, 80, 85, 90, 95].map((value) => h("option", { value, selected: value === target }, `${value}%`)));
      fill();

      page.replaceChildren(...[
        courses.length ? h("div", { class: "mini-stats" },
          metric("Average class grade", showPercent(total.average), `${total.graded} of ${courses.length} classes have scores`),
          metric("Below a requirement", String(total.attention), total.attention === 1 ? "class" : "classes"),
          metric("Points dropped from exams", showPoints(drops.dropped), drops.known ? `You had ${showPoints(drops.right)} of ${showPoints(drops.knownDropped)} right` : "Add your exam reports to compare")) : null,
        addFromTracker,
        courses.length ? h("section", { class: "card-white" },
          h("div", { class: "card-header" },
            h("h2", { class: "card-title" }, "Your classes"),
            h("label", { class: "grades-target", for: "grades-target" }, "Show what I need for", select)),
          h("table", { class: "grades-table grades-overview" },
            h("thead", {}, h("tr", {}, ["Class", "Class grade", "Exam average", "Next exam", "Needed on it", "Status"].map((label) => h("th", { scope: "col" }, label)))),
            body),
          h("p", { class: "hint" }, "“Needed on it” is the score that puts the class at your target right after that exam, with a passing exam average.")) : null,
        drops.exams.length ? renderDrops(drops) : null,
        h("section", { class: "card-white" }, h("h2", { class: "card-title" }, courses.length ? "Add another class" : "Or add a class by name"), addByHand),
      ].filter(Boolean));
    };

    /* ---- /grades/<class> ---- */
    /* Set while a syllabus waits: shows what School Scout filled in when the owner comes back. */
    let refresh = null;
    documentRef.addEventListener("visibilitychange", () => { if (!documentRef.hidden) refresh?.(); });

    const renderCourse = (initial) => {
      let course = initial;
      /* The calculator's entries, by item ID ("quizzes" for all quizzes left). Never saved. */
      const guesses = new Map();
      const first = math.nextExam(course);
      if (first) guesses.set(String(first.id), { percent: "80" });

      const stats = h("div", { class: "mini-stats grades-stats" });
      const status = h("div", { class: "grades-tags", "aria-live": "polite" });
      const table = h("div");
      const needs = h("section", { class: "card-white" });
      const calculator = h("section", { class: "card-ai grades-calculator", "aria-labelledby": "what-if-heading" });
      const rowUpdates = [];

      const apply = (next) => {
        course = next;
        renderSummary();
        renderCalculator();
        for (const update of rowUpdates) update();
      };
      const save = async (item, changes) => attempt(async () => apply(await api("PATCH", `/items/${item.id}`, changes)));
      const live = (id) => course.items.find((item) => item.id === id);

      const renderSummary = () => {
        const result = math.current(course);
        const left = math.pending(course).filter((item) => item.counts);
        const unknown = left.filter((item) => !math.worth(item)).length;
        stats.replaceChildren(
          metric("Class grade", showPercent(result.grade), `${showPoints(result.earned)} of ${showPoints(result.points)} points`),
          metric("Exam average", showPercent(result.examAverage), course.exam_gate ? `${course.exam_gate}% needed to pass` : "No exam rule"),
          metric("Still to come", String(left.length), unknown ? `${unknown} without points yet` : `${showPoints(left.reduce((total, item) => total + math.worth(item), 0))} points`));
        status.replaceChildren(...statusTags(course));

        const exam = math.nextExam(course);
        needs.replaceChildren(
          h("h2", { class: "card-title" }, "What you need"),
          h("table", { class: "grades-table grades-needs" },
            h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Target"), h("th", { scope: "col" }, exam ? `On ${exam.name}` : "Next exam"), h("th", { scope: "col" }, "On everything left"))),
            h("tbody", {}, targetsFor(course).map((target) => h("tr", {},
              h("th", { scope: "row" }, target === course.overall_gate ? `${target}% (pass)` : `${target}%`),
              h("td", {}, neededText(math.neededOnNextExam(course, target))),
              h("td", {}, math.neededOnRest(course, target).state === "points" ? "Add all points" : neededText(math.neededOnRest(course, target))))))),
          h("p", { class: "hint" }, "The first column puts you at the target right after that exam. The second is the average that finishes the class there. Both keep your exam average passing."));
      };

      const guessRows = () => {
        const left = math.pending(course);
        const quizzes = left.filter((item) => item.category === "quiz");
        const grouped = quizzes.length > 1;
        const rows = left.filter((item) => !(grouped && item.category === "quiz"))
          .map((item) => ({ key: String(item.id), label: item.name, items: [item] }));
        if (grouped) rows.push({ key: "quizzes", label: `${quizzes.length} quizzes left`, items: quizzes });
        return rows;
      };

      const renderCalculator = () => {
        const focused = documentRef.activeElement?.dataset?.guess;
        const rows = guessRows();
        const result = h("div", { class: "grades-result", "aria-live": "polite" });
        const recalculate = () => {
          const list = rows.flatMap((row) => {
            const guess = guesses.get(row.key) || {};
            const score = readScore(String(guess.percent ?? "").replace("%", ""));
            if (score === null || Number.isNaN(score)) return [];
            return row.items.flatMap((item) => {
              const points = row.items.length === 1 && guess.points !== undefined ? Number(guess.points) : math.worth(item);
              return points > 0 ? [{ id: item.id, percent: score, points }] : [];
            });
          });
          const now = math.current(course);
          const then = math.whatIf(course, list);
          const change = now.grade !== null && then.grade !== null ? then.grade - now.grade : null;
          result.replaceChildren(
            h("div", {}, h("span", {}, "Class grade would be"), h("strong", {}, showPercent(then.grade)),
              h("span", {}, change === null ? "" : `${change < 0 ? "−" : "+"}${Math.abs(change).toFixed(1)} from now`)),
            h("div", {}, h("span", {}, "Exam average would be"), h("strong", {}, showPercent(then.examAverage)),
              h("span", {}, then.problems.length ? then.problems.join(". ") : then.grade === null ? "Enter a score above" : "Meets every requirement")));
          result.classList.toggle("is-below", then.problems.length > 0);
        };
        const input = (row, field, value, label) => h("input", {
          class: "sh-input", inputmode: "decimal", value, "aria-label": `${label} for ${row.label}`, "data-guess": `${row.key}:${field}`, autocomplete: "off",
          oninput: (event) => {
            guesses.set(row.key, { ...guesses.get(row.key), [field]: event.target.value });
            recalculate();
          },
        });
        const fillAll = h("input", { class: "sh-input", inputmode: "decimal", value: "80", "aria-label": "Score for everything left, in percent", "data-guess": "all" });
        calculator.replaceChildren(
          h("h2", { class: "card-title", id: "what-if-heading" }, "What-if calculator"),
          h("p", { class: "sub" }, rows.length ? "Try scores for work you haven’t had yet. Leave one blank to skip it. Nothing here is saved." : "Everything has a score, so there is nothing left to try."),
          ...(rows.length ? [
            h("div", { class: "grades-guess-head", "aria-hidden": "true" }, h("span", {}, "Assignment"), h("span", {}, "Points"), h("span", {}, "Score %")),
            h("div", { class: "grades-guesses" }, rows.map((row) => {
              const guess = guesses.get(row.key) || {};
              const points = row.items.length === 1
                ? input(row, "points", guess.points ?? (math.worth(row.items[0]) === null ? "" : showPoints(math.worth(row.items[0]))), "Points")
                : h("span", { class: "sub" }, showPoints(row.items.reduce((total, item) => total + (math.worth(item) || 0), 0)));
              return h("div", { class: "grades-guess" }, h("span", {}, row.label), points, input(row, "percent", guess.percent ?? "", "Score percent"));
            })),
            h("div", { class: "action-row" },
              h("button", { class: "sh-btn sh-btn--secondary", type: "button", onclick: () => {
                for (const row of guessRows()) guesses.set(row.key, { ...guesses.get(row.key), percent: fillAll.value });
                renderCalculator();
              } }, "Set all to"), fillAll, h("span", { class: "sub" }, "%"),
              h("button", { class: "sh-btn sh-btn--secondary", type: "button", onclick: () => { guesses.clear(); renderCalculator(); } }, "Clear")),
            result] : []));
        if (rows.length) recalculate();
        if (focused) [...calculator.querySelectorAll("[data-guess]")].find((element) => element.dataset.guess === focused)?.focus();
      };

      const renderRow = (item) => {
        const earned = h("input", { class: "sh-input", inputmode: "decimal", autocomplete: "off", "aria-label": `Points earned on ${item.name}`, placeholder: "—" });
        const points = h("input", { class: "sh-input", inputmode: "decimal", autocomplete: "off", "aria-label": `Points possible on ${item.name}`, placeholder: "Points" });
        const name = h("input", { class: "sh-input grades-name", maxlength: "100", "aria-label": `Name of ${item.name}` });
        const score = h("span", { class: "grades-score" });
        const note = h("span", { class: "sub" });
        const isExam = item.category === "exam";
        const row = h("div", { class: isExam ? "grades-item grades-exam" : "grades-item" });
        const box = (label) => h("input", { class: "sh-input", inputmode: "decimal", autocomplete: "off", placeholder: "—", "aria-label": `${label} on ${item.name}` });
        const dropped = box("Points dropped");
        const counted = box("Points counted after drops");
        const droppedRight = box("Dropped points you had right");
        const effectNote = h("p", { class: "grades-effect", "aria-live": "polite" });
        /* Keeps what is being typed when another box's save comes back. */
        const show = (input, value) => {
          if (documentRef.activeElement === input && input.value !== input.dataset.shown) return;
          input.value = value;
          input.dataset.shown = value;
        };
        for (const input of [earned, points, name, dropped, counted, droppedRight]) {
          input.addEventListener("change", () => { input.dataset.shown = input.value; });
        }
        const update = () => {
          const fresh = live(item.id);
          if (!fresh) return;
          show(earned, fresh.earned === null ? "" : showPoints(fresh.earned));
          show(points, fresh.points === null ? "" : showPoints(fresh.points));
          show(name, fresh.name);
          const isDropped = math.current(course).droppedIds.includes(item.id);
          if (isExam) {
            const out = math.droppedFrom(fresh);
            const effect = math.dropEffect(fresh);
            show(dropped, out === null ? "" : showPoints(out));
            show(counted, fresh.counted_points === null ? "" : showPoints(fresh.counted_points));
            show(droppedRight, fresh.dropped_right === null ? "" : showPoints(fresh.dropped_right));
            effectNote.replaceChildren(...(effect ? [
              h("span", { class: effectTag(effect.change) }, effectText(effect.change)),
              h("span", { class: "sub" }, `${showPercent(effect.graded)} with the drops, ${showPercent(effect.without)} without them`),
            ] : []));
          }
          score.textContent = fresh.earned === null ? "" : showPercent(math.scoreOf(fresh));
          note.textContent = [fresh.date && showDate(fresh.date), isDropped && "Dropped", !fresh.counts && "Not in the class grade"].filter(Boolean).join(" · ");
          row.classList.toggle("is-dropped", isDropped);
        };
        const reset = () => { documentRef.activeElement?.blur?.(); update(); };
        earned.addEventListener("change", async () => {
          const fresh = live(item.id);
          const worth = math.worth(fresh);
          const value = readScore(earned.value, worth);
          if (Number.isNaN(value)) {
            toast(worth ? "Enter points like 31, or a percent like 93%." : "Enter points like 31. A percent needs the points first.");
            return reset();
          }
          if (value !== null && !worth) {
            toast("Enter how many points it is worth first.");
            return reset();
          }
          if (value !== null && value > worth) toast(`That is more than the ${showPoints(worth)} points it is worth. Saved as extra credit.`, "warning");
          if (!(await save(item, { earned: value }))) update();
        });
        points.addEventListener("change", async () => {
          const value = readScore(points.value);
          if (Number.isNaN(value) || value === 0) {
            toast("Enter the points as a number above 0.");
            return reset();
          }
          if (!(await save(item, { points: value }))) update();
        });
        /* Reads a box as points, and saves the change that goes with them. */
        const saveBox = (input, changesFor) => input.addEventListener("change", async () => {
          const value = readScore(input.value);
          if (Number.isNaN(value)) {
            toast("Enter the points as a number.");
            return reset();
          }
          const changes = changesFor(value, live(item.id));
          if (typeof changes === "string") {
            toast(changes);
            return reset();
          }
          if (!(await save(item, changes))) reset();
        });
        saveBox(counted, (value) => (value === 0 ? "Enter the points as a number above 0." : { counted_points: value }));
        saveBox(droppedRight, (value) => ({ dropped_right: value }));
        saveBox(dropped, (value, fresh) => {
          if (value === null) return { counted_points: null };
          if (!fresh.points) return "Enter the syllabus points first.";
          if (value >= fresh.points) return `Only ${showPoints(fresh.points)} points are on the syllabus.`;
          return { counted_points: Math.round((fresh.points - value) * 10000) / 10000 };
        });
        name.addEventListener("change", async () => {
          if (!name.value.trim() || !(await save(item, { name: name.value }))) reset();
        });
        const remove = h("button", { class: "icon-btn grades-remove", type: "button", "aria-label": `Delete ${item.name}`, onclick: async () => {
          const fresh = live(item.id);
          if (fresh.earned !== null && !(await confirmDelete(`Delete ${fresh.name} and its score?`))) return;
          attempt(async () => { apply(await api("DELETE", `/items/${item.id}`)); renderTable(); });
        } }, "×");
        const labelled = (label, input) => h("label", {}, h("span", {}, label), input);
        if (isExam) {
          row.append(h("div", { class: "grades-item-name" }, name, note), score, remove,
            h("div", { class: "grades-exam-boxes" },
              labelled("Syllabus points", points), labelled("Dropped", dropped), labelled("Counted", counted),
              labelled("You earned", earned), labelled("Dropped, had right", droppedRight)),
            effectNote);
        } else {
          row.append(h("div", { class: "grades-item-name" }, name, note), earned, h("span", { class: "sub" }, "of"), points, score, remove);
        }
        rowUpdates.push(update);
        update();
        return row;
      };

      const renderTable = () => {
        rowUpdates.length = 0;
        const groups = Object.entries(CATEGORIES).map(([category, label]) => {
          const items = course.items.filter((item) => item.category === category);
          return items.length ? h("section", { class: "grades-group" }, h("h3", { class: "section-label" }, label), items.map(renderRow)) : null;
        }).filter(Boolean);
        table.replaceChildren(...(groups.length ? groups : [h("p", { class: "empty-state" }, "Nothing here yet. Add the exams and quizzes from the syllabus below.")]));
      };

      const confirmDelete = (message) =>
        root.StudyHubShell.confirmAction(documentRef, { title: "Delete", message, confirmLabel: "Delete" }, documentRef.activeElement, root);

      const field = (label, control) => h("label", { class: "field" }, label, control);
      const text = (name, attributes) => h("input", { class: "sh-input", name, autocomplete: "off", ...attributes });
      const number = (form, name) => (form.elements[name].value.trim() === "" ? null : Number(form.elements[name].value));

      const addForm = h("form", { class: "grades-form", onsubmit: (event) => {
        event.preventDefault();
        const form = event.currentTarget;
        attempt(async () => {
          apply(await api("POST", `/courses/${course.id}/items`, {
            category: form.elements.category.value,
            name: form.elements.itemName.value,
            count: Number(form.elements.count.value),
            points: number(form, "points"),
            counts: form.elements.counts.checked,
          }));
          renderTable();
          form.reset();
        });
      } },
        h("div", { class: "grades-fields" },
          field("Type", h("select", { class: "sh-select", name: "category" }, h("option", { value: "exam" }, "Exam"), h("option", { value: "quiz" }, "Quiz"), h("option", { value: "practical" }, "Practical or pass/fail"), h("option", { value: "other" }, "Other"))),
          field("Name", text("itemName", { required: true, maxlength: "90", placeholder: "Lab Quiz" })),
          field("How many", text("count", { type: "number", min: "1", max: "50", value: "1", required: true })),
          field("Points each", text("points", { type: "number", min: "0.01", max: "10000", step: "any", placeholder: "If known" }))),
        h("label", { class: "grades-check" }, h("input", { type: "checkbox", name: "counts", checked: true }), "Counts toward the class grade (turn off for pass/fail)"),
        h("button", { class: "sh-btn sh-btn--secondary", type: "submit" }, "Add"));

      const gate = (name, value) => text(name, { type: "number", min: "1", max: "100", step: "any", value: value ?? "", placeholder: "No rule" });
      const rules = h("details", { class: "card-white grades-rules" },
        h("summary", {}, "Class rules"),
        h("form", { class: "grades-form", onsubmit: (event) => {
          event.preventDefault();
          const form = event.currentTarget;
          attempt(async () => {
            const next = await api("PATCH", `/courses/${course.id}`, {
              name: form.elements.courseName.value,
              overall_gate: number(form, "overall"),
              exam_gate: number(form, "exam"),
              practical_gate: number(form, "practical"),
              quizzes_dropped: number(form, "dropped") || 0,
            });
            if (next.slug !== course.slug) root.location.assign(`/grades/${next.slug}`);
            else { apply(next); toast("Class rules saved.", "success"); }
          });
        } },
          h("div", { class: "grades-fields" },
            field("Class name", text("courseName", { required: true, maxlength: "100", value: course.name })),
            field("Class grade to pass, %", gate("overall", course.overall_gate)),
            field("Exam average to pass, %", gate("exam", course.exam_gate)),
            field("Each practical or pass/fail item, %", gate("practical", course.practical_gate)),
            field("Lowest quizzes dropped", text("dropped", { type: "number", min: "0", max: "50", value: course.quizzes_dropped }))),
          h("div", { class: "action-row" },
            h("button", { class: "sh-btn sh-btn--primary", type: "submit" }, "Save rules"),
            h("button", { class: "sh-btn sh-btn--danger", type: "button", onclick: async () => {
              if (!(await confirmDelete(`Delete ${course.name} and all its scores?`))) return;
              attempt(async () => { await api("DELETE", `/courses/${course.id}`); root.location.assign("/grades"); });
            } }, "Delete class"))));

      const syllabusCard = h("section", { class: "card-white grades-syllabus", "aria-labelledby": "syllabus-heading" });
      const renderSyllabus = () => {
        const { syllabus } = course;
        const state = syllabusState(syllabus);
        const picker = h("input", { type: "file", class: "sr-only", id: "grades-syllabus-file", accept: ".docx,.pdf", tabindex: "-1", "aria-hidden": "true", onchange: async () => {
          const [file] = picker.files;
          if (!file) return;
          const form = new root.FormData();
          form.append("file", file);
          choose.disabled = true;
          choose.textContent = "Uploading…";
          await attempt(async () => { course = await api("POST", `/courses/${course.id}/syllabus`, form); });
          renderSyllabus();
        } });
        const choose = h("button", { class: `sh-btn ${syllabus ? "sh-btn--secondary" : "sh-btn--primary"}`, type: "button", onclick: () => picker.click() }, syllabus ? "Replace" : "Upload syllabus");
        const list = (heading, lines) => (lines.length ? [h("h3", { class: "section-label" }, heading), h("ul", {}, lines.map((line) => h("li", {}, line)))] : []);
        const tag = { waiting: ["status-tag", "Waiting for School Scout"], stuck: ["status-tag attention", "Not read"], read: ["status-tag converted", "Filled in"] }[state];
        const explain = {
          none: "Upload the Word or PDF file. School Scout reads it and fills in the exam points, quizzes and passing rules.",
          waiting: "School Scout will read it and fill in what is missing. Your scores and anything you entered stay as they are.",
          stuck: "School Scout did not get to this one. Upload it again to have it tried again.",
          read: syllabus?.filled.length ? "" : "Nothing needed filling in.",
        }[state];
        syllabusCard.replaceChildren(
          h("div", { class: "card-header" }, h("h2", { class: "card-title", id: "syllabus-heading" }, "Syllabus"), tag ? h("span", { class: tag[0] }, tag[1]) : ""),
          ...(syllabus ? [h("p", {}, h("a", { class: "text-link", href: `/api/grades/courses/${course.id}/syllabus/file` }, syllabus.filename), h("span", { class: "sub" }, ` · ${new Date(syllabus.uploaded_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}`))] : []),
          ...(explain ? [h("p", { class: "sub" }, explain)] : []),
          ...(state === "read" ? [...list("Check these", syllabus.to_check), ...list("Filled in from the syllabus", syllabus.filled)] : []),
          h("div", { class: "action-row" }, picker, choose, syllabus ? h("button", { class: "sh-btn sh-btn--secondary", type: "button", onclick: async () => {
            if (!(await confirmDelete("Delete this syllabus? The points and rules it filled in stay."))) return;
            attempt(async () => { course = await api("DELETE", `/courses/${course.id}/syllabus`); renderSyllabus(); });
          } }, "Delete") : ""));
        refresh = state === "waiting" ? async () => {
          const data = await api("GET", "").catch(() => null);
          const fresh = data?.courses.find((row) => row.id === course.id);
          if (fresh?.syllabus?.read_at) renderCourse(fresh);
        } : null;
      };

      page.replaceChildren(
        h("nav", { class: "lecture-breadcrumb", "aria-label": "Breadcrumb" }, h("a", { class: "text-link", href: "/grades" }, "← Grades"), h("span", { "aria-hidden": "true" }, "/"), h("span", {}, course.name), status),
        stats,
        h("div", { class: "workspace-grid" },
          h("div", { class: "stack" },
            h("section", { class: "card-white" },
              h("div", { class: "card-header" }, h("h2", { class: "card-title" }, "Scores"), h("span", { class: "sub" }, "Enter points, or a percent like 93%. Saves by itself.")),
              table),
            h("section", { class: "card-white" }, h("h2", { class: "card-title" }, "Add assignments"), addForm),
            rules,
            syllabusCard),
          h("div", { class: "stack" }, calculator, needs)));
      renderSummary();
      renderCalculator();
      renderTable();
      renderSyllabus();
    };

    return attempt(async () => {
      const data = await api("GET", "");
      if (!courseId) return renderOverview(data);
      const course = data.courses.find((row) => row.id === courseId);
      if (course) renderCourse(course);
      else root.location.assign("/grades");
    }).then((ok) => {
      const loading = page.querySelector("[data-grades-loading]");
      if (!ok && loading) loading.textContent = "Your grades could not be loaded. Reload the page to try again.";
    });
  };

  if (typeof module === "object" && module.exports) module.exports = { effectText, neededText, readScore, showNeeded, syllabusState, targetsFor };
  else initialize(root.document, root.fetch.bind(root));
})(globalThis);
