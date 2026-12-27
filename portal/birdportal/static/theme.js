"use strict";
// Light or dark, as the device is set. The ☀/🌙 button goes from that to always light, then always dark, and the choice
// is kept on this device.
(() => {
  const KEY = "portal.theme", device = matchMedia("(prefers-color-scheme: dark)");
  let mode = "auto";
  try { mode = localStorage.getItem(KEY) || mode; } catch { /* no storage */ }
  const apply = () => {
    const dark = mode === "dark" || (mode === "auto" && device.matches), b = document.getElementById("theme-toggle");
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    if (!b) return;
    b.textContent = (dark ? "🌙" : "☀️") + (mode === "auto" ? "" : "•");
    b.title = (mode === "auto" ? "Light or dark as this device is set" : `Always ${mode}`) + ". Click to change.";
  };
  device.addEventListener("change", apply);
  document.addEventListener("DOMContentLoaded", () => {
    apply();
    document.getElementById("theme-toggle")?.addEventListener("click", () => {
      mode = { auto: "light", light: "dark" }[mode] || "auto";
      try { localStorage.setItem(KEY, mode); } catch { /* private window */ }
      apply();
    });
  });
  apply();
})();
