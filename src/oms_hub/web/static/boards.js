// Level 1 Hub pages. Every save goes to /api/boards; the page then reloads
// from the server, so what is shown is always what was stored.
((root) => {
  "use strict";

  // Mirrors oms_hub.boards.qids.parse_qids (shared cases: tests/fixtures/boards_qid_cases.json).
  const QID = /^[A-Za-z0-9-]{1,32}$/;
  const PREFIX = /^(?:qid[:#-]?|#)/i;
  const parseQids = (raw) => {
    const seen = new Set();
    for (const token of String(raw || "").split(/[\s,;]+/)) {
      const qid = token.replace(PREFIX, "");
      if (!qid) continue;
      if (!QID.test(qid)) {
        const error = new Error(`“${token}” is not a QID (letters, digits and dashes, up to 32).`);
        error.token = token;
        throw error;
      }
      seen.add(qid);
    }
    return [...seen];
  };

  const formatPct = (value) =>
    value === null || value === undefined || Number.isNaN(Number(value)) ? "—" : `${Math.round(Number(value) * 100)}%`;

  const complianceTone = (week) => {
    if (!week) return "blue";
    if (week.status === "met") return "green";
    if (week.status === "deficit") return "red";
    if (week.status === "upcoming") return "blue";
    return week.timing_warning || (week.truelearn_share !== null && !week.truelearn_ok) ? "amber" : "blue";
  };

  const newBlockId = (cryptoRef = root.crypto) => {
    if (cryptoRef?.randomUUID) return cryptoRef.randomUUID();
    const bytes = new Uint8Array(16);
    cryptoRef.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  };

  // The id is made once per form and reused by every retry, so a double-click
  // or a flaky connection can never save the same block twice.
  const blockIdFor = (form, cryptoRef = root.crypto) => {
    if (!form.dataset.blockId) form.dataset.blockId = newBlockId(cryptoRef);
    return form.dataset.blockId;
  };

  const localDate = (date = new Date()) => [
    date.getFullYear(), String(date.getMonth() + 1).padStart(2, "0"), String(date.getDate()).padStart(2, "0"),
  ].join("-");

  // Today keeps the real time; an earlier day is logged at noon so the
  // Eastern-time week it lands in never depends on the browser's time zone.
  const completedAtFor = (dateValue, now = new Date()) => {
    if (!dateValue || dateValue === localDate(now)) return now.toISOString();
    const [year, month, day] = dateValue.split("-").map(Number);
    return new Date(year, month - 1, day, 12, 0, 0).toISOString();
  };

  // A retry after a lost response must resend the same time, or the server
  // sees a different block under the same id. A new date gets a new time.
  const completedAtForForm = (form, dateValue, now = new Date()) => {
    if (form.dataset.completedAt && form.dataset.completedAtDate === dateValue) {
      return form.dataset.completedAt;
    }
    form.dataset.completedAtDate = dateValue;
    form.dataset.completedAt = completedAtFor(dateValue, now);
    return form.dataset.completedAt;
  };

  const csrfToken = (documentRef) => {
    const prefix = "study_hub_csrf=";
    const cookie = String(documentRef?.cookie || "").split(";").map((value) => value.trim())
      .find((value) => value.startsWith(prefix));
    return cookie ? decodeURIComponent(cookie.slice(prefix.length)) : "";
  };

  const errorText = (body, fallback) => {
    const detail = body?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail.length) {
      return detail.map((item) => String(item.msg || "").replace(/^Value error, /, "")).join(" ");
    }
    return fallback;
  };

  const send = async (documentRef, fetchImpl, method, url, body) => {
    const response = await fetchImpl(url, {
      method,
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken(documentRef) },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
    });
    let data = null;
    try { data = await response.json(); } catch { data = null; }
    if (!response.ok) {
      const error = new Error(errorText(data, `The Hub answered ${response.status}.`));
      error.status = response.status;
      error.body = data;
      throw error;
    }
    return data;
  };

  // The Hub's own message when it answered; otherwise the request never arrived.
  const failureText = (error, notDone) => (error && error.status
    ? error.message
    : `${notDone}: the Hub could not be reached. Try again.`);

  // ---- Send to Anki --------------------------------------------------------
  // The page talks to AnkiConnect on the computer it is open on, not the Hub's
  // mini, so the browser window opens where the owner is. It only opens a
  // search; the owner unsuspends the cards in Anki.
  const ANKI_CONNECT_URL = "http://127.0.0.1:8765";

  const ankiSearch = (noteIds) => `nid:${[...new Set(noteIds)].join(",")}`;

  const ankiCall = async (fetchImpl, action, params = {}) => {
    let body;
    try {
      // No Content-Type header: AnkiConnect reads the body as JSON anyway, and
      // the request needs no CORS preflight. Chrome lets an https page call a
      // loopback http address only when targetAddressSpace says so.
      const response = await fetchImpl(ANKI_CONNECT_URL, {
        method: "POST",
        body: JSON.stringify({ action, version: 6, params }),
        targetAddressSpace: "loopback",
      });
      body = await response.json();
    } catch {
      throw new Error("Anki didn't answer on this computer. Open Anki (with the AnkiConnect add-on), allow this site if your browser asks, then try again. Or use the search below in Anki's Browse window.");
    }
    if (body.error) throw new Error(`Anki said: ${body.error}`);
    return body.result;
  };

  const sendToAnki = async (fetchImpl, noteIds) => {
    const search = ankiSearch(noteIds);
    const access = await ankiCall(fetchImpl, "requestPermission");
    if (access.permission !== "granted") throw new Error("Anki was not given permission. Try again and choose Yes in the Anki window.");
    if (access.requireApikey) throw new Error("AnkiConnect needs an API key on this computer, which the Hub does not send. Use the search below in Anki's Browse window.");
    const suspended = await ankiCall(fetchImpl, "guiBrowse", { query: `${search} is:suspended` });
    if (suspended.length) {
      return `${suspended.length} suspended card${suspended.length === 1 ? "" : "s"} open in Anki. Select all (⌘A), then Toggle Suspend (⌘J).`;
    }
    const all = await ankiCall(fetchImpl, "guiBrowse", { query: search });
    if (all.length) return `Nothing to unsuspend: ${all.length === 1 ? "the card is" : `all ${all.length} cards are`} already active.`;
    throw new Error("This Anki collection has none of these cards. Sync Anki, then try again.");
  };

  // The Targets form also edits the exam date, which reshapes the plan grid.
  const targetDateChanged = (input) => Boolean(input) && input.value !== input.defaultValue;

  // An empty booked date clears a cancelled booking.
  const bookedDatePayload = (value) => ({ booked_exam_date: String(value || "").trim() || null });

  const showStatus = (element, text, tone) => {
    if (!element) return;
    element.textContent = text;
    element.classList.toggle("error", tone === "error");
    element.classList.toggle("ok", tone === "ok");
  };

  const segValue = (group) => group?.querySelector("button[aria-pressed='true']")?.dataset.value || "";
  const setSeg = (group, value) => {
    for (const button of group?.querySelectorAll("button[data-value]") || []) {
      const on = button.dataset.value === value;
      button.setAttribute("aria-pressed", String(on));
      button.classList.toggle("selected", on);
    }
  };

  // Show the server's state after a save. Going to the same page with only a
  // new #hash would just scroll, so that case reloads explicitly.
  const navigate = (location, url) => {
    if (!url) { location.reload(); return; }
    const target = new URL(url, location.href);
    if (target.pathname === location.pathname && target.search === location.search) {
      location.hash = target.hash;
      location.reload();
    } else {
      location.assign(target.href);
    }
  };

  const checklistKey = (day) => `study-hub:l1-checklist:${day}`;

  const fieldOf = (form, name) => form.querySelector(`[name='${name}']`);
  const textOf = (form, name) => String(fieldOf(form, name)?.value ?? "").trim();
  const numberOrNull = (value) => (value === "" ? null : Number(value));

  // An assessment card (or the add form) as a JSON body. Ratings come from one
  // select per blueprint category; an empty select is left out. The school's
  // authorization is only confirmed when the box is ticked and Cleared is chosen.
  const assessmentPayload = (form) => {
    const breakdown = { dim1: {}, dim2: {} };
    for (const select of form.querySelectorAll("select[data-l1-rating]")) {
      const [dimension, code] = String(select.dataset.l1Rating || "").split(":");
      if (select.value && breakdown[dimension] && code) breakdown[dimension][code] = select.value;
    }
    const rated = Object.keys(breakdown.dim1).length + Object.keys(breakdown.dim2).length > 0;
    const body = {
      name: textOf(form, "name"),
      exam_type: textOf(form, "exam_type"),
      exam_date: textOf(form, "exam_date"),
      score_value: numberOrNull(textOf(form, "score_value")),
      score_unit: textOf(form, "score_unit"),
      target_threshold: numberOrNull(textOf(form, "target_threshold")),
      notes: textOf(form, "notes") || null,
      clearance_status: textOf(form, "clearance_status"),
      breakdown: rated ? breakdown : null,
    };
    if (body.clearance_status === "cleared" && fieldOf(form, "confirm_school_authorization")?.checked) {
      body.confirm_school_authorization = true;
    }
    return body;
  };

  // The score unit an assessment type implies; "other" (or unknown) keeps the
  // owner's choice, so it returns null. A percent never lands on the COMSAE axis.
  const UNIT_FOR_TYPE = { truelearn_midterm: "percent", uworld_sa: "percent", comsae: "comsae_3digit" };
  const unitForType = (type) => UNIT_FOR_TYPE[type] || null;

  // The optional Blueprint selects on a missed row; "Auto" (empty) sends null,
  // which clears a saved override so the system/OMM rollup applies again.
  const missedBlueprint = (form) => {
    const body = {};
    for (const name of ["dim1_competency", "dim2_presentation"]) {
      const select = fieldOf(form, name);
      if (select) body[name] = select.value || null;
    }
    return body;
  };

  // The pacing form as a JSON body: an empty field is left out (the server
  // keeps its stored value), and the two numbers are sent as numbers.
  const pacingPayload = (form) => {
    const body = {};
    const target = textOf(form, "target_exam_date");
    if (target) body.target_exam_date = target;
    for (const name of ["dedicated_q_target", "review_min_per_q"]) {
      const value = textOf(form, name);
      if (value !== "") body[name] = Number(value);
    }
    return body;
  };

  // One plan day's override form: the day is used exactly as entered.
  const overridePayload = (form) => ({
    capacity_flag: textOf(form, "capacity_flag"),
    available_minutes: Number(textOf(form, "available_minutes")),
    planned_questions: Number(textOf(form, "planned_questions")),
    is_stamina_day: Boolean(fieldOf(form, "is_stamina_day")?.checked),
  });

  const initialize = (documentRef, { fetchImpl = root.fetch?.bind(root), storage = root.localStorage, location = root.location } = {}) => {
    const reload = (url) => navigate(location, url);

    for (const group of documentRef.querySelectorAll(".l1-seg[data-seg]")) {
      group.addEventListener("click", (event) => {
        const button = event.target.closest("button[data-value]");
        if (button) setSeg(group, button.dataset.value);
      });
    }

    // ---- Block logger ------------------------------------------------------
    const form = documentRef.querySelector("#l1-block-form");
    if (form) {
      const status = documentRef.querySelector("#l1-block-status");
      const save = form.querySelector("[data-l1-save]");
      const field = (name) => form.querySelector(`[name='${name}']`);
      const seg = (name) => form.querySelector(`[data-seg='${name}']`);
      const bankDefaultsDosys = () => {
        const dosys = field("counts_toward_dosys");
        if (dosys && !form.dataset.editId) dosys.checked = true;
      };
      seg("provider")?.addEventListener("click", bankDefaultsDosys);

      const payload = () => ({
        completed_at: completedAtForForm(form, field("date").value),
        provider: segValue(seg("provider")),
        attempted: Number(field("attempted").value),
        correct: Number(field("correct").value),
        timing_mode: segValue(seg("timing_mode")),
        selection_mode: segValue(seg("selection_mode")),
        pass_type: field("repeat").checked ? "repeat" : "first_pass",
        block_topic: field("block_topic").value,
        review_status: field("review_status").value,
        counts_toward_dosys: field("counts_toward_dosys").checked,
      });

      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (form.dataset.saving === "true") return;
        const body = payload();
        if (!(body.attempted >= 1) || !(body.correct >= 0) || body.correct > body.attempted) {
          showStatus(status, "Correct must be between 0 and the number attempted.", "error");
          return;
        }
        form.dataset.saving = "true";
        if (save) save.disabled = true;
        showStatus(status, "Saving…");
        try {
          const editId = form.dataset.editId;
          const saved = editId
            ? await send(documentRef, fetchImpl, "PATCH", `/api/boards/blocks/${encodeURIComponent(editId)}`, body)
            : await send(documentRef, fetchImpl, "POST", "/api/boards/blocks", { id: blockIdFor(form), ...body });
          const warn = saved.warnings?.includes("duplicate_external_test_id") ? "&duplicate=1" : "";
          reload(`/boards/log?block=${encodeURIComponent(saved.block.id)}${warn}#review`);
        } catch (error) {
          // The same id is kept, so trying again cannot double count.
          showStatus(status, error.status ? error.message : "Not saved: the Hub could not be reached. Try again.", "error");
          form.dataset.saving = "false";
          if (save) save.disabled = false;
        }
      });

      documentRef.addEventListener("click", (event) => {
        const edit = event.target.closest("[data-l1-edit]");
        if (edit) {
          const block = JSON.parse(edit.dataset.l1Edit);
          form.dataset.editId = block.id;
          delete form.dataset.completedAt;
          field("date").value = block.eastern_date;
          field("attempted").value = block.attempted;
          field("correct").value = block.correct;
          field("block_topic").value = block.block_topic || "";
          field("review_status").value = block.review_status;
          field("counts_toward_dosys").checked = block.counts_toward_dosys;
          field("repeat").checked = block.pass_type === "repeat";
          setSeg(seg("provider"), block.provider);
          setSeg(seg("timing_mode"), block.timing_mode);
          setSeg(seg("selection_mode"), block.selection_mode);
          if (save) save.textContent = "Update block";
          const cancel = form.querySelector("[data-l1-cancel]");
          if (cancel) cancel.hidden = false;
          form.scrollIntoView?.({ behavior: "smooth", block: "start" });
          field("attempted").focus();
        }
        if (event.target.closest("[data-l1-cancel]")) reload("/boards/log");
      });
    }

    // ---- Undo / restore ----------------------------------------------------
    documentRef.addEventListener("click", async (event) => {
      const undo = event.target.closest("[data-l1-undo]");
      const restore = event.target.closest("[data-l1-restore]");
      const target = undo || restore;
      if (!target) return;
      target.disabled = true;
      try {
        if (undo) {
          await send(documentRef, fetchImpl, "DELETE", `/api/boards/blocks/${encodeURIComponent(undo.dataset.l1Undo)}`);
          reload(`/boards/log?undone=${encodeURIComponent(undo.dataset.l1Undo)}`);
        } else {
          await send(documentRef, fetchImpl, "POST", `/api/boards/blocks/${encodeURIComponent(restore.dataset.l1Restore)}/restore`);
          reload(`/boards/log?block=${encodeURIComponent(restore.dataset.l1Restore)}`);
        }
      } catch (error) {
        target.disabled = false;
        root.alert?.(error.message);
      }
    });

    // ---- Missed QIDs -------------------------------------------------------
    const qidForm = documentRef.querySelector("#l1-qid-form");
    if (qidForm) {
      const area = qidForm.querySelector("textarea");
      const count = qidForm.querySelector("[data-l1-qid-count]");
      const status = qidForm.querySelector(".l1-status");
      const max = Number(qidForm.dataset.missed);
      const update = () => {
        try {
          const qids = parseQids(area.value);
          count.textContent = `${qids.length} unique ID${qids.length === 1 ? "" : "s"} · up to ${max} missed`;
          showStatus(status, qids.length > max ? `This block has ${max} missed questions.` : "", qids.length > max ? "error" : "");
        } catch (error) {
          showStatus(status, error.message, "error");
        }
      };
      area.addEventListener("input", update);
      update();
      qidForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = qidForm.querySelector("button[type='submit']");
        button.disabled = true;
        showStatus(status, "Looking up…");
        try {
          await send(documentRef, fetchImpl, "POST", `/api/boards/blocks/${encodeURIComponent(qidForm.dataset.blockId)}/qids`, {
            provider: qidForm.dataset.provider,
            raw_text: area.value,
          });
          reload(`/boards/log?block=${encodeURIComponent(qidForm.dataset.blockId)}#review`);
        } catch (error) {
          button.disabled = false;
          showStatus(status, error.message, "error");
        }
      });
    }

    const wireAnkiSend = (button, status, noteIds) => button?.addEventListener("click", async () => {
      const ids = noteIds();
      button.disabled = true;
      showStatus(status, "Opening Anki… (Anki may ask you to allow Study Hub the first time)");
      try {
        showStatus(status, await sendToAnki(fetchImpl, ids), "ok");
      } catch (error) {
        showStatus(status, `${error.message} ${ankiSearch(ids)}`, "error");
      } finally {
        button.disabled = false;
      }
    });

    const ankiPanel = documentRef.querySelector("#l1-anki-send");
    if (ankiPanel) {
      const status = ankiPanel.querySelector(".l1-status");
      const noteIds = () => ankiPanel.dataset.l1NoteIds.split(",");
      wireAnkiSend(ankiPanel.querySelector("[data-l1-anki-send]"), status, noteIds);
      ankiPanel.querySelector("[data-l1-anki-copy]").addEventListener("click", async () => {
        const search = ankiSearch(noteIds());
        try {
          await root.navigator.clipboard.writeText(search);
          showStatus(status, "Copied. Paste it into the search bar of Anki's Browse window.", "ok");
        } catch {
          showStatus(status, search);
        }
      });
    }

    for (const row of documentRef.querySelectorAll("form[data-l1-missed]")) {
      row.addEventListener("submit", async (event) => {
        event.preventDefault();
        const status = row.querySelector(".l1-status");
        const value = (name) => row.querySelector(`[name='${name}']`);
        const errorType = segValue(row.querySelector("[data-seg='error_type']"));
        showStatus(status, "Saving…");
        try {
          await send(documentRef, fetchImpl, "PATCH", `/api/boards/missed/${encodeURIComponent(row.dataset.l1Missed)}`, {
            system_tag: value("system_tag").value,
            discipline_tag: value("discipline_tag").value,
            is_omm: value("is_omm").checked,
            error_type: errorType || null,
            takeaway: value("takeaway").value,
            ...missedBlueprint(row),
          });
          showStatus(status, "Saved", "ok");
        } catch (error) {
          showStatus(status, error.message, "error");
        }
      });
    }

    for (const button of documentRef.querySelectorAll("[data-l1-related-queue], [data-l1-related-dismiss]")) {
      button.addEventListener("click", async () => {
        const queueId = button.dataset.l1RelatedQueue;
        const id = queueId || button.dataset.l1RelatedDismiss;
        const card = button.closest("[data-l1-related]");
        for (const peer of card.querySelectorAll("button")) peer.disabled = true;
        try {
          await send(documentRef, fetchImpl, "POST", `/api/boards/related/${encodeURIComponent(id)}/${queueId ? "queue" : "dismiss"}`);
          reload();
        } catch (error) {
          for (const peer of card.querySelectorAll("button")) peer.disabled = false;
          showStatus(card.closest("form")?.querySelector(".l1-status"), error.message, "error");
        }
      });
    }

    // ---- Assessments -------------------------------------------------------
    for (const card of documentRef.querySelectorAll("form[data-l1-assessment], form[data-l1-assessment-new]")) {
      const status = card.querySelector(".l1-status");
      const clearance = fieldOf(card, "clearance_status");
      const authorized = fieldOf(card, "confirm_school_authorization");
      // Ticking the box chooses Cleared; choosing anything else unticks it.
      authorized?.addEventListener("change", () => { if (authorized.checked && clearance) clearance.value = "cleared"; });
      clearance?.addEventListener("change", () => { if (authorized && clearance.value !== "cleared") authorized.checked = false; });
      const type = fieldOf(card, "exam_type");
      const unit = fieldOf(card, "score_unit");
      type?.addEventListener("change", () => { const next = unitForType(type.value); if (next && unit) unit.value = next; });
      card.querySelector("[data-l1-delete-assessment]")?.addEventListener("click", async (event) => {
        const button = event.currentTarget;
        if (!root.confirm?.(`Delete ${button.dataset.l1Name}? This can't be undone.`)) return;
        button.disabled = true;
        showStatus(status, "Deleting…");
        try {
          const response = await fetchImpl(`/api/boards/assessments/${encodeURIComponent(button.dataset.l1DeleteAssessment)}`, {
            method: "DELETE", headers: { "X-CSRF-Token": csrfToken(documentRef) }, credentials: "same-origin",
          });
          if (response.status !== 204) {
            let data = null;
            try { data = await response.json(); } catch { data = null; }
            throw new Error(errorText(data, `The Hub answered ${response.status}.`));
          }
          reload();
        } catch (error) {
          button.disabled = false;
          showStatus(status, error.message || "Not deleted: the Hub could not be reached.", "error");
        }
      });
      card.addEventListener("submit", async (event) => {
        event.preventDefault();
        const body = assessmentPayload(card);
        if (body.clearance_status === "cleared" && !body.confirm_school_authorization) {
          showStatus(status, "To mark cleared, tick “My school has authorized me to sit for Level 1”.", "error");
          return;
        }
        const button = card.querySelector("button[type='submit']");
        if (button) button.disabled = true;
        showStatus(status, "Saving…");
        try {
          const id = card.dataset.l1Assessment;
          if (id) await send(documentRef, fetchImpl, "PATCH", `/api/boards/assessments/${encodeURIComponent(id)}`, body);
          else await send(documentRef, fetchImpl, "POST", "/api/boards/assessments", body);
          reload();
        } catch (error) {
          if (button) button.disabled = false;
          showStatus(status, error.message, "error");
        }
      });
    }

    const booked = documentRef.querySelector("form[data-l1-booked]");
    booked?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const status = booked.querySelector(".l1-status");
      showStatus(status, "Saving…");
      try {
        await send(documentRef, fetchImpl, "PATCH", "/api/boards/settings",
          bookedDatePayload(textOf(booked, "booked_exam_date")));
        reload();
      } catch (error) {
        showStatus(status, failureText(error, "Not saved"), "error");
      }
    });

    // ---- Queue -------------------------------------------------------------
    const queue = documentRef.querySelector("#l1-queue");
    if (queue) {
      const status = documentRef.querySelector("#l1-queue-status");
      const checked = () => [...queue.querySelectorAll("input[data-l1-card]:checked")].map((box) => box.dataset.l1Card);
      const decide = async (kind) => {
        const ids = checked();
        if (!ids.length) { showStatus(status, "Tick the cards first.", "error"); return; }
        showStatus(status, kind === "approve" ? "Approving…" : "Skipping…");
        try {
          await send(documentRef, fetchImpl, "POST", "/api/boards/queue/approve", {
            approve_ids: kind === "approve" ? ids : [],
            skip_ids: kind === "skip" ? ids : [],
          });
          reload();
        } catch (error) {
          showStatus(status, error.message, "error");
        }
      };
      wireAnkiSend(documentRef.querySelector("[data-l1-queue-anki]"), status, () => {
        const boxes = [...queue.querySelectorAll("input[data-l1-card]")];
        const ticked = boxes.filter((box) => box.checked);
        return (ticked.length ? ticked : boxes).map((box) => box.dataset.l1Note);
      });
      documentRef.querySelector("[data-l1-approve]")?.addEventListener("click", () => decide("approve"));
      documentRef.querySelector("[data-l1-skip]")?.addEventListener("click", () => decide("skip"));
    }

    // ---- Weeks, events, settings (Today and Plan) ---------------------------
    for (const toggle of documentRef.querySelectorAll("input[data-l1-video]")) {
      toggle.addEventListener("change", async () => {
        toggle.disabled = true;
        try {
          await send(documentRef, fetchImpl, "PATCH", `/api/boards/weeks/${encodeURIComponent(toggle.dataset.l1Video)}`, { video_completed: toggle.checked });
          reload();
        } catch (error) {
          toggle.checked = !toggle.checked;
          toggle.disabled = false;
          root.alert?.(error.message);
        }
      });
    }

    for (const row of documentRef.querySelectorAll("form[data-l1-week]")) {
      row.addEventListener("submit", async (event) => {
        event.preventDefault();
        // The row's inputs sit in table cells and join the form by its id.
        const value = (name) => row.elements.namedItem(name);
        const status = documentRef.querySelector("#l1-weeks-status");
        try {
          await send(documentRef, fetchImpl, "PATCH", `/api/boards/weeks/${encodeURIComponent(row.dataset.l1Week)}`, {
            start_date: value("start_date").value,
            end_date: value("end_date").value,
            min_questions: Number(value("min_questions").value),
            required_mode: value("required_mode").value,
            rule_status: value("rule_status").value,
          });
          reload();
        } catch (error) {
          showStatus(status, `Week ${row.dataset.l1WeekNumber}: ${error.message}`, "error");
        }
      });
    }

    const eventForm = documentRef.querySelector("#l1-event-form");
    eventForm?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const status = eventForm.querySelector(".l1-status");
      const data = new root.FormData(eventForm);
      try {
        await send(documentRef, fetchImpl, "POST", "/api/boards/events", {
          title: data.get("title"), event_date: data.get("event_date"), capacity_flag: data.get("capacity_flag"),
        });
        reload();
      } catch (error) {
        showStatus(status, error.message, "error");
      }
    });
    documentRef.addEventListener("click", async (event) => {
      const remove = event.target.closest("[data-l1-delete-event]");
      if (!remove) return;
      remove.disabled = true;
      try {
        await send(documentRef, fetchImpl, "DELETE", `/api/boards/events/${encodeURIComponent(remove.dataset.l1DeleteEvent)}`);
        reload("/boards/plan#events");
      } catch (error) {
        remove.disabled = false;
        showStatus(documentRef.querySelector("#l1-events-status"), failureText(error, "Not removed"), "error");
      }
    });
    // A suggested calendar event: Keep accepts it as-is, Dismiss hides it for good.
    documentRef.addEventListener("click", async (event) => {
      const keep = event.target.closest("[data-l1-keep-event]");
      const dismiss = event.target.closest("[data-l1-dismiss-event]");
      const target = keep || dismiss;
      if (!target) return;
      const id = keep ? keep.dataset.l1KeepEvent : dismiss.dataset.l1DismissEvent;
      const peers = target.closest(".l1-actions")?.querySelectorAll("button") || [target];
      for (const peer of peers) peer.disabled = true;
      try {
        await send(documentRef, fetchImpl, "POST", `/api/boards/events/${encodeURIComponent(id)}/${keep ? "keep" : "dismiss"}`);
        reload("/boards/plan#events");
      } catch (error) {
        for (const peer of peers) peer.disabled = false;
        showStatus(documentRef.querySelector("#l1-events-status"), failureText(error, "Not saved"), "error");
      }
    });

    const settingsForm = documentRef.querySelector("#l1-settings-form");
    settingsForm?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const status = settingsForm.querySelector(".l1-status");
      const data = new root.FormData(settingsForm);
      try {
        await send(documentRef, fetchImpl, "PATCH", "/api/boards/settings", {
          target_exam_date: data.get("target_exam_date"),
          daily_card_cap: Number(data.get("daily_card_cap")),
          overdue_pause_threshold: Number(data.get("overdue_pause_threshold")),
        });
        if (targetDateChanged(settingsForm.elements.namedItem("target_exam_date"))) {
          reload("/boards/plan#dedicated");
          return;
        }
        showStatus(status, "Saved", "ok");
      } catch (error) {
        showStatus(status, failureText(error, "Not saved"), "error");
      }
    });

    // ---- Dedicated plan (Plan page) -----------------------------------------
    const pacingForm = documentRef.querySelector("#l1-pacing-form");
    pacingForm?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const status = pacingForm.querySelector(".l1-status");
      const body = pacingPayload(pacingForm);
      if (!Object.keys(body).length) { showStatus(status, "Fill in at least one value.", "error"); return; }
      const button = pacingForm.querySelector("button[type='submit']");
      if (button) button.disabled = true;
      showStatus(status, "Recalculating…");
      try {
        await send(documentRef, fetchImpl, "POST", "/api/boards/plan/recalculate", body);
        reload("/boards/plan#dedicated");
      } catch (error) {
        if (button) button.disabled = false;
        showStatus(status, error.message, "error");
      }
    });

    for (const dayForm of documentRef.querySelectorAll("form[data-l1-plan-day]")) {
      const status = dayForm.querySelector(".l1-status");
      const url = `/api/boards/plan/day/${encodeURIComponent(dayForm.dataset.l1PlanDay)}`;
      const buttons = () => dayForm.querySelectorAll("button");
      const run = async (method, body, label) => {
        for (const button of buttons()) button.disabled = true;
        showStatus(status, label);
        try {
          await send(documentRef, fetchImpl, method, url, body);
          reload(`/boards/plan#day-${dayForm.dataset.l1PlanDay}`);
        } catch (error) {
          for (const button of buttons()) button.disabled = false;
          showStatus(status, error.message, "error");
        }
      };
      dayForm.addEventListener("submit", (event) => {
        event.preventDefault();
        run("PATCH", overridePayload(dayForm), "Saving…");
      });
      dayForm.querySelector("[data-l1-plan-reset]")?.addEventListener("click", () => run("DELETE", undefined, "Resetting…"));
    }

    // ---- Today's checklist (this browser only; never counts toward DOSYS) ---
    const checklist = documentRef.querySelector("[data-l1-checklist]");
    if (checklist) {
      const key = checklistKey(checklist.dataset.l1Checklist);
      let ticked = [];
      try { ticked = JSON.parse(storage?.getItem(key) || "[]"); } catch { ticked = []; }
      const boxes = [...checklist.querySelectorAll("input[data-l1-task]")];
      const counter = documentRef.querySelector("[data-l1-checklist-count]");
      const render = () => {
        const done = boxes.filter((box) => box.checked).length;
        if (counter) counter.textContent = `${done} / ${boxes.length} done`;
      };
      for (const box of boxes) {
        box.checked = ticked.includes(box.dataset.l1Task);
        box.addEventListener("change", () => {
          const now = boxes.filter((item) => item.checked).map((item) => item.dataset.l1Task);
          try { storage?.setItem(key, JSON.stringify(now)); } catch { /* private browsing */ }
          render();
        });
      }
      render();
    }
  };

  const api = {
    ankiSearch, assessmentPayload, blockIdFor, bookedDatePayload, checklistKey, navigate, completedAtFor, completedAtForForm, complianceTone, csrfToken, errorText, failureText, formatPct, initialize, missedBlueprint, newBlockId, overridePayload, pacingPayload, parseQids, sendToAnki, targetDateChanged, unitForType,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root.document) {
    if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", () => initialize(root.document), { once: true });
    else initialize(root.document);
  }
})(typeof window !== "undefined" ? window : globalThis);
