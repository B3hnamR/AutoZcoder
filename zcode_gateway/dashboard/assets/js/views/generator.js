// Generator: run options, the worker/claim board, and email setup.

import { el, fill, copyText } from "../core/dom.js";
import { api } from "../core/api.js";
import { toast, confirmDialog } from "../core/toast.js";
import { card, button, badge, metric } from "../core/ui.js";
import { locateCard } from "./generator/setup.js";
import { can, isHeadless, platform } from "../core/caps.js";
import { createClaimBatch } from "./claim-batch.js";

const WORKER_TONE = {
  running: "ok", starting: "warn", exited: "ok", failed: "err", killed: "err",
};

/* ------------------------------------------------------------- board ---- */

function trimProxy(value) {
  const s = String(value || "");
  return s.length > 34 ? s.slice(0, 34) + "…" : s;
}

function planBadges(w) {
  const out = [];
  if (w.giveaway500) out.push(badge("500M claimed", "warn"));
  else if (w.giveaway500_unavailable) out.push(badge("500M unavailable", "warn"));
  if (w.global_build) out.push(badge("100M global build", "warn"));
   else if (w.start_plan) out.push(badge("Start Plan", "ok"));
   else if (w.starter === true) out.push(badge("Starter", "ok"));
   else if (w.starter === false && !w.start_plan && !w.giveaway500 && !w.global_build) out.push(badge("No plan"));
  return out;
}

function workerCard(w, onStop, onRemove, onDetail) {
  const live = w.state === "running" || w.state === "starting";
  const lines = (w.lines || []).slice(-6);

  return el("div", { class: "job" }, [
    el("div", { class: "job__head" }, [
      el("span", { class: "dot dot--" + (WORKER_TONE[w.state] || "") + (w.state === "running" ? " dot--live" : "") }),
      el("b", { class: "job__name truncate", text: w.name }),
      badge(w.state, WORKER_TONE[w.state]),
      w.email ? el("span", { class: "mono text-xs muted truncate", text: w.email }) : null,
      w.route_label || w.proxy ? el("span", { class: "mono text-xs faint", title: w.proxy,
        text: w.route_label || trimProxy(w.proxy) }) : null,
      el("span", { class: "faint text-xs", text: "captcha " + (w.captcha || "—") }),
      ...planBadges(w),
      w.has_log && platform() === "windows"
        ? button({ label: "Open log", variant: "quiet", onClick: () => onDetail(w, "open-log") }) : null,
      w.has_log
        ? button({ label: "Copy log", variant: "quiet", onClick: () => onDetail(w, "log") }) : null,
      w.has_password
        ? button({ label: "Copy password", variant: "quiet", onClick: () => onDetail(w, "password") }) : null,
      el("span", { class: "spacer" }),
      live
        ? button({ label: "Kill", variant: "danger", onClick: () => onStop(w.name) })
        : button({ icon: "eyeOff", title: "Remove from list", variant: "quiet", onClick: () => onRemove(w.name) }),
    ]),
    lines.length
      ? el("div", { class: "job__log mono" }, lines.map((l) => el("div", { class: "logpane__line", text: l })))
      : null,
  ]);
}

function claimCard(c, onStop, onRemove) {
  const live = c.state === "running" || c.state === "starting";
  const kind = c.kind === "500m" ? "500M" : c.kind === "start" ? "Start Plan" : "100M";
  const issued = c.result?.summary?.issued;
  const unavailable = c.result?.unavailable;
  const lines = (c.lines || []).slice(-10);

  return el("div", { class: "job job--claim" }, [
    el("div", { class: "job__head" }, [
      el("span", { class: "dot dot--" + (WORKER_TONE[c.state] || "") + (c.state === "running" ? " dot--live" : "") }),
      el("b", { class: "job__name truncate", text: kind + " claim · " + (c.email || c.name) }),
      badge(c.state, WORKER_TONE[c.state]),
      el("span", { class: "mono text-xs muted", text: c.mode || "proxy" }),
      c.proxy ? el("span", { class: "mono text-xs faint", title: c.proxy, text: trimProxy(c.proxy) }) : null,
      el("span", { class: "faint text-xs", text: (c.elapsed || 0) + "s" }),
      issued ? badge("100M issued", "warn") : unavailable ? badge("giveaway unavailable", "warn") : null,
      el("span", { class: "spacer" }),
      live
        ? button({ label: "Kill", variant: "danger", onClick: () => onStop(c.name) })
        : button({ icon: "eyeOff", title: "Remove from list", variant: "quiet", onClick: () => onRemove(c.name) }),
    ]),
    unavailable
      ? el("p", { class: "text-warn text-sm", text:
          (c.result.error || "The giveaway is not available right now.")
          + " Nothing was claimed; retrying through other IPs will not help." })
      : null,
    !live && !issued && c.result?.error
      ? el("p", { class: "field__help", text: "Result: " + c.result.error }) : null,
    lines.length
      ? el("div", { class: "job__log mono" }, lines.map((l) => el("div", { class: "logpane__line", text: l })))
      : null,
  ]);
}

/* -------------------------------------------------------------- view ---- */

export async function mount({ root, signal }) {
  let status = null;
  const claimStates = new Map();
  const batch = createClaimBatch({ signal });

  const optionsBox = el("div", { class: "grid", style: { gridTemplateColumns: "repeat(auto-fit, minmax(190px, 1fr))" } });
  const boardBox = el("div", { class: "stack--tight" });
  const summaryBox = el("div", { class: "grid grid--metrics" });
  const savedNote = el("span", { class: "text-ok text-xs", hidden: true, text: "Saved" });
  savedNote.setAttribute("role", "status");
  const saveFeedback = el("span", { class: "text-warn text-xs", role: "status", hidden: true });
  const statusError = el("div", { class: "notice notice--warn", role: "status", hidden: true });

  // Controls are created once so a 3s poll never steals focus mid-edit.
  const controls = {};
  // Option-backed switch: kept outside `controls` because the field wrapper is
  // a <label>, not an input.
  let claimStartOn = false;

  function field(key, label, node, help) {
    controls[key] = node;
    if (node.matches("input, select")) node.id = "generator-" + key;
    return el("div", { class: "field" }, [
      el("label", { class: "field__label", for: node.id || null, text: label }),
      node,
      help ? el("div", { class: "field__help", text: help }) : null,
    ]);
  }

  let saveTimer = null;
  let saveQueue = Promise.resolve();
  let feedbackTimer = null;
  let revision = 0;
  let savedRevision = 0;
  let destroyed = false;
  function saveOptions() {
    revision++;
    clearTimeout(feedbackTimer);
    savedNote.hidden = true;
    saveFeedback.hidden = false;
    saveFeedback.className = "text-warn text-xs";
    saveFeedback.textContent = "Unsaved changes";
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => persistOptions().catch(() => {}), 600);
  }
  function persistOptions() {
    clearTimeout(saveTimer);
    saveTimer = null;
    const snapshotRevision = revision;
    const body = {
      captcha: controls.captcha.value,
      captcha_strategy: controls.strategy.value,
      ip_source: ipSources[0],
      ip_sources: ipSources,
      ip_mode: ipMode,
      ip_pick: ipPick,
      proxy_types: controls.ptypes.value,
      country: controls.country.value,
      pin_proxy: controls.pin.value.trim(),
      browser_display: controls.display.value,
      retries: parseInt(controls.retries.value, 10) || 0,
      claim_start: claimStartOn,
    };
    // Capture controls before queueing: navigation can detach them while an
    // earlier save is still in flight. The flush intentionally outlives signal.
    const saved = saveQueue.then(async () => {
      const result = await api.post("/admin/dash/generator/options", body);
      if (result?.ok === false || result?.error) throw new Error(result.error || "Save rejected");
      savedRevision = Math.max(savedRevision, snapshotRevision);
      if (snapshotRevision === revision) {
        savedNote.hidden = false;
        saveFeedback.hidden = true;
        feedbackTimer = setTimeout(() => { savedNote.hidden = true; }, 1600);
      }
    }).catch(e => {
      if (snapshotRevision === revision) {
        clearTimeout(feedbackTimer);
        savedNote.hidden = true;
        saveFeedback.hidden = false;
        saveFeedback.className = "text-err text-xs";
        saveFeedback.textContent = "Options not saved. Edit to retry.";
      }
      toast("Options were not saved: " + e.message, "err");
      throw e;
    });
    saveQueue = saved.catch(() => {});
    return saved;
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    clearTimeout(feedbackTimer);
    window.removeEventListener("beforeunload", warnUnsaved);
    if (saveTimer !== null) persistOptions().catch(() => {});
  }
  signal.addEventListener("abort", destroy, { once: true });
  function warnUnsaved(event) {
    if (revision <= savedRevision) return;
    event.preventDefault();
    event.returnValue = "";
  }
  window.addEventListener("beforeunload", warnUnsaved);

  let ipSources = [];
  let ipMode = "spread";
  let ipPick = "";
  let renderIpExits;

  function ipField(o) {
    const known = Array.isArray(o.ip_sources) && o.ip_sources.length
      ? o.ip_sources : [["socks", "pool"].includes(o.ip_source) ? "pool" : o.ip_source || "direct"];
    ipSources = known.filter((s) => ["pool", "direct", "pin", "psiphon", "surfshark"].includes(s));
    if (!ipSources.length) ipSources = ["direct"];
    ipMode = o.ip_mode === "single" ? "single" : "spread";
    ipPick = o.ip_pick || "";

    const changed = () => { renderIpExits(true); syncVisibility(); saveOptions(); };
    const card = (id, label, detail) => {
      const input = el("input", { type: "checkbox", checked: ipSources.includes(id) });
      input.addEventListener("change", () => {
        if (!input.checked && ipSources.length === 1) {
          input.checked = true;
          toast("Keep at least one IP source selected", "warn");
          return;
        }
        ipSources = input.checked ? [...ipSources, id] : ipSources.filter((s) => s !== id);
        changed();
      });
      return el("label", { class: "chip", title: detail }, [input, el("span", { text: label })]);
    };
    const modeOption = (value, title, detail) => {
      const input = el("input", { type: "radio", name: "generator-ip-mode", checked: ipMode === value });
      input.addEventListener("change", () => { ipMode = value; changed(); });
      return el("label", { class: "chip", title: detail }, [input, el("span", { text: title })]);
    };

    const vpnSources = ["psiphon", "surfshark"];
    const pick = el("select", { class: "select", id: "generator-ippick", "aria-label": "Exit in use" });
    pick.addEventListener("change", () => { ipPick = pick.value; saveOptions(); });
    const pickSlot = el("div", { class: "ip-pick", hidden: true }, [pick]);
    const help = el("div", { class: "field__help" });
    const modeRow = el("div", { class: "row ip-line" }, [
      el("span", { class: "field__label ip-label", text: "Mode" }),
      modeOption("spread", "Random", "Each signup picks a random connected exit"),
      modeOption("single", "Stay on one", "Use the chosen VPN exit or the first connected VPN exit if it goes offline"),
      pickSlot,
    ]);
    let renderedChoices;
    renderIpExits = (edited = false) => {
      const selectedVpns = vpnSources.filter((source) => ipSources.includes(source));
      modeRow.hidden = !selectedVpns.length;
      pickSlot.hidden = ipMode !== "single" || modeRow.hidden;
      help.textContent = modeRow.hidden ? "Pick one or more IP sources."
        : "Signups use the selected VPNs. Connect at least one exit before starting.";
      if (pickSlot.hidden) return;
      const choices = (status?.options?.ip_exits || []).filter((e) =>
        selectedVpns.includes(e.key.split(":")[0]));
      if (edited && !selectedVpns.includes(ipPick.split(":")[0])) ipPick = choices[0]?.key || "";
      const selected = choices.some((e) => e.key === ipPick) ? ipPick : "";
      const options = selected ? choices : [{ key: "", label: choices.length
        ? "First connected VPN exit" : "No connected VPN exits" }, ...choices];
      const signature = JSON.stringify(options);
      if (signature !== renderedChoices) {
        fill(pick, options.map((e) => el("option", { value: e.key, text: e.label })));
        renderedChoices = signature;
      }
      pick.value = selected;
      pick.disabled = !choices.length;
    };

    const field = el("div", { class: "field ip-field" }, [
      el("div", { class: "row ip-line" }, [
        el("span", { class: "field__label ip-label", text: "IP sources" }),
        card("pool", "Proxy pool (" + (o.pool_available || 0) + ")", "Rotates proxies from the pool"),
        card("direct", "My network", "No proxy"),
        card("pin", "Pinned proxy", "One fixed proxy address"),
        card("psiphon", "Psiphon", "Connected Psiphon regions"),
        card("surfshark", "Surfshark", "Connected Surfshark locations"),
      ]),
      modeRow,
      help,
    ]);
    renderIpExits();
    return field;
  }

  function buildOptions(o) {
    const select = (opts, value) => el("select", {
      class: "select", on: { change: () => { syncVisibility(); saveOptions(); } },
    }, opts.map(([v, label]) => el("option", { value: v, text: label, selected: String(value) === String(v) })));

    // The switch reflects any active claim pipeline: a seeded or persisted
    // legacy claim would otherwise read "Off" while still claiming.
    claimStartOn = o.claim_start === true || o.claim === true || o.claim500 === true;
    const claimToggle = el("input", {
      class: "switch__input", type: "checkbox", checked: claimStartOn,
    });
    const claimState = el("span", { class: "text-sm muted", text: claimStartOn ? "On" : "Off" });
    claimToggle.addEventListener("change", () => {
      claimStartOn = claimToggle.checked;
      claimState.textContent = claimStartOn ? "On" : "Off";
      saveOptions();
    });

    fill(optionsBox, [
      field("count", "Browsers", el("input", {
        class: "input", type: "number", value: 1, min: 1, max: 8,
      })),
      // "manual" needs a browser window you can actually reach; a headless
      // host would just hang on a captcha nobody can see.
      field("captcha", "Captcha", select([
        ["auto", "auto — CV + AI vote"], ["ai", "ai — AI judge only"],
        ["classic", "classic — CV solver"],
        ["mint", "mint — headless token (no drag)"],
        ...(can("manual_captcha") ? [["manual", "manual — I solve"]] : []),
      ], can("manual_captcha") || o.captcha !== "manual" ? o.captcha : "auto"),
        can("manual_captcha") ? null : "Manual solving needs a display; this host has none."),
      field("strategy", "AI judge model", select([
        ["auto", "auto — CV + AI vote"], ["ai", "ai — AI judge only"], ["classic", "classic — CV solver"],
      ], o.captcha_strategy || "auto"), "How the solver picks the drag distance."),
      ipField(o),
      field("ptypes", "Proxy types", select([
        ["all", "All types (" + ((o.types_counts || {}).all || 0) + ")"],
        ["socks", "socks4 + socks5 (" + ((o.types_counts || {}).socks || 0) + ")"],
        ["socks5", "socks5 only (" + ((o.types_counts || {}).socks5 || 0) + ")"],
        ["socks4", "socks4 only (" + ((o.types_counts || {}).socks4 || 0) + ")"],
        ["http", "http(s) only (" + ((o.types_counts || {}).http || 0) + ")"],
      ], o.proxy_types || "socks")),
      field("country", "Country", select([
        ["ALL", "Any country"],
        ...Object.entries(o.countries_available || {}).map(([c, n]) => [c, c + " (" + n + ")"]),
      ], o.country || "ALL")),
      field("pin", "Pinned proxy", el("input", {
        class: "input input--mono", type: "text", value: o.pin_proxy || "",
        placeholder: "http://ip:port or socks5://…", on: { input: saveOptions },
      })),
      field("display", "Browser display", select([
        ["auto", platform() === "linux" ? "Automatic (desktop or Xvfb)" : "Desktop window"],
        ...(platform() === "linux" ? [
          ...(can("visible_browser") ? [["desktop", "Desktop window"]] : []),
          ["virtual", "Virtual display (background)"],
        ] : []),
        ...(platform() === "windows" ? [["headless", "Native headless (background)"]] : []),
      ], platform() === "linux" ? (o.browser_display || (o.headless ? "virtual" : "auto"))
        : platform() === "windows" && o.browser_display === "headless" ? "headless" : "auto"),
        platform() === "linux"
          ? "Background uses headed Chromium on Xvfb, not Chromium headless. Applies to new workers."
          : "Native headless hides the Windows browser but may be rejected by the provider. Manual captcha requires a desktop window. Applies to new workers, not Auto Generate."),
      field("retries", "Retries", el("input", {
        class: "input", type: "number", value: o.retries ?? 5, min: 0, max: 10, on: { input: saveOptions },
      })),
      field("claim", "After signup", el("label", { class: "switch" }, [
        claimToggle, el("span", { class: "switch__track" }), claimState,
      ]), "Claims the Start Plan and any Global/Weekend Build card on offer. "
        + "Off means a signup is kept only if the provider granted a plan by itself."),
    ]);
    controls.captcha.addEventListener("change", () => {
      // Only the drag solvers carry a strategy; manual and mint do not.
      const value = controls.captcha.value;
      if (value === "auto" || value === "ai" || value === "classic") {
        controls.strategy.value = value;
      }
      saveOptions();
    });
    controls.strategy.addEventListener("change", () => {
      if (["auto", "ai", "classic"].includes(controls.captcha.value)) {
        controls.captcha.value = controls.strategy.value;
      }
      saveOptions();
    });
  }

  function syncVisibility() {
    const captcha = controls.captcha?.value;
    const strategyField = controls.strategy?.closest(".field");
    if (strategyField) strategyField.hidden = captcha === "manual";

    // Manual solving needs a window you can actually see. On a host with no
    // display the option is not offered at all, so this only fires where a
    // visible window is genuinely possible.
    if (captcha === "manual" && controls.display && (can("visible_browser") || platform() === "windows")) {
      controls.display.value = platform() === "linux" ? "desktop" : "auto";
      controls.display.disabled = true;
      controls.display.title = "Manual captcha needs a desktop window";
    } else if (controls.display) {
      controls.display.disabled = !["linux", "windows"].includes(platform());
      controls.display.title = "";
    }

    for (const key of ["ptypes", "country"]) {
      if (controls[key]) controls[key].closest(".field").hidden = !ipSources.includes("pool");
    }
    if (controls.pin) {
      controls.pin.closest(".field").hidden = !ipSources.includes("pin");
    }
  }

  let starting = false;
  const startButton = button({ label: "Start manual signup", icon: "bolt", variant: "primary", size: "md", onClick: start });

  async function start() {
    if (starting) return;
    starting = startButton.disabled = true;
    try {
      await startOnce();
    } finally {
      starting = startButton.disabled = false;
    }
  }

  async function startOnce() {
    const email = await api.get("/admin/dash/generator/mail", { signal }).catch(() => null);
    if (signal.aborted || destroyed) return;
    if (!email?.ready) {
      toast(email ? "Finish Email setup before starting. Configure routing and verify the worker inbox."
        : "Could not check Email setup. Try again when the gateway is reachable.", "warn");
      if (email) location.hash = "#/generator/mail";
      return;
    }
    const environment = await api.get("/admin/dash/setup/check", { signal }).catch(() => null);
    if (signal.aborted || destroyed) return;
    if (!environment?.all_ok) {
      toast(environment ? "Check and repair the generator tools in Doctor before starting."
        : "Could not check the generator tools. Use Check again in Doctor.", "warn");
      location.hash = "#/doctor";
      return;
    }
    const count = parseInt(controls.count.value, 10) || 1;
    try {
      await persistOptions();
      if (signal.aborted || destroyed) return;
      const r = await api.post("/admin/dash/generator/start", { count });
      if (r?.error) { toast(r.error, "err"); return; }
      const started = r.started.length;
      toast("Started " + started + " worker" + (started === 1 ? "" : "s"), "ok");
      load();
    } catch (e) { toast("start: " + e.message, "err"); }
  }

  async function stopAll() {
    const ok = await confirmDialog({
      title: "Stop every worker?",
      body: "Stops signup workers. Use Stop batch for the queued claims, or Kill on an individual claim.",
      okLabel: "Stop all", danger: true,
    });
    if (!ok) return;
    try { await api.post("/admin/dash/generator/stopall"); toast("Stopping all workers", "ok"); load(); }
    catch (e) { toast(e.message, "err"); }
  }

  // Claims are a separate job table from signup workers, with their own
  // endpoints — stopping a claim through the worker route is a 404.
  const stopWorker = async (name) => {
    try { await api.post("/admin/dash/generator/stop", { name }); load(); }
    catch (e) { toast(e.message, "err"); }
  };
  const removeWorker = async (name) => {
    try { await api.post("/admin/dash/generator/workers/remove", { name }); load(); }
    catch (e) { toast(e.message, "err"); }
  };
  const stopClaim = async (name) => {
    try { await api.post("/admin/claims/stop", { name }); load(); }
    catch (e) { toast(e.message, "err"); }
  };
  const removeClaim = async (name) => {
    try { await api.post("/admin/claims/remove", { name }); load(); }
    catch (e) { toast(e.message, "err"); }
  };
  const clearFinished = async () => {
    try {
      await api.post("/admin/dash/generator/workers/clear");
      await api.post("/admin/claims/clear");
      load();
    } catch (e) { toast(e.message, "err"); }
  };

  function announceClaims(claims) {
    for (const c of claims) {
      const prev = claimStates.get(c.name);
      const terminal = ["exited", "failed", "killed"].includes(c.state);
      if (prev === "running" && terminal) {
        const kind = c.kind === "500m" ? "500M" : c.kind === "start" ? "Start Plan" : "100M";
        if (c.result?.summary?.issued) toast("100M issued: " + c.email, "ok");
        else if (c.result?.unavailable) toast(kind + " giveaway unavailable — nothing claimed for " + c.email, "warn");
        else if (c.state === "exited") toast(kind + " claim finished: " + c.email, "ok");
        else toast(kind + " claim finished (not issued): " + c.email, "err");
      }
      claimStates.set(c.name, c.state);
    }
  }

  async function workerDetail(worker, action) {
    try {
      const result = await api.post(`/admin/dash/generator/workers/details/${action}`,
        { name: worker.name, created: worker.created }, { signal });
      if (signal.aborted || action === "open-log") return;
      const password = action === "password";
      const text = password ? result.password : result.log;
      if (typeof text !== "string") throw new Error("Worker details are unavailable");
      if (!await copyText(text)) throw new Error("Clipboard is unavailable");
      toast(password ? "Password copied" : "Full log copied", "ok");
    } catch (e) {
      if (!signal.aborted) toast(e.message, "err");
    }
  }

  function paintBoard(st) {
    const workers = st.workers || [];
    const claims = st.claims || [];
    announceClaims(claims);

    const running = workers.filter((w) => w.state === "running" || w.state === "starting").length;
    const done = workers.filter((w) => w.state === "exited").length;
    const failed = workers.filter((w) => ["failed", "killed"].includes(w.state)).length;

    fill(summaryBox, [
      metric({ label: "Running", value: running, tone: running ? "ok" : null }),
      metric({ label: "Finished", value: done }),
      metric({ label: "Failed", value: failed, tone: failed ? "err" : null }),
      metric({ label: "Claims", value: claims.length }),
    ]);

    const cards = [
      ...claims.map((c) => claimCard(c, stopClaim, removeClaim)),
      ...workers.map((w) => workerCard(w, stopWorker, removeWorker, workerDetail)),
    ];
    fill(boardBox, cards.length
      ? cards
      : el("div", { class: "empty" }, [
          el("div", { class: "empty__title", text: "No workers running" }),
          el("div", { class: "empty__text", text: "Signup and claim workers appear here when they start." }),
        ]));
  }

  function buildShell() {
    const actions = el("div", { class: "row manual-signup-controls" }, [
      startButton,
      button({ label: "Stop all", onClick: stopAll }),
      el("span", { class: "manual-signup-status" }, [savedNote, saveFeedback]),
    ]);

    fill(root, el("div", { class: "stack" }, [
      statusError,
      isHeadless()
        ? el("div", { class: "notice notice--info" }, [
            el("b", { text: "Headless host. " }),
            el("span", { text:
              "No desktop display is available. Signups use headed Chromium on an invisible Xvfb screen "
              + "and automatic captcha solving. Xvfb must be installed; manual solving is unavailable." }),
          ])
        : null,
      summaryBox,
      card({
        title: "Manual signup",
        desc: "Launch a one-time run using these settings. Use Auto Generate for unattended runs.",
        body: el("div", { class: "stack" }, [actions, optionsBox]),
      }),
      batch.node,
      card({ title: "Workers", body: boardBox, flush: true,
        actions: button({ label: "Clear finished", variant: "quiet", onClick: clearFinished }) }),
      card({
        title: "Pipeline",
        body: el("p", { class: "field__help", text:
          "signup → device login → app activity → billing preview → Aliyun captcha → billing claim → "
          + "the account joins the pool automatically." }),
      }),
    ]));
  }

  const load = async () => {
    if (signal.aborted || destroyed) return;
    let st;
    try {
      st = await api.get("/admin/dash/generator/status", { signal });
    } catch (e) {
      if (signal.aborted || destroyed || e.name === "AbortError") return;
      // Only an actual missing-scripts response warrants the locator. A brief
      // restart/network failure must not erase the current worker board.
      if (e.status === 404) {
        fill(root, locateCard(e.message, () => load()));
        status = null;
      } else {
        statusError.textContent = "Gateway temporarily unavailable: " + e.message + ". Use Refresh to retry; generator files have not necessarily disappeared.";
        statusError.hidden = false;
        if (!status) fill(root, statusError);
      }
      return;
    }
    if (signal.aborted || destroyed) return;
    statusError.hidden = true;
    const firstPaint = !status;
    status = st;
    if (firstPaint) {
      buildShell();
      buildOptions(st.options || {});
      syncVisibility();
    } else {
      renderIpExits();
    }
    paintBoard(st);
    batch.refresh();
  };

  await load();
  return { refresh: load, destroy };
}
