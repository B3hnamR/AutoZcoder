// Config Doctor: one page that answers "why isn't this working?" without
// making the user read five different tabs. No secret is ever rendered here.

import { el, fill } from "../core/dom.js";
import { api, getKey } from "../core/api.js";
import { toast } from "../core/toast.js";
import { card, button, badge } from "../core/ui.js";
import * as theme from "../core/theme.js";

const DOCTOR = "/admin/dash/doctor";
const REPORTS = "/admin/dash/reports";

const LABELS = {
  python: "Python runtime",
  packages: "Generator packages",
  chromium: "Chromium browser",
  generator: "Generator folder",
  node: "Node.js (mail worker)",
  wrangler: "Wrangler / Cloudflare credentials",
  cloudflare: "Cloudflare token & routing",
  inbox: "Verification inbox",
  mail_rotation: "Domain rotation",
  pool: "Account pool",
  ai_judge: "AI judge for captcha",
};

function tone(status) {
  if (status === "ok") return "ok";
  if (status === "error") return "err";
  if (status === "missing") return "warn";
  return "";
}

export function mount({ root, signal }) {
  const summary = el("div", { class: "doctor-summary" });
  const checks = el("div", { class: "doctor-grid" });
  const reportBox = el("div", { class: "doctor-reports" });
  const busy = el("p", { class: "auto-note", hidden: true, text: "Checking…" });

  const repairAll = button({
    label: "Repair what is safe", variant: "primary",
    onClick: async () => {
      busy.hidden = false;
      try {
        const result = await api.post(DOCTOR + "/repair", { check: "all" }, { signal });
        const failed = (result.actions || []).filter((a) => a.error).length;
        toast(failed ? `Repaired with ${failed} manual step(s) left` : "Safe repairs applied",
              failed ? "warn" : "ok");
        await refresh();
      } catch (error) {
        toast("Repair failed: " + error.message, "err");
      } finally { busy.hidden = true; }
    },
  });

  const themeSelect = el("select", {
    class: "select", "aria-label": "Colour theme",
    on: { change: (event) => { theme.apply(event.target.value); paintTheme(); } },
  }, theme.THEMES.map((name) => el("option", { value: name, text: theme.LABELS[name] })));

  function paintTheme() { themeSelect.value = theme.current(); }
  paintTheme();

  const appearance = card({
    title: "Appearance",
    desc: "Dark, light, midnight, sepia and high-contrast. Saved on this device.",
    body: el("div", { class: "row" }, [
      el("label", { class: "field__label", text: "Colour theme" }), themeSelect,
      el("span", { class: "spacer" }),
      button({ label: "Next theme", onClick: () => { theme.toggle(); paintTheme(); } }),
    ]),
  });

  const reportGenerate = button({
    label: "Generate latest HTML report", icon: "logs",
    onClick: async () => {
      try {
        const made = await api.post(REPORTS + "/generate", { run_id: "" }, { signal });
        const response = await fetch(made.url, {
          headers: { Authorization: "Bearer " + getKey() }, signal,
        });
        if (!response.ok) throw new Error("HTTP " + response.status);
        const url = URL.createObjectURL(new Blob([await response.text()], { type: "text/html" }));
        window.open(url, "_blank", "noopener,noreferrer");
        setTimeout(() => URL.revokeObjectURL(url), 60000);
        await loadReports();
      } catch (error) { toast("Report failed: " + error.message, "err"); }
    },
  });

  async function loadReports() {
    try {
      const data = await api.get(REPORTS, { signal });
      const rows = data.reports || [];
      fill(reportBox, rows.length
        ? rows.map((row) => el("div", { class: "row row--tight" }, [
            el("span", { class: "mono text-sm", text: row.name }),
            el("span", { class: "muted text-xs", text: (row.size / 1024).toFixed(1) + " KB" }),
          ]))
        : el("p", { class: "auto-note", text: "No HTML reports yet. Generate one from Auto Generate or here." }));
    } catch (_) { /* the doctor call below reports reachability */ }
  }

  function checkCard(name, value) {
    const fix = value.fixable && value.status !== "ok"
      ? button({ label: "Repair", variant: "quiet", onClick: async () => {
          try {
            await api.post(DOCTOR + "/repair", { check: name }, { signal });
            toast("Repair attempted for " + (LABELS[name] || name), "ok");
            await refresh();
          } catch (error) { toast("Repair failed: " + error.message, "err"); }
        } })
      : null;
    return card({
      title: LABELS[name] || name,
      desc: value.detail || "",
      actions: [badge(value.status || "unknown", tone(value.status)), fix],
      body: value.hint ? el("p", { class: "auto-note", text: value.hint }) : el("span"),
    });
  }

  async function refresh() {
    try {
      const data = await api.get(DOCTOR, { signal });
      fill(summary, el("div", { class: "row" }, [
        badge(data.overall === "ok" ? "Everything ready" :
              data.overall === "blocked" ? "Setup blocked" : "Needs attention",
              data.overall === "ok" ? "ok" : data.overall === "blocked" ? "err" : "warn"),
        el("span", { class: "muted text-sm", text: (data.failed || []).length + " check(s) need work" }),
        el("span", { class: "spacer" }), repairAll,
      ]));
      fill(checks, Object.entries(data.checks || {}).map(([name, value]) => checkCard(name, value)));
    } catch (error) {
      fill(summary, el("p", { class: "auto-error", text: error.message }));
    }
    await loadReports();
  }

  fill(root, [
    el("div", { class: "doctor-wrap" }, [
      el("h2", { class: "auto-subtitle", text: "Config Doctor" }),
      el("p", { class: "auto-note", text: "From the log you sent: German locale and a small browser fingerprint were fine; the blockers were captcha timeouts and an IP rate limit. These checks tell you what is ready right now." }),
      el("p", { class: "auto-note text-sm", text: "ساخت انبوه اکانت و دور زدن محدودیتها بر خلاف قوانین سرویسدهنده است." }),
      busy, summary, checks, appearance,
      card({ title: "HTML reports", desc: "Redacted, printable, safe to share.",
             actions: [reportGenerate], body: reportBox }),
    ]),
  ]);
  await refresh();
  return { refresh };
}
