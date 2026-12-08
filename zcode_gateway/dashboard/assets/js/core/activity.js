import { api } from "./api.js";
import { $, el, fill } from "./dom.js";
import { open as openUpdates } from "./updates.js";

const tasks = {
  setup: ["Generator tools", "#/doctor"],
  inbox: ["Inbox test", "#/generator/mail"],
  mail: ["Email deployment", "#/generator/mail"],
  update: ["App update", "#/settings"],
};
const issues = {
  webview: ["The Windows desktop window needs WebView2 repair.", "Open Doctor", "#/doctor"],
  setup: ["Generator tools did not finish installing.", "Review installation", "#/doctor"],
  routing: ["Saved email domains still need routing.", "Review routing", "#/generator/mail"],
  inbox: ["The configured inbox has not passed verification.", "Test inbox", "#/generator/mail"],
  update: ["An update is downloaded and ready to apply.", "Review update", "#/settings"],
};
const labels = { running: "In progress", done: "Completed", failed: "Failed" };
let controller, timer, last = "";

function render(data) {
  const bar = $("#dashboard-activity"), panel = $("#dashboard-attention");
  const rows = Object.entries(tasks).filter(([id]) => Object.hasOwn(labels, data.activity?.[id]));
  const pending = Object.entries(issues).filter(([id]) => data.attention?.includes(id));
  const snapshot = JSON.stringify([rows.map(([id]) => [id, data.activity[id]]), pending.map(([id]) => id)]);
  if (snapshot === last) return;
  const focus = document.activeElement?.dataset.activityKey;
  last = snapshot;
  fill(bar, rows.length ? [el("strong", { text: "Activity" }), ...rows.map(([id, [name, href]]) => {
    const state = data.activity[id];
    return el("a", { href, data: { activityKey: `task-${id}` }, class: "dashboard-activity__item" }, [
      el("span", { text: name }), el("span", { class: state === "failed" ? "text-warn" : "muted", text: labels[state] }),
    ]);
  })] : []);
  bar.hidden = !rows.length;
  const list = panel.querySelector("ul");
  if (panel.hidden && pending.length) panel.open = true;
  panel.hidden = !pending.length;
  panel.querySelector("summary").textContent = `Action needed (${pending.length})`;
  fill(list, pending.map(([id, [text, action, href]]) => el("li", {}, [
    el("span", { text }), el("a", { href, text: action, data: { activityKey: `issue-${id}` },
      on: id === "update" ? { click: event => { event.preventDefault(); openUpdates(); } } : null }),
  ])));
  if (focus) document.querySelector(`[data-activity-key="${focus}"]`)?.focus();
}

async function poll(active) {
  if (active.signal.aborted) return;
  try {
    if (!document.hidden) {
      const data = await api.get("/admin/dash/activity", { signal: active.signal });
      if (!active.signal.aborted) render(data || {});
    }
  } catch {
    if (!active.signal.aborted) render({});
  } finally {
    if (!active.signal.aborted) timer = setTimeout(() => poll(active), 3000);
  }
}

export function start() {
  if (controller) return;
  controller = new AbortController();
  void poll(controller);
}

export function stop() {
  controller?.abort();
  controller = null;
  clearTimeout(timer);
  render({});
}
