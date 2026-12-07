const test = require("node:test");
const assert = require("node:assert/strict");

const settings = require("../../src/oms_hub/web/static/settings.js");

test("password toggle reveals only the current input", () => {
  const input = { type: "password" };
  const button = {
    textContent: "",
    attributes: {},
    setAttribute(name, value) {
      this.attributes[name] = value;
    },
  };

  settings.togglePassword(input, button, "OpenAI");
  assert.equal(input.type, "text");
  assert.equal(button.textContent, "Hide");
  assert.equal(button.attributes["aria-label"], "Hide OpenAI");

  settings.togglePassword(input, button, "OpenAI");
  assert.equal(input.type, "password");
  assert.equal(button.textContent, "Show");
});

test("test states use semantic pill modifiers", () => {
  assert.deepEqual(settings.testPresentation("testing"), {
    label: "Testing…",
    className: "sh-pill--info",
  });
  assert.deepEqual(settings.testPresentation("connected"), {
    label: "Connected",
    className: "sh-pill--ok",
  });
  assert.deepEqual(settings.testPresentation("failed"), {
    label: "Connection failed",
    className: "sh-pill--err",
  });
  assert.deepEqual(settings.testPresentation("neutral"), {
    label: "Not tested",
    className: "",
  });
});

test("connection state recolors only the status pill", () => {
  const changes = [];
  const button = {
    textContent: "",
    classList: { add() {}, remove() {} },
  };
  const statusBadge = {
    textContent: "",
    classList: {
      add(name) { changes.push(`add:${name}`); },
      remove(...names) { changes.push(`remove:${names.join(",")}`); },
      toggle(name, active) { changes.push(`toggle:${name}:${active}`); },
    },
  };

  settings.setTestState(button, "connected", statusBadge);

  assert.equal(button.textContent, "Test connection");
  assert.equal(statusBadge.textContent, "Connected");
  assert.ok(changes.includes("add:sh-pill--ok"));
  assert.equal(changes.some((change) => change.includes("is-connected")), false);
});

test("postJson sends CSRF protection and never puts a credential in the URL", async () => {
  let captured;
  const fakeFetch = async (url, options) => {
    captured = { url, options };
    return { ok: true, json: async () => ({ configured: true }) };
  };

  await settings.postJson(
    fakeFetch,
    "/settings/ai/openai/credential",
    { credential: "sentinel-secret" },
    "csrf-token",
  );

  assert.equal(captured.url, "/settings/ai/openai/credential");
  assert.equal(captured.options.method, "POST");
  assert.equal(captured.options.headers["X-CSRF-Token"], "csrf-token");
  assert.equal(captured.options.headers["Content-Type"], "application/json");
  assert.equal(captured.url.includes("sentinel-secret"), false);
  assert.equal(captured.options.body.includes("sentinel-secret"), true);
});

test("diagnostics return safe text fields without HTML", () => {
  const lines = settings.diagnosticLines({
    source: "provider_authentication",
    message: "OpenAI rejected the credential",
    http_status: 401,
    next_action: "Replace the OpenAI API key and test again.",
  }, "correlation-1");

  assert.deepEqual(lines, [
    "OpenAI key issue",
    "OpenAI rejected the credential",
    "HTTP 401",
    "Replace the OpenAI API key and test again.",
    "Study Hub reference: correlation-1",
  ]);
});

test("invalid provider requests have a distinct safe diagnostic", () => {
  const lines = settings.diagnosticLines({
    source: "provider_request",
    message: "OpenAI rejected the request",
    http_status: 400,
    next_action: "Check the model name, then try again.",
  }, "correlation-2");

  assert.deepEqual(lines, [
    "OpenAI request issue",
    "OpenAI rejected the request",
    "HTTP 400",
    "Check the model name, then try again.",
    "Study Hub reference: correlation-2",
  ]);
});

test("settings initialize immediately when the page is already loaded", () => {
  let starts = 0;
  const documentRef = {
    readyState: "complete",
    addEventListener() {
      throw new Error("DOMContentLoaded listener should not be registered");
    },
  };

  settings.runWhenReady(documentRef, () => {
    starts += 1;
  });

  assert.equal(starts, 1);
});

test("settings wait for DOMContentLoaded while the page is loading", () => {
  let listener;
  let starts = 0;
  const documentRef = {
    readyState: "loading",
    addEventListener(name, callback) {
      assert.equal(name, "DOMContentLoaded");
      listener = callback;
    },
  };

  settings.runWhenReady(documentRef, () => {
    starts += 1;
  });
  assert.equal(starts, 0);

  listener();
  assert.equal(starts, 1);
});

test("postJson surfaces a friendly message when the response body is not JSON", async () => {
  const fakeFetch = async () => ({
    ok: false,
    status: 500,
    json: async () => {
      throw new SyntaxError("Unexpected token < in JSON at position 0");
    },
  });

  await assert.rejects(
    settings.postJson(
      fakeFetch,
      "/api/settings/task-assignments/transcripts",
      { provider: "openai", model: "gpt-4o-mini" },
      "csrf-token",
      "PUT",
    ),
    /Study Hub rejected the request\./,
  );
});

test("getJson surfaces a friendly message when the response body is not JSON", async () => {
  const fakeFetch = async () => ({
    ok: false,
    json: async () => {
      throw new SyntaxError("Unexpected token < in JSON at position 0");
    },
  });

  await assert.rejects(
    settings.getJson(fakeFetch, "/api/settings/providers/openai/models"),
    /Study Hub rejected the request\./,
  );
});

test("modelOptionValues inserts a saved model that is missing from the fetched list", () => {
  assert.deepEqual(
    settings.modelOptionValues(["gpt-4o", "gpt-4o-mini"], "custom/my-model"),
    ["custom/my-model", "gpt-4o", "gpt-4o-mini"],
  );
});

test("modelOptionValues deduplicates and leaves an already-listed model in place", () => {
  assert.deepEqual(
    settings.modelOptionValues(["gpt-4o", "gpt-4o-mini", "gpt-4o"], "gpt-4o-mini"),
    ["gpt-4o", "gpt-4o-mini"],
  );
});

// -- Minimal fake DOM sufficient to drive settings.initialize() end to end --

class FakeClassList {
  constructor() {
    this.tokens = new Set();
  }

  add(name) {
    this.tokens.add(name);
  }

  remove(name) {
    this.tokens.delete(name);
  }

  toggle(name, force) {
    const shouldHave = force === undefined ? !this.tokens.has(name) : force;
    if (shouldHave) this.tokens.add(name);
    else this.tokens.delete(name);
    return shouldHave;
  }

  contains(name) {
    return this.tokens.has(name);
  }
}

const toCamelCase = (name) => name.replace(/-([a-z0-9])/g, (_, char) => char.toUpperCase());

class FakeElement {
  constructor(tagName) {
    this.tagName = tagName;
    this.children = [];
    this.dataset = {};
    this.classList = new FakeClassList();
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.textContent = "";
    this.value = "";
    this._listeners = {};
  }

  setDataset(key, value = "") {
    this.dataset[toCamelCase(key)] = value;
    return this;
  }

  append(...nodes) {
    nodes.forEach((node) => this.children.push(node));
  }

  replaceChildren(...nodes) {
    this.children = [];
    this.append(...nodes);
  }

  addEventListener(type, handler) {
    (this._listeners[type] = this._listeners[type] || []).push(handler);
  }

  dispatchEvent(type, event = {}) {
    return (this._listeners[type] || []).map((handler) => handler(event));
  }

  querySelectorAll(selector) {
    const matches = [];
    const walk = (node) => {
      node.children.forEach((child) => {
        if (matchesSelector(child, selector)) matches.push(child);
        walk(child);
      });
    };
    walk(this);
    return matches;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
}

const matchesSelector = (element, selector) => {
  if (selector.startsWith("[") && selector.endsWith("]")) {
    const attribute = selector.slice(1, -1);
    if (attribute.startsWith("data-")) {
      return Object.prototype.hasOwnProperty.call(
        element.dataset,
        toCamelCase(attribute.slice(5)),
      );
    }
    return false;
  }
  return element.tagName.toLowerCase() === selector.toLowerCase();
};

class FakeDocument extends FakeElement {
  constructor() {
    super("#document");
    this.cookie = "study_hub_csrf=test-csrf-token";
    this.readyState = "complete";
  }

  createElement(tagName) {
    return new FakeElement(tagName);
  }
}

const flush = async () => {
  await new Promise((resolve) => { setImmediate(resolve); });
};

test("populateModelSelect inserts a saved model missing from the list and keeps it selected", () => {
  const documentRef = new FakeDocument();
  const select = documentRef.createElement("select");
  const customInput = documentRef.createElement("input");
  customInput.hidden = true;

  settings.populateModelSelect(
    documentRef,
    select,
    customInput,
    ["gpt-4o", "gpt-4o-mini"],
    "custom/my-model",
  );

  assert.deepEqual(
    select.children.map((option) => option.value),
    ["custom/my-model", "gpt-4o", "gpt-4o-mini", "__custom__"],
  );
  assert.equal(select.value, "custom/my-model");
  assert.equal(customInput.hidden, true);
});

test("populateModelSelect reveals the custom input when no models are available", () => {
  const documentRef = new FakeDocument();
  const select = documentRef.createElement("select");
  const customInput = documentRef.createElement("input");

  settings.populateModelSelect(documentRef, select, customInput, [], "");

  assert.equal(select.value, "__custom__");
  assert.equal(customInput.hidden, false);
});

test("selecting the custom model option reveals the free-text input", () => {
  const select = { value: "__custom__" };
  const customInput = { hidden: true };

  settings.syncCustomModelVisibility(select, customInput);
  assert.equal(customInput.hidden, false);

  select.value = "gpt-4o";
  settings.syncCustomModelVisibility(select, customInput);
  assert.equal(customInput.hidden, true);
});

test("resolvedModelValue reads the free-text field only when custom is selected", () => {
  const select = { value: "gpt-4o" };
  const customInput = { value: "  ignored  " };
  assert.equal(settings.resolvedModelValue(select, customInput), "gpt-4o");

  select.value = "__custom__";
  customInput.value = "  custom/model-id  ";
  assert.equal(settings.resolvedModelValue(select, customInput), "custom/model-id");
});

const element = (documentRef, tag, dataName, extra = {}) => {
  const node = documentRef.createElement(tag).setDataset(dataName);
  Object.assign(node, extra);
  return node;
};

const buildOpenAICard = (documentRef, model) => {
  const card = element(documentRef, "article", "provider-card");
  const select = element(documentRef, "select", "model-select", { value: model });
  card.append(
    select,
    element(documentRef, "input", "model-custom", { hidden: true, labels: [] }),
    element(documentRef, "input", "credential-input", { type: "password" }),
    element(documentRef, "button", "toggle-password", { setAttribute() {} }),
    element(documentRef, "span", "configured-state"),
    element(documentRef, "p", "provider-message"),
    element(documentRef, "div", "diagnostic", { ownerDocument: documentRef }),
    element(documentRef, "button", "test-connection"),
    element(documentRef, "span", "connection-state"),
    element(documentRef, "button", "save-credential"),
    element(documentRef, "button", "save-model"),
  );
  return card;
};

const buildPromptCard = (documentRef, text) => {
  const card = element(documentRef, "article", "prompt-card");
  card.append(
    element(documentRef, "textarea", "prompt-text", { value: text }),
    element(documentRef, "p", "prompt-status"),
    element(documentRef, "p", "prompt-message"),
    element(documentRef, "button", "save-prompt"),
  );
  return card;
};

const recordingFetch = (responder) => {
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    calls.push({ url, options });
    return { ok: true, json: async () => responder(url, options) };
  };
  return { calls, fetchImpl };
};

test("OpenAI card loads its model list and saves the chosen model with CSRF", async () => {
  const documentRef = new FakeDocument();
  const card = buildOpenAICard(documentRef, "gpt-5.2");
  documentRef.append(card);
  const { calls, fetchImpl } = recordingFetch((url) => (
    url === "/api/settings/openai/models"
      ? { models: ["gpt-4.1", "gpt-5.2"], source: "live" }
      : { model: "gpt-4.1" }
  ));

  settings.initialize(documentRef, fetchImpl);
  await flush();
  const select = card.querySelector("[data-model-select]");
  assert.deepEqual(select.children.map((option) => option.value), ["gpt-4.1", "gpt-5.2", "__custom__"]);
  assert.equal(select.value, "gpt-5.2");

  select.value = "gpt-4.1";
  await Promise.all(card.querySelector("[data-save-model]").dispatchEvent("click", {
    currentTarget: card.querySelector("[data-save-model]"),
  }));

  const save = calls.find((call) => call.url === "/settings/openai/model");
  assert.equal(save.options.headers["X-CSRF-Token"], "test-csrf-token");
  assert.deepEqual(JSON.parse(save.options.body), { model: "gpt-4.1" });
  assert.equal(card.querySelector("[data-provider-message]").textContent, "Model saved.");
});

test("OpenAI key is sent only in the JSON body and the field is cleared", async () => {
  const documentRef = new FakeDocument();
  const card = buildOpenAICard(documentRef, "gpt-5.2");
  documentRef.append(card);
  const { calls, fetchImpl } = recordingFetch(() => ({ configured: true, models: [] }));
  settings.initialize(documentRef, fetchImpl);
  const credential = card.querySelector("[data-credential-input]");
  credential.value = "sk-private";

  const button = card.querySelector("[data-save-credential]");
  await Promise.all(button.dispatchEvent("click", { currentTarget: button }));

  const save = calls.find((call) => call.url === "/settings/openai/credential");
  assert.ok(!save.url.includes("sk-private"));
  assert.deepEqual(JSON.parse(save.options.body), { credential: "sk-private" });
  assert.equal(credential.value, "");
  assert.equal(card.querySelector("[data-configured-state]").textContent, "Key saved");
});

test("saving the prompt posts the textarea text and reports the version", async () => {
  const documentRef = new FakeDocument();
  const card = buildPromptCard(documentRef, "Keep every fact.");
  documentRef.append(card);
  const { calls, fetchImpl } = recordingFetch(() => ({ version: 3, changed: true }));
  settings.initialize(documentRef, fetchImpl);

  card.querySelector("[data-prompt-text]").dispatchEvent("input");
  assert.equal(card.querySelector("[data-prompt-message]").textContent, "Unsaved changes.");
  await Promise.all(card.querySelector("[data-save-prompt]").dispatchEvent("click"));

  assert.equal(calls[0].url, "/settings/transcript-prompt");
  assert.equal(calls[0].options.headers["X-CSRF-Token"], "test-csrf-token");
  assert.deepEqual(JSON.parse(calls[0].options.body), { text: "Keep every fact." });
  assert.equal(card.querySelector("[data-prompt-status]").textContent, "Version 3 · saved");
  assert.equal(
    card.querySelector("[data-prompt-message]").textContent,
    "Saved as version 3. New transcripts use it.",
  );
});

test("an unchanged prompt says which version stays current", () => {
  assert.equal(
    settings.promptSavedMessage({ version: 2, changed: false }),
    "No changes. Version 2 is current.",
  );
});
