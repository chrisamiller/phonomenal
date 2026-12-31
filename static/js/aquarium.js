import { ART, EFFECTS, SAND_TOP, artSvg, sceneLights, sceneSvg, tankSvg } from "./art.js";
import { $, api, celebrate, closeSheet, el, notify, onLeave, openSheet, setBalance, show } from "./ui.js";

const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
const BOTTOM = 7;            // bottom items stand this far (% of tank height) above the bottom edge
const rand = (a, b) => a + Math.random() * (b - a);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

let view = null;
let moving = false;
let night = isNightTime();
let anim = null;
let world = null;            // the live tank: size, fish, food, decorations
let taps = { uid: null, n: 0 };

function isNightTime() {
  const h = new Date().getHours();
  return h >= 19 || h < 7;
}

export async function openAquarium() {
  view = await api("/api/aquarium");
  show("aquarium");
  render();
}

function render(arrival = null) {
  const p = view.project;
  $("aq-name").textContent = p.name;
  setBalance(view.balance);
  $("aq-capacity").textContent = `${p.items.length} of ${view.capacity} spaces used`;
  $("aq-move").textContent = moving ? "✓ Done moving" : "✋ Move things";
  $("aq-night").textContent = night ? "☀️ Daytime" : "🌙 Night-time";
  drawTank($("tank"), p, !still);
  if (arrival) arrive(arrival);
}

// ---------------------------------------------------------------- drawing

// Draws a project into `tank`. Live tanks animate; gallery tanks and shop previews are still.
function drawTank(tank, p, live) {
  tank.classList.toggle("moving", live && moving);
  tank.classList.toggle("night", tank.id === "tank" && night);
  const effects = p.tank?.effects || [];
  tank.classList.toggle("has-nightlight", effects.includes("fx-nightlight"));
  const fx = el("div", { class: "fx" });
  tank.replaceChildren(el("div", { class: "scene", html: sceneSvg(p.tank?.background, p.tank?.sand) }),
    el("div", { class: "night-overlay" }),
    el("div", { class: "scene-lights", html: sceneLights(p.tank?.background) }), fx,
    ...(tank.id === "tank" ? [el("div", { class: "plankton" }, ...Array.from({ length: 14 }, (_, i) =>
      el("span", { style: `left:${(i * 37) % 100}%;top:${10 + ((i * 29) % 70)}%;animation-delay:-${i * 0.9}s` })))] : []),
    ...effectLayers(effects));
  if (tank === $("tank")) {
    cancelAnimationFrame(anim);
    world = live ? { tank, fx, fish: [], food: [], decor: [], W: 0, H: 0 } : null;
  }

  for (const it of p.items) {
    const a = ART[it.item];
    if (!a) continue;
    const node = el("div", { class: `item ${a.move === "swim" ? "swimmer" : "bottom"} kind-${a.kind || it.item}${a.glow ? " glow" : ""}${a.lights ? " lit" : ""}`,
                             "data-uid": it.uid, html: tankSvg(it.item) });
    node.style.width = `${a.w}%`;
    node.style.setProperty("--blink", `-${rand(0, 5).toFixed(1)}s`);   // don't all blink at once
    if (a.move === "swim") {
      if (live && world) {
        const shadow = el("div", { class: "fish-shadow" });
        tank.append(shadow, node);
        world.fish.push(newFish(it, a, node, shadow));
        node.addEventListener("pointerdown", (e) => { e.stopPropagation(); tapFish(it.uid); });
      } else {
        node.style.left = `${it.x}%`;
        node.style.top = `${Math.min(it.y, 60)}%`;
        tank.append(node);
      }
    } else {
      node.style.left = `${it.x}%`;
      node.style.bottom = `${BOTTOM}%`;
      if (a.bubbles) {
        const [bx, by] = a.bubbleAt || [];   // where they come from, if not the middle
        node.append(...[0, 1, 2, 3].map((i) => el("span", { class: `bubble b${i}`,
          style: a.bubbleAt ? `left:${bx + [0, -3, 3, 1][i]}%;bottom:${by}%` : null })));
      }
      if (a.blobs) node.append(...[0, 1, 2, 3].map((i) => el("span", { class: `lava l${i}` })));
      if (a.bigBubble) node.append(el("span", { class: "big-bubble" }));
      tank.append(node);
      if (live && world) {
        world.decor.push({ it, a, node });
        node.addEventListener("pointerdown", (e) => moving ? startDrag(e, node, it) : poke(e, node));
      }
    }
  }
  if (p.items.some((it) => ART[it.item]?.disco)) tank.append(discoLights());
  if (live && world) {
    tank.onpointerdown = (e) => { if (!moving) dropFood(e); };
    measure();
    startAnimation();
  }
}

// Tank effects: a bubble machine in the corner, a moon night light.
function effectLayers(effects) {
  const out = [];
  if (effects.includes("fx-bubbles")) {
    out.push(el("div", { class: "bubble-machine" }, el("div", { class: "pump", html: EFFECTS["fx-bubbles"] }),
      ...Array.from({ length: 12 }, (_, i) => el("span", {
        style: `left:${3 + (i * 7) % 6}%;animation-delay:-${(i * 0.53).toFixed(2)}s;animation-duration:${(4.2 + (i % 4) * 0.6).toFixed(1)}s;` +
          `--s:${(0.6 + (i % 3) * 0.3).toFixed(1)}` }))));
  }
  if (effects.includes("fx-nightlight")) {
    out.push(el("div", { class: "nightlight-glow" }), el("div", { class: "nightlight", html: EFFECTS["fx-nightlight"] }));
  }
  return out;
}

// Spots of light from the disco ball, sweeping around the tank.
function discoLights() {
  const colors = ["#ff8fab", "#ffd43b", "#74c0fc", "#b197fc", "#8ce99a", "#fff"];
  return el("div", { class: "disco-lights" }, ...Array.from({ length: 14 }, (_, i) => el("span", {
    style: `left:${(i * 29) % 92}%;top:${8 + ((i * 41) % 70)}%;background:${colors[i % colors.length]};animation-delay:-${(i * 0.8).toFixed(1)}s`,
  })));
}

function measure() {
  const r = world.tank.getBoundingClientRect();
  const [oldW, oldH] = [world.W, world.H];
  world.W = r.width;
  world.H = r.height;
  for (const f of world.fish) {
    const [, , vw, vh] = f.a.vb.split(" ").map(Number);
    f.w = (f.a.w / 100) * world.W;
    f.h = f.w * (vh / vw);
    if (oldW) {
      f.x *= world.W / oldW; f.y *= world.H / oldH; f.tx *= world.W / oldW; f.ty *= world.H / oldH;
    } else {
      f.x = (f.it.x / 100) * world.W;
      f.y = f.kind === "crawl" ? sandY(f) : f.kind === "boats" ? surfaceY(f) : clamp((f.it.y / 100) * world.H, top(), floor(f));
      pickTarget(f);
    }
  }
}

const top = () => world.H * 0.07;
const floor = (f) => world.H * SAND_TOP - f.h * 0.85;
const sandY = (f) => world.H * 0.93 - f.h;                    // crawlers sit on the sand
const surfaceY = (f) => world.H * 0.045 - f.h * 0.72;         // boats float with their hulls in the water
const NO_FOOD = ["jelly", "boats", "crawl"];                  // these don't come for food
const NO_TURN = ["octopus", "jelly", "boats"];
const STAYS_PUT = ["boats", "crawl"];                         // no laps around the tank: they keep to the surface / sand
const PREY = (o) => !["cat", "boats", "crawl", "jelly", "blob", "octopus"].includes(o.kind);

// ---------------------------------------------------------------- fish behaviour

function newFish(it, a, node, shadow) {
  return { it, a, node, shadow, kind: a.kind, x: 0, y: 0, vx: 0, vy: 0, tx: 0, ty: 0, w: 0, h: 0,
           face: Math.random() < 0.5 ? 1 : -1, wait: rand(0, 2), boost: 0, phase: rand(0, 6), path: [],
           near: Math.random() < 0.65, eaten: 0, fullUntil: 0, hideUntil: 0, pulse: rand(0, 1.8) };
}

// Where a fish heads next, by personality.
function pickTarget(f) {
  const { W, H } = world;
  const maxX = W - f.w;
  const anyWhere = () => [rand(0, maxX), rand(top(), floor(f))];
  let [tx, ty] = anyWhere();
  const plants = world.decor.filter((d) => ["seaweed", "kelp-forest", "fan-coral", "anemone"].includes(d.it.item));
  const anemone = world.decor.find((d) => d.it.item === "anemone");
  switch (f.kind) {
    case "clown":       // stays close to its anemone
      if (anemone) {
        const ax = (anemone.it.x / 100) * W + (anemone.a.w / 200) * W;
        tx = clamp(ax - f.w / 2 + rand(-1.2, 1.2) * f.w, 0, maxX);
        ty = clamp(H * SAND_TOP - H * 0.22 + rand(-0.6, 0.6) * f.h, top(), floor(f));
      }
      break;
    case "seahorse":    // drifts between plants
      if (plants.length) {
        const pl = plants[Math.floor(Math.random() * plants.length)];
        tx = clamp((pl.it.x / 100) * W + rand(-0.5, 1.5) * f.w, 0, maxX);
      }
      ty = rand(H * 0.35, floor(f));
      break;
    case "turtle":      // long glides, sometimes up to the surface for air
      ty = Math.random() < 0.25 ? top() : rand(top(), floor(f));
      tx = f.x < W / 2 ? rand(W * 0.5, maxX) : rand(0, W * 0.4);
      break;
    case "shark":       // slow, wide, mid-water
      tx = f.x < W / 2 ? rand(W * 0.45, maxX) : rand(0, W * 0.2);
      ty = rand(H * 0.18, Math.max(H * 0.2, floor(f) - H * 0.1));
      break;
    case "angler":      // keeps to the deep, dim water
      ty = rand(H * 0.45, floor(f));
      break;
    case "blob":        // hangs about near the bottom
      ty = rand(H * 0.55, floor(f));
      break;
    case "crawl":       // creeps a little way along the sand
      tx = clamp(f.x + rand(-0.25, 0.25) * W, 0, maxX);
      ty = sandY(f);
      break;
    case "boats":       // float along the surface
      ty = surfaceY(f);
      break;
    case "cat": {       // picks a fish to chase (it never catches one)
      const prey = world.fish.filter((o) => o !== f && PREY(o));
      f.prey = prey.length ? prey[Math.floor(Math.random() * prey.length)] : null;
      f.chase = rand(5, 9);
      break;
    }
    case "octopus":     // sometimes hides behind a decoration for a while
      if (world.decor.length && Math.random() < 0.5) {
        const d = world.decor[Math.floor(Math.random() * world.decor.length)];
        tx = clamp((d.it.x / 100) * W + (d.a.w / 200) * W - f.w / 2, 0, maxX);
        ty = H * (1 - BOTTOM / 100) - f.h * 0.95;
        f.hiding = true;
      } else {
        f.hiding = false;
        ty = rand(H * 0.3, floor(f));
      }
      break;
  }
  f.tx = tx;
  f.ty = ty;
}

function leaderOf(f) {
  return world.fish.find((o) => o.it.item === f.it.item);
}

function step(dt, now) {
  const { W, H } = world;
  for (const f of world.fish) {
    f.phase += dt;
    f.boost = Math.max(0, f.boost - dt);
    let speed = f.a.speed * W * (night ? 0.55 : 1);

    // Food first (jellyfish just drift).
    const hungry = !NO_FOOD.includes(f.kind) && now > f.fullUntil && world.food.length;
    let chasing = false;
    if (hungry) {
      const mouthX = f.face > 0 ? f.w * 0.92 : f.w * 0.08;
      let best = null, bestD = Infinity;
      for (const p of world.food) {
        const d = Math.hypot(p.x - (f.x + mouthX), p.y - (f.y + f.h / 2));
        if (d < bestD) { best = p; bestD = d; }
      }
      if (best) {
        chasing = true;
        f.tx = clamp(best.x - mouthX, 0, W - f.w);
        f.ty = clamp(best.y - f.h / 2, top(), floor(f));
        speed *= 1.8;
        if (bestD < Math.max(10, f.h * 0.4)) eat(f, best, now);
      }
    } else if (f.path.length) {
      [f.tx, f.ty] = f.path[0];
      speed *= 2.4;
    } else if (f.kind === "school" && leaderOf(f) !== f) {
      const lead = leaderOf(f);
      f.off ??= [rand(-1.6, 1.6), rand(-1.4, 1.4)];
      f.tx = clamp(lead.x - lead.face * f.w * 1.1 + f.off[0] * f.w, 0, W - f.w);
      f.ty = clamp(lead.y + f.off[1] * f.h, top(), floor(f));
      speed *= 1.25;
    } else if (f.kind === "cat" && f.prey) {
      const p = f.prey;
      f.chase -= dt;
      if (!world.fish.includes(p) || f.chase <= 0) {
        f.prey = null;
        f.wait = rand(1, 3);
      } else {
        f.tx = clamp(p.x - p.face * f.w * 0.7, 0, W - f.w);
        f.ty = clamp(p.y + (p.h - f.h) / 2, top(), floor(f));
        speed *= 1.3;
        if (Math.hypot(p.x - f.x, p.y - f.y) < f.w * 0.75) {   // so close! the fish darts off
          startle(p);
          f.prey = null;
          f.wait = rand(1.5, 3);
        }
      }
    } else if (f.wait > 0) {
      f.wait -= dt;
      if (f.wait <= 0) pickTarget(f);
    }
    if (f.kind === "narwhal") {               // a twirl now and then
      f.twirlIn = (f.twirlIn ?? rand(4, 10)) - dt;
      if (f.twirlIn <= 0) { flourish(f, "twirl", 1300); f.twirlIn = rand(9, 18); }
    }
    if (f.kind === "axolotl") {               // floats belly-up for a moment, then wiggles back over
      f.flipIn = (f.flipIn ?? rand(8, 16)) - dt;
      if (f.flipIn <= 0) { flourish(f, "belly-up", 3200); f.flipIn = rand(14, 26); f.restUntil = now + 3200; }
      if (now < f.restUntil) speed *= 0.08;
    }
    if (f.puffed) speed *= 0.3;
    if (f.boost) speed *= 3;

    if (f.kind === "jelly") {
      // Pulses upward, then sinks slowly; drifts sideways toward its target.
      f.pulse -= dt;
      if (f.pulse <= 0) { f.pulse = 1.8; f.vy -= H * 0.05; }
      f.vy += H * 0.012 * dt;
      f.vy *= 1 - Math.min(1, dt * 1.2);
      f.vx += ((Math.sign(f.tx - f.x) * speed) - f.vx) * Math.min(1, dt);
      if (f.y <= top()) f.vy = Math.abs(f.vy) * 0.3;
      if (Math.abs(f.tx - f.x) < 8 && f.wait <= 0) f.wait = rand(1, 4);
    } else {
      const dx = f.tx - f.x, dy = f.ty - f.y, dist = Math.hypot(dx, dy) || 1;
      const sp = speed * Math.min(1, dist / (f.w * 0.8));      // ease in to the target
      const steer = Math.min(1, dt * (f.boost ? 6 : 2.2));
      f.vx += ((dx / dist) * sp - f.vx) * steer;
      f.vy += ((dy / dist) * sp - f.vy) * steer;
      if (dist < Math.max(4, f.w * 0.1) && !chasing) {
        if (f.path.length) f.path.shift();
        else if (f.wait <= 0) f.wait = f.kind === "octopus" && f.hiding ? rand(6, 12) : f.kind === "blob" || f.kind === "crawl" ? rand(5, 12) : rand(0.4, 3);
      }
    }
    f.x = clamp(f.x + f.vx * dt, 0, W - f.w);
    const lowest = f.kind === "boats" ? -f.h : f.kind === "turtle" ? 0 : top();
    f.y = clamp(f.y + f.vy * dt, lowest, ["octopus", "crawl"].includes(f.kind) ? H : floor(f));

    // Turn smoothly to face the way it's going (octopus, jellyfish and boats don't turn).
    if (!NO_TURN.includes(f.kind) && Math.abs(f.vx) > speed * 0.12) {
      f.face += (Math.sign(f.vx) - f.face) * Math.min(1, dt * 5);
    }
    const tilt = ["octopus", "jelly", "seahorse", "crawl", "boats", "blob"].includes(f.kind) ? 0 : clamp((f.vy / (speed + 1)) * 22, -22, 22);
    const bob = f.kind === "crawl" ? 0 : Math.sin(f.phase * (f.kind === "seahorse" ? 1.2 : 2)) * f.h * (f.kind === "seahorse" ? 0.08 : 0.04);
    const scale = f.near ? 1 : 0.82;
    const face = Math.abs(f.face) < 0.08 ? Math.sign(f.face || 1) * 0.08 : f.face;
    f.node.style.transform = `translate(${f.x}px, ${f.y + bob}px) rotate(${tilt * Math.sign(face)}deg) scale(${face * scale}, ${scale})`;
    // Things that glow come up over the night shade (an anglerfish's lure, a ghost fish).
    f.node.style.zIndex = night && f.a.nightGlow ? 7 : f.kind === "octopus" && f.hiding && f.wait > 0 ? 1 : f.near ? 5 : 1;
    f.node.classList.toggle("fast", f.boost > 0 || chasing || f.path.length > 0);
    // A soft shadow on the sand, fainter the higher the fish swims.
    const height = 1 - f.y / (H * SAND_TOP);
    f.shadow.style.transform = `translate(${f.x + f.w * 0.1}px, ${H * (SAND_TOP + 0.02)}px) scale(${1 - height * 0.5})`;
    f.shadow.style.width = `${f.w * 0.8}px`;
    f.shadow.style.opacity = String(clamp(0.5 - height * 0.45, 0.05, 0.5));
  }
  stepFood(dt);
}

function startAnimation() {
  cancelAnimationFrame(anim);
  let last = performance.now();
  const loop = (now) => {
    if (!world) return;
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    if (world.tank.clientWidth !== Math.round(world.W)) measure();
    step(dt, now);
    anim = requestAnimationFrame(loop);
  };
  anim = requestAnimationFrame(loop);
}

onLeave("aquarium", () => { cancelAnimationFrame(anim); world = null; });

// ---------------------------------------------------------------- effects

function fxAt(cls, x, y, life = 1200, extra = {}) {
  const n = el("div", { class: cls, ...extra });
  n.style.left = `${x}px`;
  n.style.top = `${y}px`;
  world.fx.append(n);
  setTimeout(() => n.remove(), life);
  return n;
}

function bubbles(x, y, count = 3) {
  for (let i = 0; i < count; i++) {
    const b = fxAt("pop-bubble", x + rand(-6, 6), y, 1800);
    b.style.animationDelay = `${i * 0.12}s`;
    b.style.setProperty("--s", rand(0.6, 1.2).toFixed(2));
  }
}

// Plays a one-off animation (a CSS class on the fish's picture), then takes the class off again.
function flourish(f, cls, ms) {
  const svg = f.node.querySelector("svg");
  svg.classList.remove(cls);
  void svg.getBoundingClientRect();
  svg.classList.add(cls);
  clearTimeout(f[`${cls}Timer`]);
  f[`${cls}Timer`] = setTimeout(() => svg.classList.remove(cls), ms);
}

// Startled: darts off the other way.
function startle(f) {
  f.boost = 1.1;
  f.path = [];
  f.tx = clamp(f.x - f.face * world.W * rand(0.25, 0.4), 0, world.W - f.w);
  f.ty = clamp(f.y + rand(-1, 1) * f.h * 2, top(), floor(f));
  f.wait = 0;
  bubbles(f.face > 0 ? f.x + f.w : f.x, f.y + f.h / 2, 3);
}

// ---------------------------------------------------------------- tapping

async function tapFish(uid) {
  if (moving || !world) return;
  const f = world.fish.find((x) => x.it.uid === uid);
  taps = taps.uid === uid ? { uid, n: taps.n + 1 } : { uid, n: 1 };
  const svg = f.node.querySelector("svg");
  svg.classList.remove("wiggle");
  void svg.getBoundingClientRect();
  svg.classList.add("wiggle");
  const cx = f.x + f.w / 2, cy = f.y + f.h / 2;
  if (f.kind === "puffer") {
    f.puffed = true;
    f.node.classList.add("puffed");
    clearTimeout(f.puffTimer);
    f.puffTimer = setTimeout(() => { f.puffed = false; f.node.classList.remove("puffed"); }, 3500);
  } else if (f.kind === "octopus") {
    fxAt("ink", cx, cy, 2200);
    f.boost = 1.5;
    f.wait = 0;
    pickTarget(f);
  } else if (f.kind === "jelly") {
    f.node.classList.remove("flash");
    void f.node.offsetWidth;
    f.node.classList.add("flash");
    clearTimeout(f.flashTimer);   // drop the class afterwards so the steady glow comes back
    f.flashTimer = setTimeout(() => f.node.classList.remove("flash"), 900);
    f.vy -= world.H * 0.08;
  } else if (["turtle", "seahorse", "axolotl", "cat", "crawl"].includes(f.kind)) {
    fxAt("heart", cx, f.y, 1600, { html: "💗" });
  } else if (f.kind === "narwhal") {
    flourish(f, "twirl", 1300);
  } else if (f.kind === "blob") {        // tips its hat
    flourish(f, "tip", 1200);
  } else if (f.kind === "ghost") {       // vanishes, and turns up somewhere else
    f.node.classList.add("vanish");
    setTimeout(() => {
      if (!world) return;
      f.x = rand(0, world.W - f.w);
      f.y = rand(top(), floor(f));
      f.vx = f.vy = 0;
      pickTarget(f);
      f.node.classList.remove("vanish");
    }, 700);
  } else if (f.kind === "boats") {       // a splash, and they drift off along the surface
    fxAt("plop", cx, f.y + f.h * 0.8, 700);
    f.boost = 1.2;
    f.tx = clamp(f.x + (Math.random() < 0.5 ? -1 : 1) * world.W * rand(0.2, 0.35), 0, world.W - f.w);
    f.ty = surfaceY(f);
    f.wait = 0;
  } else {
    startle(f);
  }
  if (taps.n === 10) celebrate((await api("/api/fish-whisperer", {})).awards);
}

function poke(e, node) {
  e.stopPropagation();
  node.classList.remove("poked");
  void node.offsetWidth;
  node.classList.add("poked");
  const r = node.getBoundingClientRect(), t = world.tank.getBoundingClientRect();
  if (node.querySelector(".lid, .twinkle")) bubbles(r.left - t.left + r.width / 2, r.top - t.top + r.height * 0.3, 4);
  const d = world.decor.find((x) => x.node === node);
  if (d?.a.bottle) readBottle(r.left - t.left + r.width / 2, r.top - t.top);
}

// The message in a bottle: a note pops out (sometimes a word she has learned).
async function readBottle(x, y) {
  if (world.fx.querySelector(".note-paper")) return;      // one at a time
  let message;
  try { message = (await api("/api/aquarium/bottle")).message; } catch { return; }
  if (!world) return;
  const note = fxAt("note-paper", clamp(x, 90, world.W - 90), Math.max(y - 10, 50), 5000);
  note.textContent = message;
}

// ---------------------------------------------------------------- feeding

function dropFood(e) {
  if (!world.fish.length) return;
  const t = world.tank.getBoundingClientRect();
  const x = e.clientX - t.left;
  if (e.clientY - t.top > world.H * SAND_TOP) return;
  fxAt("plop", x, world.H * 0.04, 700);
  for (let i = 0; i < 5; i++) {
    const node = el("span", { class: "flake" });
    world.fx.append(node);
    world.food.push({ node, x: x + rand(-14, 14), y: world.H * 0.05 + rand(0, 8), vy: rand(14, 24), phase: rand(0, 6), age: 0 });
  }
}

function stepFood(dt) {
  const bottom = world.H * (SAND_TOP + 0.03);
  for (const p of [...world.food]) {
    p.age += dt;
    p.phase += dt * 2;
    if (p.y < bottom) {
      p.y += p.vy * dt * (world.H / 300);
      p.x += Math.sin(p.phase) * 6 * dt;
    }
    p.node.style.transform = `translate(${p.x}px, ${p.y}px) rotate(${p.phase * 40}deg)`;
    if (p.age > 14) removeFood(p);
    else if (p.age > 12) p.node.style.opacity = String((14 - p.age) / 2);
  }
}

function removeFood(p) {
  p.node.remove();
  world.food = world.food.filter((x) => x !== p);
}

function eat(f, p, now) {
  removeFood(p);
  f.eaten += 1;
  f.node.classList.remove("gulp");
  void f.node.offsetWidth;
  f.node.classList.add("gulp");
  if (f.eaten % 3 === 0) {           // full for a while; leaves food for the others
    f.fullUntil = now + 20000;
    f.wait = 0;
    pickTarget(f);
  }
}

// ---------------------------------------------------------------- arrivals

// A newly bought item makes an entrance: fish splash in and swim a happy lap,
// decorations sink to the sand with a puff.
function arrive(uid) {
  if (!world) return;
  const f = world.fish.find((x) => x.it.uid === uid);
  const { W, H } = world;
  if (f && STAYS_PUT.includes(f.kind)) {        // boats land on the surface, a sea bunny drops onto the sand
    fxAt("splash", f.x + f.w / 2, 0, 1000);
    return;
  }
  if (f) {
    f.y = -f.h;
    f.x = clamp(f.x, W * 0.1, W * 0.9 - f.w);
    fxAt("splash", f.x + f.w / 2, 0, 1000);
    const right = f.x < W / 2;
    f.path = [[f.x, H * 0.35], [right ? W * 0.85 - f.w : W * 0.15, H * 0.3], [right ? W * 0.85 - f.w : W * 0.15, H * 0.6],
              [right ? W * 0.1 : W * 0.9 - f.w, H * 0.55], [W / 2 - f.w / 2, H * 0.4]];
    f.vy = H * 0.4;
    // The other fish come over to say hello.
    for (const o of world.fish) if (o !== f && !o.path.length && !STAYS_PUT.includes(o.kind)) {
      o.tx = clamp(W / 2 + rand(-0.25, 0.25) * W, 0, W - o.w);
      o.ty = clamp(H * 0.45 + rand(-0.15, 0.15) * H, top(), floor(o));
      o.wait = 0;
    }
    return;
  }
  const d = world.decor.find((x) => x.it.uid === uid);
  if (d) {
    const r = d.node.getBoundingClientRect(), t = world.tank.getBoundingClientRect();
    fxAt("splash", r.left - t.left + r.width / 2, 0, 1000);
    d.node.classList.add("sinking");
    setTimeout(() => {
      d.node.classList.remove("sinking");
      fxAt("sand-puff", r.left - t.left + r.width / 2, H * (1 - BOTTOM / 100), 1000);
    }, 900);
  }
}

// ---------------------------------------------------------------- moving things on the sand

function startDrag(e, node, it) {
  e.preventDefault();
  e.stopPropagation();
  const tank = $("tank").getBoundingClientRect();
  const offset = e.clientX - node.getBoundingClientRect().left;
  node.setPointerCapture(e.pointerId);
  node.classList.add("dragging");
  const move = (ev) => {
    const pct = ((ev.clientX - offset - tank.left) / tank.width) * 100;
    it.x = Math.round(clamp(pct, 0, 100 - ART[it.item].w) * 10) / 10;
    node.style.left = `${it.x}%`;
  };
  const up = () => {
    node.classList.remove("dragging");
    node.removeEventListener("pointermove", move);
    node.removeEventListener("pointerup", up);
  };
  node.addEventListener("pointermove", move);
  node.addEventListener("pointerup", up);
}

async function toggleMove() {
  moving = !moving;
  if (!moving) {
    const positions = Object.fromEntries(view.project.items.map((i) => [i.uid, { x: i.x, y: i.y }]));
    celebrate((await api("/api/aquarium/layout", { positions })).awards);
  }
  render();
}

function toggleNight() {
  night = !night;
  $("tank").classList.toggle("night", night);
  $("aq-night").textContent = night ? "☀️ Daytime" : "🌙 Night-time";
}

// ---------------------------------------------------------------- shop

const TABS = [
  { id: "fish", label: "🐟 Fish" }, { id: "coral", label: "🪸 Coral" },
  { id: "decor", label: "🏰 Decorations" }, { id: "tank", label: "🪟 Tank" },
];

// The standard looks, always owned, so she can switch back to them.
const STOCK = [
  { id: "bg-default", name: "Standard Water", category: "tank", owned: true, stock: true, before: "bg-" },
  { id: "sand-default", name: "Standard Sand", category: "tank", owned: true, stock: true, before: "sand-" },
];

const tankGroup = (id) => ["sand-", "bg-", "fx-"].findIndex((p) => id.startsWith(p)) + 1;   // other upgrades first

function shopItems(tab) {
  const items = view.shop.filter((i) => i.category === tab);
  if (tab !== "tank") return items;
  items.sort((a, b) => tankGroup(a.id) - tankGroup(b.id));   // stable: shop.toml order within each group
  for (const s of STOCK) {
    const at = items.findIndex((i) => i.id.startsWith(s.before));
    items.splice(at < 0 ? items.length : at, 0, s);
  }
  return items;
}

function upgradePreview(id) {
  if (id === "big-tank") return el("span", { class: "shop-emoji" }, "↔️");
  const t = el("div", { class: "tank mini" });
  const look = id.startsWith("bg-") ? { background: id } : id.startsWith("fx-") ? { effects: [id] } : { sand: id };
  drawTank(t, { tank: look, items: [] }, false);
  if (id === "fx-nightlight") t.classList.add("night");   // shown as it looks at night
  return t;
}

function openShop() {
  const sheet = openSheet("Shop", {
    tabs: TABS,
    render: (tab) => {
      const items = shopItems(tab);
      const full = view.project.items.length >= view.capacity;
      return el("div", { class: "shop-grid" }, ...items.map((i) => {
        const isTank = i.category === "tank";
        const slot = i.id.startsWith("bg-") ? "background" : i.id.startsWith("sand-") ? "sand" : null;
        const current = view.project.tank?.[slot] || null;
        const inUse = slot && (i.stock ? !current : current === i.id);
        const isEffect = i.id.startsWith("fx-");
        const on = isEffect && (view.project.tank?.effects || []).includes(i.id);
        let action;
        if (isTank && i.owned && isEffect) {
          action = el("button", { class: on ? "" : "primary", onclick: () => switchEffect(i.id, !on, sheet) }, on ? "Turn off" : "Turn on");
        } else if (isTank && i.owned) {
          action = !slot ? el("span", { class: "muted" }, "✓ Owned")
            : inUse ? el("button", { class: "primary", disabled: true }, "✓ Using")
            : el("button", { onclick: () => useUpgrade(slot, i.stock ? null : i.id, sheet) }, "Use");
        } else {
          const afford = view.balance >= i.price;
          action = el("button", {
            class: "primary", disabled: !afford || (!isTank && full),
            onclick: () => buy(i.id),
          }, `🪙 ${i.price}`);
        }
        const art = isTank ? upgradePreview(i.id) : el("div", { html: artSvg(i.id) });
        return el("div", { class: "shop-card" },
          el("div", { class: "shop-art" }, art),
          el("strong", {}, i.name),
          i.limited ? el("span", { class: "shop-limited" }, "Limited time!") : null,
          i.new ? el("span", { class: "shop-new" }, "New!") : null,
          !isTank && i.owned ? el("span", { class: "muted" }, `You have ${i.owned}`) : null,
          action);
      }), full ? el("p", { class: "note" }, "Your tank is full. A bigger tank makes more room!") : null);
    },
  });
}

async function buy(id) {
  try {
    const before = new Set(view.project.items.map((i) => i.uid));
    const r = await api("/api/aquarium/buy", { item: id });
    view = r;
    closeSheet();           // so she sees it arrive
    const added = view.project.items.find((i) => !before.has(i.uid));
    render(added?.uid);
    celebrate(r.awards);
  } catch (e) {
    notify(e.message);
  }
}

async function switchEffect(item, on, sheet) {
  view = await api("/api/aquarium/use", { slot: "effect", item, on });
  render();
  sheet.redraw();
}

async function useUpgrade(slot, item, sheet) {
  view = await api("/api/aquarium/use", { slot, item });
  render();
  sheet.redraw();
}

// ---------------------------------------------------------------- inventory

// Fish and decorations she has taken out of the tank. They stay hers (and move with her to a new
// tank) until she puts them back.
async function openInventory() {
  if (moving) await toggleMove();   // save where things were dragged first
  const sheet = openSheet("Inventory", {
    tabs: [{ id: "stored", label: "🎒 Put back" }, { id: "tank", label: "🐠 Take out" }],
    render: (tab) => {
      const full = view.project.items.length >= view.capacity;
      const list = tab === "stored" ? view.inventory : view.project.items;
      if (!list.length) {
        return el("p", { class: "muted" }, tab === "stored"
          ? "Nothing in here yet. Use “Take out” to move a fish or decoration out of your tank."
          : "Your tank is empty.");
      }
      return el("div", { class: "shop-grid" }, ...list.map((it) => el("div", { class: "shop-card" },
        el("div", { class: "shop-art" }, el("div", { html: artSvg(it.item) })),
        el("strong", {}, view.names[it.item] || it.item),
        tab === "stored"
          ? el("button", { class: "primary", disabled: full, onclick: () => placeItem(it.uid) }, "Put in tank")
          : el("button", { onclick: () => stashItem(it.uid, sheet) }, "Take out"))),
        tab === "stored" && full ? el("p", { class: "note" }, "Your tank is full. Take something out to make room.") : null);
    },
  });
}

async function stashItem(uid, sheet) {
  try {
    view = await api("/api/aquarium/stash", { uid });
    render();
    sheet.redraw();
  } catch (e) {
    notify(e.message);
  }
}

async function placeItem(uid) {
  try {
    const r = await api("/api/aquarium/place", { uid });
    view = r;
    closeSheet();           // so she sees it arrive
    render(uid);
    celebrate(r.awards);
  } catch (e) {
    notify(e.message);
  }
}

// ---------------------------------------------------------------- gallery & new tank

function openGallery() {
  openSheet("Gallery", {
    render: () => view.gallery.length
      ? view.gallery.map((p) => {
          const t = el("div", { class: "tank small" });
          drawTank(t, p, false);
          return el("div", { class: "gallery-item" }, el("strong", {}, p.name),
            el("span", { class: "muted" }, new Date(p.archived_at).toLocaleDateString()), t);
        })
      : el("p", { class: "muted" }, "Finished tanks will be shown here."),
  });
}

function openNewTank() {
  openSheet("Start a new tank?", {
    render: () => {
      const name = el("input", { class: "text-input", maxlength: 40, value: view.project.name });
      return [
        el("p", {}, "Your current tank will go into the gallery, and you'll start fresh with an empty tank. You keep all your credits, and everything in your inventory."),
        el("label", {}, "Name your finished tank:", name),
        el("button", { class: "big primary", onclick: async () => {
          try {
            view = await api("/api/aquarium/archive", { name: name.value });
            celebrate(view.awards);
            closeSheet();
            render();
          } catch (e) {
            name.after(el("p", { class: "note" }, e.message));
          }
        } }, "✨ Start a new tank"),
      ];
    },
  });
}

$("aq-shop").onclick = openShop;
$("aq-move").onclick = toggleMove;
$("aq-inventory").onclick = openInventory;
$("aq-night").onclick = toggleNight;
$("aq-gallery").onclick = openGallery;
$("aq-new").onclick = openNewTank;
