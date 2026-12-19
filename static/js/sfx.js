// Small sound effects made in the browser, so there are no files to load.
let ctx = null;

function tone(freq, to, ms, { type = "sine", gain = 0.12, delay = 0 } = {}) {
  ctx ||= new (window.AudioContext || window.webkitAudioContext)();
  if (ctx.state === "suspended") ctx.resume();
  const t = ctx.currentTime + delay / 1000, end = t + ms / 1000;
  const osc = ctx.createOscillator(), vol = ctx.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(freq, t);
  osc.frequency.exponentialRampToValueAtTime(to, end);
  vol.gain.setValueAtTime(gain, t);
  vol.gain.exponentialRampToValueAtTime(0.001, end);
  osc.connect(vol).connect(ctx.destination);
  osc.start(t);
  osc.stop(end);
}

const SOUNDS = {
  pop: () => tone(260, 900, 110),
  buzz: () => tone(130, 95, 220, { type: "triangle", gain: 0.2 }),
  dot: () => tone(620, 680, 120, { gain: 0.1 }),
  slice: () => tone(1800, 300, 130, { type: "sawtooth", gain: 0.05 }),
  snap: () => { tone(400, 200, 60); tone(700, 700, 90, { delay: 70 }); },
  ping: (streak) => {              // a little higher for each one in a row
    const f = 660 * 2 ** (Math.min(streak, 12) / 12);
    tone(f, f, 420, { gain: 0.1 });
    tone(f, f, 300, { gain: 0.03, delay: 160 });
  },
  blip: () => tone(300, 240, 160, { gain: 0.07 }),
  done: () => [523, 659, 784].forEach((f, i) => tone(f, f, 180, { delay: i * 110, gain: 0.1 })),
};

export function sfx(name, arg) {
  try { SOUNDS[name](arg); } catch { /* no Web Audio: play on silently */ }
}
