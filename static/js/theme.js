// Light/dark toggle. Without a saved choice the page follows the device (prefers-color-scheme in style.css);
// a choice is saved on this device and set as data-theme on <html>. Loaded in <head> (not a module) so the
// saved theme is on before the page draws, with no flash of the wrong colors.
(() => {
  const KEY = "theme";
  const root = document.documentElement;
  const dark = matchMedia("(prefers-color-scheme: dark)");
  let saved = null;
  try { saved = localStorage.getItem(KEY); } catch { /* private window: follow the device */ }
  if (saved === "light" || saved === "dark") root.dataset.theme = saved;

  const isDark = () => (root.dataset.theme || (dark.matches ? "dark" : "light")) === "dark";

  function label(btn) {
    btn.textContent = isDark() ? "☀️" : "🌙";
    btn.setAttribute("aria-label", isDark() ? "Switch to light mode" : "Switch to dark mode");
    btn.title = btn.getAttribute("aria-label");
  }

  document.addEventListener("DOMContentLoaded", () => {
    const btn = document.getElementById("theme-toggle");
    if (!btn) return;
    label(btn);
    btn.onclick = () => {
      root.dataset.theme = isDark() ? "light" : "dark";
      try { localStorage.setItem(KEY, root.dataset.theme); } catch { /* just for now */ }
      label(btn);
    };
    dark.addEventListener("change", () => label(btn));   // device switched while the page is open
  });
})();
