// Playing recorded clips, with the browser's own voice for anything that has no clip.
let audio = null;

export function stopSound() {
  if (audio) audio.pause();
  if ("speechSynthesis" in window) speechSynthesis.cancel();
}

export function playUrl(url) {
  return new Promise((resolve) => {
    if (audio) audio.pause();
    audio = new Audio(url);
    audio.onended = audio.onerror = resolve;
    audio.play().catch(resolve);
  });
}

export function speak(text) {
  return new Promise((resolve) => {
    if (!("speechSynthesis" in window)) return resolve();
    speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.rate = 0.8;
    u.lang = "en-US";
    u.onend = u.onerror = resolve;
    speechSynthesis.speak(u);
  });
}
