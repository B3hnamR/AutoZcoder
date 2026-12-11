<<<<<<< HEAD
// Config Doctor: one page that answers "why isn't this working?" without
// making the user read five different tabs. No secret is ever rendered here.

import { el, fill } from "../core/dom.js";
import { api } from "../core/api.js";
import { toast } from "../core/toast.js";
import { card, button, badge } from "../core/ui.js";
import * as theme from "../core/theme.js";
import { openReport } from "../core/report.js";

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
  const safeToggle = el("input", { type: "checkbox", id: "safe-mode-toggle" });
  const safeState = el("p", { class: "auto-note", text: "Checking Safe Mode…" });
  let safeMode = { enabled: true, active: false, seconds_left: 0, message: "" };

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
    desc: "Ten looks: dark, light, midnight, sepia, contrast, ocean, forest, sunset, nord and cyber. Saved on this device.",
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
        await openReport(made.name, { signal });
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
            el("span", { class: "spacer" }),
            button({ label: "Open", variant: "quiet",
                     onClick: () => openReport(row.name, { signal })
                       .catch((error) => toast("Report failed: " + error.message, "err")) }),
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

  async function loadSafeMode() {
    try {
      safeMode = await api.get("/admin/dash/safe-mode", { signal });
    } catch (_) { /* the doctor summary already reports reachability */ }
    safeToggle.checked = safeMode.enabled !== false;
    if (safeMode.enabled === false) {
      safeState.textContent = "Off — new attempts are allowed, but the provider can still reject them.";
      safeState.className = "auto-note text-warn";
    } else if (safeMode.active) {
      safeState.textContent = safeMode.message || "Rate limit active.";
      safeState.className = "auto-note text-warn";
    } else {
      safeState.textContent = "On — no active rate limit. New attempts are allowed.";
      safeState.className = "auto-note text-sm";
    }
  }

  safeToggle.addEventListener("change", async () => {
    const want = safeToggle.checked;
    if (!want && !window.confirm(
      "Safe Mode جلوی تلاش‌های تکراری در زمان rate-limit را می‌گیرد.\n\n"
      + "خاموش کردنش محدودیت z.ai را برنمی‌دارد؛ فقط اپ دیگر جلوی تو را نمی‌گیرد "
      + "و ممکن است ایمیل/سهمیه هدر برود. مطمئنی؟")) {
      safeToggle.checked = true;
      return;
    }
    try {
      await api.post("/admin/dash/safe-mode", { enabled: want }, { signal });
      toast(want ? "Safe Mode روشن شد" : "Safe Mode خاموش شد", want ? "ok" : "warn");
      await loadSafeMode();
    } catch (error) {
      safeToggle.checked = !want;
      toast("تغییر Safe Mode نشد: " + error.message, "err");
    }
  });

  const safeCard = card({
    title: "Safe Mode",
    desc: "یک قفل محلی؛ محدودیت خود provider را تغییر نمی‌دهد.",
    body: el("div", { class: "stack--tight" }, [
      el("label", { class: "checkline" }, [
        safeToggle,
        el("span", { text: "While the provider rate-limits this IP, block new signup attempts" }),
      ]),
      safeState,
    ]),
  });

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
    await loadSafeMode();
    await loadReports();
  }

  fill(root, [
    el("div", { class: "doctor-wrap" }, [
      el("h2", { class: "auto-subtitle", text: "Config Doctor" }),
      el("p", { class: "auto-note", text: "From the log you sent: German locale and a small browser fingerprint were fine; the blockers were captcha timeouts and an IP rate limit. These checks tell you what is ready right now." }),
      el("p", { class: "auto-note text-sm", text: "ساخت انبوه اکانت و دور زدن محدودیتها بر خلاف قوانین سرویسدهنده است." }),
      busy, summary, checks, safeCard, appearance,
      card({ title: "HTML reports", desc: "Redacted, printable, safe to share.",
             actions: [reportGenerate], body: reportBox }),
    ]),
  ]);
  refresh();
  return { refresh };
=======
import { copyText, el, fill } from "../core/dom.js";
import { api } from "../core/api.js";
import { platform } from "../core/caps.js";
import { badge, button } from "../core/ui.js";

const STATES = {
  ready: ["Ready", "ok"], missing: ["Missing", "warn"], error: ["Needs repair", "warn"],
  unchecked: ["Not checked", "neutral"], checking: ["Checking", "neutral"],
  not_applicable: ["Not needed", "neutral"],
};
const ACTIONS = {
  webview: ["Get WebView2 from Microsoft", "https://developer.microsoft.com/microsoft-edge/webview2/#download-section"],
  mail: ["Open Email setup", "#/generator/mail"],
  psiphon: ["Open Psiphon settings", "#/ip-routes/psiphon"],
  surfshark: ["Open Surfshark settings", "#/ip-routes/surfshark"],
  generator: ["Open Generator", "#/generator"],
};

// Export known checks only. Keep this list in sync with the Doctor API and GEN_DEPS.
const SHAREABLE_CHECKS = new Set([
  "Gateway", "Microsoft Edge WebView2 Runtime", "Python", "Python 3.9–3.14", "Playwright Chromium",
  "playwright", "ddddocr", "opencv-python", "opencv-python-headless", "Pillow", "numpy", "requests",
  "urllib3", "certifi", "PySocks", "Node.js 22+, npm and npx", "Native captcha helper", "Psiphon",
  "Surfshark wireproxy", "Xvfb and xauth",
]);
const SHAREABLE_OS = new Map([["windows", "Windows"], ["linux", "Linux"], ["darwin", "macOS"]]);

const ERROR_SUMMARIES = new Map([
  ["webview", "WebView2 was unavailable or failed to start."],
  ["setup", "Generator tools installation failed."],
  ["inbox", "Inbox verification failed."],
  ["mail", "Email deployment failed."],
  ["update", "App update download failed."],
]);

function shareableReport({ sections, version, startup, recent_errors }) {
  const checks = new Map();
  for (const { items } of sections) {
    for (const { label, status } of items) {
      if (SHAREABLE_CHECKS.has(label) && typeof status === "string" && Object.hasOwn(STATES, status)) {
        checks.set(label, STATES[status][0]);
      }
    }
  }
  if (!checks.size) return "";
  const lines = ["AutoZCoder Doctor report"];
  if (typeof version === "string" && /^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?![\s\S])/.test(version)) {
    lines.push(`App version: ${version}`);
  }
  const os = SHAREABLE_OS.get(platform());
  if (os) lines.push(`Gateway OS: ${os}`);
  if (typeof startup === "string" && Object.hasOwn(STATES, startup)) lines.push(`Desktop startup: ${STATES[startup][0]}`);
  const errors = [...new Set(Array.isArray(recent_errors) ? recent_errors : [])]
    .map(code => ERROR_SUMMARIES.get(code)).filter(Boolean);
  return [...lines, "", ...Array.from(checks, ([label, status]) => `${label}: ${status}`),
    "", "Recent errors:", ...(errors.length ? errors.map(text => `- ${text}`) : ["None recorded."])].join("\n");
}

export function mount({ root, signal }) {
  let timer, busy = false, repairable = false, installing = false;
  const summary = el("h2", { text: "Checking dependencies…" });
  const message = el("p", { class: "muted", role: "status" });
  const error = el("p", { class: "field__error", role: "alert", hidden: true });
  const results = el("div", { class: "doctor-results" });
  const output = el("pre", { class: "mono", tabindex: 0 });
  const details = el("details", { class: "doctor-output help-details", hidden: true }, [
    el("summary", { text: "Installation output" }), output,
  ]);
  const scan = button({ label: "Check again", icon: "refresh", onClick: refresh });
  const repair = button({ label: "Install or repair generator tools", variant: "primary", onClick: install });
  repair.hidden = true;
  const preview = el("pre", { class: "mono doctor-diagnostics-preview", tabindex: 0, "aria-label": "Diagnostics report" });
  const copyFeedback = el("p", { class: "muted", role: "status" });
  const copy = button({ label: "Copy diagnostics", icon: "copy", onClick: async () => {
    const text = preview.textContent;
    if (!diagnostics.open || diagnostics.hidden || busy || !text) return;
    const copied = await copyText(text);
    if (signal.aborted || diagnostics.hidden || preview.textContent !== text) return;
    copyFeedback.textContent = copied ? "Diagnostics copied." : "Could not copy. Select the report text and copy it manually.";
  } });
  const diagnostics = el("details", { class: "doctor-diagnostics help-details", hidden: true }, [
    el("summary", {}, [el("span", { text: "Preview diagnostics" }),
      el("span", { class: "doctor-share-hint muted", text: "Share a report with support" })]),
    el("div", { class: "stack--tight doctor-diagnostics-body" }, [
      el("p", { class: "muted", text: "Review before sharing. The report includes dependency statuses, startup outcome, and preset error summaries. It does not include raw logs or account details." }),
      preview,
    ]),
    el("div", { class: "doctor-diagnostics-footer" }, [copy, copyFeedback]),
  ]);
  root.append(el("div", { class: "doctor stack" }, [
    el("header", { class: "doctor-summary" }, [
      el("div", { class: "stack--tight" }, [summary, message]),
      el("div", { class: "row doctor-actions" }, [repair, scan]),
    ]),
    error, details, results, diagnostics,
  ]));

  function controls() {
    scan.disabled = busy || installing;
    repair.disabled = busy || installing || !repairable;
    repair.hidden = !repairable || installing;
    copy.disabled = busy || installing;
    results.setAttribute("aria-busy", String(busy));
  }

  function render({ sections, version }) {
    const needs = ({ status }) => ["missing", "error"].includes(status);
    const all = sections.flatMap(s => s.items);
    const attention = sections.slice(0, 3).flatMap(s => s.items).filter(needs).length;
    const optional = sections.slice(3).flatMap(s => s.items).filter(needs).length;
    const ready = all.filter(i => i.status === "ready").length;
    summary.textContent = attention ? `${attention} ${attention === 1 ? "check needs" : "checks need"} attention`
      : all.some(i => i.status === "checking") ? "Some checks are still running" : "Required checks passed";
    const featureStatus = optional ? `${optional} feature-specific ${optional === 1 ? "check needs" : "checks need"} attention`
      : "No feature-specific warnings";
    message.textContent = `${ready} ready · Version ${version || "unknown"}`;
    const list = items => el("ul", { class: "doctor-list" }, items.map(item => {
        const [label, tone] = STATES[item.status] || STATES.unchecked;
        const action = ACTIONS[item.action];
        return el("li", { class: "doctor-item" }, [
           el("div", { class: "doctor-item__title" }, [el("strong", { text: item.label }), badge(label, tone)]),
           el("div", { class: "doctor-item__detail" }, [
             el("p", { class: "muted", text: item.detail }),
            action ? el("a", { href: action[1], text: action[0],
              target: item.action === "webview" ? "_blank" : null,
               rel: item.action === "webview" ? "noopener noreferrer" : null }) : null,
           ]),
        ]);
    }));
    const required = sections.slice(0, 3).flatMap(section => section.items);
    const featureTools = sections.slice(3).flatMap(section => section.items);
    const problems = required.filter(needs);
    const other = required.filter(item => !needs(item));
    fill(results, [
      problems.length ? el("section", { class: "doctor-section" }, [
         el("h3", { text: "Needs attention" }),
         repairable ? el("p", { class: "muted", text: "Use the repair button above to install missing generator tools." }) : null,
         list(problems),
      ]) : null,
      other.length ? el("details", { class: "help-details doctor-section" }, [
        el("summary", { text: `Other checks (${other.length})` }), list(other),
      ]) : null,
      featureTools.length ? el("details", { class: "help-details doctor-section" }, [
         el("summary", { text: `Optional tools (${featureTools.length})` }),
         el("p", { class: "muted doctor-optional-note", text: optional ? `${featureStatus}. Only needed for the features that use them.` : "Only needed for the features that use them." }),
         list(featureTools),
      ]) : null,
    ]);
  }

  function schedule() {
    clearTimeout(timer);
    if (installing && !signal.aborted) timer = setTimeout(refresh, 1800);
  }

  function showError(text) {
    error.textContent = text;
    error.hidden = !text;
  }

  async function refresh() {
    if (busy || signal.aborted) return;
    busy = true;
    copyFeedback.textContent = "";
    controls();
    try {
      const status = await api.get("/admin/dash/setup/status", { signal });
      installing = status.state === "installing";
      output.textContent = (status.lines || []).join("\n");
      details.hidden = !output.textContent && !installing;
      showError(status.state === "failed" ? status.error || "Installation failed. Check the output and retry." : "");
      if (installing) {
        diagnostics.hidden = true;
        summary.textContent = "Installing generator tools…";
        message.textContent = "You can leave this page. Installation continues in the background.";
        details.open = true;
      } else {
        message.textContent = "Checking the interpreter, packages, and Chromium startup…";
        const report = await api.get("/admin/dash/doctor", { signal });
        repairable = report.repairable;
        render(report);
        preview.textContent = shareableReport(report);
        diagnostics.hidden = !preview.textContent;
      }
    } catch {
      if (!signal.aborted) {
        repairable = false;
        diagnostics.hidden = true;
        summary.textContent = installing ? "Waiting for installation status" : "Check could not finish";
        message.textContent = installing ? "Doctor will check again automatically." : "Use Check again to retry.";
        showError("Could not read dependency status from the gateway.");
      }
    } finally {
      busy = false;
      controls();
      schedule();
    }
  }

  async function install() {
    if (busy || installing || !repairable) return;
    busy = true;
    controls();
    showError("");
    try {
      await api.post("/admin/dash/setup/install", {}, { signal });
      installing = true;
    } catch {
      if (!signal.aborted) showError("Could not start installation. Check the gateway and try again.");
      return;
    } finally {
      busy = false;
      controls();
    }
    await refresh();
  }

  refresh();
  return { refresh, destroy: () => clearTimeout(timer) };
>>>>>>> 7173e54c96ef2aa7f2cad34268db9d0eb4821c86
}
