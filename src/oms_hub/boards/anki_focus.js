// Run by open_anki with osascript. Anki brings itself to the front while it starts, whatever way it
// is opened. This gives the front, and so the keyboard, back to the app that had it. It asks macOS
// about apps directly and sends no Apple events, so it needs no permission.
const START_MS = 30000; // how long Anki may take to come to the front
const SETTLE_MS = 2000; // Anki may bring itself forward twice
const CLICK_MS = 300; // a click just before Anki came forward was meant for Anki
const EVERY_SECONDS = 0.05;

// Says what to do at each look: "wait", "give back" or "stop".
const focusKeeper = (startedAt) => {
  let [previous, ankiAt] = [null, null];
  return {
    previous: () => previous,
    look({ now, front, isAnki, clickedAgo }) {
      if (now - (ankiAt ?? startedAt) > (ankiAt === null ? START_MS : SETTLE_MS)) return "stop";
      if (!isAnki) {
        if (ankiAt !== null && front !== previous) return "stop"; // the owner went elsewhere
        previous = front;
        return "wait";
      }
      ankiAt ??= now;
      if (previous === null || clickedAgo < now - ankiAt + CLICK_MS) return "stop"; // the owner wants Anki
      return "give back";
    },
  };
};

// `since` is when the Hub opened Anki. An Anki that was open before that is left alone.
function run([since]) {
  ObjC.import("AppKit");
  ObjC.bindFunction("CGEventSourceSecondsSinceLastEventType", ["double", ["int", "uint32"]]);
  const LEFT_MOUSE_DOWN = 1;
  const apps = $.NSWorkspace.sharedWorkspace;
  const keeper = focusKeeper(Date.now());
  let [first, last] = [null, null];
  for (;;) {
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(EVERY_SECONDS));
    const app = apps.frontmostApplication;
    if (app.isNil()) continue;
    const now = Date.now();
    const isAnki = ObjC.unwrap(app.bundleIdentifier) === "net.ankiweb.anki"
      && !app.launchDate.isNil() && app.launchDate.timeIntervalSince1970 * 1000 >= Number(since);
    if (isAnki) { first ??= now; last = now; }
    const clickedAgo = $.CGEventSourceSecondsSinceLastEventType(0, LEFT_MOUSE_DOWN) * 1000;
    const next = keeper.look({ now, front: app.processIdentifier, isAnki, clickedAgo });
    if (next === "stop") return first === null ? "Anki never came forward" : `Anki was in front for ${last - first} ms`;
    if (next === "give back") {
      const before = $.NSRunningApplication.runningApplicationWithProcessIdentifier(keeper.previous());
      if (!before.isNil()) before.activateWithOptions(2); // also while another app is active
    }
  }
}

if (typeof module !== "undefined" && module.exports) module.exports = { focusKeeper };
