const test = require("node:test");
const assert = require("node:assert/strict");

const { badgeFor, countText, readNumber } = require("../../src/oms_hub/web/static/labs.js");

test("the badge shows the lab number, or LAB without one", () => {
  assert.equal(badgeFor({ number: 9 }), "L09");
  assert.equal(badgeFor({ number: null }), "LAB");
});

test("one lab is not plural", () => {
  assert.equal(countText(1), "1 lab");
  assert.equal(countText(0), "0 labs");
});

test("a lab number is empty or 1 to 99", () => {
  assert.equal(readNumber(" 12 "), 12);
  assert.equal(readNumber(""), null);
  for (const wrong of ["0", "100", "4a", "-1"]) assert.ok(Number.isNaN(readNumber(wrong)));
});
