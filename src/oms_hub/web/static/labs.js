/* Lab slides (/labs): drop lab PowerPoints, watch their PDFs appear, rename or delete them. */
((root) => {
  "use strict";

  const STATES = {
    converting: { label: "Making PDF", tone: "converting" },
    ready: { label: "Ready", tone: "converted" },
    failed: { label: "Failed", tone: "attention" },
  };

  const badgeFor = (deck) => (deck.number === null ? "LAB" : `L${String(deck.number).padStart(2, "0")}`);
  const countText = (count) => (count === 1 ? "1 lab" : `${count} labs`);
  /* "" stays without a number; anything else must be 1 to 99. */
  const readNumber = (text) => {
    const value = String(text).trim();
    if (!value) return null;
    return /^\d{1,2}$/.test(value) && Number(value) > 0 ? Number(value) : NaN;
  };

  const initialize = (documentRef, fetchImpl) => {
    const page = documentRef.querySelector("[data-labs-page]");
    if (!page) return null;
    const shell = root.StudyHubShell;
    const toast = (message, tone = "error") => shell?.showToast?.(documentRef, message, tone, root);
    const sections = new Map(Array.from(page.querySelectorAll("[data-lab-course]"), (section) => [section.dataset.labCourse, section]));
    let renaming = null;
    let timer = null;

    const h = (tag, attributes = {}, ...children) => {
      const element = documentRef.createElement(tag);
      for (const [name, value] of Object.entries(attributes)) {
        if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
        else if (value !== null && value !== undefined) element.setAttribute(name, value);
      }
      element.append(...children.filter((child) => child !== null && child !== undefined));
      return element;
    };

    const csrfToken = () => {
      const cookie = documentRef.cookie.split("; ").find((value) => value.startsWith("study_hub_csrf="));
      return cookie ? decodeURIComponent(cookie.slice("study_hub_csrf=".length)) : "";
    };

    const api = async (method, path = "", body = undefined) => {
      const isFile = body instanceof root.FormData;
      const response = await fetchImpl(`/api/labs${path}`, {
        method,
        cache: "no-store",
        headers: { ...(isFile || body === undefined ? {} : { "Content-Type": "application/json" }), "X-CSRF-Token": csrfToken() },
        body: body === undefined || isFile ? body : JSON.stringify(body),
      });
      if (response.status === 204) return null;
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : "Study Hub could not do that. Try again.");
      return payload;
    };

    const change = async (work) => {
      try {
        await work();
        await load();
      } catch (error) {
        toast(error.message || "Study Hub could not be reached.");
      }
    };

    const remove = async (deck, button) => {
      const message = `This deletes the PowerPoint and PDF of “${deck.name}” from Study Hub and from your OMS-II folder. Other files in that folder stay.`;
      const accepted = shell
        ? await shell.confirmAction(documentRef, { title: "Delete this lab?", message, confirmLabel: "Delete lab", cancelLabel: "Keep it" }, button)
        : root.confirm?.(message);
      if (accepted) await change(() => api("DELETE", `/decks/${deck.id}`));
    };

    const renderRename = (deck) => {
      const number = h("input", { class: "sh-input", inputmode: "numeric", maxlength: "2", value: deck.number ?? "" });
      const title = h("input", { class: "sh-input", maxlength: "200", value: deck.title });
      return h("form", {
        class: "labs-rename",
        onsubmit: (event) => {
          event.preventDefault();
          const value = readNumber(number.value);
          if (Number.isNaN(value)) { toast("The lab number must be 1 to 99, or empty."); return; }
          change(async () => {
            await api("PATCH", `/decks/${deck.id}`, { number: value, title: title.value });
            renaming = null;
          });
        },
      },
      h("label", {}, "Lab", number),
      h("label", {}, "Title", title),
      h("div", { class: "labs-actions" },
        h("button", { type: "submit", class: "text-link" }, "Save name"),
        h("button", { type: "button", class: "text-link", onclick: () => { renaming = null; load(); } }, "Cancel")));
    };

    const renderDeck = (deck) => {
      const state = STATES[deck.state];
      const ready = deck.state === "ready";
      const settled = deck.state !== "converting";
      const info = renaming === deck.id ? renderRename(deck) : h("div", {},
        h("p", { class: "file-name" }, deck.name),
        h("p", { class: "file-meta" }, deck.filename),
        deck.error ? h("p", { class: "labs-error" }, deck.error) : null,
        h("div", { class: "labs-actions" },
          ready ? h("a", { class: "text-link", href: `/labs/decks/${deck.id}/pdf`, target: "_blank", rel: "noopener", "aria-label": `Open the PDF of ${deck.name}` }, "Open PDF") : null,
          /\.pdf$/i.test(deck.filename) ? null : h("a", { class: "text-link", href: `/labs/decks/${deck.id}/original`, "aria-label": `Download the PowerPoint of ${deck.name}` }, "PowerPoint"),
          deck.state === "failed" ? h("button", { type: "button", class: "text-link", onclick: () => change(() => api("POST", `/decks/${deck.id}/retry`)) }, "Try again") : null,
          settled ? h("button", { type: "button", class: "text-link", "aria-label": `Rename ${deck.name}`, onclick: () => { renaming = deck.id; load(); } }, "Rename") : null,
          settled ? h("button", { type: "button", class: "labs-delete", "aria-label": `Delete ${deck.name}`, onclick: (event) => remove(deck, event.currentTarget) }, "Delete") : null));
      return h("div", { class: "file-row" },
        h("span", { class: "file-badge", "aria-hidden": "true" }, badgeFor(deck)),
        info,
        h("span", { class: `status-tag ${state.tone}` }, state.label));
    };

    const load = async () => {
      root.clearTimeout(timer);
      const { courses } = await api("GET");
      for (const course of courses) {
        const section = sections.get(course.subject);
        if (!section) continue;
        section.querySelector("[data-lab-count]").textContent = countText(course.decks.length);
        section.querySelector("[data-lab-list]").replaceChildren(...(course.decks.length
          ? course.decks.map(renderDeck)
          : [h("p", { class: "empty-state" }, "No lab slides yet.")]));
      }
      // Typing in a name must not be interrupted by a refresh.
      if (!renaming && courses.some((course) => course.decks.some((deck) => deck.state === "converting"))) {
        timer = root.setTimeout(() => load().catch(() => {}), 2000);
      }
    };

    const upload = async (subject, files) => {
      const section = sections.get(subject);
      const status = section.querySelector("[data-lab-status]");
      const zone = section.querySelector("[data-lab-dropzone]");
      const chosen = Array.from(files);
      if (!chosen.length || zone.disabled) return;
      const problems = [];
      zone.disabled = true;
      for (const [index, file] of chosen.entries()) {
        status.textContent = `Uploading ${file.name}${chosen.length > 1 ? ` (${index + 1} of ${chosen.length})` : ""}…`;
        const body = new root.FormData();
        body.append("file", file);
        try {
          await api("POST", `/${subject}`, body);
          await load();
        } catch (error) {
          problems.push(error.message || `${file.name} could not be uploaded.`);
        }
      }
      status.textContent = problems.join(" ");
      zone.disabled = false;
    };

    for (const [subject, section] of sections) {
      const zone = section.querySelector("[data-lab-dropzone]");
      const input = section.querySelector("[data-lab-input]");
      zone.addEventListener("click", () => { input.value = ""; input.click(); });
      input.addEventListener("change", () => upload(subject, input.files));
      // The whole card takes the drop.
      let depth = 0;
      section.addEventListener("dragenter", (event) => { event.preventDefault(); depth += 1; section.classList.add("is-dragging"); });
      section.addEventListener("dragover", (event) => event.preventDefault());
      section.addEventListener("dragleave", () => { depth = Math.max(0, depth - 1); if (!depth) section.classList.remove("is-dragging"); });
      section.addEventListener("drop", (event) => {
        event.preventDefault();
        depth = 0;
        section.classList.remove("is-dragging");
        upload(subject, event.dataTransfer?.files || []);
      });
    }
    // A file dropped beside a card must not replace this page with the file.
    for (const eventName of ["dragover", "drop"]) {
      documentRef.addEventListener(eventName, (event) => { if (!event.defaultPrevented) event.preventDefault(); });
    }
    load().catch((error) => {
      for (const section of sections.values()) {
        section.querySelector("[data-lab-list]").replaceChildren(h("p", { class: "empty-state" }, error.message || "Study Hub could not be reached."));
      }
    });
    return { load, upload };
  };

  if (typeof module !== "undefined" && module.exports) module.exports = { badgeFor, countText, readNumber, initialize };
  if (root.document) root.document.addEventListener("DOMContentLoaded", () => initialize(root.document, root.fetch.bind(root)));
})(typeof globalThis === "undefined" ? this : globalThis);
