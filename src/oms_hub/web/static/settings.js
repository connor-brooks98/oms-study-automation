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

  const togglePassword = (input, button, label) => {
    const revealing = input.type === "password";
    input.type = revealing ? "text" : "password";
    button.textContent = revealing ? "Hide" : "Show";
    button.setAttribute("aria-label", `${revealing ? "Hide" : "Show"} ${label}`);
  };

  const testPresentation = (state) => {
    if (state === "testing") {
      return { label: "Testing…", className: "sh-pill--info" };
    }
    if (state === "connected") {
      return { label: "Connected", className: "sh-pill--ok" };
    }
    if (state === "failed") {
      return { label: "Connection failed", className: "sh-pill--err" };
    }
    return { label: "Not tested", className: "" };
  };

  const sourceLabels = {
    study_hub: "Study Hub issue",
    network: "Network issue",
    provider_authentication: "OpenAI key issue",
    provider_model: "OpenAI model issue",
    provider_request: "OpenAI request issue",
    provider_quota: "OpenAI quota issue",
    provider_service: "OpenAI service issue",
  };

  const diagnosticLines = (diagnostic, correlationId) => {
    if (!diagnostic) return [];
    const lines = [
      sourceLabels[diagnostic.source] || "Connection issue",
      diagnostic.message,
    ];
    if (diagnostic.http_status) lines.push(`HTTP ${diagnostic.http_status}`);
    if (diagnostic.next_action) lines.push(diagnostic.next_action);
    if (correlationId) lines.push(`Study Hub reference: ${correlationId}`);
    return lines;
  };

  const postJson = async (fetchImpl, url, body, token, method = "POST") => {
    const response = await fetchImpl(url, {
      method,
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": token,
      },
      body: JSON.stringify(body),
      cache: "no-store",
    });
    let payload;
    try {
      payload = await response.json();
    } catch {
      payload = {};
    }
    if (!response.ok) {
      throw new Error(payload.detail || "Study Hub rejected the request.");
    }
    return payload;
  };

  const getJson = async (fetchImpl, url) => {
    const response = await fetchImpl(url, {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    let payload;
    try {
      payload = await response.json();
    } catch {
      payload = {};
    }
    if (!response.ok) {
      throw new Error(payload.detail || "Study Hub rejected the request.");
    }
    return payload;
  };

  const CUSTOM_MODEL_VALUE = "__custom__";

  const modelOptionValues = (models, currentModel) => {
    const list = Array.isArray(models) ? models.map((model) => String(model)) : [];
    const unique = [...new Set(list)];
    const current = String(currentModel || "").trim();
    if (current && !unique.includes(current)) {
      return [current, ...unique];
    }
    return unique;
  };

  const syncCustomModelVisibility = (select, customInput) => {
    const hidden = select.value !== CUSTOM_MODEL_VALUE;
    customInput.hidden = hidden;
    Array.from(customInput.labels || []).forEach((label) => { label.hidden = hidden; });
  };

  const populateModelSelect = (documentRef, select, customInput, models, currentModel) => {
    const values = modelOptionValues(models, currentModel);
    select.replaceChildren();
    values.forEach((value) => {
      const option = documentRef.createElement("option");
      option.value = value;
      option.textContent = value;
      select.append(option);
    });
    const customOption = documentRef.createElement("option");
    customOption.value = CUSTOM_MODEL_VALUE;
    customOption.textContent = "Custom model ID…";
    select.append(customOption);

    const current = String(currentModel || "").trim();
    if (current && values.includes(current)) {
      select.value = current;
    } else if (values.length) {
      select.value = values[0];
    } else {
      select.value = CUSTOM_MODEL_VALUE;
      customInput.value = current;
    }
    syncCustomModelVisibility(select, customInput);
  };

  const resolvedModelValue = (select, customInput) => (
    select.value === CUSTOM_MODEL_VALUE ? customInput.value.trim() : select.value
  );

  const setTestState = (button, state, statusBadge) => {
    const presentation = testPresentation(state);
    button.textContent = state === "testing" ? presentation.label : "Test connection";
    if (statusBadge) {
      statusBadge.textContent = presentation.label;
      statusBadge.classList.remove("sh-pill--info", "sh-pill--ok", "sh-pill--err");
      if (presentation.className) statusBadge.classList.add(presentation.className);
      statusBadge.classList.toggle("sh-pill--ok", state === "connected");
      statusBadge.classList.toggle("sh-pill--err", state === "failed");
      statusBadge.classList.toggle("sh-pill--info", state === "testing");
    }
  };

  const renderDiagnostic = (container, diagnostic, correlationId) => {
    container.replaceChildren();
    const lines = diagnosticLines(diagnostic, correlationId);
    lines.forEach((line, index) => {
      const paragraph = container.ownerDocument.createElement("p");
      paragraph.textContent = line;
      if (index === 0) paragraph.className = "diagnostic-title";
      container.append(paragraph);
    });
    container.hidden = lines.length === 0;
  };

  const runWhenReady = (documentRef, callback) => {
    if (documentRef.readyState === "loading") {
      documentRef.addEventListener("DOMContentLoaded", callback, { once: true });
      return;
    }
    callback();
  };

  const initializeOpenAI = (documentRef, fetchImpl, token) => {
    const card = documentRef.querySelector("[data-provider-card]");
    if (!card) return;
    const credential = card.querySelector("[data-credential-input]");
    const toggle = card.querySelector("[data-toggle-password]");
    const configured = card.querySelector("[data-configured-state]");
    const message = card.querySelector("[data-provider-message]");
    const diagnostic = card.querySelector("[data-diagnostic]");
    const testButton = card.querySelector("[data-test-connection]");
    const connectionState = card.querySelector("[data-connection-state]");
    const model = card.querySelector("[data-model-select]");
    const customModel = card.querySelector("[data-model-custom]");
    const initialModel = model.value;
    let fetchedModels = [];

    const refreshModelOptions = (currentModel) => {
      populateModelSelect(documentRef, model, customModel, fetchedModels, currentModel);
    };
    const resetTest = () => {
      setTestState(testButton, "neutral", connectionState);
      renderDiagnostic(diagnostic, null, null);
    };

    model.addEventListener("change", () => syncCustomModelVisibility(model, customModel));
    void getJson(fetchImpl, "/api/settings/openai/models")
      .then((result) => {
        fetchedModels = Array.isArray(result.models) ? result.models : [];
        refreshModelOptions(initialModel);
      })
      .catch(() => refreshModelOptions(initialModel));

    toggle.addEventListener("click", () => togglePassword(credential, toggle, "OpenAI API key"));

    card.querySelector("[data-save-credential]").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      message.textContent = "Saving key…";
      try {
        const result = await postJson(
          fetchImpl, "/settings/openai/credential", { credential: credential.value }, token(),
        );
        credential.value = "";
        credential.type = "password";
        toggle.textContent = "Show";
        configured.textContent = result.configured ? "Key saved" : "No key saved";
        configured.classList.toggle("sh-pill--ok", result.configured);
        message.textContent = result.configured ? "Key saved to the keychain." : "No key is saved.";
        resetTest();
      } catch (error) {
        message.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });

    card.querySelector("[data-save-model]").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      message.textContent = "Saving model…";
      try {
        const result = await postJson(
          fetchImpl,
          "/settings/openai/model",
          { model: resolvedModelValue(model, customModel) },
          token(),
        );
        refreshModelOptions(result.model);
        message.textContent = "Model saved.";
        resetTest();
      } catch (error) {
        message.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });

    testButton.addEventListener("click", async () => {
      testButton.disabled = true;
      setTestState(testButton, "testing", connectionState);
      message.textContent = "Testing the selected model with a small request…";
      renderDiagnostic(diagnostic, null, null);
      try {
        const result = await postJson(fetchImpl, "/settings/openai/test", {}, token());
        setTestState(testButton, result.state, connectionState);
        message.textContent = result.state === "connected"
          ? "OpenAI key and model are ready."
          : "The connection test found a problem.";
        renderDiagnostic(diagnostic, result.diagnostic, result.correlation_id);
      } catch (error) {
        setTestState(testButton, "failed", connectionState);
        message.textContent = error.message;
      } finally {
        testButton.disabled = false;
      }
    });
  };

  const promptSavedMessage = (result) => (
    result.changed
      ? `Saved as version ${result.version}. New transcripts use it.`
      : `No changes. Version ${result.version} is current.`
  );

  const initializePrompt = (documentRef, fetchImpl, token) => {
    const card = documentRef.querySelector("[data-prompt-card]");
    if (!card) return;
    const text = card.querySelector("[data-prompt-text]");
    const status = card.querySelector("[data-prompt-status]");
    const message = card.querySelector("[data-prompt-message]");
    const save = card.querySelector("[data-save-prompt]");
    text.addEventListener("input", () => { message.textContent = "Unsaved changes."; });
    save.addEventListener("click", async () => {
      save.disabled = true;
      message.textContent = "Saving prompt…";
      try {
        const result = await postJson(
          fetchImpl, "/settings/transcript-prompt", { text: text.value }, token(),
        );
        status.textContent = `Version ${result.version} · saved`;
        message.textContent = promptSavedMessage(result);
      } catch (error) {
        message.textContent = error.message;
      } finally {
        save.disabled = false;
      }
    });
  };

  const initialize = (documentRef, fetchImpl) => {
    const token = () => csrfToken(documentRef);
    initializeOpenAI(documentRef, fetchImpl, token);
    initializePrompt(documentRef, fetchImpl, token);
  };

  const api = {
    csrfToken,
    diagnosticLines,
    getJson,
    initialize,
    modelOptionValues,
    populateModelSelect,
    postJson,
    promptSavedMessage,
    resolvedModelValue,
    runWhenReady,
    setTestState,
    syncCustomModelVisibility,
    testPresentation,
    togglePassword,
    CUSTOM_MODEL_VALUE,
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root.document) {
    runWhenReady(root.document, () => {
      initialize(root.document, root.fetch.bind(root));
    });
  }
})(typeof globalThis === "undefined" ? this : globalThis);
