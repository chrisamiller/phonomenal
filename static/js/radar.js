import { sfx } from "./sfx.js";
import { playUrl, speak, stopSound } from "./speech.js";
import { $, api, beginActivity, el, loadSaved, onLeave, saveProgress, savesDone, show, showComplete } from "./ui.js";

// Word Radar: two spellings, pick the one that looks right. First a real word against one that sounds the
// same, then two made-up words where one breaks the rules. Nothing is said before she picks, as the sound
// can't help. Afterwards a tap says the real word; made-up words are never said aloud. The streak is only for show: it never changes the credits.
const BLOCKS = {
  A: { name: "Real or Sound-Alike", prompt: "Which one is the real spelling?",
       intro: "Both words sound the same, but only one is spelled right. Go with what looks right." },
  B: { name: "English or Impossible", prompt: "Which one could be an English word?",
       intro: "These words are all made up. One of each pair could be English. The other one breaks the rules." },
};
const HIT_MS = 1200;            // then the next pair comes up by itself
const RETRY_AFTER = 4;          // a missed pair comes back this many rounds later
const CLIP_LIMIT_MS = 6000;     // some browsers never report that their voice has finished
const FONT_KEY = "radar-dyslexic-font";

const SPEAKER = () => el("i", { "aria-hidden": "true" }, "🔊");
const canHear = (item) => item.freq === "A";

let s = null;                   // the session; s.queue is the rounds: { i: which item, retry }
let round = null;               // { item, retry, right: the button with the right word }
let phase = "off";              // intro, scan, hit, miss
let block = null;               // which block's intro has been shown
let timer = null;
let run = 0;                    // goes up with each round and on leaving, so anything still waiting knows to stop
let posts = [];
let onFinished = null;

export async function startRadar(finished) {
  onFinished = finished;
  block = null;
  posts = [];
  const saved = await loadSaved("radar");
  if (saved) {
    beginActivity(saved.tally);
    s = { ...saved, pos: saved.pos + (saved.answered ? 1 : 0) };
  } else {
    beginActivity();
    const fresh = await api("/api/radar/session", {});
    s = { ...fresh, queue: fresh.items.map((_, i) => ({ i, retry: false })), pos: 0, streak: 0, best: 0, right: 0, missed: [] };
  }
  show("radar");
  nextRound();
}

const pairsDone = (upTo) => s.queue.slice(0, upTo).filter((q) => !q.retry).length;

function save(answered = false) {
  const { session, items, tiers, queue, pos, streak, best, right, missed } = s;
  saveProgress("radar", { session, items, tiers, queue, pos, streak, best, right, missed, answered,
                          label: `${pairsDone(pos + (answered ? 1 : 0))} of ${items.length} pairs` });
}

function note(text, kind = "plain") {
  $("radar-note").className = `feedback ${kind}`;
  $("radar-note").textContent = text;
}

function nextButton(text) {
  $("radar-next").textContent = text || "Next";
  $("radar-next").classList.toggle("rd-off", !text);
  if (text) $("radar-next").focus({ preventScroll: true });
}

function drawStreak() {
  $("radar-streak").textContent = s.streak > 1 ? `×${s.streak} in a row` : "";
}

function nextRound() {
  clearTimeout(timer);
  run += 1;
  stopSound();
  if (s.pos >= s.queue.length) return finish();
  const { i, retry } = s.queue[s.pos];
  const item = s.items[i];
  save();
  $("radar-bar").style.width = `${(100 * pairsDone(s.pos)) / s.items.length}%`;
  $("radar-tier").textContent = `${BLOCKS[item.freq].name} · Level ${s.tiers[item.freq].tier}: ${s.tiers[item.freq].name}`;
  drawStreak();
  if (block !== item.freq) return showIntro(item.freq);
  scan(item, retry);
}

function showIntro(freq) {
  block = freq;
  phase = "intro";
  $("radar-prompt").textContent = BLOCKS[freq].name;
  $("radar-sentence").hidden = false;
  $("radar-sentence").textContent = BLOCKS[freq].intro;
  $("radar-stage").hidden = true;
  note("Tap a word, or use the ← and → keys. There's no timer.");
  nextButton("Start");
}

// Letters as big as they can be. On a phone, longer words go one above the other.
function fit() {
  const n = Math.max(round.item.word.length, round.item.foil.length);
  $("radar-stage").style.setProperty("--n", n);
  $("radar-stage").classList.toggle("long", n > ($("radar").classList.contains("dyslexic") ? 4 : 6));
}

function scan(item, retry) {
  phase = "scan";
  const right = Math.random() < 0.5 ? "left" : "right";
  round = { item, retry, right };
  $("radar-prompt").textContent = item.sentence ? "Which one fits?" : BLOCKS[item.freq].prompt;
  $("radar-sentence").hidden = !item.sentence;
  $("radar-sentence").textContent = item.sentence.replace("___", "_____");
  const stage = $("radar-stage");
  stage.hidden = false;
  fit();
  for (const side of ["left", "right"]) {
    const b = $(`radar-${side}`);
    b.className = "rd-blip";
    b.removeAttribute("aria-label");
    b.replaceChildren(el("span", {}, side === right ? item.word : item.foil));
  }
  stage.classList.remove("sweep");
  void stage.offsetWidth;       // restart the animation
  stage.classList.add("sweep");
  note(retry ? "This pair is back for another look." : "");
  nextButton(null);
  $("radar-prompt").focus({ preventScroll: true });
}

// The word with the part that matters picked out.
const marked = (word, [from, to]) => el("span", {}, word.slice(0, from), el("mark", {}, word.slice(from, to)), word.slice(to));

function pick(side) {
  const { item, retry, right } = round;
  const hit = side === right;
  const winner = $(`radar-${right}`), loser = $(`radar-${right === "left" ? "right" : "left"}`);
  if (!retry) {
    posts.push(api("/api/radar/answer", { session: s.session, freq: item.freq, word: item.word, right: hit }).catch(() => {}));
    if (hit) s.right += 1;
    else {
      s.missed.push({ freq: item.freq, word: item.word });
      // Back in a few rounds, but before the other block starts.
      let at = s.pos + 1;
      while (at < s.queue.length && at <= s.pos + RETRY_AFTER && s.items[s.queue[at].i].freq === item.freq) at += 1;
      s.queue.splice(at, 0, { i: s.queue[s.pos].i, retry: true });
    }
  }
  s.streak = hit ? s.streak + 1 : 0;
  s.best = Math.max(s.best, s.streak);
  drawStreak();
  winner.classList.add("won");
  if (canHear(item)) winner.setAttribute("aria-label", `Hear ${item.word}`);
  if (item.sentence) $("radar-sentence").textContent = item.sentence.replace("___", item.word);
  phase = hit ? "hit" : "miss";
  if (hit) {
    sfx("ping", s.streak);
    loser.classList.add("gone");
    if (canHear(item)) winner.append(SPEAKER());
    note(s.streak % 5 === 0 ? `${s.streak} in a row!` : "Got it!", "good");
    timer = setTimeout(advance, HIT_MS);
  } else {
    sfx("blip");
    loser.classList.add("off");
    loser.replaceChildren(marked(item.foil, item.bad));
    winner.replaceChildren(marked(item.word, item.good), ...(canHear(item) ? [SPEAKER()] : []));
    note(`It's “${item.word}.” ${item.tag}.`, "gentle");
    nextButton("Next");
  }
  save(true);
}

function advance() {
  s.pos += 1;
  nextRound();
}

async function hear() {
  const { word, audio_url } = round.item;
  const mine = run += 1;
  clearTimeout(timer);          // wait for the word before moving on
  stopSound();
  await Promise.race([audio_url ? playUrl(audio_url) : speak(word), new Promise((r) => setTimeout(r, CLIP_LIMIT_MS))]);
  if (mine === run && phase === "hit") timer = setTimeout(advance, HIT_MS / 3);
}

function tap(side) {
  if (phase === "scan") pick(side);
  else if (side === round.right && canHear(round.item) && phase !== "intro") hear();
  else if (phase === "hit") advance();
}

async function finish() {
  phase = "off";
  $("radar-bar").style.width = "100%";
  await Promise.all([...posts, savesDone()]);
  const r = await api("/api/radar/finish", {});
  const ups = Object.keys(BLOCKS).filter((f) => r.tiers[f].tier > s.tiers[f].tier)
    .map((f) => ` New level in ${BLOCKS[f].name}: ${r.tiers[f].name}!`);
  const missed = s.missed.filter((m) => m.freq === "A").map((m) => m.word);
  showComplete({
    title: "Radar clear! 📡",
    summary: `${s.right} of ${s.items.length} on the first look. Best run: ${s.best} in a row.${ups.join("")}`
      + (missed.length ? " Spellings to remember:" : ""),
    list: missed,
  }, r.awards, onFinished);
}

function setFont(on) {
  $("radar").classList.toggle("dyslexic", on);
  $("radar-font").setAttribute("aria-pressed", String(on));
  if (round) fit();
  try { localStorage.setItem(FONT_KEY, on ? "1" : ""); } catch { /* private window: just for now */ }
}

onLeave("radar", () => { run += 1; phase = "off"; clearTimeout(timer); stopSound(); });
$("radar-left").onclick = () => tap("left");
$("radar-right").onclick = () => tap("right");
$("radar-stage").onclick = (e) => { if (e.target === e.currentTarget && phase === "hit") advance(); };
$("radar-next").onclick = () => {
  if (phase === "intro") nextRound();
  else if (phase === "miss") advance();
};
$("radar-font").onclick = () => setFont(!$("radar").classList.contains("dyslexic"));
document.addEventListener("keydown", (e) => {
  const side = { ArrowLeft: "left", ArrowRight: "right" }[e.key];
  if (!side || e.repeat || e.metaKey || e.ctrlKey || e.altKey || $("radar").hidden) return;
  if (phase === "scan") { e.preventDefault(); pick(side); }
  else if (phase === "hit") { e.preventDefault(); advance(); }
});
try { setFont(Boolean(localStorage.getItem(FONT_KEY))); } catch { /* keep the usual font */ }
