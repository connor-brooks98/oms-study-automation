// Going through a lecture's Anki deck: choose the cards, edit them, preview them, approve them.
((root) => {
  "use strict";

  const REASONS = [
    ["off_topic", "Off topic"], ["too_detailed", "Too detailed"], ["duplicate", "Duplicate"],
    ["badly_written", "Badly written"], ["wrong", "Wrong"], ["other", "Other"],
  ];
  const SAVE_MS = 600;
  const RETRY_MS = 5000;
  // Anki on the mini closes after 15 idle minutes, so tell it now and then that this page is in use.
  const KEEP_OPEN_MS = 5 * 60 * 1000;
  const NARROW = "(max-width: 1080px)";
  // The colours and sizes of the AnKing note type, until Anki has given its own.
  const FALLBACK_CSS = ".card{background:#d1cfce;color:#000;font:28px/1.25 Arial,sans-serif;text-align:center}"
    + ".cloze,.cloze *{color:blue;font-weight:bold}#extra{color:navy;font-style:italic}img{max-width:85%}"
    + ".nightMode.card{background:#272828;color:#fffafa}.nightMode .cloze,.nightMode .cloze *{color:#4297f9}.nightMode #extra{color:magenta}";

  // ---- Card text. These work on strings, in the HTML that Anki keeps. ----
  const CLOZE = /\{\{c(\d+)::([\s\S]*?)\}\}/g;
  const escapeText = (text) => text.replace(/[&<>]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[char]);
  const escapeAttribute = (text) => escapeText(text).replace(/"/g, "&quot;");
  const clozeNumbers = (text) => [...new Set([...text.matchAll(CLOZE)].map((match) => Number(match[1])))].sort((a, b) => a - b);
  const isBroken = (text) => (text.match(/\{\{c\d+::/g) || []).length !== [...text.matchAll(CLOZE)].length;
  const imageTag = (name, width) => `<img src="${escapeAttribute(name)}" style="${width ? `width:${width};` : ""}max-width:100%;height:auto;">`;
  const plain = (text) => text.replace(CLOZE, (_, number, words) => words.split("::")[0])
    .replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim()
    .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");
  /** The front as Anki shows card `number`: its own blank hidden, or shown on the back. */
  const cardFace = (text, number, answered) => text.replace(CLOZE, (_, found, inside) => {
    const [words, hint] = inside.split("::");
    if (Number(found) !== number) return words;
    return `<span class="cloze">${answered ? words : `[${hint || "..."}]`}</span>`;
  });
  /** What to save: only what differs from the proposed deck. */
  const draftOf = (cards, state) => {
    const saved = {};
    for (const card of cards) {
      const change = state.cards[card.key];
      if (!change) continue;
      const text = change.text ?? card.text;
      const extra = change.extra ?? card.extra;
      const edited = text !== card.text || extra !== card.extra;
      const entry = {};
      if (change.off) {
        entry.off = true;
        if (change.reason) entry.reason = change.reason;
        if (change.reason === "other" && change.note) entry.note = change.note;
      }
      // The Hub may not know an AnKing note's clozes, so an edited copy always brings its front.
      if (text !== card.text || (edited && card.kind === "anking")) entry.text = text;
      if (extra !== card.extra) entry.extra = extra;
      if (Object.keys(entry).length) saved[card.key] = entry;
    }
    return { cards: saved, added: [...state.added] };
  };

  // Runs `tell` when the page is used, at most once in KEEP_OPEN_MS. The page itself has just told Anki.
  const onUse = (view, page, tell, now = Date.now) => {
    let toldAt = now();
    const used = () => {
      if (now() - toldAt < KEEP_OPEN_MS) return;
      toldAt = now();
      tell();
    };
    for (const kind of ["click", "input", "keydown"]) page.addEventListener(kind, used);
    // Scrolling doesn't bubble, so capture it: the page scrolls, and so do the lists inside it.
    view.addEventListener("scroll", used, { capture: true, passive: true });
  };

  // ---- Card text and the page's own elements. ----
  const TAGS = { B: "b", STRONG: "b", I: "i", EM: "i", U: "u", SUP: "sup", SUB: "sub", UL: "ul", OL: "ol", LI: "li", TABLE: "table", THEAD: "thead", TBODY: "tbody", TR: "tr", TH: "th", TD: "td" };
  /** Turn an edit box back into card text, keeping only simple formatting and pictures. */
  const serialize = (node) => {
    let out = "";
    let afterBlock = false;
    const add = (html, startsLine = false) => {
      if (!html || (afterBlock && !html.trim())) return;
      if ((afterBlock || startsLine) && out && !out.endsWith("<br>")) out += "<br>";
      afterBlock = false;
      out += html;
    };
    for (const child of node.childNodes) {
      if (child.nodeType === 3) { add(escapeText(child.data.replace(/\u00a0/g, " "))); continue; }
      if (child.nodeType !== 1) continue;
      const tag = child.tagName;
      if (tag === "BR") { out += "<br>"; afterBlock = false; }
      else if (tag === "IMG") { if (child.dataset.file) add(imageTag(child.dataset.file, child.dataset.width)); }
      else {
        const inside = serialize(child);
        if (tag === "DIV" || tag === "P") { add(inside, true); afterBlock = true; }
        else add(TAGS[tag] && inside ? `<${TAGS[tag]}>${inside}</${TAGS[tag]}>` : inside);
      }
    }
    return out;
  };
  const readBox = (box) => serialize(box).replace(/(<br>)+$/, "").trim();

  const start = (documentRef) => {
    const page = documentRef.querySelector("#deck-review");
    if (!page) return;
    const $ = (selector) => page.querySelector(selector);
    const data = JSON.parse(documentRef.querySelector("#deck-review-data").textContent);
    const lecture = encodeURIComponent(page.dataset.lecture);
    const api = `/api/lectures/${lecture}`;
    const locked = new Set(data.inAnki);
    const narrow = root.matchMedia(NARROW);

    /** Card HTML made ready for this page: pictures come from the Hub, by their Anki name. */
    const toPage = (html) => {
      const template = documentRef.createElement("template");
      template.innerHTML = html;
      for (const image of template.content.querySelectorAll("img")) {
        const name = image.getAttribute("src") || "";
        const attribute = image.getAttribute("width") || "";
        const width = image.style.width || (/^\d+$/.test(attribute) ? `${attribute}px` : "");
        for (const { name: old } of [...image.attributes]) image.removeAttribute(old);
        image.dataset.file = name;
        if (width) { image.dataset.width = width; image.style.width = width; }
        image.alt = "Picture on the card";
        image.src = `/lectures/${lecture}/media/${encodeURIComponent(name)}`;
      }
      return template;
    };
    const pageHtml = (html) => toPage(html).innerHTML;
    // Both sides of a comparison go through the same reader, so only real edits count.
    const normalize = (html) => readBox(toPage(html).content);

    const proposed = data.cards.map((card) => ({ ...card, ready: card.kind !== "anking", text: normalize(card.text), extra: normalize(card.extra) }));
    const added = new Map();
    const newCard = (key) => {
      if (!added.has(key)) added.set(key, { key, kind: "new", text: "", extra: "", cards: 1, why: "", ready: true });
      return added.get(key);
    };
    let state = { cards: { ...data.draft.cards }, added: [...(data.draft.added || [])] };
    for (const change of Object.values(state.cards)) {
      if (change.text != null) change.text = normalize(change.text);
      if (change.extra != null) change.extra = normalize(change.extra);
    }
    let open = null;
    let filter = "all";
    let history = [];
    let typedAt = 0;
    let picture = null;
    let preview = null;
    let night = false;
    let anking = { status: "loading", styles: {}, customType: "" };

    const all = () => [...proposed, ...state.added.map(newCard)];
    const get = (key) => all().find((card) => card.key === key);
    const now = (card) => {
      const change = state.cards[card.key] || {};
      return { off: Boolean(change.off), reason: change.reason || "", note: change.note || "", text: change.text ?? card.text, extra: change.extra ?? card.extra };
    };
    const isEdited = (card) => { const view = now(card); return card.kind !== "new" && (view.text !== card.text || view.extra !== card.extra); };
    const isAnking = (card) => card.kind === "anking" && !isEdited(card);
    const isLocked = (card) => data.closed || locked.has(card.key);
    const canEdit = (card) => card.ready && !isLocked(card);
    const needsCloze = (card) => !isAnking(card) && (!clozeNumbers(now(card).text).length || isBroken(now(card).text));
    const cardCount = (card) => (isAnking(card) ? card.cards : clozeNumbers(now(card).text).length || 1);
    const element = (key) => [...page.querySelectorAll("[data-card]")].find((item) => item.dataset.card === key);

    // ---- Saving. One request at a time, always with the newest choices. ----
    const headers = () => {
      const prefix = "study_hub_csrf=";
      const cookie = documentRef.cookie.split(";").map((value) => value.trim()).find((value) => value.startsWith(prefix));
      return { "X-CSRF-Token": cookie ? decodeURIComponent(cookie.slice(prefix.length)) : "" };
    };
    const send = async (path, options) => {
      const response = await root.fetch(api + path, { credentials: "same-origin", ...options, headers: { ...headers(), ...options?.headers } });
      if (response.ok) return response.json();
      const problem = await response.json().catch(() => null);
      const error = new Error(typeof problem?.detail === "string" ? problem.detail : `The Hub answered ${response.status}.`);
      error.final = response.status < 500;
      throw error;
    };
    const saving = { timer: 0, waiting: false, running: null };
    const saved = (text, failed = false) => { const line = $("[data-saved]"); if (line) { line.textContent = text; line.classList.toggle("bad", failed); } };
    const body = (more) => JSON.stringify({ version: data.version, draft: draftOf(all(), state), ...more });
    const saveNow = async (keepalive = false) => {
      root.clearTimeout(saving.timer);
      if (saving.running) await saving.running;
      if (!saving.waiting) return;
      saving.waiting = false;
      saving.running = send("/cards/draft", { method: "PUT", keepalive, headers: { "Content-Type": "application/json" }, body: body() })
        .then(() => { if (!saving.waiting) saved("Choices saved"); })
        .catch((error) => {
          saving.waiting = true;
          saved(`Not saved: ${error.message}`, true);
          if (!error.final) saving.timer = root.setTimeout(saveNow, RETRY_MS);
        })
        .finally(() => { saving.running = null; });
      await saving.running;
    };
    const save = () => {
      saving.waiting = true;
      saved("Saving…");
      root.clearTimeout(saving.timer);
      saving.timer = root.setTimeout(saveNow, SAVE_MS);
    };
    const remember = () => { history.push(JSON.stringify(state)); if (history.length > 100) history.shift(); };
    const change = (key, values) => { state.cards[key] = { ...state.cards[key], ...values }; save(); };
    const setOff = (key, off) => change(key, off ? { off: true } : { off: false, reason: "", note: "" });

    // ---- Drawing. ----
    const hint = (card) => {
      const view = now(card);
      if (locked.has(card.key)) return "This card is already in Anki, so change it there.";
      if (data.closed) return "";
      if (!card.ready) {
        if (anking.status === "loading") return "Getting this card's clozes from Anki…";
        return anking.status === "failed" ? "Anki didn't answer, so this card can't be edited now." : "This note can't be edited here. You can still keep or unselect it.";
      }
      if (isBroken(view.text)) return '<span class="bad">A cloze is missing its closing }}.</span>';
      if (needsCloze(card)) return '<span class="bad">Cloze at least one word, or Anki can\'t make this card.</span>';
      if (card.kind === "anking") return isEdited(card) ? "Your version goes in as a custom card. The AnKing original stays as it is and out of this deck." : "If you edit this card, your version goes in as a custom card.";
      return "Highlight words, then press Cloze or a format button.";
    };
    const tagsOf = (card) => (isAnking(card) ? [data.tag] : data.customTags).filter(Boolean);
    const codes = (names) => names.map((name) => `<code>${escapeText(name)}</code>`).join("");
    const destination = (card) => { const names = tagsOf(card); return names.length ? `<b>Tag${names.length > 1 ? "s" : ""}</b>${codes(names)}` : ""; };
    const TOOLS = [
      ["cloze", "Cloze", "Hide these words on the same card", "main"], ["cloze-new", "Cloze as new card", "Hide these words on a new card"], ["uncloze", "Remove cloze", "Take the cloze off these words"],
      ["bold", "<b>B</b>", "Bold"], ["italic", "<i>I</i>", "Italic"], ["underline", "<u>U</u>", "Underline"], ["superscript", "x²", "Superscript"], ["subscript", "x₂", "Subscript"], ["removeFormat", "Clear format", "Clear format"],
    ];
    const editor = (card) => {
      const view = now(card);
      const editable = canEdit(card);
      const box = (side, title) => `<h3>${title}</h3><div class="box" contenteditable="${editable}" role="textbox" aria-multiline="true" aria-readonly="${!editable}" aria-label="${title}" data-box="${side}">${pageHtml(view[side])}</div>`;
      return `<div class="editor" data-editor="${card.key}">
        ${editable ? `<div class="tools" role="toolbar" aria-label="Formatting">${TOOLS.map(([tool, label, title, kind]) => `<button type="button" class="${kind || ""}" data-tool="${tool}" title="${title}" aria-label="${title}">${label}</button>`).join("")}</div>` : ""}
        ${box("text", "Front")}${card.ready ? box("extra", "Back") : ""}
        ${editable ? '<div class="pictures"><button type="button" data-do="file">Add image</button><span data-picture-tools>or drag one onto the back</span></div>' : ""}
        <p class="note" data-hint role="status">${hint(card)}</p>
        ${!card.ready && anking.status === "failed" && !data.closed ? '<button type="button" class="plain" data-do="anki">Try Anki again</button>' : ""}
        <div class="where" data-where>${destination(card)}</div>
        <div class="foot"><button type="button" class="go" data-do="preview">Preview</button>${editable && card.kind !== "new" ? `<button type="button" class="plain" data-do="restore" ${isEdited(card) ? "" : "disabled"}>Restore original</button>` : ""}${narrow.matches ? '<button type="button" class="plain" data-do="close">Done</button>' : ""}</div>
      </div>`;
    };
    const labels = (card) => {
      const view = now(card);
      const count = cardCount(card);
      return [
        [isAnking(card) ? "AnKing" : card.kind === "new" ? "Added by you" : "Custom"],
        card.why && [card.why, /out loud/.test(card.why) ? "stressed" : ""],
        /<img/.test(view.extra) && ["Image on back"],
        count > 1 && [`${count} cards`],
        isEdited(card) && [card.kind === "anking" ? "Edited from AnKing" : "Edited", "edited"],
        locked.has(card.key) && !data.closed && ["In Anki", "stressed"],
        card.picture && [card.picture],
        card.clip && [card.clipProblem ? `No GIF of ${card.clip} (${card.clipProblem})` : `GIF wanted: ${card.clip}`],
        !view.off && needsCloze(card) && ["Needs a cloze", "warning"],
      ].filter(Boolean).map(([text, kind = ""]) => `<span class="label ${kind}">${escapeText(text)}</span>`).join("");
    };
    const reasons = (card) => {
      const view = now(card);
      if (isLocked(card)) return view.reason ? `<p class="reasons">${escapeText(view.note || REASONS.find(([name]) => name === view.reason)[1])}</p>` : "";
      return `<div class="reasons"><span>Why? Optional</span>${REASONS.map(([name, label]) => `<button type="button" data-reason="${name}" aria-pressed="${view.reason === name}">${label}</button>`).join("")}${view.reason === "other" ? `<input data-note maxlength="300" placeholder="Say why" aria-label="Say why" value="${escapeAttribute(view.note)}">` : ""}</div>`;
    };
    const marked = (text) => pageHtml(text.replace(CLOZE, (_, number, words) => `<mark>${words.split("::")[0]}${number > 1 ? `<sup>${number}</sup>` : ""}</mark>`));
    const row = (card) => {
      const view = now(card);
      const isOpen = open === card.key;
      return `<article class="row${view.off ? " off" : ""}${isOpen ? " open" : ""}" data-card="${card.key}">
        <label class="tick"><input type="checkbox" data-keep ${view.off ? "" : "checked"} ${isLocked(card) ? "disabled" : ""} aria-label="Add: ${escapeAttribute(plain(view.text).slice(0, 80) || "New card")}"></label>
        <div class="row-body">${isOpen && narrow.matches ? editor(card) : `<div class="text" role="button" tabindex="0">${marked(view.text) || "<i>New card</i>"}</div><div class="labels">${labels(card)}</div>`}${view.off ? reasons(card) : ""}</div></article>`;
    };
    const inGroup = (group) => all().filter((card) => (card.kind === "anking") === (group === "anking"));
    const passes = {
      all: () => true, anking: (card) => card.kind === "anking", custom: (card) => card.kind !== "anking",
      off: (card) => now(card).off, edited: (card) => isEdited(card) || card.kind === "new",
    };
    const isShown = (card) => {
      if (open === card.key && (narrow.matches || !plain(now(card).text))) return true;
      const words = $("[data-search]").value.trim().toLowerCase();
      const view = now(card);
      return passes[filter](card) && (!words || plain(`${view.text} ${view.extra}`).toLowerCase().includes(words));
    };
    const groupLine = (group) => {
      const cards = inGroup(group);
      const on = cards.filter((card) => !now(card).off).length;
      return [`${on} of ${cards.length} selected`, on === cards.length ? "Unselect all" : "Select all"];
    };
    const drawList = () => {
      const section = (group, title) => {
        const shown = inGroup(group).filter(isShown);
        if (!shown.length && (group === "anking" || data.closed)) return "";
        const [count, toggle] = groupLine(group);
        return `<div class="group-head"><h2>${title}</h2><span data-count="${group}">${count}</span>${data.closed ? "" : `<button type="button" class="link" data-group="${group}">${toggle}</button>${group === "custom" ? '<button type="button" class="link" data-do="new">Add your own card</button>' : ""}`}</div>${shown.length ? `<div class="list">${shown.map(row).join("")}</div>` : ""}`;
      };
      $("[data-lists]").innerHTML = section("anking", "AnKing cards") + section("custom", "Custom cards")
        + (all().some(isShown) ? "" : '<p class="nothing">No cards match. Clear the search or choose All.</p>');
      paint();
    };
    const drawSide = () => {
      picture = null;
      const card = open && get(open);
      $("[data-side]").innerHTML = narrow.matches ? "" : card ? editor(card) : '<div class="editor"><p class="note">Click a card to see its front and back here.</p></div>';
      paint();
    };
    const drawBar = () => {
      const cards = all();
      const on = cards.filter((card) => !now(card).off);
      const total = on.reduce((sum, card) => sum + cardCount(card), 0);
      for (const button of page.querySelectorAll("[data-filter]")) {
        const name = button.dataset.filter;
        button.querySelector("span").textContent = cards.filter(passes[name]).length;
        button.setAttribute("aria-pressed", String(filter === name));
      }
      const bar = $("[data-bar]");
      if (!bar) return;
      const off = cards.length - on.length;
      const edited = on.filter(isEdited).length;
      const broken = on.filter(needsCloze).length;
      $("[data-summary]").textContent = [`${on.length} of ${cards.length} selected`, off && `${off} removed`, edited && `${edited} edited`, broken && `${broken} need${broken === 1 ? "s" : ""} a cloze`].filter(Boolean).join(", ");
      const add = $("[data-do=review]");
      add.textContent = `Add ${total} card${total === 1 ? "" : "s"} to Anki`;
      add.disabled = !total || !data.tag;
      $("[data-do=undo]").disabled = !history.length;
    };
    const drawCard = (key) => {
      const item = element(key);
      const card = get(key);
      if (item && card) item.outerHTML = row(card);
      for (const group of ["anking", "custom"]) {
        const [count, toggle] = groupLine(group);
        const line = $(`[data-count=${group}]`);
        const button = $(`[data-group=${group}]`);
        if (line) line.textContent = count;
        if (button) button.textContent = toggle;
      }
      drawBar();
    };
    const draw = () => { drawList(); drawSide(); drawBar(); };
    const openCard = (key, focus = false) => {
      const before = open;
      open = key;
      typedAt = 0;
      if (before && before !== key) drawCard(before);
      if (key) drawCard(key);
      drawSide();
      if (focus) $("[data-box=text]")?.focus({ preventScroll: true });
      if (key && narrow.matches) element(key)?.scrollIntoView({ block: "nearest" });
    };

    // ---- Editing. Places in a box are counted in characters, so formatting never blocks a cloze. ----
    const textNodes = function* (box) {
      const walker = documentRef.createTreeWalker(box, 4);
      while (walker.nextNode()) yield walker.currentNode;
    };
    const rangeOf = (box, from, to) => {
      const range = documentRef.createRange();
      range.selectNodeContents(box);
      let passed = 0;
      let started = false;
      for (const node of textNodes(box)) {
        const end = passed + node.length;
        if (!started && from < end) { range.setStart(node, from - passed); started = true; }
        if (to <= end) { range.setEnd(node, to - passed); break; }
        passed = end;
      }
      return range;
    };
    const selected = (box) => {
      const selection = root.getSelection();
      if (!selection.rangeCount || !box.contains(selection.anchorNode) || !box.contains(selection.focusNode)) return null;
      const range = selection.getRangeAt(0);
      const before = documentRef.createRange();
      before.selectNodeContents(box);
      before.setEnd(range.startContainer, range.startOffset);
      const from = before.toString().length;
      return [from, from + range.toString().length];
    };
    const clozesIn = (box) => [...box.textContent.matchAll(CLOZE)].map((match) => ({ from: match.index, to: match.index + match[0].length, head: match[0].indexOf("::") + 2, words: match[2].split("::")[0] }));
    const paint = () => {
      if (!root.Highlight || !root.CSS?.highlights) return;
      const highlight = new root.Highlight();
      for (const box of page.querySelectorAll("[data-box=text]")) for (const { from, to } of clozesIn(box)) highlight.add(rangeOf(box, from, to));
      root.CSS.highlights.set("cloze", highlight);
    };
    const say = (area, text) => { area.querySelector("[data-hint]").textContent = text; };
    const readEdit = (box) => {
      const area = box.closest("[data-editor]");
      const card = get(area.dataset.editor);
      const side = box.dataset.box;
      const value = readBox(box);
      if (now(card)[side] === value) { paint(); return; }
      const time = Date.now();
      if (time - typedAt > 900) remember();
      typedAt = time;
      change(card.key, { [side]: value });
      area.querySelector("[data-hint]").innerHTML = hint(card);
      area.querySelector("[data-where]").innerHTML = destination(card);
      const restore = area.querySelector("[data-do=restore]");
      if (restore) restore.disabled = !isEdited(card);
      paint();
      if (narrow.matches) drawBar(); else drawCard(card.key);
    };
    const removeClozes = (box, clozes) => {
      for (const cloze of clozes.reverse()) {
        rangeOf(box, cloze.from + cloze.head + cloze.words.length, cloze.to).deleteContents();
        rangeOf(box, cloze.from, cloze.from + cloze.head).deleteContents();
      }
      box.normalize();
      readEdit(box);
    };
    const useTool = (tool, area) => {
      typedAt = 0;
      if (!["cloze", "cloze-new", "uncloze"].includes(tool)) {
        const box = documentRef.activeElement?.closest("[data-box]");
        if (!box) { say(area, "Highlight the words to format first."); return; }
        documentRef.execCommand("styleWithCSS", false, false);
        documentRef.execCommand(tool);
        readEdit(box);
        return;
      }
      const box = area.querySelector("[data-box=text]");
      const range = selected(box);
      const ask = tool === "uncloze" ? "Click inside a cloze on the front first." : "Highlight the words on the front first, then press Cloze.";
      if (!range) { say(area, ask); return; }
      let [from, to] = range;
      const touched = clozesIn(box).filter((cloze) => (from === to ? from >= cloze.from && from <= cloze.to : from < cloze.to && to > cloze.from));
      if (tool === "uncloze") { if (touched.length) removeClozes(box, touched); else say(area, ask); return; }
      const text = box.textContent;
      while (from < to && /\s/.test(text[from])) from += 1;
      while (to > from && /\s/.test(text[to - 1])) to -= 1;
      if (from === to) { say(area, ask); return; }
      if (touched.length) { say(area, "Those words are already in a cloze. Press Remove cloze first."); return; }
      const numbers = clozeNumbers(text);
      const head = `{{c${tool === "cloze-new" ? Math.max(0, ...numbers) + 1 : numbers[0] || 1}::`;
      const words = rangeOf(box, from, to);
      const content = words.extractContents();
      content.prepend(head);
      content.append("}}");
      words.insertNode(content);
      box.normalize();
      readEdit(box);
      const selection = root.getSelection();
      selection.removeAllRanges();
      selection.addRange(rangeOf(box, from, to + head.length + 2));
    };
    const undo = () => {
      if (!history.length) return;
      const side = documentRef.activeElement?.dataset?.box;
      state = JSON.parse(history.pop());
      typedAt = 0;
      if (open && !get(open)) open = null;
      save();
      draw();
      if (side) $(`[data-box=${side}]`)?.focus({ preventScroll: true });
    };

    // ---- Pictures: big photos are made smaller, GIFs stay as they are. ----
    const shrink = (file) => new Promise((resolve, reject) => {
      const reader = new root.FileReader();
      reader.onerror = reject;
      reader.onload = () => {
        const image = new root.Image();
        image.onerror = reject;
        image.onload = () => {
          const scale = Math.min(1, 1200 / Math.max(image.width, image.height));
          if (file.type === "image/gif" || (scale === 1 && file.size < 4e5 && /png|jpeg|webp/.test(file.type))) { resolve(file); return; }
          const canvas = documentRef.createElement("canvas");
          canvas.width = Math.round(image.width * scale);
          canvas.height = Math.round(image.height * scale);
          const context = canvas.getContext("2d");
          context.fillStyle = "#fff";
          context.fillRect(0, 0, canvas.width, canvas.height);
          context.drawImage(image, 0, 0, canvas.width, canvas.height);
          canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("not drawn"))), "image/jpeg", 0.86);
        };
        image.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
    /** Put a picture on its own line: after the line it was dropped on, or at the end. */
    const placePicture = (box, image, at) => {
      let line = at && box.contains(at.startContainer) ? at.startContainer : null;
      if (line === box) line = box.childNodes[at.startOffset] || null;
      while (line && line.parentNode !== box) line = line.parentNode;
      while (line && line.nodeName !== "BR") line = line.nextSibling;
      if (line) { line.before(documentRef.createElement("br"), image); return; }
      if (box.textContent.trim() || box.querySelector("img")) {
        while (box.lastChild?.nodeName === "BR") box.lastChild.remove();
        box.append(documentRef.createElement("br"), documentRef.createElement("br"));
      }
      box.append(image);
    };
    const addPictures = async (area, files, at) => {
      const key = area.dataset.editor;
      const images = [...files].filter((file) => file.type.startsWith("image/"));
      if (!images.length) { say(area, "That wasn't an image file. Save the picture to your Mac first, then drag it in."); return; }
      const here = () => [...page.querySelectorAll("[data-editor]")].find((item) => item.dataset.editor === key);
      for (const file of images) {
        if (here()) say(here(), "Adding the picture…");
        try {
          const small = await shrink(file).catch(() => { throw new Error("it couldn't be read as an image"); });
          const { name } = await send("/cards/pictures", { method: "POST", headers: { "Content-Type": small.type }, body: small });
          const box = here()?.querySelector("[data-box=extra]");
          if (!box) return; // Another card was opened meanwhile.
          placePicture(box, toPage(imageTag(name)).content.firstChild, at);
          typedAt = 0;
          readEdit(box);
        } catch (error) {
          if (here()) say(here(), `${file.name} wasn't added: ${error.message}`);
        }
      }
    };
    const dropPoint = (event) => {
      const position = documentRef.caretPositionFromPoint?.(event.clientX, event.clientY);
      if (!position) return documentRef.caretRangeFromPoint?.(event.clientX, event.clientY) || null;
      const range = documentRef.createRange();
      range.setStart(position.offsetNode, position.offset);
      return range;
    };
    const choosePicture = (image) => {
      for (const old of page.querySelectorAll(".box img.chosen")) old.classList.remove("chosen");
      picture = image;
      const tools = $("[data-picture-tools]");
      if (!tools) return;
      if (!image) { tools.textContent = "or drag one onto the back"; return; }
      image.classList.add("chosen");
      tools.innerHTML = [["Small", "30%"], ["Medium", "55%"], ["Large", "85%"], ["Remove image", ""]].map(([label, width]) => `<button type="button" data-width="${width}">${label}</button>`).join(" ");
    };
    const resizePicture = (width) => {
      const image = picture;
      if (!image) return;
      const box = image.closest(".box");
      typedAt = 0;
      if (width) { image.dataset.width = width; image.style.width = width; } else { image.remove(); choosePicture(null); }
      readEdit(box);
    };

    // ---- Preview: what Anki shows before and after you answer. ----
    const previewBox = $("[data-preview]");
    const showPreview = () => {
      const card = get(preview.key);
      const view = now(card);
      const numbers = clozeNumbers(view.text);
      const number = numbers[preview.index] || 1;
      const css = anking.styles[isAnking(card) ? card.noteType : anking.customType] || FALLBACK_CSS;
      // Colours and the like stay in Anki's own notes, though the editor doesn't keep them.
      const side = (name) => (card.original && view[name] === card[name] ? card.original[name] : view[name]);
      const front = pageHtml(cardFace(side("text"), number, preview.back));
      const back = preview.back ? `<br><hr><div id="extra">${pageHtml(side("extra"))}</div>` : "";
      // Without scripts, and apart from this page's own styles.
      $("[data-preview] iframe").srcdoc = `<!doctype html><html class="${night ? "night-mode" : ""}"><head><meta charset="utf-8"><style>body{margin:0;padding:15px;box-sizing:border-box;min-height:100vh;overflow-wrap:break-word}${css.replace(/<\//g, "<\\/")}</style></head><body class="card card${number}${night ? " nightMode night_mode" : ""}"><div id="text">${front}</div>${back}</body></html>`;
      const which = numbers.length > 1 ? `, card ${preview.index + 1} of ${numbers.length}` : "";
      $("[data-preview-title]").textContent = `Preview: ${preview.back ? "back" : "front"}${which}${numbers.length ? "" : card.ready ? " (no cloze yet)" : " (clozes not loaded)"}`;
      $("[data-do=night]").textContent = night ? "Light mode" : "Night mode";
      $("[data-do=next]").hidden = numbers.length < 2;
      $("[data-do=flip]").textContent = preview.back ? "Show front" : "Show answer";
    };

    // ---- The last look before Anki. ----
    const confirmBox = $("[data-confirm]");
    const askToAdd = () => {
      const cards = all();
      const on = cards.filter((card) => !now(card).off);
      const broken = on.filter(needsCloze);
      const fronts = (title, list, more = () => "") => (list.length ? `<details ${list.length < 6 ? "open" : ""}><summary>${title}</summary><ul>${list.map((card) => `<li>${escapeText(plain(now(card).text).slice(0, 110) || "New card")}${more(card)}</li>`).join("")}</ul></details>` : "");
      const fromAnking = on.filter(isAnking).length;
      const custom = on.length - fromAnking;
      const why = (card) => { const view = now(card); const label = REASONS.find(([name]) => name === view.reason)?.[1]; return label ? ` <b>(${escapeText(view.reason === "other" && view.note ? view.note : label)})</b>` : ""; };
      $("[data-confirm-title]").textContent = broken.length ? "Fix these first" : "Add these cards to Anki?";
      $("[data-confirm-body]").innerHTML = broken.length ? fronts("These cards need a working cloze", broken) : [
        fromAnking && `<p><b>${fromAnking} AnKing note${fromAnking === 1 ? "" : "s"}</b> get${fromAnking === 1 ? "s" : ""} this tag:</p><div class="where">${codes([data.tag])}</div>`,
        custom && `<p><b>${custom} custom note${custom === 1 ? "" : "s"}</b> go${custom === 1 ? "es" : ""} into this deck:</p><div class="where">${codes([data.deck])}</div><p>with these tags:</p><div class="where">${codes(data.customTags)}</div><p class="note">Note type: ${escapeText(data.noteType)}</p>`,
        fronts(`${on.filter(isEdited).length} edited by you`, on.filter(isEdited)),
        fronts(`${cards.length - on.length} left out, and saved so the next deck improves`, cards.filter((card) => now(card).off), why),
        '<p class="note">Anki then syncs to AnkiWeb. Nothing goes to AnkiHub, and no note you already have is changed or deleted.</p>',
      ].filter(Boolean).join("");
      $("[data-do=add]").hidden = broken.length > 0;
      $("[data-do=add]").disabled = false;
      $("[data-confirm-status]").textContent = "";
      confirmBox.showModal();
    };
    const add = async (button) => {
      button.disabled = true;
      $("[data-confirm-status]").textContent = "Starting…";
      root.clearTimeout(saving.timer);
      if (saving.running) await saving.running;
      try {
        await send("/anki", { method: "POST", headers: { "Content-Type": "application/json" }, body: body({ deck: data.deck, tag: data.tag }) });
        saving.waiting = false;
        root.location.reload();
      } catch (error) {
        button.disabled = false;
        $("[data-confirm-status]").textContent = `Not started: ${error.message}`;
      }
    };

    if (!data.closed) onUse(root, page, () => { send("/cards/anking", { method: "POST" }).catch(() => {}); });

    const loadAnking = async () => {
      if (!proposed.some((card) => card.kind === "anking") && data.closed) return;
      anking = { ...anking, status: "loading" };
      $("[data-anki-note]").hidden = true;
      try {
        const found = await send("/cards/anking");
        askedAt = Date.now();
        // The page was drawn before Anki was open. Never change the names under an open question.
        if (found.where && !confirmBox.open) Object.assign(data, { deck: found.where.deck, tag: found.where.anking_tag, customTags: found.where.custom_tags });
        anking = { status: "ready", styles: found.styles, customType: found.custom_type };
        for (const card of proposed) {
          const note = found.notes[card.key];
          if (!note) continue;
          Object.assign(card, { text: normalize(note.text), extra: normalize(note.extra), original: { text: note.text, extra: note.extra }, noteType: note.note_type, ready: true });
        }
      } catch (error) {
        anking = { ...anking, status: "failed" };
        $("[data-anki-note]").hidden = false;
        $("[data-anki-note] span").textContent = `The AnKing cards show without their clozes. ${error.message}`;
      }
      // Leave a box alone while someone is typing in it.
      const typing = documentRef.activeElement?.closest?.("[data-editor]");
      if (!typing) draw(); else if (!narrow.matches) { drawList(); drawBar(); }
      if (previewBox.open) showPreview();
    };

    const actions = {
      file: () => $("[data-files]").click(),
      anki: () => { loadAnking(); drawSide(); },
      close: () => openCard(null),
      undo,
      review: askToAdd,
      add,
      cancel: () => confirmBox.close(),
      preview: (button, key) => { preview = { key, index: 0, back: false }; showPreview(); previewBox.showModal(); $("[data-do=flip]").focus(); },
      flip: () => { preview.back = !preview.back; showPreview(); },
      next: () => { preview = { ...preview, index: (preview.index + 1) % clozeNumbers(now(get(preview.key)).text).length, back: false }; showPreview(); },
      night: () => { night = !night; showPreview(); },
      "close-preview": () => previewBox.close(),
      restore: (button, key) => {
        remember();
        const { text, extra, ...rest } = state.cards[key] || {};
        state.cards[key] = rest;
        save();
        drawCard(key);
        drawSide();
      },
      new: () => {
        remember();
        const key = `new:${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
        state.added.push(key);
        open = key;
        filter = "all";
        $("[data-search]").value = "";
        save();
        draw();
        element(key).scrollIntoView({ block: "center" });
        $("[data-box=text]").focus({ preventScroll: true });
      },
    };
    page.addEventListener("click", (event) => {
      const target = event.target;
      const button = target.closest("button");
      const key = target.closest("[data-card]")?.dataset.card || target.closest("[data-editor]")?.dataset.editor;
      if (target.matches(".box[contenteditable=true] img")) { choosePicture(target); return; }
      if (button?.dataset.width != null) { resizePicture(button.dataset.width); return; }
      if (picture) choosePicture(null);
      if (button?.dataset.filter) { filter = button.dataset.filter; drawList(); drawBar(); }
      else if (button?.dataset.tool) useTool(button.dataset.tool, button.closest("[data-editor]"));
      else if (button?.dataset.reason) {
        remember();
        const reason = button.dataset.reason;
        change(key, { reason: now(get(key)).reason === reason ? "" : reason });
        drawCard(key);
        if (reason === "other") element(key).querySelector("[data-note]")?.focus();
      } else if (button?.dataset.group) {
        remember();
        const cards = inGroup(button.dataset.group).filter((card) => !isLocked(card));
        const off = inGroup(button.dataset.group).every((card) => !now(card).off);
        for (const card of cards) setOff(card.key, off);
        drawList();
        drawBar();
      } else if (button?.dataset.do) actions[button.dataset.do](button, key);
      else if (target === previewBox || target === confirmBox) target.close();
      else if (target.closest(".row .text")) openCard(key);
    });
    // A press on a tool must not take the selection out of the box.
    page.addEventListener("mousedown", (event) => { if (event.target.closest("[data-tool],[data-width]")) event.preventDefault(); });
    page.addEventListener("input", (event) => {
      const { target } = event;
      if (target.dataset.box) readEdit(target);
      else if (target.matches("[data-search]")) drawList();
      else if (target.matches("[data-note]")) change(target.closest("[data-card]").dataset.card, { note: target.value });
    });
    page.addEventListener("change", (event) => {
      const { target } = event;
      if (target.matches("[data-files]")) {
        const area = $("[data-editor]");
        if (area) addPictures(area, [...target.files], null);
        target.value = "";
      } else if (target.matches("[data-keep]")) {
        const key = target.closest("[data-card]").dataset.card;
        remember();
        setOff(key, !target.checked);
        drawCard(key);
        element(key)?.querySelector("[data-keep]").focus({ preventScroll: true });
      }
    });
    page.addEventListener("paste", (event) => {
      const box = event.target.closest?.("[data-box]");
      if (!box) return;
      event.preventDefault();
      const { files } = event.clipboardData;
      if (!files.length) { documentRef.execCommand("insertText", false, event.clipboardData.getData("text/plain")); return; }
      const selection = root.getSelection();
      addPictures(box.closest("[data-editor]"), files, box.dataset.box === "extra" && selection.rangeCount ? selection.getRangeAt(0).cloneRange() : null);
    });
    page.addEventListener("keydown", (event) => {
      const box = event.target.closest?.("[data-box]");
      if (box && (event.metaKey || event.ctrlKey) && !event.shiftKey && event.key.toLowerCase() === "z") { event.preventDefault(); undo(); }
      else if (box && event.key === "Enter" && !event.isComposing) { event.preventDefault(); documentRef.execCommand("insertLineBreak"); }
      else if (box && picture && (event.key === "Backspace" || event.key === "Delete")) { event.preventDefault(); resizePicture(""); }
      else if (event.key === "Enter" && event.target.matches?.(".row .text")) openCard(event.target.closest("[data-card]").dataset.card, true);
    });

    // Text and pictures can also be moved inside a box; the browser does that by itself.
    let inside = false;
    const unmark = () => { for (const area of page.querySelectorAll(".dropping")) area.classList.remove("dropping"); };
    documentRef.addEventListener("dragstart", () => { inside = true; });
    documentRef.addEventListener("dragend", () => { inside = false; unmark(); });
    documentRef.addEventListener("dragleave", (event) => { if (!event.relatedTarget) unmark(); });
    documentRef.addEventListener("dragover", (event) => {
      if (inside) return;
      event.preventDefault();
      unmark();
      const area = event.target.closest?.("[data-editor]");
      const allowed = area && canEdit(get(area.dataset.editor));
      event.dataTransfer.dropEffect = allowed ? "copy" : "none";
      if (allowed) area.classList.add("dropping");
    });
    documentRef.addEventListener("drop", (event) => {
      if (inside) { inside = false; return; }
      event.preventDefault();
      unmark();
      const area = event.target.closest?.("[data-editor]");
      if (area && canEdit(get(area.dataset.editor))) addPictures(area, event.dataTransfer.files, event.target.closest("[data-box=extra]") ? dropPoint(event) : null);
    });
    documentRef.addEventListener("visibilitychange", () => { if (documentRef.visibilityState === "hidden") saveNow(true); });
    root.addEventListener("beforeunload", (event) => { if (saving.waiting) { saveNow(true); if ($("[data-saved]")?.classList.contains("bad")) event.preventDefault(); } });
    narrow.addEventListener("change", draw);

    if (!narrow.matches) open = (proposed.find((card) => card.kind === "anking") || proposed[0])?.key || null;
    draw();
    loadAnking();
  };

  const api = { cardFace, clozeNumbers, draftOf, imageTag, isBroken, onUse, plain };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root.document) {
    if (root.document.readyState === "loading") root.document.addEventListener("DOMContentLoaded", () => start(root.document), { once: true });
    else start(root.document);
  }
})(typeof window !== "undefined" ? window : globalThis);
