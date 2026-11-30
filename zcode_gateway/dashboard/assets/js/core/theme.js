// Theme: persisted locally. Five looks, cycled by the header button and
// selectable from Config Doctor > Appearance.
// localStorage (not sessionStorage) — a look preference should survive a restart.

const STORAGE = "gw-theme";
export const THEMES = ["dark", "light", "midnight", "sepia", "contrast",
                       "ocean", "forest", "sunset", "nord", "cyber"];
export const LABELS = {
  dark: "Dark",
  light: "Light",
  midnight: "Midnight blue",
  sepia: "Sepia (warm light)",
  contrast: "High contrast",
  ocean: "Ocean depth",
  forest: "Forest night",
  sunset: "Sunset neon",
  nord: "Nord daylight",
  cyber: "Cyber lime",
};
const root = document.documentElement;

export function current() {
  const value = root.getAttribute("data-theme");
  return THEMES.includes(value) ? value : "dark";
}

export function apply(theme) {
  const next = THEMES.includes(theme) ? theme : "dark";
  root.setAttribute("data-theme", next);
  try { localStorage.setItem(STORAGE, next); } catch (_) { /* private mode */ }
  return next;
}

export function toggle() {
  const index = THEMES.indexOf(current());
  return apply(THEMES[(index + 1) % THEMES.length]);
}

export function isLight(theme = current()) {
  return theme === "light" || theme === "sepia";
}

export function init() {
  let saved = null;
  try { saved = localStorage.getItem(STORAGE); } catch (_) { /* private mode */ }
  if (THEMES.includes(saved)) return apply(saved);
  const prefersLight = window.matchMedia?.("(prefers-color-scheme: light)").matches;
  return apply(prefersLight ? "light" : "dark");
}
