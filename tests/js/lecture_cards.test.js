const test = require("node:test");
const assert = require("node:assert/strict");
const { initialize } = require("../../src/oms_hub/web/static/lecture_cards.js");

const setup = (status, responses) => {
  const line = { textContent: "" };
  const makeButton = () => ({
    disabled: false, closest: () => ({ querySelector: () => line }),
    addEventListener(_, handler) { this.click = () => handler({ target: this }); },
  });
  const button = makeButton();
  const gifs = makeButton();
  const noVideo = makeButton();
  const anki = makeButton();
  const page = { dataset: { lecture: "7", status } };
  const documentRef = {
    cookie: "study_hub_csrf=tok%3D",
    querySelector: (selector) => ({ "#lecture-cards": page, "[data-build-deck]": button, "[data-make-clips]": gifs, "[data-build-without-video]": noVideo, "[data-add-to-anki]": anki })[selector],
  };
  const seen = { calls: [], bodies: [], reloads: 0, timers: [] };
  initialize(documentRef, {
    fetchImpl: async (url, options) => {
      seen.calls.push([options.method || "GET", url, options.headers?.["X-CSRF-Token"]]);
      if (options.body) seen.bodies.push(options.body);
      const next = responses.shift();
      if (next instanceof Error) throw next;
      return next;
    },
    location: { reload: () => { seen.reloads += 1; } },
    setTimer: (handler) => seen.timers.push(handler),
  });
  return { ...seen, seen, button, anki, line, click: () => button.click(), clickGifs: () => gifs.click(), clickNoVideo: () => noVideo.click() };
};
const reply = (body, status = 200) => ({ ok: status < 400, status, json: async () => body });

test("the button starts a build and reloads", async () => {
  const page = setup("", [reply({ status: "building" }, 202)]);
  await page.click();
  assert.deepEqual(page.seen.calls, [["POST", "/api/lectures/7/cards", "tok="]]);
  assert.equal(page.seen.reloads, 1);
  assert.equal(page.seen.timers.length, 0);
});

test("the GIF button asks for clips only", async () => {
  const page = setup("ready", [reply({ status: "building" }, 202)]);
  await page.clickGifs();
  assert.deepEqual(page.seen.calls, [["POST", "/api/lectures/7/clips", "tok="]]);
  assert.equal(page.seen.reloads, 1);
});

test("the no-video button says so when it builds", async () => {
  const page = setup("", [reply({ status: "building" }, 202)]);
  await page.clickNoVideo();
  assert.deepEqual(page.seen.calls, [["POST", "/api/lectures/7/cards?without_video=true", "tok="]]);
});

test("a refusal is shown and the button works again", async () => {
  const page = setup("", [reply({ detail: "Upload the slides first." }, 409)]);
  await page.click();
  assert.match(page.line.textContent, /Upload the slides first/);
  assert.equal(page.button.disabled, false);
  assert.equal(page.seen.reloads, 0);
});

test("a building page keeps asking, through errors, until the build ends", async () => {
  const page = setup("building", [new Error("offline"), reply({ status: "building" }), reply({ status: "failed" })]);
  for (let turn = 0; turn < 3; turn += 1) await page.seen.timers[turn]();
  assert.equal(page.seen.timers.length, 3);
  assert.equal(page.seen.reloads, 1);
});

test("approving sends exactly the deck that was shown", async () => {
  const page = setup("ready", [reply({ status: "building" }, 202)]);
  page.anki.dataset = { version: "v1", deck: "LMU_OMS_II::GI", tag: "t", addToAnki: "" };
  await page.anki.click();
  assert.deepEqual(page.seen.calls, [["POST", "/api/lectures/7/anki", "tok="]]);
  assert.deepEqual(JSON.parse(page.seen.bodies[0]), { version: "v1", deck: "LMU_OMS_II::GI", tag: "t" });
});
