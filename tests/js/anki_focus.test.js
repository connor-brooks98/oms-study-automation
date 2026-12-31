const test = require("node:test");
const assert = require("node:assert/strict");
const { focusKeeper } = require("../../src/oms_hub/boards/anki_focus.js");

const CHROME = 1, ANKI = 2, NOTES = 3;
const looks = (steps) => {
  const keeper = focusKeeper(0);
  const said = steps.map(([now, front, clickedAgo = 60000]) => keeper.look({ now, front, isAnki: front === ANKI, clickedAgo }));
  return [said.join(", "), keeper.previous()];
};

test("the app that was in front gets it back, also when Anki comes forward twice", () => {
  assert.deepEqual(looks([[0, CHROME], [1400, ANKI], [1450, CHROME], [1600, ANKI], [1650, CHROME], [3500, CHROME]]),
    ["wait, give back, wait, give back, wait, stop", CHROME]);
});

test("it is the app in front just before Anki, not the one when Anki was opened", () => {
  assert.deepEqual(looks([[0, CHROME], [900, NOTES], [1400, ANKI]]), ["wait, wait, give back", NOTES]);
});

test("an owner who went elsewhere or clicked into Anki is left alone", () => {
  assert.equal(looks([[0, CHROME], [1400, ANKI], [1450, NOTES]])[0], "wait, give back, stop");
  assert.equal(looks([[0, CHROME], [1400, ANKI, 100]])[0], "wait, stop");
  assert.equal(looks([[0, CHROME], [1400, ANKI], [1450, CHROME], [2400, ANKI, 50]])[0], "wait, give back, wait, stop");
});

test("it stops by itself", () => {
  assert.equal(looks([[0, CHROME], [30001, CHROME]])[0], "wait, stop");
  assert.equal(looks([[0, CHROME], [1400, ANKI], [3401, ANKI]])[0], "wait, give back, stop");
  assert.equal(looks([[0, ANKI]])[0], "stop");
});
