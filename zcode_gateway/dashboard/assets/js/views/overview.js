// Overview: the one screen that answers "is everything healthy, and what do I
// do next?" without visiting five tabs. Every panel loads its own endpoint, so
// one slow or failing source degrades that panel alone instead of the page.

import { el, fill, icon } from "../core/dom.js";
import { api, getKey } from "../core/api.js";
import { toast } from "../core/toast.js";
import { card, button, copyable } from "../core/ui.js";
import { num, bytes, duration, dateTime } from "../core/format.js";
import { compactNumber } from "../core/chart.js";
import { ICONS } from "../core/icons.js";
import * as router from "../core/router.js";

const CHECK_LABELS = {
  python: "Python runtime",
  packages: "Generator packages",
  chromium: "Chromium browser",
  generator: "Generator folder",
  node: "Node.js (mail worker)",
  wrangler: "Wrangler / Cloudflare",
  cloudflare: "Cloudflare token & routing",
  inbox: "Verification inbox",
  mail_rotation: "Domain rotation",
  pool: "Account pool",
  ai_judge: "AI judge for captcha",
};

const QUICK = [
  { title: "Accounts", desc: "Pool health, JWT refresh and balances.", icon: "accounts", route: "accounts" },
  { title: "Manual signup", desc: "One account, step by step, with live logs.", icon: "bolt", route: "generator" },
  { title: "Auto Generate", desc: "Batch runs, worker output and HTML reports.", icon: "terminal", route: "generator/auto" },
  { title: "IP routes", desc: "Proxy pool and VPN exits for outbound traffic.", icon: "swap", route: "proxy" },
  { title: "Config Doctor", desc: "Eleven checks with safe one-click repairs.", icon: "shield", route: "doctor" },
  { title: "Analytics", desc: "Requests, tokens, latency and error breakdown.", icon: "chart", route: "analytics" },
];

const reportUrl = (name) => "/admin/dash/reports/file/" + encodeURIComponent(name);

async function openReport(name) {
  const response = await fetch(reportUrl(name), { headers: { Authorization: "Bearer " + getKey() } });
  if (!response.ok) throw new Error("HTTP " + response.status);
  const url = URL.createObjectURL(new Blob([await response.text()], { type: "text/html" }));
  window.open(url, "_blank", "noopener,noreferrer");
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

export async function mount({ root, signal }) {
  // ---- hero -------------------------------------------------------------
  const heroVersion = el("span", { text: "starting…" });
  const heroRing = el("div", { class: "ring ring--muted", role: "img", "aria-label": "Health" });
  const heroPct = el("span", { class: "ring__value", text: "—" });
  heroRing.append(heroPct);
  const heroDetail = el("p", { class: "hero__side-sub", text: "Waiting for the first health report." });
  const kvGateway = el("span", { class: "muted", text: "checking…" });
  const kvPool = el("span", { class: "muted", text: "—" });
  const kvZcode = el("span", { class: "muted", text: "—" });
  const kvVersion = el("span", { class: "muted", text: "—" });
  const updated = el("span", { text: "never" });

  const healthBtn = button({
    label: "Run health check", icon: "shield", variant: "primary", size: "lg",
    onClick: () => runHealthCheck(),
  });
  const accountsBtn = button({
    label: "Open Accounts", icon: "accounts", variant: "ghost", size: "lg",
    onClick: () => router.navigate("accounts"),
  });
  const logsBtn = button({
    label: "View logs", icon: "logs", variant: "quiet", size: "lg",
    onClick: () => router.navigate("logs"),
  });

  const hero = el("section", { class: "hero", "aria-label": "Gateway status" }, [
    el("div", { class: "hero__grid" }, [
      el("div", {}, [
        el("span", { class: "hero__eyebrow" }, [
          el("span", { class: "dot dot--ok dot--live" }),
          el("span", { text: "Zcode Gateway · " }),
          heroVersion,
        ]),
        el("h2", { class: "hero__title" }, [
          "Your models, pool and reports ",
          el("em", { text: "at a glance" }),
          ".",
        ]),
        el("p", {
          class: "hero__sub",
          text: "An OpenAI- and Anthropic-compatible relay for Z.ai, running on this machine. " +
                "Check health, jump into a task, or hand a redacted HTML report to someone else.",
        }),
        el("div", { class: "hero__actions" }, [healthBtn, accountsBtn, logsBtn]),
        el("div", { class: "hero__meta" }, [
          el("span", { text: "Local admin console" }),
          el("span", { text: "·" }),
          el("span", { text: "API on /v1 and /v1/messages" }),
          el("span", { text: "·" }),
          el("span", { text: "Updated " }),
          updated,
        ]),
      ]),
      el("div", { class: "hero__side" }, [
        el("div", { class: "hero__side-head" }, [
          heroRing,
          el("div", {}, [
            el("div", { class: "hero__side-title", text: "System health" }),
            heroDetail,
          ]),
        ]),
        el("div", { class: "kv" }, [
          el("span", { class: "kv__key", text: "Gateway" }), el("span", { class: "kv__val" }, kvGateway),
          el("span", { class: "kv__key", text: "Pool" }), el("span", { class: "kv__val" }, kvPool),
          el("span", { class: "kv__key", text: "Zcode app" }), el("span", { class: "kv__val" }, kvZcode),
          el("span", { class: "kv__key", text: "Version" }), el("span", { class: "kv__val" }, kvVersion),
        ]),
      ]),
    ]),
  ]);

  // ---- alerts, KPIs, grids ---------------------------------------------
  const alerts = el("div", { class: "stack stack--tight" });
  const kpis = el("div", { class: "kpis", "aria-live": "polite" });

  const quickGrid = el("div", { class: "quick" }, QUICK.map((item) =>
    el("button", {
      class: "quick__item", type: "button", title: item.title,
      on: { click: () => router.navigate(item.route) },
    }, [
      el("span", { class: "quick__icon" }, iconFor(item.icon)),
      el("span", { class: "quick__title", text: item.title }),
      el("span", { class: "quick__desc", text: item.desc }),
      el("span", { class: "quick__go", "aria-hidden": "true" }, iconFor("arrowRight", 14)),
    ])));
  const quickCard = card({
    title: "Quick actions",
    desc: "The six places people open most, one click away.",
    body: quickGrid,
  });

  const healthBody = el("div", { class: "checklist" }, loadingLines(4));
  const doctorLink = button({
    label: "Open doctor", icon: "shield", variant: "quiet",
    onClick: () => router.navigate("doctor"),
  });
  const repairBtn = button({
    label: "Repair safe", icon: "refresh", variant: "ghost",
    onClick: () => repairSafe(),
  });
  const healthCard = card({
    title: "Health check",
    desc: "Local runtime, folders, pool and mail setup.",
    actions: [repairBtn, doctorLink],
    body: healthBody,
  });

  const activityBody = el("div", { class: "feed" }, loadingLines(5));
  const activityCard = card({
    title: "Recent activity",
    desc: "Newest log lines from the gateway process.",
    actions: [button({ label: "All logs", icon: "logs", variant: "quiet", onClick: () => router.navigate("logs") })],
    body: activityBody,
  });

  const reportsBody = el("div", {}, loadingLines(3));
  const reportBtn = button({
    label: "Generate report", icon: "logs", variant: "primary",
    onClick: (event) => generateReport(event.currentTarget),
  });
  const reportsCard = card({
    title: "HTML reports",
    desc: "Redacted run reports, safe to share or print.",
    actions: [reportBtn],
    body: reportsBody,
  });

  const endpointsBody = el("div", { class: "endpoints" }, loadingLines(3));
  const endpointsCard = card({
    title: "Client endpoints",
    desc: "Point an OpenAI or Anthropic client at this gateway.",
    actions: [button({ label: "Server settings", icon: "server", variant: "quiet", onClick: () => router.navigate("server") })],
    body: endpointsBody,
  });

  const compliance = el("p", {
    class: "field__help",
    text: "Use this tool only with accounts you are entitled to. Auto-creating accounts, " +
          "solving captchas or rotating IPs to bypass provider limits may violate z.ai's terms.",
  });

  fill(root, el("div", { class: "ov" }, [
    alerts,
    hero,
    kpis,
    quickCard,
    el("div", { class: "ov-grid" }, [
      el("div", { class: "ov-col" }, [reportsCard, endpointsCard, compliance]),
      el("div", { class: "ov-col" }, [healthCard, activityCard]),
    ]),
  ]));

  // ---- data -------------------------------------------------------------
  let repairing = false;
  let lastDoctor = null;

  async function load({ withDoctor = lastDoctor == null } = {}) {
    const paths = [
      "/admin/dash/server",
      "/admin/pool/state",
      ...(withDoctor ? ["/admin/dash/doctor"] : []),
      "/admin/dash/generator/rate-limit",
      "/admin/dash/zcode-status",
      "/admin/dash/analytics/overview?range=24h",
      "/admin/dash/reports",
      "/admin/dash/logs?limit=40",
    ];
    const results = await Promise.allSettled(paths.map((path) => api.get(path, { signal })));
    if (signal.aborted) return;
    const values = results.map((result) => result.status === "fulfilled" ? result.value : null);
    const [server, pool, ...rest] = values;
    const doctor = withDoctor ? rest.shift() : lastDoctor;
    const [rate, zcode, usage, reports, logs] = rest;
    if (withDoctor) lastDoctor = doctor;

    paintHero(server, pool, doctor, zcode);
    paintAlerts(rate);
    paintKpis(usage, pool, doctor);
    paintHealth(doctor);
    paintActivity(logs);
    paintReports(reports);
    paintEndpoints(server);
    updated.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function paintHero(server, pool, doctor, zcode) {
    if (server) {
      heroVersion.textContent = "v" + server.version;
      kvGateway.replaceChildren(el("span", { class: "dot dot--ok dot--live" }), el("span", { text: "online" }));
      kvVersion.textContent = server.version;
    } else {
      heroVersion.textContent = "offline";
      kvGateway.replaceChildren(el("span", { class: "dot dot--err" }), el("span", { text: "unreachable" }));
      kvVersion.textContent = "—";
    }
    if (pool) {
      kvPool.textContent = pool.ready + "/" + pool.accounts + " ready";
    } else {
      kvPool.textContent = "—";
    }
    kvZcode.textContent = zcode?.detail || "—";

    const checks = doctor ? Object.values(doctor.checks || {}) : [];
    const total = checks.length;
    const ok = checks.filter((value) => value.ok).length;
    const pct = total ? Math.round((ok / total) * 100) : 0;
    heroRing.style.setProperty("--pct", String(pct));
    heroRing.className = "ring " + (!doctor ? "ring--muted"
      : doctor.overall === "ok" ? "ring--ok"
      : doctor.overall === "blocked" ? "ring--err" : "ring--warn");
    heroPct.textContent = total ? pct + "%" : "—";
    heroDetail.textContent = !doctor
      ? "Health check is not reachable right now."
      : doctor.overall === "ok"
        ? "All " + total + " checks pass. Nothing needs attention."
        : ok + " of " + total + " checks pass. " +
          (doctor.overall === "blocked" ? "A blocking check needs a fix." : "A few optional checks need work.");
  }

  function paintAlerts(rate) {
    const nodes = [];
    if (rate?.active) {
      nodes.push(el("div", { class: "ov-callout", role: "alert" }, [
        el("span", { class: "dot dot--warn" }),
        el("div", {}, [
          el("div", { class: "ov-callout__title", text: "Safe Mode is on" }),
          el("div", { class: "text-sm" }, [
            rate.message || "Provider rate limit is active.",
            " Unlocks in " + duration(rate.seconds_left) + ".",
          ]),
          el("div", { class: "text-sm", text: rate.notice || "" }),
        ]),
      ]));
    }
    fill(alerts, nodes);
    alerts.hidden = !nodes.length;
  }

  function paintKpis(usage, pool, doctor) {
    const summary = usage?.summary || null;
    const requests = summary ? Number(summary.requests) || 0 : null;
    const ok = summary ? Number(summary.ok) || 0 : 0;
    const tokens = summary ? Number(summary.total_tokens) || 0 : null;

    const checks = doctor ? Object.values(doctor.checks || {}) : [];
    const okChecks = checks.filter((value) => value.ok).length;

    fill(kpis, [
      kpi({
        icon: "accounts", label: "Pool ready",
        value: pool ? pool.ready : "—",
        unit: pool ? "of " + pool.accounts : "",
        hint: pool ? stateSummary(pool.by_state) : "Pool snapshot unavailable",
        tone: pool && pool.accounts ? (pool.ready > 0 ? "ok" : "err") : "",
      }),
      kpi({
        icon: "chart", label: "Requests · 24h",
        value: requests === null ? "—" : num(requests),
        hint: requests === null ? "Usage ledger unavailable"
          : num(ok) + " succeeded · " + num(Math.max(0, requests - ok)) + " failed",
        tone: requests ? "ok" : "",
      }),
      kpi({
        icon: "models", label: "Tokens · 24h",
        value: tokens === null ? "—" : compactNumber(tokens),
        hint: tokens === null ? "No ledger data"
          : "Prompt " + compactNumber(summary.prompt_tokens) + " · completion " + compactNumber(summary.completion_tokens),
        tone: "",
      }),
      kpi({
        icon: "shield", label: "Checks passing",
        value: doctor ? okChecks + "/" + checks.length : "—",
        hint: !doctor ? "Doctor unavailable"
          : (doctor.failed || []).length ? (doctor.failed || []).length + " need attention" : "Everything ready",
        tone: !doctor ? "" : (doctor.failed || []).length ? "warn" : "ok",
      }),
    ]);
  }

  function paintHealth(doctor) {
    if (!doctor) {
      repairBtn.hidden = true;
      fill(healthBody, el("p", { class: "auto-note", text: "The doctor endpoint did not answer. Try again from Config Doctor." }));
      return;
    }
    repairBtn.hidden = !(doctor.failed || []).length;
    const entries = Object.entries(doctor.checks || {});
    fill(healthBody, entries.map(([name, value]) => el("div", {
      class: "check" + (value.ok ? "" : value.status === "error" ? " check--err" : " check--warn"),
      title: value.detail || "",
    }, [
      el("span", { class: "dot " + (value.ok ? "dot--ok" : value.status === "error" ? "dot--err" : "dot--warn") }),
      el("span", { class: "check__name", text: CHECK_LABELS[name] || name.replace(/_/g, " ") }),
      el("span", { class: "check__detail", text: value.detail || "" }),
      value.ok ? null : button({
        label: "Fix", icon: "refresh", size: "sm", variant: "quiet",
        onClick: (event) => repairOne(name, event.currentTarget),
      }),
    ])));
    if (!entries.length) {
      fill(healthBody, el("p", { class: "auto-note", text: "No checks reported." }));
    }
  }

  function paintActivity(logs) {
    const records = (logs?.records || []).slice(-9).reverse();
    if (!records.length) {
      fill(activityBody, el("p", { class: "auto-note", text: "No log records yet. The ring buffer fills as requests arrive." }));
      return;
    }
    const tone = (level) => {
      if (level === "ERROR" || level === "CRITICAL") return " feed__msg--err";
      if (level === "WARNING") return " feed__msg--warn";
      if (level === "INFO") return "";
      return " faint";
    };
    fill(activityBody, records.map((record) => el("div", { class: "feed__row" }, [
      el("span", { class: "feed__time", text: record.time || "" }),
      el("span", {
        class: "feed__msg" + tone(record.level),
        text: record.message || record.logger || "",
        title: (record.level || "") + " · " + (record.logger || ""),
      }),
    ])));
  }

  function paintReports(reports) {
    const rows = (reports?.reports || []).slice(0, 4);
    if (!rows.length) {
      fill(reportsBody, el("p", { class: "auto-note", text: "No reports yet. Generate one after a run to get a redacted HTML summary." }));
      return;
    }
    fill(reportsBody, rows.map((row) => el("div", { class: "report-row" }, [
      el("span", { class: "report-row__name mono text-sm", text: row.name, title: row.name }),
      el("span", { class: "faint text-xs", text: bytes(row.size) }),
      el("span", { class: "spacer" }),
      el("span", { class: "faint text-xs", text: dateTime(Number(row.modified) * 1000) }),
      button({
        label: "Open", icon: "eye", size: "sm", variant: "ghost",
        onClick: () => openReport(row.name).catch((error) => toast("Could not open report: " + error.message, "err")),
      }),
    ])));
  }

  function paintEndpoints(server) {
    if (!server) {
      fill(endpointsBody, el("p", { class: "auto-note", text: "Server info unavailable." }));
      return;
    }
    const origin = "http://" + server.host + ":" + server.port;
    const endpoint = (label, path) => el("div", { class: "endpoint" }, [
      el("span", { class: "endpoint__label", text: label }),
      copyable(origin + path, { label }),
    ]);
    fill(endpointsBody, [
      endpoint("Base URL", ""),
      endpoint("OpenAI", server.endpoints.openai),
      endpoint("Anthropic", server.endpoints.anthropic),
      endpoint("Models", server.endpoints.models),
    ]);
  }

  async function refresh() {
    try {
      await load();
    } catch (error) {
      if (error?.name !== "AbortError" && !signal.aborted) {
        toast("Overview refresh failed: " + error.message, "err", 5000);
      }
    }
  }

  async function runHealthCheck() {
    healthBtn.setAttribute("aria-busy", "true");
    healthBtn.disabled = true;
    try {
      lastDoctor = await api.get("/admin/dash/doctor", { signal });
      await load({ withDoctor: false });
      const failed = (doctor.failed || []).length;
      toast(failed ? "Health check finished — " + failed + " item(s) need attention" : "All checks pass",
            failed ? "warn" : "ok");
    } catch (error) {
      toast("Health check failed: " + error.message, "err");
    } finally {
      healthBtn.removeAttribute("aria-busy");
      healthBtn.disabled = false;
    }
  }

  async function repairSafe() {
    if (repairing) return;
    repairing = true;
    repairBtn.setAttribute("aria-busy", "true");
    try {
      const result = await api.post("/admin/dash/doctor/repair", { check: "all" }, { signal });
      const leftover = (result.actions || []).filter((action) => action.error).length;
      toast(leftover ? "Repaired what was safe — " + leftover + " manual step(s) left"
                     : "Safe repairs applied", leftover ? "warn" : "ok");
      lastDoctor = null;
      await load();
    } catch (error) {
      toast("Repair failed: " + error.message, "err");
    } finally {
      repairBtn.removeAttribute("aria-busy");
      repairing = false;
    }
  }

  async function repairOne(name, btn) {
    btn.setAttribute("aria-busy", "true");
    try {
      await api.post("/admin/dash/doctor/repair", { check: name }, { signal });
      toast("Repair attempted for " + (CHECK_LABELS[name] || name), "ok");
      lastDoctor = null;
      await load();
    } catch (error) {
      toast("Repair failed: " + error.message, "err");
    } finally {
      btn.removeAttribute("aria-busy");
    }
  }

  async function generateReport(btn) {
    btn.setAttribute("aria-busy", "true");
    btn.disabled = true;
    try {
      const made = await api.post("/admin/dash/reports/generate", { run_id: "" }, { signal });
      await openReport(made.name);
      toast("Report generated", "ok");
      const reports = await api.get("/admin/dash/reports", { signal });
      paintReports(reports);
    } catch (error) {
      toast("Report failed: " + error.message, "err");
    } finally {
      btn.removeAttribute("aria-busy");
      btn.disabled = false;
    }
  }

  await load();
  return { refresh };
}

function iconFor(name, size = 16) {
  return icon(ICONS[name] || ICONS.dot, size);
}

function kpi({ icon: name, label, value, unit, hint, tone }) {
  return el("div", { class: "kpi" + (tone ? " kpi--" + tone : "") }, [
    el("div", { class: "kpi__top" }, [
      el("span", { class: "kpi__icon" }, iconFor(name)),
      el("span", { class: "kpi__label", text: label }),
    ]),
    el("div", { class: "kpi__value" }, [
      String(value),
      unit ? el("small", { text: unit }) : null,
    ]),
    el("div", { class: "kpi__hint", text: hint }),
  ]);
}

function stateSummary(byState = {}) {
  const parts = Object.entries(byState)
    .sort((a, b) => b[1] - a[1])
    .map(([state, count]) => count + " " + state.replace(/_/g, " "));
  return parts.length ? parts.join(" · ") : "No accounts in the pool yet";
}

function loadingLines(count) {
  return Array.from({ length: count }, (_, index) => el("div", {
    class: "skeleton",
    style: { height: "14px", width: (60 + ((index * 17) % 40)) + "%" },
  }));
}