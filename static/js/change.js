import { playUrl, speak, stopSound } from "./speech.js";
import { $, api, beginActivity, el, loadSaved, onLeave, saveProgress, savesDone, show, showComplete } from "./ui.js";

// Change the word: hear "cap" while looking at "cat", and type it. The chain builds up down the screen.
const MAX_TRIES = 2;
const CHAIN_PAUSE_MS = 900;     // long enough to see the finished chain before it clears
let s = null;
let pause = null;
let onFinished = null;

export async function startChange(finished) {
  onFinished = finished;
  const saved = await loadSaved("change");
  if (saved) {
    // Carry on after a reload; a word already finished moves on rather than being scored twice.
    beginActivity(saved.tally);
    s = { session: saved.session, chains: saved.chains, idx: saved.idx + (saved.answered ? 1 : 0),
          right: saved.right, tries: saved.tries };
    if (saved.answered) s.tries = 0;
  } else {
    beginActivity();
    const data = await api("/api/change/session", {});
    s = { session: data.session, chains: data.chains, idx: 0, right: 0, tries: 0 };
  }
  s.steps = s.chains.flatMap((c) => c.slice(1).map((to, i) => ({ from: c[i], to, before: c.slice(0, i + 1) })));
  show("change");
  if (s.idx >= s.steps.length) return finish();
  showStep();
}

function save(answered = false) {
  const { session, chains, idx, right, tries, steps } = s;
  saveProgress("change", { session, chains, idx, right, tries, answered,
                           label: `${idx + (answered ? 1 : 0)} of ${steps.length} words` });
}

function play() {
  const { to } = s.steps[s.idx];
  stopSound();
  return to.audio_url ? playUrl(to.audio_url) : speak(to.word);
}

// The chain so far, one word under another.
function drawChain(words) {
  $("change-words").replaceChildren(...words.map((w) => el("div", {}, w.word)));
}

function showStep() {
  save();
  s.busy = false;
  $("change-bar").style.width = `${(100 * s.idx) / s.steps.length}%`;
  drawChain(s.steps[s.idx].before);
  $("change-feedback").hidden = true;
  $("change-form").hidden = false;
  $("change-answer").value = "";
  $("change-answer").focus();
  play();
}

function feedback(kind, result, note, done) {
  $("change-feedback").className = `feedback ${kind}`;
  $("change-result").textContent = result;
  $("change-note").textContent = note;
  $("change-next").hidden = !done;
  $("change-feedback").hidden = false;
  $("change-form").hidden = done;
  if (done) $("change-next").focus();
  else $("change-answer").select();
  $("change-feedback").scrollIntoView({ block: "nearest" });
}

async function check(e) {
  e.preventDefault();
  const typed = $("change-answer").value.trim();
  if (!typed || s.busy) return;
  s.busy = true;
  const { from, to, before } = s.steps[s.idx];
  let r;
  try {
    r = await api("/api/change/answer", { session: s.session, start: from.word, target: to.word, typed, attempt: s.tries + 1 });
  } catch (err) {
    s.busy = false;
    throw err;
  }
  if (r.homophone) {
    s.busy = false;
    return feedback("gentle", "Those are the right sounds!", "Now try another way to spell them.", false);
  }
  s.tries += 1;
  if (!r.correct && s.tries < MAX_TRIES) {
    save();
    s.busy = false;
    feedback("gentle", "Not quite.", "Listen again. Only one sound changes.", false);
    return play();
  }
  if (r.correct && s.tries === 1) s.right += 1;
  save(true);
  drawChain([...before, to]);
  if (!r.correct) return feedback("bad", `The word is ${to.word}.`, "We'll use it for the next one.", true);
  // Right: straight on to the next word, with no button to press. s.busy stays set until it's showing.
  $("change-feedback").hidden = true;
  $("change-answer").value = "";
  if (s.steps[s.idx + 1]?.before.length > 1) return next();
  pause = setTimeout(next, CHAIN_PAUSE_MS);
}

function next() {
  if (s.idx >= s.steps.length) return;      // already finishing
  s.idx += 1;
  s.tries = 0;
  if (s.idx >= s.steps.length) return finish();
  showStep();
}

async function finish() {
  $("change-bar").style.width = "100%";
  await savesDone();
  const r = await api("/api/change/finish", {});
  showComplete({ title: "Great word changing! 🔁",
                 summary: `You got ${s.right} of ${s.steps.length} words on the first try.` }, r.awards, onFinished);
}

onLeave("change", () => { clearTimeout(pause); stopSound(); });
$("change-play").onclick = () => { play(); $("change-answer").focus(); };
$("change-form").addEventListener("submit", check);
$("change-next").onclick = next;
