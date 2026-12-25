"use strict";

(() => {
  const key = "voc-shopcam-appearance";
  const system = window.matchMedia("(prefers-color-scheme: light)");
  let choice = "system";
  try {
    const saved = localStorage.getItem(key);
    if (saved === "light" || saved === "dark") choice = saved;
  } catch {
    // Appearance still works when browser storage is unavailable.
  }
  const apply = () => {
    document.documentElement.dataset.appearance = choice === "system" ? (system.matches ? "light" : "dark") : choice;
  };
  apply();
  system.addEventListener("change", apply);
  document.addEventListener("DOMContentLoaded", () => {
    const input = document.getElementById("appearance");
    if (!input) return;
    input.value = choice;
    input.addEventListener("change", () => {
      choice = input.value;
      apply();
      try { localStorage.setItem(key, choice); } catch { /* Preference lasts for the page. */ }
    });
  });
})();
