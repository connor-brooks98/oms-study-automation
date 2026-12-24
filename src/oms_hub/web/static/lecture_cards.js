// The lecture's Anki deck page: start a build, then reload when it ends.
((root) => {
  "use strict";

  const POLL_MS = 5000;

  const csrfToken = (documentRef) => {
    const prefix = "study_hub_csrf=";
    const cookie = String(documentRef.cookie || "").split(";").map((value) => value.trim())
      .find((value) => value.startsWith(prefix));
    return cookie ? decodeURIComponent(cookie.slice(prefix.length)) : "";
  };

  const initialize = (documentRef, {
    fetchImpl = root.fetch?.bind(root), location = root.location, setTimer = root.setTimeout?.bind(root),
  } = {}) => {
    const page = documentRef.querySelector("#lecture-cards");
    if (!page) return;
    const url = `/api/lectures/${encodeURIComponent(page.dataset.lecture)}/cards`;

    const startOn = (selector, target, shown) => documentRef.querySelector(selector)?.addEventListener("click", async (event) => {
      const button = event.target;
      const status = button.closest("section").querySelector(".l1-status");
      button.disabled = true;
      status.textContent = "Starting…";
      try {
        const response = await fetchImpl(target, {
          method: "POST",
          headers: { "X-CSRF-Token": csrfToken(documentRef), ...(shown && { "Content-Type": "application/json" }) },
          credentials: "same-origin",
          ...(shown && { body: JSON.stringify(shown(button.dataset)) }),
        });
        if (!response.ok) {
          const data = await response.json().catch(() => null);
          throw new Error(typeof data?.detail === "string" ? data.detail : `The Hub answered ${response.status}.`);
        }
        location.reload();
      } catch (error) {
        button.disabled = false;
        status.textContent = `Not started: ${error.message}`;
      }
    });
    startOn("[data-build-deck]", url);
    startOn("[data-build-without-video]", `${url}?without_video=true`);
    startOn("[data-make-clips]", url.replace(/cards$/, "clips"));
    startOn("[data-add-to-anki]", url.replace(/cards$/, "anki"), ({ version, deck, tag }) => ({ version, deck, tag }));

    if (page.dataset.status !== "building") return;
    const poll = async () => {
      try {
        const response = await fetchImpl(url, { credentials: "same-origin" });
        if (response.ok && (await response.json()).status !== "building") { location.reload(); return; }
      } catch { /* The Hub may be restarting; keep asking. */ }
      setTimer(poll, POLL_MS);
    };
    setTimer(poll, POLL_MS);
  };

  const api = { initialize };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root.document) {
    if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", () => initialize(root.document), { once: true });
    else initialize(root.document);
  }
})(typeof window !== "undefined" ? window : globalThis);
