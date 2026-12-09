((root) => {
  "use strict";

  const csrfToken = (documentRef) => {
    const prefix = "study_hub_csrf=";
    const cookie = documentRef.cookie
      .split(";")
      .map((value) => value.trim())
      .find((value) => value.startsWith(prefix));
    return cookie ? decodeURIComponent(cookie.slice(prefix.length)) : "";
  };

  const runWhenReady = (documentRef, callback) => {
    if (documentRef.readyState === "loading") {
      documentRef.addEventListener("DOMContentLoaded", callback, { once: true });
      return;
    }
    callback();
  };

  const localDateValue = (value = new Date()) => {
    const pad = (part) => String(part).padStart(2, "0");
    return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`;
  };

  const initializePassTracker = (documentRef, fetchImpl, lectureId) => {
    const rows = [...documentRef.querySelectorAll("[data-pass-row]")];
    const passCount = documentRef.querySelector("[data-pass-count]");
    const addPass = documentRef.querySelector("[data-add-pass]");
    const feedback = documentRef.querySelector("[data-pass-feedback]");
    const progress = documentRef.querySelector("[data-pass-progress]");
    if (!rows.length) return;

    const announce = (message) => {
      if (feedback) feedback.textContent = message;
    };
    const updateSummary = () => {
      const completed = rows.filter(
        (row) => row.querySelector("[data-pass-complete]").checked,
      ).length;
      if (passCount) {
        passCount.textContent = `${completed}/${rows.length}`;
        passCount.classList.remove("sh-pill--ok", "sh-pill--info", "t-number");
        passCount.classList.add(completed === rows.length ? "sh-pill--ok" : "sh-pill--info");
        void passCount.offsetWidth;
        passCount.classList.add("t-number");
      }
      if (progress) {
        progress.setAttribute("aria-valuenow", String(completed));
        const bar = progress.firstElementChild;
        if (bar) bar.style.width = `${Math.round((completed / rows.length) * 100)}%`;
      }
      const saving = rows.some((row) => (
        row.querySelector("[data-pass-complete]").disabled
        || row.querySelector("[data-pass-resource]").disabled
        || (
          row.querySelector("[data-pass-complete]").checked
          && row.querySelector("[data-pass-date]").disabled
        )
      ));
      if (addPass) addPass.disabled = completed !== rows.length || saving;
    };
    const renderCompletion = (row, payload) => {
      const checkbox = row.querySelector("[data-pass-complete]");
      const date = row.querySelector("[data-pass-date]");
      checkbox.checked = Boolean(payload.completed_on);
      date.value = payload.completed_on || "";
      date.disabled = !checkbox.checked;
      row.classList[checkbox.checked ? "add" : "remove"]("is-complete");
      updateSummary();
    };
    const renderResource = (row, payload) => {
      if (payload.resource !== undefined) {
        row.querySelector("[data-pass-resource]").value = payload.resource || "";
      }
    };
    const patchPass = async (position, body) => {
      const response = await fetchImpl(
        `/api/lectures/${lectureId}/passes/${position}`,
        {
          method: "PATCH",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": csrfToken(documentRef),
          },
          body: JSON.stringify(body),
          cache: "no-store",
        },
      );
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "Pass update failed.");
      return payload;
    };
    const ensureResourceOption = (name) => {
      documentRef.querySelectorAll("[data-pass-resource]").forEach((select) => {
        const exists = [...select.options].some((option) => (
          String(option.value).toLowerCase() === String(name).toLowerCase()
        ));
        if (!exists) {
          const option = documentRef.createElement("option");
          option.value = name;
          option.textContent = name;
          const other = [...select.options].find((option) => option.value === "Other");
          if (other) select.insertBefore(option, other);
          else select.append(option);
        }
      });
    };

    rows.forEach((row) => {
      const position = row.dataset.passPosition;
      const checkbox = row.querySelector("[data-pass-complete]");
      const date = row.querySelector("[data-pass-date]");
      const resource = row.querySelector("[data-pass-resource]");
      const custom = row.querySelector("[data-pass-resource-custom]");
      const customInput = row.querySelector("[data-pass-resource-name]");
      const addResource = row.querySelector("[data-add-pass-resource]");
      let savedCompletedOn = date.value;
      let savedResource = resource.value;
      const hideCustomResource = () => {
        if (!custom) return;
        custom.hidden = true;
        if (customInput) customInput.value = "";
      };
      const showCustomResource = () => {
        custom.hidden = false;
        customInput.focus();
      };
      if (resource.value === "Other") showCustomResource();

      checkbox.addEventListener("change", async () => {
        if (checkbox.disabled) return;
        const previousCompleted = !checkbox.checked;
        const previousCompletedOn = savedCompletedOn;
        const completedOn = checkbox.checked ? localDateValue() : null;
        if (checkbox.checked) {
          date.value = completedOn;
        }
        date.disabled = true;
        checkbox.disabled = true;
        updateSummary();
        try {
          const payload = await patchPass(
            position,
            checkbox.checked ? { completed_on: completedOn } : { completed: false },
          );
          renderCompletion(row, payload);
          savedCompletedOn = date.value;
          announce(`Pass ${position} saved.`);
        } catch (error) {
          checkbox.checked = previousCompleted;
          date.value = previousCompletedOn;
          date.disabled = !previousCompleted;
          updateSummary();
          announce(`Pass ${position} update failed: ${error.message}`);
        } finally {
          checkbox.disabled = false;
          updateSummary();
        }
      });

      date.addEventListener("change", async () => {
        if (!checkbox.checked || date.disabled) return;
        const previousCompletedOn = savedCompletedOn;
        checkbox.disabled = true;
        date.disabled = true;
        updateSummary();
        try {
          const payload = await patchPass(position, { completed_on: date.value });
          renderCompletion(row, payload);
          savedCompletedOn = date.value;
          announce(`Pass ${position} date saved.`);
        } catch (error) {
          date.value = previousCompletedOn;
          date.disabled = false;
          announce(`Pass ${position} date update failed: ${error.message}`);
        } finally {
          checkbox.disabled = false;
          date.disabled = !checkbox.checked;
          updateSummary();
        }
      });

      resource.addEventListener("change", async () => {
        if (resource.value === "Other") {
          showCustomResource();
          return;
        }
        hideCustomResource();
        resource.disabled = true;
        updateSummary();
        try {
          const payload = await patchPass(position, { resource: resource.value });
          renderResource(row, payload);
          savedResource = resource.value;
          announce(`Pass ${position} resource saved.`);
        } catch (error) {
          resource.value = savedResource;
          announce(`Pass ${position} resource update failed: ${error.message}`);
        } finally {
          resource.disabled = false;
          updateSummary();
        }
      });

      addResource?.addEventListener("click", async () => {
        const name = customInput.value.trim();
        if (!name) {
          announce(`Pass ${position} resource name is required.`);
          customInput.focus();
          return;
        }
        checkbox.disabled = true;
        resource.disabled = true;
        customInput.disabled = true;
        addResource.disabled = true;
        updateSummary();
        try {
          const payload = await patchPass(position, { resource: name });
          ensureResourceOption(payload.resource);
          renderResource(row, payload);
          savedResource = resource.value;
          hideCustomResource();
          announce(`Pass ${position} resource saved.`);
        } catch (error) {
          resource.value = savedResource;
          announce(`Pass ${position} resource update failed: ${error.message}`);
        } finally {
          checkbox.disabled = false;
          resource.disabled = false;
          customInput.disabled = false;
          addResource.disabled = false;
          updateSummary();
        }
      });
    });

    updateSummary();
    addPass?.addEventListener("click", async () => {
      if (addPass.disabled) return;
      addPass.disabled = true;
      try {
        const response = await fetchImpl(`/api/lectures/${lectureId}/passes`, {
          method: "POST",
          headers: { "X-CSRF-Token": csrfToken(documentRef) },
          cache: "no-store",
        });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.detail || "Pass could not be added.");
        root.location.reload();
      } catch (error) {
        updateSummary();
        announce(`Add pass failed: ${error.message}`);
      }
    });
  };

  const initialize = (documentRef, fetchImpl = root.fetch.bind(root)) => {
    const match = root.location.pathname.match(/^\/lectures\/(\d+)/);
    if (!match) return;
    const lectureId = match[1];
    try {
      const context = documentRef.querySelector("[data-lecture-context]");
      if (context) root.localStorage?.setItem("study-hub:recent-lecture", context.dataset.lectureContext);
    } catch (_) {
      // Lecture study controls remain usable when storage is unavailable.
    }
    initializePassTracker(documentRef, fetchImpl, lectureId);
  };

  const api = { csrfToken, initialize, localDateValue, runWhenReady };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root.document) {
    runWhenReady(
      root.document,
      () => initialize(root.document),
    );
  }
})(typeof globalThis === "undefined" ? this : globalThis);
