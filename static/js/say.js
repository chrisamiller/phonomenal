// Say it out loud, a resource for grown-ups to use with her (opened from the progress page).
// She reads a word; a click or the down arrow adds the next one, a sound away. Chains keep coming,
// and nothing is scored or saved.
const words = document.getElementById("say-words");
const button = document.getElementById("say-next");
let chain = [];
let shown = 0;

async function newChain() {
  button.disabled = true;      // also stops a second press while the chain loads
  try {
    const r = await fetch("/api/say/chain" + location.search, { method: "POST" });   // ?student= from the progress page
    if (r.status === 401) return void (location.href = "/login?next=/say");
    if (!r.ok) throw new Error(r.statusText);
    chain = (await r.json()).words;
    shown = 1;
    draw();
  } catch {
    button.textContent = "Couldn't load. Try again";
  }
  button.disabled = false;
  button.focus({ preventScroll: true });
}

function draw() {
  words.replaceChildren(...chain.slice(0, shown).map((w) => {
    const div = document.createElement("div");
    div.textContent = w;
    return div;
  }));
  button.textContent = shown < chain.length ? "Next word ↓" : "New chain ↓";
  button.scrollIntoView({ block: "nearest" });
}

function next() {
  if (button.disabled) return;
  if (shown >= chain.length) return newChain();
  shown += 1;
  draw();
}

button.onclick = next;
document.addEventListener("keydown", (e) => {
  if (e.key !== "ArrowDown") return;
  e.preventDefault();          // don't scroll the page
  if (!e.repeat) next();       // holding the key down shouldn't race through the words
});
newChain();
