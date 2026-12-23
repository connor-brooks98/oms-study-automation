// TrueLearn report pages: upload, matching status, and choosing cards to send.
((root) => {
  "use strict";

  const POLL_MS = 3000;

  const csrfToken = (documentRef) => {
    const prefix = "study_hub_csrf=";
    const cookie = String(documentRef.cookie || "").split(";").map((value) => value.trim())
      .find((value) => value.startsWith(prefix));
    return cookie ? decodeURIComponent(cookie.slice(prefix.length)) : "";
  };

  const request = async (documentRef, fetchImpl, method, url, body) => {
    const headers = { "X-CSRF-Token": csrfToken(documentRef) };
    const isForm = typeof FormData !== "undefined" && body instanceof FormData;
    if (body !== undefined && !isForm) headers["Content-Type"] = "application/json";
    let response;
    try {
      response = await fetchImpl(url, {
        method, headers, credentials: "same-origin",
        body: body === undefined || isForm ? body : JSON.stringify(body),
      });
    } catch {
      throw new Error("The Hub could not be reached.");
    }
    let data = null;
    try { data = await response.json(); } catch { data = null; }
    if (!response.ok) {
      throw new Error(typeof data?.detail === "string" ? data.detail : `The Hub answered ${response.status}.`);
    }
    return data;
  };

  const showStatus = (element, text, tone = "") => {
    element.textContent = text;
    element.className = `l1-status ${tone}`.trim();
  };

  const sendLabel = (count) => (count ? `Send ${count} card${count === 1 ? "" : "s"} to Anki` : "Send to Anki");

  // The same card can sit under two questions; it is one card in Anki.
  const chosenCards = (boxes) => [
    ...new Set([...boxes].filter((box) => box.checked && !box.disabled).map((box) => Number(box.value))),
  ];

  // Queue first, then send: if the send fails, the choice is already saved in the Anki queue.
  const sendCards = async (documentRef, fetchImpl, reportId, cardIds) => {
    const queued = await request(
      documentRef, fetchImpl, "POST", `/api/boards/reports/${encodeURIComponent(reportId)}/queue`, { card_ids: cardIds },
    );
    if (!queued.item_ids.length) return { message: "Those cards are already in Anki.", waiting: 0 };
    return request(documentRef, fetchImpl, "POST", "/api/boards/queue/send", { item_ids: queued.item_ids });
  };

  const saveDecision = (documentRef, fetchImpl, matchId, decision) => request(
    documentRef, fetchImpl, "POST", `/api/boards/report-matches/${encodeURIComponent(matchId)}/decision`, { decision },
  );

  const initialize = (documentRef, {
    fetchImpl = root.fetch?.bind(root), location = root.location, setTimer = root.setTimeout?.bind(root),
  } = {}) => {
    const upload = documentRef.querySelector("#l1-report-form");
    upload?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const status = upload.querySelector(".l1-status");
      const button = upload.querySelector("button");
      button.disabled = true;
      showStatus(status, "Reading the report…");
      try {
        const saved = await request(documentRef, fetchImpl, "POST", "/api/boards/reports", new FormData(upload));
        location.assign(`/boards/reports/${encodeURIComponent(saved.id)}`);
      } catch (error) {
        button.disabled = false;
        showStatus(status, error.message, "error");
      }
    });

    const practice = documentRef.querySelector("[data-l1-practice]");
    practice?.addEventListener("click", async () => {
      const status = documentRef.querySelector("#l1-practice-status");
      practice.disabled = true;
      try {
        const saved = await request(documentRef, fetchImpl, "POST", "/api/boards/practice-topics");
        location.assign(`/boards/reports/${encodeURIComponent(saved.id)}`);
      } catch (error) {
        practice.disabled = false;
        showStatus(status, error.message, "error");
      }
    });

    const report = documentRef.querySelector("#l1-report");
    if (!report) return;
    const reportId = report.dataset.report;
    const status = documentRef.querySelector("#l1-report-status");
    const boxes = documentRef.querySelectorAll("input[data-l1-report-card]");
    const sendButton = documentRef.querySelector("[data-l1-report-send]");
    const refresh = () => {
      const count = chosenCards(boxes).length;
      if (!sendButton) return; // Practice topics have nothing to send.
      sendButton.disabled = !count;
      sendButton.textContent = sendLabel(count);
    };
    for (const box of boxes) box.addEventListener("change", refresh);
    refresh();

    documentRef.querySelector("[data-l1-greens]")?.addEventListener("click", () => {
      let greens = 0;
      for (const box of boxes) {
        if (box.dataset.l1ReportCard !== "green" || box.disabled) continue;
        box.checked = true;
        greens += 1;
      }
      showStatus(status, greens ? "" : "There are no green cards left to send.");
      refresh();
    });

    sendButton?.addEventListener("click", async () => {
      const chosen = chosenCards(boxes);
      sendButton.disabled = true;
      showStatus(status, "Sending to Anki on the mini… This can take a minute if Anki is closed.");
      try {
        const result = await sendCards(documentRef, fetchImpl, reportId, chosen);
        for (const box of boxes) {
          if (!chosen.includes(Number(box.value))) continue;
          box.checked = false;
          if (!result.waiting) box.disabled = true;
        }
        showStatus(status, result.message, result.waiting ? "error" : "ok");
      } catch (error) {
        showStatus(status, `Not confirmed: ${error.message}`, "error");
      }
      refresh();
    });

    for (const group of documentRef.querySelectorAll("[data-l1-match]")) {
      const buttons = [...group.querySelectorAll("[data-l1-decision]")];
      for (const button of buttons) {
        button.addEventListener("click", async () => {
          const decision = button.getAttribute("aria-pressed") === "true" ? null : button.dataset.l1Decision;
          for (const each of buttons) each.disabled = true;
          try {
            await saveDecision(documentRef, fetchImpl, group.dataset.l1Match, decision);
            for (const each of buttons) each.setAttribute("aria-pressed", String(each.dataset.l1Decision === decision));
            showStatus(status, "");
          } catch (error) {
            showStatus(status, `Not saved: ${error.message}`, "error");
          }
          for (const each of buttons) each.disabled = false;
        });
      }
    }

    documentRef.querySelector("[data-l1-report-retry]")?.addEventListener("click", async (event) => {
      event.target.disabled = true;
      try {
        await request(documentRef, fetchImpl, "POST", `/api/boards/reports/${encodeURIComponent(reportId)}/retry`);
        location.reload();
      } catch (error) {
        event.target.disabled = false;
        showStatus(status, error.message, "error");
      }
    });

    for (const form of documentRef.querySelectorAll("form[data-l1-reword]")) {
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        try {
          await request(
            documentRef, fetchImpl, "POST",
            `/api/boards/report-misses/${encodeURIComponent(form.dataset.l1Reword)}/search`,
            { query: form.querySelector("[name='query']").value },
          );
          location.reload();
        } catch (error) {
          showStatus(form.querySelector(".l1-status"), error.message, "error");
        }
      });
    }

    if (report.dataset.status === "matching") {
      const poll = async () => {
        try {
          const now = await request(documentRef, fetchImpl, "GET", `/api/boards/reports/${encodeURIComponent(reportId)}`);
          if (now.status !== "matching") { location.reload(); return; }
        } catch { /* The Hub may be restarting; keep asking. */ }
        setTimer(poll, POLL_MS);
      };
      setTimer(poll, POLL_MS);
    }
  };

  const api = { chosenCards, initialize, saveDecision, sendCards, sendLabel };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root.document) {
    if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", () => initialize(root.document), { once: true });
    else initialize(root.document);
  }
})(typeof window !== "undefined" ? window : globalThis);
