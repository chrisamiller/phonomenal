import { sfx } from "./sfx.js";
import { playUrl, speak, stopSound } from "./speech.js";
import { $, api, beginActivity, el, loadSaved, onLeave, saveProgress, savesDone, show, showComplete } from "./ui.js";

// Word Slicer: peel off the prefix and suffix, dot the vowels, slice the root into syllables, then say
// the whole word and check it against a recording. Nothing here is scored.
const STEPS = ["peel", "dot", "slice", "say"];
const HINT_AFTER = 2;           // misses before the answer starts to pulse
const MAX_SAYS = 3;             // "Not yet" this many times, and we move on
const BEAT_MS = 900;            // between steps, to see what just happened
const READ_MS = 1900;           // when there's a sentence to read first
const CLIP_LIMIT_MS = 6000;     // some browsers never report that their voice has finished

let s = null;                   // the session
let w = null;                   // the word being worked on
let run = 0;                    // goes up on leaving, so anything still waiting knows to stop
let onFinished = null;

export async function startSlicer(finished) {
  onFinished = finished;
  run += 1;
  const saved = await loadSaved("slicer");
  if (saved) {
    beginActivity(saved.tally);
    s = { ...saved, idx: saved.idx + (saved.answered ? 1 : 0) };
  } else {
    beginActivity();
    s = { ...(await api("/api/slicer/session", {})), idx: 0, right: 0 };
  }
  show("slicer");
  if (s.idx >= s.items.length) return finish();
  showWord();
}

function save(answered = false) {
  const { session, items, prefixes, suffixes, idx, right } = s;
  saveProgress("slicer", { session, items, prefixes, suffixes, idx, right, answered,
                           label: `${idx + (answered ? 1 : 0)} of ${items.length} words` });
}

// True once the time is up, or false if she has left the game.
async function pause(ms) {
  const mine = run;
  await new Promise((done) => setTimeout(done, ms));
  return mine === run;
}

async function play() {
  const { word, audio_url } = w.item;
  const mine = run;
  stopSound();
  await Promise.race([audio_url ? playUrl(audio_url) : speak(word), new Promise((r) => setTimeout(r, CLIP_LIMIT_MS))]);
  return mine === run;
}

function note(text, kind = "gentle") {
  $("slicer-note").className = `feedback ${kind}`;
  $("slicer-note").textContent = text;
}

function miss(text) {
  w.misses += 1;
  w.wrong += 1;                             // the whole word, for Clean Cut
  sfx("buzz");
  note(text);
  draw();
  const row = $("slicer-word");
  row.classList.remove("shake");
  void row.offsetWidth;                     // restart the animation
  row.classList.add("shake");
}

function startStep(step, prompt) {
  Object.assign(w, { step, misses: 0, busy: false });
  $("slicer-prompt").textContent = prompt;
  for (const li of $("slicer-steps").children) {
    const n = STEPS.indexOf(li.dataset.step), now = STEPS.indexOf(step);
    li.className = n < now ? "done" : n === now ? "now" : "";
    if (n === now) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current");
  }
  $("slicer-peel-actions").hidden = step !== "peel";
  $("slicer-say-actions").hidden = step !== "say";
  draw();
}

function showWord() {
  save();
  const item = s.items[s.idx];
  w = { item, picked: new Set(), off: { prefix: false, suffix: false }, lit: new Set(), cuts: [], says: 0, pieces: [], wrong: 0 };
  $("slicer-bar").style.width = `${(100 * s.idx) / s.items.length}%`;
  $("slicer-ask").hidden = true;
  note("Tap the letters of a prefix or suffix. Then press Peel.", "plain");
  startStep("peel", "Is there a part you can peel off?");
  const stage = $("slicer-stage");
  stage.classList.remove("arrive");
  void stage.offsetWidth;
  stage.classList.add("arrive");
}

// ---------------------------------------------------------------- drawing

// Letters sit together on one plain block, with nothing drawn between them.
const block = (cells) => el("span", { class: "sl-block" }, cells);
const letter = (text, attrs) => el("button", { type: "button", class: "sl-letter", ...attrs }, text);

function draw() {
  const row = $("slicer-word");
  const focused = row.contains(document.activeElement) ? document.activeElement.dataset.key : null;
  const { item, step, off } = w;
  $("slicer-prefix").textContent = off.prefix && step !== "say" ? `${item.prefix}-` : "";
  $("slicer-suffix").textContent = off.suffix && step !== "say" ? `-${item.suffix}` : "";
  const [cells, width] = { peel: drawPeel, dot: drawDots, slice: drawSlices, say: drawPieces }[step]();
  row.style.setProperty("--n", width);
  row.replaceChildren(...cells);
  if (focused) row.querySelector(`[data-key="${focused}"]`)?.focus();
}

function drawPeel() {
  const { item, picked, misses, busy } = w;
  const [lo, hi] = left();
  const hint = misses >= HINT_AFTER ? affixes()[0] : null;
  const cells = [];
  for (let i = lo; i < hi; i++) {
    cells.push(letter(item.word[i], {
      "data-key": i, "aria-pressed": String(picked.has(i)), disabled: busy,
      class: `sl-letter${picked.has(i) ? " picked" : ""}${hint && i >= hint.from && i < hint.to ? " hint" : ""}`,
      onclick: () => { if (picked.has(i)) picked.delete(i); else picked.add(i); draw(); },
    }));
  }
  $("slicer-peel").disabled = busy || !picked.size;
  $("slicer-whole").disabled = busy;
  $("slicer-whole").classList.toggle("hint", Boolean(item.trap) && misses >= HINT_AFTER);
  return [[block(cells)], hi - lo];
}

// The root in groups: a vowel team is one group with one dot over it.
function groups() {
  const { root, dots } = w.item, out = [];
  for (let i = 0; i < root.length;) {
    const dot = dots.find((d) => d.at === i);
    const text = dot ? dot.text : root[i];
    out.push({ at: i, text, dot });
    i += text.length;
  }
  return out;
}

const dotClass = (dot) => !dot || !w.lit.has(dot.at) ? "" : dot.silent ? " ghost" : " lit";

function drawDots() {
  const cells = groups().map(({ at, text, dot }) => el("span", {
    class: `sl-team${dotClass(dot)}${dot && !dot.silent && !w.lit.has(dot.at) && w.misses >= HINT_AFTER ? " hint" : ""}`,
  }, [...text].map((c, i) => letter(c, { "data-key": at + i, disabled: w.busy, onclick: () => tapVowel(at + i) }))));
  return [[block(cells)], w.item.root.length];
}

const SPACE = 0.5;              // the space a slice opens up, next to a letter's width (also in style.css)

function drawSlices() {
  const { root, cuts } = w.item;
  const wanted = w.misses >= HINT_AFTER ? cuts.find((c, k) => w.cuts[k] == null) : null;
  const cells = [];             // blocks, with the slices made so far between them
  let part = [];
  for (const { at, text, dot } of groups()) {
    [...text].forEach((c, i) => {
      const pos = at + i;
      if (pos) {
        const cut = w.cuts.includes(pos);
        const gap = el("button", {
          type: "button", class: `sl-gap${cut ? " cut" : ""}${wanted?.at === pos ? " hint" : ""}`, "data-key": pos,
          disabled: w.busy || cut, "aria-label": `Slice between ${root[pos - 1]} and ${c}`, onclick: () => tapGap(pos),
        });
        if (cut) { cells.push(block(part), gap); part = []; } else part.push(gap);
      }
      // One dot per team, centered over it.
      part.push(el("span", { class: `sl-letter${dot?.silent ? " ghost" : ""}` }, c,
                    dot && !dot.silent && i === 0 ? el("i", { class: "sl-dot", style: `--len: ${text.length}` }) : null));
    });
  }
  cells.push(block(part));
  return [cells, root.length + cuts.length * SPACE];   // room for every slice, so letters never change size
}

function drawPieces() {
  const cells = w.pieces.map((p, i) => el("span", { class: `sl-piece p${i % 4}` }, p));
  return [cells, w.item.word.length * 0.65 + w.pieces.length * 0.6];
}

// ---------------------------------------------------------------- 1. peel

// The part of the word that's still on the belt.
function left() {
  const { word, prefix, suffix } = w.item;
  return [w.off.prefix ? prefix.length : 0, word.length - (w.off.suffix ? suffix.length : 0)];
}

// The real prefix and suffix still to peel. A trap word has none.
function affixes() {
  const { word, prefix, suffix } = w.item, out = [];
  if (prefix && !w.off.prefix) out.push({ side: "prefix", from: 0, to: prefix.length });
  if (suffix && !w.off.suffix) out.push({ side: "suffix", from: word.length - suffix.length, to: word.length });
  return out;
}

async function peel() {
  if (w.busy || !w.picked.size) return;
  const picked = [...w.picked].sort((a, b) => a - b);
  const same = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
  const letters = (parts) => parts.flatMap((p) => Array.from({ length: p.to - p.from }, (_, i) => p.from + i));
  const todo = affixes();
  const hit = [...todo.map((p) => [p]), todo].find((parts) => parts.length && same(letters(parts), picked));
  w.picked.clear();
  if (!hit) return miss(whyNot(picked, todo));
  for (const p of hit) w.off[p.side] = true;
  w.misses = 0;
  sfx("pop");
  if (affixes().length) {
    note("Pop! Can you peel anything else?", "good");
    return draw();
  }
  w.busy = true;
  note(`Pop! The root word is “${w.item.root}.”`, "good");
  draw();
  if (await pause(READ_MS)) startDots();
}

function whyNot(picked, todo) {
  const { item } = w, [lo, hi] = left();
  const from = picked[0], to = picked[picked.length - 1] + 1;
  const text = item.word.slice(from, to), rest = item.word.slice(lo, from) + item.word.slice(to, hi);
  const inOneRun = to - from === picked.length;
  if (inOneRun && text === item.trap && (item.at_start ? from === 0 : to === hi)) {
    return `Take away “${text}” and you get “${rest}.” Is that a real word?`;
  }
  if (inOneRun && !rest) return "That's the whole word! Peel off just one part.";
  const known = inOneRun && (s.prefixes.includes(text) ? "prefix" : s.suffixes.includes(text) ? "suffix" : null);
  const atStart = from === lo, atEnd = to === hi;
  if (!inOneRun || !(atStart || atEnd)) {
    if (inOneRun && todo.some((p) => (p.side === "prefix" && p.to === from && s.prefixes.includes(text))
                                  || (p.side === "suffix" && p.from === to && s.suffixes.includes(text)))) {
      return "Good eye! Start with the part on the outside.";
    }
    return "A prefix is at the start of the word. A suffix is at the end.";
  }
  const part = todo.find((p) => (atStart ? p.side === "prefix" : p.side === "suffix"));
  if (part) {
    return to - from < part.to - part.from ? `Almost! That ${part.side} has more letters.`
      : `Almost! That's too many letters for the ${part.side}.`;
  }
  if (known === (atStart ? "prefix" : "suffix")) {
    return item.trap ? `Good eye! But “${item.word}” is one whole word.`
      : `Good eye! We're keeping “${item.root}” whole this time.`;
  }
  return `“${text}” isn't a prefix or suffix. Look for a part you've seen on other words.`;
}

async function nothingToPeel() {
  if (w.busy) return;
  w.picked.clear();
  if (!w.item.trap) return miss("Look again. There's a part that comes off.");
  w.busy = true;
  sfx("done");
  note(`You got it! “${w.item.word}” is one whole word.`, "good");
  draw();
  save(true);
  if (await play() && await pause(BEAT_MS)) nextWord();
}

// ---------------------------------------------------------------- 2. dot the vowels

function startDots() {
  note("Vowels that work as a team share one dot.", "plain");
  startStep("dot", "Tap every vowel sound.");
}

async function tapVowel(i) {
  if (w.busy) return;
  const { root, dots } = w.item;
  const dot = dots.find((d) => i >= d.at && i < d.at + d.text.length);
  if (!dot) {
    return miss(root[i] === "u" && root[i - 1] === "q" ? "Q and u stick together to say “kw.” That u doesn't get a dot."
      : `“${root[i]}” is a consonant here. Look for a, e, i, o, u, and sometimes y.`);
  }
  if (w.lit.has(dot.at)) return;
  w.lit.add(dot.at);
  w.misses = 0;
  if (dot.silent) {
    sfx("pop");
    note("Silent e! It makes no sound, so it gets no dot.", "good");
  } else {
    sfx("dot");
    note(dot.text.length > 1 ? `“${dot.text}” is a team. One sound, one dot.` : "Yes!", "good");
  }
  const voiced = dots.filter((d) => !d.silent);
  if (!voiced.every((d) => w.lit.has(d.at))) return draw();
  w.busy = true;
  draw();
  const hidden = dots.filter((d) => !w.lit.has(d.at));
  if (hidden.length) {
    if (!(await pause(BEAT_MS))) return;
    hidden.forEach((d) => w.lit.add(d.at));
    sfx("pop");
    note("The last e is silent. No dot!", "good");
    draw();
  }
  if (!(await pause(hidden.length || dot.silent || dot.text.length > 1 ? READ_MS : BEAT_MS))) return;
  note(`${voiced.length} dots, so ${voiced.length} syllables. Tap between two letters to slice.`, "good");
  startStep("slice", "Slice between the syllables.");
}

// ---------------------------------------------------------------- 3. slice

async function tapGap(pos) {
  if (w.busy) return;
  const { dots, cuts } = w.item;
  const k = cuts.findIndex((c, n) => w.cuts[n] == null && (c.at === pos || c.also === pos));
  if (k < 0) {
    const team = dots.find((d) => pos > d.at && pos < d.at + d.text.length);
    if (team) return miss(`“${team.text}” is a team. Keep it together.`);
    const voiced = dots.filter((d) => !d.silent);
    const zone = voiced.filter((d) => d.at < pos).length - 1;       // which pair of dots this is between
    if (zone < 0 || zone >= cuts.length) return miss("Each piece needs a dot. One of those wouldn't have any.");
    if (w.cuts[zone] != null) return note("You already sliced between those two dots.");
    return miss("Close! It's between the right dots. Try another spot.");
  }
  w.cuts[k] = pos;
  w.misses = 0;
  w.busy = true;
  sfx("slice");
  note("Nice slice!", "good");
  draw();
  if (pos !== cuts[k].at) {             // ca-bin: fine, but it's usually written cab-in
    if (!(await pause(BEAT_MS))) return;
    w.cuts[k] = cuts[k].at;
    sfx("snap");
    note("That works! It's usually split right here.", "good");
  }
  w.busy = false;
  if (cuts.some((c, n) => w.cuts[n] == null)) return draw();    // the next slice doesn't wait for the note to be read
  w.busy = true;
  draw();
  if (await pause(pos === cuts[k].at ? BEAT_MS : READ_MS - BEAT_MS)) startSay();
}

// ---------------------------------------------------------------- 4. say it

async function startSay() {
  const { prefix, slices, suffix, say } = w.item;
  w.pieces = [prefix, ...slices, suffix].filter(Boolean);
  $("slicer-hear").disabled = true;
  sfx("snap");
  note("Back together!", "good");
  startStep("say", "Sound it out, then say it out loud.");
  if (say.length !== w.pieces.length) {
    if (!(await pause(BEAT_MS))) return;
    w.pieces = say;
    sfx("snap");
    note("Here, -ed isn't its own beat. It joins the last syllable.", "good");
    draw();
  } else {
    note("Say it first. Then press Hear it to check.", "plain");
  }
  $("slicer-hear").disabled = false;
  $("slicer-hear").focus();
}

async function hear() {
  if (w.busy) return;
  $("slicer-hear").disabled = true;
  const here = await play();
  $("slicer-hear").disabled = false;
  if (!here) return;
  if (!$("slicer-ask").hidden) return;
  $("slicer-ask").hidden = false;
  $("slicer-yes").focus();
}

async function answer(gotIt) {
  if (w.busy) return;
  w.says += 1;
  // Only a note for the progress page, so a failed save shouldn't stop the game.
  api("/api/slicer/said", { session: s.session, word: w.item.word, got_it: gotIt, attempt: w.says, clean: w.wrong === 0 }).catch(() => {});
  if (!gotIt && w.says < MAX_SAYS) {
    note("That's okay. Listen again, then say it with me.");
    $("slicer-ask").hidden = true;
    return hear();
  }
  w.busy = true;
  if (gotIt) s.right += 1;
  save(true);
  $("slicer-ask").hidden = true;
  $("slicer-hear").disabled = true;
  stopSound();
  if (gotIt) sfx("done");
  note(gotIt ? `You read “${w.item.word}”!` : "That's a tricky one. Good work sticking with it.", gotIt ? "good" : "gentle");
  if (await pause(READ_MS)) nextWord();
}

// ---------------------------------------------------------------- moving on

function nextWord() {
  s.idx += 1;
  if (s.idx >= s.items.length) return finish();
  showWord();
}

async function finish() {
  $("slicer-bar").style.width = "100%";
  await savesDone();
  const r = await api("/api/slicer/finish", {});
  const sliced = s.items.filter((i) => !i.trap).map((i) => i.say.join("·"));
  showComplete({ title: "Great slicing! 🍉", summary: "You took these long words apart:", list: sliced },
               r.awards, onFinished);
}

onLeave("slicer", () => { run += 1; stopSound(); });
$("slicer-peel").onclick = peel;
$("slicer-whole").onclick = nothingToPeel;
$("slicer-hear").onclick = hear;
$("slicer-yes").onclick = () => answer(true);
$("slicer-notyet").onclick = () => answer(false);
