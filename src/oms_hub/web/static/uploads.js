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

  const formatLecture = (warning) => {
    const number = String(warning.lecture_number).padStart(2, "0");
    return `${warning.subject} Lecture ${number} · ${warning.topic}`;
  };

  const nextConfirmation = (batch) => batch.items.find(
    (item) => item.state === "awaiting_confirmation"
      && item.duplicate_warning,
  ) || null;

  const freezeManifest = (files, createId = () => crypto.randomUUID()) => (
    Object.freeze(Array.from(files, (file) => Object.freeze({
      file,
      slotId: createId(),
      filename: file.name,
      size: file.size,
    })))
  );

  const defaultFileKind = (filename, preferred = "") => preferred || (
    /\.(txt|md)$/i.test(filename) ? "transcripts" : "slides"
  );

  // Keep each role in the existing atomic manifest lifecycle.
  const groupFilesByKind = (files, roles) => ["slides", "transcripts"]
    .map((kind) => ({ kind, files: files.filter((file) => roles.get(file) === kind) }))
    .filter((group) => group.files.length);

  const batchIsTerminal = (batch) => batch.lifecycle === "terminal";

  const selectionIsLocked = (activeSubmission) => Boolean(activeSubmission);

  const fileKey = (file) => `${file.name}:${file.size}:${file.lastModified}`;

  const appendUniqueFiles = (current, incoming) => {
    const known = new Set(current.map(fileKey));
    return current.concat(Array.from(incoming).filter((file) => !known.has(fileKey(file))));
  };

  const removeFileAt = (files, index) => (
    files.filter((_file, itemIndex) => itemIndex !== index)
  );

  const itemErrorText = (item) => item.error || "";

  const rejectionDetail = (payload, fallback) => {
    if (payload?.detail) return payload.detail;
    if (Array.isArray(payload?.errors)) {
      return payload.errors.map((error) => (
        `${error.filename || "Upload"}: ${error.detail || "rejected"}`
      )).join(" ");
    }
    return fallback;
  };

  const requestWithTimeout = async (
    fetchImpl,
    url,
    options = {},
    timeoutMs = 120000,
  ) => {
    const controller = new AbortController();
    const external = options.signal;
    if (external?.aborted) {
      throw new DOMException("Cancelled", "AbortError");
    }
    const cancel = () => controller.abort();
    external?.addEventListener("abort", cancel, { once: true });
    let timedOut = false;
    const timer = root.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
    try {
      return await fetchImpl(url, { ...options, signal: controller.signal });
    } catch (error) {
      if (timedOut) throw new Error("Upload request timed out.");
      throw error;
    } finally {
      root.clearTimeout(timer);
      external?.removeEventListener("abort", cancel);
    }
  };

  const createDecisionWait = (signal, deadline = Infinity) => {
    let resume;
    const promise = new Promise((resolve, reject) => {
      let timer = null;
      let settled = false;
      const settle = (callback, value) => {
        if (settled) return;
        settled = true;
        signal.removeEventListener("abort", abort);
        if (timer !== null) root.clearTimeout(timer);
        callback(value);
      };
      const abort = () => settle(
        reject, new DOMException("Cancelled", "AbortError"),
      );
      if (signal.aborted) {
        abort();
        return;
      }
      resume = () => settle(resolve);
      signal.addEventListener("abort", abort, { once: true });
      if (Number.isFinite(deadline)) {
        const remaining = deadline - Date.now();
        if (remaining <= 0) {
          settle(reject, new Error("Upload status timed out before a terminal result."));
        } else {
          timer = root.setTimeout(() => {
            settle(reject, new Error("Upload status timed out before a terminal result."));
          }, remaining);
        }
      }
    });
    return { promise, resume: () => resume?.() };
  };

  const chunkFinalizeUrl = (sessionId, lectureId) => (
    `/api/upload-chunks/${encodeURIComponent(sessionId)}/finalize${
      lectureId ? `?lecture_id=${encodeURIComponent(lectureId)}` : ""
    }`
  );

  const postDecision = async (
    fetchImpl,
    itemId,
    decision,
    token,
    signal,
    timeoutMs = 120000,
  ) => {
    const response = await requestWithTimeout(
      fetchImpl,
      `/api/upload-items/${encodeURIComponent(itemId)}/${decision}`,
      {
        method: "POST",
        headers: { "X-CSRF-Token": token },
        cache: "no-store",
        signal,
      },
      timeoutMs,
    );
    const payload = response.status === 204 ? {} : await response.json();
    if (!response.ok) {
      throw new Error(payload.detail || "Study Hub rejected the decision.");
    }
    return payload;
  };

  const handleDecisionDialogCancel = (event, activeSubmission) => {
    event.preventDefault();
    if (activeSubmission) activeSubmission.controller.abort();
  };

  const cancelManifest = async (fetchImpl, manifestId, headers, signal) => {
    const response = await requestWithTimeout(
      fetchImpl,
      `/api/upload-manifests/${encodeURIComponent(manifestId)}`,
      { method: "DELETE", headers, keepalive: true, signal },
      5000,
    );
    const payload = response.status === 204 ? {} : await response.json();
    if (response.status === 409 && payload.batch_id) {
      return { finalized: true, batchId: payload.batch_id };
    }
    if (response.status === 409) return { finalized: false, finalizing: true };
    if (!response.ok) throw new Error("Upload cancellation could not be confirmed.");
    return { finalized: false, batchId: null };
  };

  const pollUntilTerminal = async (
    readBatch,
    render,
    signal,
    deadline,
    onAwaiting = async () => false,
    sleep = (delay) => new Promise((resolve) => root.setTimeout(resolve, delay)),
  ) => {
    let delay = 750;
    while (Date.now() < deadline) {
      if (signal.aborted) throw new DOMException("Cancelled", "AbortError");
      const batch = await readBatch(signal);
      render(batch);
      if (batchIsTerminal(batch)) return batch;
      if (await onAwaiting(batch)) {
        delay = 750;
        continue;
      }
      await sleep(delay);
      delay = Math.min(delay * 1.7, 8000);
    }
    throw new Error("Upload status timed out before a terminal result.");
  };

  const reconcileFinalizedBatch = async (
    poll,
    batchId,
    timeoutMs = 120000,
    onController = () => {},
  ) => {
    const controller = new AbortController();
    onController(controller);
    let timedOut = false;
    const timer = root.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
    try {
      return await poll(batchId, controller.signal, Date.now() + timeoutMs);
    } catch (error) {
      if (timedOut) {
        throw new Error("Upload status timed out before a terminal result.");
      }
      throw error;
    } finally {
      root.clearTimeout(timer);
      onController(null);
    }
  };

  const isDefinitiveFinalizationRejection = (status) => (
    Number.isInteger(status) && status >= 400 && status < 500
  );

  const reconcileAmbiguousFinalization = async (
    fetchImpl,
    manifestId,
    headers,
    poll,
    timeoutMs = 120000,
    onController = () => {},
    sleep = (delay) => new Promise((resolve) => root.setTimeout(resolve, delay)),
  ) => {
    const controller = new AbortController();
    onController(controller);
    const deadline = Date.now() + timeoutMs;
    try {
      while (Date.now() < deadline) {
        const outcome = await cancelManifest(
          fetchImpl, manifestId, headers, controller.signal,
        );
        if (outcome.finalized) {
          await poll(outcome.batchId, controller.signal, deadline);
          return outcome;
        }
        if (!outcome.finalizing) return outcome;
        await sleep(250);
      }
      throw new Error("Upload finalization outcome timed out.");
    } finally {
      onController(null);
    }
  };

  const cancellationOwner = (activeSubmission, recoveryController) => (
    recoveryController ? { controller: recoveryController } : activeSubmission
  );

  const cancelActiveSubmission = (activeSubmission, recoveryController) => {
    cancellationOwner(activeSubmission, recoveryController)?.controller.abort();
  };

  const waitForDecision = async (signal, deadline, setResume, onRejected) => {
    const decision = createDecisionWait(signal, deadline);
    setResume(decision.resume);
    try {
      await decision.promise;
    } catch (error) {
      onRejected();
      throw error;
    } finally {
      setResume(null);
    }
  };

  const initialize = (documentRef, fetchImpl) => {
    const form = documentRef.querySelector("[data-upload-form]");
    if (!form) return;

    const input = form.querySelector("#upload-files");
    const browse = form.querySelector(".upload-browse");
    const zone = form.querySelector("[data-drop-zone]");
    const selected = form.querySelector("[data-selected-files]");
    const status = documentRef.querySelector("[data-upload-status]");
    const items = documentRef.querySelector("[data-upload-items]");
    const progressWrap = documentRef.querySelector("[data-progress-wrap]");
    const progressBar = documentRef.querySelector("[data-progress-bar]");
    const submit = form.querySelector(".upload-submit");
    let kind = "slides";
    let lectureId = "";
    const picker = form.querySelector("[data-lecture-picker]");
    const roles = new Map();
    const completedItems = new Map();
    const dialog = documentRef.querySelector("[data-duplicate-dialog]");
    const dialogLecture = dialog?.querySelector("[data-duplicate-lecture]");
    const dialogError = dialog?.querySelector("[data-duplicate-error]");
    const confirmButton = dialog?.querySelector("[data-confirm-duplicate]");
    const discardButton = dialog?.querySelector("[data-discard-duplicate]");
    const cancelButton = dialog?.querySelector("[data-cancel-duplicate]");
    const chunkThreshold = 8 * 1024 * 1024;
    const chunkSize = 5 * 1024 * 1024;
    let chosenFiles = [];
    let pausedItem = null;
    let pausedBatchId = null;
    let resumeDecision = null;
    let decisionSignal = null;
    let recoveryController = null;
    let activeSubmission = null;

    const csrfHeaders = (headers = {}) => ({
      ...headers,
      "X-CSRF-Token": csrfToken(documentRef),
    });

    const formatBytes = (bytes) => {
      if (bytes < 1024 * 1024) return `${Math.ceil(bytes / 1024)} KB`;
      return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
    };

    const showFiles = (files) => {
      if (selectionIsLocked(activeSubmission)) return;
      chosenFiles = appendUniqueFiles(chosenFiles, files);
      input.value = ""; // permits selecting the same file again after removal
      selected.replaceChildren();
      chosenFiles.forEach((file, index) => {
        if (!roles.has(file)) roles.set(file, defaultFileKind(file.name, form.dataset.defaultKind));
        const row = documentRef.createElement("div");
        row.className = "selected-file";
        const name = documentRef.createElement("span");
        const size = documentRef.createElement("span");
        const remove = documentRef.createElement("button");
        const role = documentRef.createElement("select");
        role.className = "sh-select selected-file-role";
        role.setAttribute("aria-label", `Use ${file.name} as`);
        for (const [value, label] of [["slides", "Lecture material"], ["transcripts", "Transcript"]]) {
          const option = documentRef.createElement("option");
          option.value = value;
          option.textContent = label;
          role.append(option);
        }
        role.value = roles.get(file);
        role.addEventListener("change", () => roles.set(file, role.value));
        name.textContent = file.name;
        name.className = "selected-file-name";
        size.textContent = formatBytes(file.size);
        size.className = "selected-file-size";
        remove.type = "button";
        remove.className = "button secondary sh-btn sh-btn--secondary";
        remove.setAttribute("aria-label", `Remove ${file.name}`);
        remove.textContent = "Remove";
        remove.addEventListener("click", () => {
          if (selectionIsLocked(activeSubmission)) return;
          roles.delete(file);
          chosenFiles = removeFileAt(chosenFiles, index);
          showFiles([]);
        });
        row.append(name, size, role, remove);
        selected.append(row);
      });
      status.textContent = chosenFiles.length
        ? `${chosenFiles.length} file${chosenFiles.length === 1 ? "" : "s"} ready.`
        : "Ready for files.";
    };

    const retireSubmittedFiles = () => {
      const submitted = new Set((activeSubmission?.snapshot || []).map((slot) => slot.file));
      chosenFiles = chosenFiles.filter((file) => !submitted.has(file));
      submitted.forEach((file) => roles.delete(file));
    };

    const setProgress = (value) => {
      const normalized = Math.max(0, Math.min(100, value));
      progressWrap.hidden = false;
      progressBar.value = normalized;
      progressBar.textContent = `${Math.round(normalized)}%`;
    };

    const itemStateLabel = (item) => {
      if (
        item.state === "complete"
        && (item.evidence || []).includes(
          "Exact transcript already processed",
        )
      ) {
        return "Already processed · no API request made";
      }
      if (item.state === "awaiting_confirmation") {
        return "Waiting for your decision";
      }
      return item.state.replaceAll("_", " ");
    };

    const renderBatch = (batch) => {
      items.replaceChildren();
      batch.items.forEach((item) => completedItems.set(item.id, item));
      completedItems.forEach((item) => {
        const row = documentRef.createElement("li");
        const name = documentRef.createElement("span");
        const state = documentRef.createElement("span");
        name.textContent = item.original_filename;
        state.textContent = itemStateLabel(item);
        row.append(name, state);
        if (itemErrorText(item)) {
          const error = documentRef.createElement("span");
          error.className = "upload-item-error";
          error.textContent = itemErrorText(item);
          row.append(error);
        }
        if (item.can_delete_upload || item.cleanup_pending) {
          const remove = documentRef.createElement("button");
          remove.type = "button";
          remove.className = "sh-btn sh-btn--danger";
          remove.textContent = item.cleanup_pending ? "Retry file cleanup" : "Delete upload";
          remove.addEventListener("click", async () => {
            remove.disabled = true;
            try {
              const result = await root.StudyHubUploads.runDelete(documentRef, remove, item, fetchImpl);
              if (!result) return;
              completedItems.set(item.id, {
                ...item, state: result.state, can_delete_upload: false,
                cleanup_pending: result.cleanup_pending,
                error: result.cleanup_pending ? result.message : null,
              });
              renderBatch({ ...batch, items: [] });
            } catch (error) {
              state.textContent = error.message || "Could not delete upload.";
            } finally {
              remove.disabled = false;
            }
          });
          row.append(remove);
        } else if (item.state === "quarantined") {
          const recovery = documentRef.createElement("a");
          recovery.href = item.lecture_id ? `/lectures/${item.lecture_id}` : "/processes#unmatched";
          recovery.textContent = item.lecture_id ? "Review lecture materials" : "Review upload";
          row.append(recovery);
        }
        items.append(row);
      });
      status.textContent = `Batch ${batch.outcome.replaceAll("_", " ")}.`;
    };

    const showConfirmation = (batch, batchId) => {
      if (!dialog) return false;
      const pending = nextConfirmation(batch);
      if (!pending) return false;
      pausedItem = pending;
      pausedBatchId = batchId;
      dialogLecture.textContent = formatLecture(pending.duplicate_warning);
      dialogError.textContent = "";
      if (!dialog.open) dialog.showModal();
      (cancelButton || discardButton).focus();
      return true;
    };

    const clearPausedDecision = () => {
      if (dialog?.open) dialog.close();
      pausedItem = null;
      pausedBatchId = null;
      resumeDecision = null;
      decisionSignal = null;
    };

    const fetchWithTimeout = (url, options = {}, timeoutMs = 120000) => (
      requestWithTimeout(fetchImpl, url, options, timeoutMs)
    );

    const pollBatch = (batchId, signal, deadline) => pollUntilTerminal(
      async (pollSignal) => {
        const response = await fetchWithTimeout(`/api/upload-batches/${batchId}`, {
          headers: { Accept: "application/json" },
          cache: "no-store",
          signal: pollSignal,
        });
        if (!response.ok) throw new Error("Could not read upload status.");
        return response.json();
      },
      renderBatch,
      signal,
      deadline,
      async (batch) => {
        if (showConfirmation(batch, batchId)) {
          decisionSignal = signal;
          try {
            await waitForDecision(
              signal,
              deadline,
              (resume) => { resumeDecision = resume; },
              clearPausedDecision,
            );
          } finally {
            decisionSignal = null;
          }
          return true;
        }
        return false;
      },
    );

    const multipartUpload = (manifestId, slots, signal) => new Promise((resolve, reject) => {
      const body = new FormData();
      slots.forEach((slot) => {
        body.append("files", slot.file);
        body.append("slot_ids", slot.slotId);
      });
      body.append("manifest_id", manifestId);
      if (lectureId) body.append("lecture_id", lectureId);
      const request = new XMLHttpRequest();
      request.open("POST", `/uploads/${kind}`);
      request.setRequestHeader(
        "X-CSRF-Token",
        csrfToken(documentRef),
      );
      request.responseType = "json";
      request.timeout = 120000;
      const abort = () => request.abort();
      signal.addEventListener("abort", abort, { once: true });
      request.upload.addEventListener("progress", (event) => {
        if (event.lengthComputable) {
          setProgress((event.loaded / event.total) * 100);
        }
      });
      request.addEventListener("load", () => {
        if (request.status >= 200 && request.status < 300) {
          resolve(request.response);
        } else {
          reject(
            new Error(
              rejectionDetail(request.response, "Upload was rejected."),
            ),
          );
        }
      });
      request.addEventListener(
        "error",
        () => reject(new Error("Upload connection failed.")),
      );
      request.addEventListener(
        "abort",
        () => reject(new DOMException("Cancelled", "AbortError")),
      );
      request.addEventListener(
        "timeout",
        () => reject(new Error("Upload request timed out.")),
      );
      request.send(body);
    });

    const sha256 = async (file) => {
      const digest = await crypto.subtle.digest(
        "SHA-256",
        await file.arrayBuffer(),
      );
      return Array.from(new Uint8Array(digest))
        .map((byte) => byte.toString(16).padStart(2, "0"))
        .join("");
    };

    const chunkUpload = async (manifestId, slot, signal) => {
      const file = slot.file;
      const created = await fetchWithTimeout("/api/upload-chunks", {
        method: "POST",
        headers: csrfHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          kind,
          filename: file.name,
          total_size: file.size,
          sha256: await sha256(file),
          manifest_id: manifestId,
          slot_id: slot.slotId,
        }),
        signal,
      });
      if (!created.ok) {
        throw new Error(
          (await created.json()).detail || "Upload could not start.",
        );
      }
      const session = await created.json();
      let offset = 0;
      while (offset < file.size) {
        const chunk = file.slice(offset, offset + chunkSize);
        const response = await fetchWithTimeout(
          `/api/upload-chunks/${session.session_id}?offset=${offset}`,
          { method: "PUT", headers: csrfHeaders(), body: chunk, signal },
        );
        if (!response.ok) {
          throw new Error(
            (await response.json()).detail || "A file chunk failed.",
          );
        }
        offset = (await response.json()).received;
        setProgress((offset / file.size) * 100);
      }
      const finalized = await fetchWithTimeout(
        chunkFinalizeUrl(session.session_id, lectureId),
        { method: "POST", headers: csrfHeaders(), signal },
      );
      if (!finalized.ok) {
        throw new Error(
          (await finalized.json()).detail || "Upload could not finish.",
        );
      }
      return finalized.json();
    };

    const createManifest = async (slots, signal) => {
      const files = [];
      for (const slot of slots) {
        files.push({
          slot_id: slot.slotId,
          filename: slot.filename,
          size_bytes: slot.size,
          sha256: await sha256(slot.file),
        });
      }
      const response = await fetchWithTimeout("/api/upload-manifests", {
        method: "POST",
        headers: csrfHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ kind, lecture_id: lectureId || null, files }),
        signal,
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(rejectionDetail(payload, "Upload could not start."));
      return payload.manifest_id;
    };

    browse.addEventListener("click", () => {
      if (!selectionIsLocked(activeSubmission)) input.click();
    });
    input.addEventListener("change", () => showFiles(input.files));
    ["dragenter", "dragover"].forEach((name) => {
      zone.addEventListener(name, (event) => {
        event.preventDefault();
        zone.classList.add("is-dragging");
      });
    });
    ["dragleave", "drop"].forEach((name) => {
      zone.addEventListener(name, (event) => {
        event.preventDefault();
        zone.classList.remove("is-dragging");
      });
    });
    zone.addEventListener("drop", (event) => {
      if (selectionIsLocked(activeSubmission)) return;
      showFiles(event.dataTransfer.files);
    });

    if (dialog) {
      cancelButton?.addEventListener("click", () => {
        cancelActiveSubmission(activeSubmission, recoveryController);
      });
      dialog.addEventListener("cancel", (event) => {
        handleDecisionDialogCancel(
          event,
          cancellationOwner(activeSubmission, recoveryController),
        );
      });
      dialog.addEventListener("click", (event) => {
        if (event.target === dialog) event.preventDefault();
      });

      const decide = async (decision) => {
        if (!pausedItem || !pausedBatchId) return;
        confirmButton.disabled = true;
        discardButton.disabled = true;
        if (cancelButton) cancelButton.disabled = true;
        dialogError.textContent = "";
        try {
          await postDecision(
            fetchImpl,
            pausedItem.id,
            decision,
            csrfToken(documentRef),
            decisionSignal || activeSubmission?.controller.signal,
          );
          const resume = resumeDecision;
          pausedItem = null;
          pausedBatchId = null;
          resumeDecision = null;
          dialog.close();
          if (resume) resume();
        } catch (error) {
          dialogError.textContent = error instanceof Error
            ? error.message
            : "Study Hub could not save your decision.";
        } finally {
          confirmButton.disabled = false;
          discardButton.disabled = false;
          if (cancelButton) cancelButton.disabled = false;
        }
      };

      confirmButton.addEventListener(
        "click",
        () => decide("confirm"),
      );
      discardButton.addEventListener(
        "click",
        () => decide("discard"),
      );
    }

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (activeSubmission) {
        cancelActiveSubmission(activeSubmission, recoveryController);
        return;
      }
      if (!chosenFiles.length) {
        status.textContent = "Choose at least one file.";
        input.focus();
        return;
      }
      const invalid = chosenFiles.find((file) => !/\.(pptx|pdf|docx|txt|md|rtf|ppt|pps|ppsx|doc|odt)$/i.test(file.name) || !file.size || file.size > 100 * 1024 * 1024);
      if (invalid) {
        status.textContent = `${invalid.name}: choose a supported, nonempty file up to 100 MB.`;
        return;
      }
      const groups = groupFilesByKind(chosenFiles, roles).map((group) => ({
        kind: group.kind, snapshot: freezeManifest(group.files),
      }));
      lectureId = picker?.lecturePicker?.getValues()[0] || "";
      picker?.lecturePicker?.setDisabled(true);
      selected.querySelectorAll("button, select").forEach((element) => { element.disabled = true; });
      const controller = new AbortController();
      const deadline = Date.now() + (20 * 60 * 1000);
      activeSubmission = {
        controller, manifestId: null, finalizeStarted: false, definitiveFinalizationRejection: false,
      };
      input.disabled = true;
      browse.disabled = true;
      zone.setAttribute("aria-disabled", "true");
      submit.textContent = "Cancel upload";
      status.textContent = "Uploading files…";
      completedItems.clear();
      items.replaceChildren();
      try {
        for (const group of groups) {
        controller.signal.throwIfAborted();
        kind = group.kind;
        const snapshot = group.snapshot;
        Object.assign(activeSubmission, { snapshot, manifestId: null, finalizeStarted: false, definitiveFinalizationRejection: false });
        const manifestId = await createManifest(snapshot, controller.signal);
        activeSubmission.manifestId = manifestId;
        const small = snapshot.filter((slot) => slot.size <= chunkThreshold);
        const large = snapshot.filter((slot) => slot.size > chunkThreshold);
        if (small.length) await multipartUpload(manifestId, small, controller.signal);
        for (const slot of large) {
          status.textContent = `Uploading ${slot.filename}…`;
          await chunkUpload(manifestId, slot, controller.signal);
        }
        activeSubmission.finalizeStarted = true;
        const finalized = await fetchWithTimeout(
          `/api/upload-manifests/${encodeURIComponent(manifestId)}/finalize`,
          { method: "POST", headers: csrfHeaders(), signal: controller.signal },
        );
        const result = await finalized.json();
        if (!finalized.ok) {
          activeSubmission.definitiveFinalizationRejection = isDefinitiveFinalizationRejection(
            finalized.status,
          );
          throw new Error(rejectionDetail(result, "Upload was rejected."));
        }
        retireSubmittedFiles();
        setProgress(100);
        await pollBatch(result.batch_id, controller.signal, deadline);
        }
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") {
          const manifestId = activeSubmission?.manifestId;
          if (manifestId) {
            try {
              const cancelled = await reconcileAmbiguousFinalization(
                fetchImpl,
                manifestId,
                csrfHeaders(),
                pollBatch,
                120000,
                (controller) => { recoveryController = controller; },
              );
              if (cancelled.finalized) {
                retireSubmittedFiles();
                clearPausedDecision();
                status.textContent = "Upload was already finalized.";
                return;
              }
            } catch (_cancelError) {
              clearPausedDecision();
              status.textContent = "Upload cancellation could not be confirmed.";
              return;
            }
          }
          clearPausedDecision();
          status.textContent = "Upload cancelled.";
        } else {
          if (
            activeSubmission?.finalizeStarted
            && !activeSubmission.definitiveFinalizationRejection
            && activeSubmission?.manifestId
          ) {
            try {
              const outcome = await reconcileAmbiguousFinalization(
                fetchImpl,
                activeSubmission.manifestId,
                csrfHeaders(),
                pollBatch,
                120000,
                (controller) => { recoveryController = controller; },
              );
              if (outcome.finalized) {
                retireSubmittedFiles();
                clearPausedDecision();
                status.textContent = "Upload was already finalized.";
                return;
              }
            } catch (_reconcileError) {
              clearPausedDecision();
              status.textContent = "Upload finalization outcome could not be confirmed.";
              return;
            }
          }
          clearPausedDecision();
          status.textContent = error instanceof Error
            ? error.message
            : "Upload failed.";
        }
      } finally {
        activeSubmission = null;
        input.disabled = false;
        browse.disabled = false;
        zone.removeAttribute("aria-disabled");
        submit.textContent = "Upload files";
        picker?.lecturePicker?.setDisabled(false);
        const finalStatus = status.textContent;
        showFiles([]);
        status.textContent = finalStatus + (chosenFiles.length ? ` ${chosenFiles.length} file(s) remain selected.` : "");
      }
    });
  };

  const api = {
    defaultFileKind,
    groupFilesByKind,
    appendUniqueFiles,
    chunkFinalizeUrl,
    csrfToken,
    batchIsTerminal,
    createDecisionWait,
    handleDecisionDialogCancel,
    cancelManifest,
    reconcileFinalizedBatch,
    reconcileAmbiguousFinalization,
    isDefinitiveFinalizationRejection,
    cancellationOwner,
    cancelActiveSubmission,
    pollUntilTerminal,
    waitForDecision,
    freezeManifest,
    itemErrorText,
    rejectionDetail,
    requestWithTimeout,
    removeFileAt,
    selectionIsLocked,
    formatLecture,
    initialize,
    nextConfirmation,
    postDecision,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root.document) {
    root.document.addEventListener("DOMContentLoaded", () => {
      initialize(root.document, root.fetch.bind(root));
    });
  }
})(typeof globalThis === "undefined" ? this : globalThis);
