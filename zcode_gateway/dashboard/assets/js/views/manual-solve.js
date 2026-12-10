// Manual solve: start/stop the card solver, solve captcha cards, watch the
// finish queue. The solver browsers run headless on the gateway host; this
// view is the only human surface, so every card interaction is keyboard-safe.

import { el, fill } from "../core/dom.js";
import { toast, confirmDialog } from "../core/toast.js";
import { api } from "../core/api.js";
import { card, button, stateBadge, logPane } from "../core/ui.js";
import { can, why } from "../core/caps.js";

const BASE = "/admin/dash/solver";
const RUNNING = new Set(["starting", "running"]);
const BUSY_STATES = new Set(["starting", "running", "stopping"]);
const IP_SOURCES = ["pool", "pin", "psiphon", "surfshark"];
const IP_LABELS = { pool: "Proxy pool", pin: "Pinned proxy",
  psiphon: "Psiphon", surfshark: "Surfshark" };
const HINTS = {
  SPAWNING: "launching headless chrome…",
  LOADING: "loading a puzzle…",
  SIGNUP: "captcha passed — posting signup…",
  MAIL: "signup ok — waiting for the verify mail…",
  BANKED: "banked → finish queue",
  DRAGGING: "dragging…",
  CLOSED: "closed (respawning)",
  LOGIN: "signing in…",
  ACTIVATED: "activated",
  LOGIN_FAILED: "login failed",
};

function fmtAge(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  return s >= 60 ? Math.floor(s / 60) + "m" + String(s % 60).padStart(2, "0") + "s" : s + "s";
}

function fmtTime(ts) {
  return new Date((Number(ts) || 0) * 1000).toLocaleTimeString();
}

function fmtAgo(ts) {
  const seconds = Math.max(0, Math.round(Date.now() / 1000 - (Number(ts) || 0)));
  if (seconds < 5) return "just now";
  if (seconds < 60) return seconds + "s ago";
  if (seconds < 3600) return Math.floor(seconds / 60) + "m ago";
  if (seconds < 86400) return Math.floor(seconds / 3600) + "h ago";
  return Math.floor(seconds / 86400) + "d ago";
}

function historyLine(h) {
  const time = fmtTime(h.ts);
  if (h.event === "card") return `${time} card ${h.email || ""} pid ${h.pid} lib ${h.library_id || ""}`;
  if (h.event === "closed") return `${time} closed ${h.email || h.sid || ""}`;
  if (h.event === "finished") return `${time} FINISHED ${h.email || ""} via ${h.exit || ""}`;
  if (h.event === "consent") return `${time} consent ${h.email || ""} ok=${h.ok} plan=${h.plan || ""}`;
  if (h.code) {
    return `${time} ${h.email || ""} ${h.code} req ${h.requested_dx} → landed ${h.dx}px hole ${h.hole_pct}%`;
  }
  return `${time} ${JSON.stringify(h)}`;
}

export function createManualSolve({ signal } = {}) {
  const controller = new AbortController();
  const cards = new Map();          // sid -> card state
  const slots = [];                // fixed grid positions: {sid|null, node, st}
  const images = new Map();         // "sid:pid:which" -> {url, pid}
  let cardSeq = 0;
  let logLines = [];
  let logCollapsed = false;
  let logPinned = true;
  let logScrollTop = 0;
  let disposed = false;
  let status = null;
  let snapshot = null;
  let hydrated = false;
  let healthy = false;
  let busy = "";
  let pending = null;
  let poolDirty = false;
  let portDirty = false;
  let ipDirty = false;
  let ipSources = [...IP_SOURCES];
  const ipInputs = [];
  const ipLabels = {};

  /* ------------------------------------------------------------- chrome ---- */
  const stateSlot = el("span", { class: "solve-service__state" });
  const serviceMeta = el("span", { class: "solve-service__meta mono" });
  const serviceDetail = el("p", { class: "solve-note", hidden: true });
  const error = el("p", { class: "solve-error", role: "alert", hidden: true });
  const connection = el("p", { class: "solve-error", role: "status", hidden: true });
  const warning = el("p", { class: "solve-warn", role: "status", hidden: true });
  const loading = el("div", { class: "solve-loading", "aria-hidden": "true" }, [
    el("div", { class: "skeleton", text: "loading", style: { height: "13px", width: "45%" } }),
    el("div", { class: "skeleton", text: "loading", style: { height: "13px", width: "80%" } }),
  ]);

  const poolRange = el("input", { class: "solve-range", type: "range", min: 0, max: 16, step: 1,
    value: 0, "aria-label": "Signup browsers" });
  const poolValue = el("span", { class: "solve-pool__value", text: "Auto (1)" });
  const poolHelp = el("p", { class: "field__help", text: "Reading this host's memory…" });
  const portInput = el("input", { class: "input solve-port", type: "number", min: 0, max: 65535,
    step: 1, value: 0, "aria-label": "Solver port" });
  const saveButton = button({ label: "Save", onClick: () => saveSettings() });
  const useRecommended = button({ label: "Use recommended", variant: "quiet",
    onClick: async () => {
      // Re-read the host's memory at click time: the recommendation must
      // follow what is free NOW, not what was free when the page loaded.
      try { await refresh(); } catch { /* keep the last known status */ }
      poolRange.value = String(Number(status?.recommendation?.cap) || 1);
      poolDirty = true;
      paintPoolLabel();
    } });
  const startButton = button({ label: "Start", variant: "primary",
    onClick: () => startSolver() });
  const stopButton = button({ label: "Stop", variant: "danger", onClick: () => stopSolver() });
  const refreshButton = button({ label: "Refresh", icon: "refresh", onClick: () => refresh() });
  const logView = logPane({ lines: [], height: "220px" });
  logView.node.classList.add("solve-log-pane");
  logView.node.id = "solve-log";
  logView.node.tabIndex = 0;
  logView.node.setAttribute("aria-label", "Service log");
  const jumpLatest = button({ label: "Jump to latest", variant: "quiet", onClick: () => {
    logView.node.scrollTop = logView.node.scrollHeight;
  } });
  jumpLatest.hidden = true;
  const logToggle = el("button", {
    class: "solve-toggle solve-log-toggle", type: "button",
    "aria-expanded": "true", "aria-controls": logView.node.id, title: "Hide the service log",
  }, [
    el("span", { class: "solve-log-toggle__label", text: "Hide" }),
    el("span", { class: "solve-card__chevron", "aria-hidden": "true", text: "▾" }),
  ]);
  const logBlock = el("div", { class: "solve-log-block" }, [
    el("div", { class: "solve-log-head" }, [
      el("span", { class: "field__label", text: "Service log" }),
      el("div", { class: "solve-actions" }, [jumpLatest, logToggle]),
    ]),
    logView.node,
  ]);
  const ipHelp = el("p", { class: "field__help",
    text: "Only the selected sources are handed to the solver. My network is not available: every solver browser must use a proxy exit." });
  function ipChip(value, title) {
    const text = el("span", { text: IP_LABELS[value] });
    const input = el("input", { type: "checkbox", checked: true });
    input.value = value;
    ipInputs.push(input);
    ipLabels[value] = text;
    input.addEventListener("change", () => {
      if (!input.checked && ipSources.length === 1) {
        input.checked = true;
        toast("Keep at least one IP source selected", "warn");
        return;
      }
      ipSources = input.checked
        ? [...IP_SOURCES.filter((source) => ipSources.includes(source) || source === value)]
        : ipSources.filter((source) => source !== value);
      ipDirty = true;
      renderControls();
    });
    return el("label", { class: "chip", title }, [input, text]);
  }
  const ipBlock = el("div", { class: "field ip-field" }, [
    el("div", { class: "row ip-line" }, [
      el("span", { class: "field__label ip-label", text: "IP sources" }),
      ipChip("pool", "Verified proxies from the generator proxy pool"),
      ipChip("pin", "The pinned proxy from the generator settings"),
      ipChip("psiphon", "Connected Psiphon regions"),
      ipChip("surfshark", "Connected Surfshark locations"),
    ]),
    ipHelp,
  ]);

  const cardsGrid = el("div", { class: "solve-grid" });
  const cardsEmpty = el("div", { class: "empty" }, [
    el("div", { class: "empty__title", text: "No live puzzles" }),
    el("div", { class: "empty__text", text: "Start Manual solve to open captcha cards." }),
  ]);
  const cardsError = el("p", { class: "solve-error", role: "status", hidden: true });

  const fqBody = el("tbody");
  const fqCount = el("span", { class: "solve-section__count" });
  const fqEmpty = el("div", { class: "empty" }, [
    el("div", { class: "empty__title", text: "Finish queue is empty" }),
    el("div", { class: "empty__text", text: "Banked signups wait here while they finish and consent." }),
  ]);
  const fqTable = el("div", { class: "table-wrap solve-fq" }, el("table", { class: "table" }, [
    el("thead", {}, el("tr", {}, ["Email", "State", "Exit", "Eligible in", "Attempts"]
      .map((label) => el("th", { text: label })))),
    fqBody,
  ]));
  const history = el("div", { class: "solve-history mono", "aria-label": "Recent solver history" });
  const sessionLine = el("p", { class: "solve-session mono" });

  const node = el("div", { class: "stack solve-view" }, [
    card({
      title: "Manual solve",
      desc: "Solve signup captchas as cards here. Each solved card continues its own signup in the background; browsers run headless on the gateway host.",
      body: [
        loading,
        el("div", { class: "solve-service" }, [stateSlot, serviceMeta,
          el("div", { class: "solve-actions" }, [startButton, stopButton, refreshButton])]),
        serviceDetail,
        el("div", { class: "solve-config" }, [
          el("div", { class: "field solve-pool" }, [
            el("div", { class: "solve-pool__head" }, [
              el("label", { class: "field__label", htmlFor: "solve-pool-range", text: "Signup browsers" }),
              poolValue,
            ]),
            poolRange, poolHelp,
            el("div", { class: "solve-actions" }, [useRecommended, saveButton]),
          ]),
          el("div", { class: "field solve-port-field" }, [
            el("label", { class: "field__label", htmlFor: "solve-port", text: "Solver port" }),
            portInput,
            el("p", { class: "field__help", text: "0 = pick a free port from 8811. Stop Manual solve before changing it. The dashboard never talks to this port directly." }),
          ]),
          ipBlock,
        ]),
        warning, error, connection, logBlock,
        el("p", { class: "solve-help field__help" }, [
          "Full walkthrough: ",
          el("a", { href: "#/guide", text: "Guide" }),
          " · docs/guides/MANUAL-SOLVE.md",
        ]),
      ],
    }),
    el("section", { class: "solve-section", "aria-labelledby": "solve-cards-title" }, [
      el("div", { class: "solve-section__head" }, [
        el("h3", { class: "solve-section__title", id: "solve-cards-title", text: "Captcha cards" }),
      ]),
      cardsError, cardsEmpty, cardsGrid,
    ]),
    el("section", { class: "solve-section", "aria-labelledby": "solve-fq-title" }, [
      el("div", { class: "solve-section__head" }, [
        el("h3", { class: "solve-section__title", id: "solve-fq-title", text: "Finish queue" }),
        fqCount,
      ]),
      fqEmpty, fqTable,
    ]),
    sessionLine,
  ]);
  node.classList.add("manual-solve");
  poolRange.id = "solve-pool-range";
  portInput.id = "solve-port";

  /* ------------------------------------------------------------- events ---- */
  poolRange.addEventListener("input", () => { poolDirty = true; paintPoolLabel(); });
  portInput.addEventListener("input", () => { portDirty = true; });

  /* ------------------------------------------------------------ helpers ---- */
  function solverRunning() { return status?.state === "running"; }

  function paintPoolLabel() {
    const value = Number(poolRange.value) || 0;
    const rec = Number(status?.recommendation?.cap) || 1;
    poolValue.textContent = value === 0 ? "Auto (" + rec + ")"
      : value + (value === 1 ? " browser" : " browsers");
  }

  function knownSources(value) {
    const known = Array.isArray(value)
      ? [...new Set(value.filter((source) => IP_LABELS[source]))] : [];
    return known.length ? known : [...IP_SOURCES];
  }

  function paintIpSources() {
    const options = new Map((status?.ip_source_options || [])
      .map((option) => [option.value, option]));
    for (const input of ipInputs) {
      const option = options.get(input.value);
      if (option) ipLabels[input.value].textContent =
        option.label + " (" + (Number(option.count) || 0) + ")";
      if (!ipDirty) input.checked = ipSources.includes(input.value);
    }
  }

  function setError(message) {
    error.textContent = message || "";
    error.hidden = !message;
  }

  /* ---------------------------------------------------------------- log ---- */
  function logAtBottom() {
    const pane = logView.node;
    return pane.scrollHeight - pane.scrollTop - pane.clientHeight < 48;
  }

  logView.node.addEventListener("scroll", () => {
    if (logCollapsed) return;
    logPinned = logAtBottom();
    jumpLatest.hidden = logPinned;
  });

  function setLogCollapsed(collapsed) {
    if (collapsed) {
      logPinned = logAtBottom();
      logScrollTop = logView.node.scrollTop;
    }
    logCollapsed = collapsed;
    logView.node.hidden = collapsed;
    logToggle.setAttribute("aria-expanded", String(!collapsed));
    logToggle.title = collapsed ? "Show the service log" : "Hide the service log";
    logToggle.querySelector(".solve-log-toggle__label").textContent = collapsed ? "Show" : "Hide";
    jumpLatest.hidden = collapsed || logPinned;
    if (!collapsed) logView.node.scrollTop = logPinned ? logView.node.scrollHeight : logScrollTop;
  }

  logToggle.addEventListener("click", () => setLogCollapsed(!logCollapsed));

  function mergeLog(tail) {
    const incoming = (Array.isArray(tail) ? tail : []).map(String);
    if (!incoming.length) return;
    let overlap = 0;
    for (let k = Math.min(logLines.length, incoming.length); k > 0; k--) {
      let same = true;
      for (let i = 0; i < k; i++) {
        if (logLines[logLines.length - k + i] !== incoming[i]) { same = false; break; }
      }
      if (same) { overlap = k; break; }
    }
    const added = incoming.slice(overlap);
    if (!added.length) return;
    logLines = logLines.concat(added).slice(-500);
    logView.write(logLines);
    if (!logCollapsed) {
      logPinned = logAtBottom();
      jumpLatest.hidden = logPinned;
    }
  }

  function renderControls() {
    const state = status?.state || "";
    const chromeOK = can("manual_solve_chrome");
    startButton.disabled = !!busy || BUSY_STATES.has(state) || !healthy;
    startButton.title = chromeOK ? "Start"
      : (why("manual_solve_chrome") || "Google Chrome is required for the manual solve browsers.");
    if (!chromeOK) startButton.disabled = true;
    stopButton.disabled = !!busy || !(RUNNING.has(state) || state === "orphan");
    refreshButton.disabled = !!busy;
    saveButton.disabled = !!busy || !hydrated;
    useRecommended.disabled = !!busy || !hydrated;
    poolRange.disabled = !!busy || !hydrated;
    portInput.disabled = !!busy || !hydrated || BUSY_STATES.has(state) || state === "orphan";
    const ipOptions = new Map((status?.ip_source_options || [])
      .map((option) => [option.value, option]));
    for (const input of ipInputs) {
      const option = ipOptions.get(input.value);
      input.disabled = !!busy || !hydrated || BUSY_STATES.has(state) || state === "orphan"
        || (!input.checked && !!option && !option.available);
    }
    for (const st of cards.values()) renderCardControls(st);
  }

  function paintStatus(data) {
    status = data;
    fill(stateSlot, stateBadge(data.state));
    const bits = [];
    const port = data.port ?? (data.config?.port || "auto");
    bits.push("port " + port);
    if (data.pid) bits.push("pid " + data.pid);
    if (data.state === "running" && snapshot) {
      bits.push(snapshot.sessions.length + "/" + (data.effective_pool_cap || snapshot.pool_cap) + " browsers");
    } else if (data.effective_pool_cap) {
      bits.push(data.effective_pool_cap + " browsers");
    }
    const exits = Number(data.exits) || 0;
    bits.push(exits + (exits === 1 ? " exit" : " exits"));
    serviceMeta.textContent = bits.join(" · ");
    serviceDetail.textContent = data.detail || "";
    serviceDetail.hidden = !data.detail;

    const rec = data.recommendation || {};
    poolHelp.textContent = Number(rec.total_gb) > 0
      ? (rec.available_gb != null
          ? `Recommended: ${rec.cap} for ${rec.available_gb} GiB free right now of ${rec.total_gb} GiB (0.7 GB per browser, 1 GB kept free).`
          : `Recommended: ${rec.cap} for ${rec.total_gb} GiB RAM (0.7 GB per browser, 25% kept for the OS, 2 GB for the gateway).`)
      : "Recommended: 1 (memory could not be detected on this host).";
    const notes = [];
    if (rec.warning) notes.push(rec.warning);
    if (data.chrome && !data.chrome.ok) notes.push("Google Chrome was not found. Install Google Chrome, then retry.");
    if (data.config?.dry_run) notes.push("Dry run is on: finish and consent are skipped.");
    warning.textContent = notes.join(" ");
    warning.hidden = !notes.length;

    mergeLog(data.log_tail);

    if (!hydrated) {
      portInput.value = String(data.config?.port ?? 0);
      poolRange.value = String(data.config?.pool_cap ?? 0);
      const saved = Array.isArray(data.ip_sources) ? data.ip_sources : data.config?.ip_sources;
      if (Array.isArray(saved)) ipSources = knownSources(saved);
      hydrated = true;
      loading.hidden = true;
    } else {
      if (!portDirty && document.activeElement !== portInput) portInput.value = String(data.config?.port ?? 0);
      if (!poolDirty && document.activeElement !== poolRange) poolRange.value = String(data.config?.pool_cap ?? 0);
      const saved = Array.isArray(data.ip_sources) ? data.ip_sources : data.config?.ip_sources;
      if (!ipDirty && Array.isArray(saved)) ipSources = knownSources(saved);
    }
    paintPoolLabel();
    paintIpSources();
    renderControls();
  }

  /* -------------------------------------------------------------- images ---- */
  function dropImages(sid, keepPid = null) {
    for (const [key, entry] of images) {
      const [keySid, pid] = key.split(":");
      if (keySid !== sid) continue;
      if (keepPid !== null && Number(pid) === Number(keepPid)) continue;
      if (entry.url) URL.revokeObjectURL(entry.url);
      images.delete(key);
    }
  }

  function ensureImage(st, which) {
    if (!st.pid) return;
    const key = st.sid + ":" + st.pid + ":" + which;
    if (images.has(key)) return;
    const entry = { url: "", pid: st.pid };
    images.set(key, entry);
    const path = BASE + "/img/" + encodeURIComponent(st.sid) + "/" + encodeURIComponent(st.pid) + "/" + which;
    api.blob(path, { signal: controller.signal }).then((blob) => {
      if (disposed || entry.pid !== st.pid || images.get(key) !== entry) return;
      entry.url = URL.createObjectURL(blob);
      const img = which === "bg" ? st.bgImg : st.pieceImg;
      img.src = entry.url;
      img.hidden = false;
      if (which === "bg") layout(st);
      else ensureCrop(st, img);
    }).catch((exception) => {
      if (images.get(key) === entry) images.delete(key);
      if (disposed || exception.name === "AbortError") return;
      st.err.textContent = "Could not load the puzzle image: " + exception.message;
    });
  }

  /* --------------------------------------------------------------- cards ---- */
  // The piece image is a full-height strip whose opaque part is the piece.
  // The solver publishes the bbox as geo.crop; when it does not (older solver
  // builds), measure it from the image's alpha channel so both UIs agree.
  function alphaBbox(img) {
    const canvas = document.createElement("canvas");
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(img, 0, 0);
    const { data } = ctx.getImageData(0, 0, canvas.width, canvas.height);
    let minX = canvas.width, minY = canvas.height, maxX = -1, maxY = -1;
    for (let y = 0; y < canvas.height; y++) {
      for (let x = 0; x < canvas.width; x++) {
        if (data[(y * canvas.width + x) * 4 + 3] > 128) {
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
          if (y < minY) minY = y;
          if (y > maxY) maxY = y;
        }
      }
    }
    return maxX >= 0 ? { x: minX, y: minY, w: maxX - minX + 1, h: maxY - minY + 1 } : null;
  }

  function pieceCrop(st) {
    const g = st.data?.geo;
    if (!g) return null;
    if (g.crop) return g.crop;
    const measured = st.crop;
    return measured && measured.pid === st.pid ? measured.box : null;
  }

  function ensureCrop(st, img) {
    const g = st.data?.geo;
    if (!g || g.crop || (st.crop && st.crop.pid === st.pid)) return;
    const apply = () => {
      if (!img.naturalWidth || !img.naturalHeight) return;
      const bb = alphaBbox(img);
      if (!bb) return;
      const sx = g.pw / img.naturalWidth;
      const sy = g.ph / img.naturalHeight;
      st.crop = { pid: st.pid, box: { x: g.left + bb.x * sx, y: g.top + bb.y * sy,
                                     w: bb.w * sx, h: bb.h * sy } };
      paintPiece(st);
      move(st, st.dx || 0);
    };
    if (img.complete && img.naturalWidth) apply();
    else img.addEventListener("load", apply, { once: true });
  }

  function move(st, value) {
    const g = st.data.geo;
    const lo = -g.left;
    const hi = g.bgw - g.pw - g.left;
    st.dx = Math.max(lo, Math.min(hi, value));
    const c = pieceCrop(st) || { x: g.left, y: g.top, w: g.pw, h: g.ph };
    // The wrapper carries the piece AND clips it to the piece's alpha bbox,
    // exactly like the solver's own page: the piece image is the full
    // pw x ph element (with wide shadow margins), only the bbox is visible.
    // The wrapper sits on the crop; the drag offset is a transform so a
    // pointermove only repaints the compositor, never re-lays- out the
    // (large, clipped) piece image. Same rendered position either way.
    st.pieceWrap.style.left = (c.x / g.bgw * 100) + "%";
    st.pieceWrap.style.transform = "translateX(" + (st.dx * stageScale(st)) + "px)";
    st.guide.style.left = ((g.left + st.dx + g.pw / 2) / g.bgw * 100) + "%";
    st.dxVal.textContent = st.dx.toFixed(1);
    if (st.fineArrow) {
      // The arrow rides the same physical track as the piece: its position is
      // dx normalized between the clamp bounds, in the track's own pixels.
      const span = Math.max(1, hi - lo);
      const track = st.fineTrack.clientWidth;
      const handle = st.fineArrow.offsetWidth || 34;
      st.fineArrow.style.left = Math.round((st.dx - lo) / span * Math.max(0, track - handle)) + "px";
      st.fineArrow.setAttribute("aria-valuemin", lo.toFixed(0));
      st.fineArrow.setAttribute("aria-valuemax", hi.toFixed(0));
      st.fineArrow.setAttribute("aria-valuenow", st.dx.toFixed(0));
    }
  }

  function stageScale(st) {
    const g = st.data?.geo;
    const width = st.stage.getBoundingClientRect().width;
    return g && g.bgw > 0 && width > 0 ? width / g.bgw : 1;
  }

  // The wrapper sits on the piece's alpha bbox and clips the full-size piece
  // image to it; every size is a fraction of the background geometry, so it
  // scales exactly with the bg at any card width and never depends on the
  // image's natural size. Same composition as the solver's own page.
  function paintPiece(st) {
    const g = st.data?.geo;
    if (!(g && g.bgw > 0)) return;
    const bgh = Number(g.bgh) || 0;
    const c = pieceCrop(st) || { x: g.left, y: g.top, w: g.pw, h: g.ph };
    st.pieceWrap.style.top = bgh > 0 ? (c.y / bgh * 100) + "%" : "0px";
    st.pieceWrap.style.width = (c.w / g.bgw * 100) + "%";
    st.pieceWrap.style.height = bgh > 0 ? (c.h / bgh * 100) + "%" : "0px";
    // Inside the wrapper, relative to the bbox: the piece element's true
    // position is (left, top) and its true size is (pw, ph).
    const cw = c.w || g.pw, ch = c.h || g.ph;
    st.pieceImg.style.left = ((g.left - c.x) / cw * 100) + "%";
    st.pieceImg.style.top = ((g.top - c.y) / ch * 100) + "%";
    st.pieceImg.style.width = (g.pw / cw * 100) + "%";
    st.pieceImg.style.height = (g.ph / ch * 100) + "%";
  }

  function layout(st) {
    const g = st.data?.geo;
    if (!(g && g.bgw > 100 && g.pw > 0 && g.ph > 0)) return;
    const bgh = Number(g.bgh) || 0;
    st.stage.style.aspectRatio = bgh > 0 ? g.bgw + " / " + g.bgh : "";
    st.stage.style.minHeight = bgh > 0 ? "" : "110px";
    paintPiece(st);
    move(st, st.dx || 0);
  }

  function setResult(st, tone, text) {
    st.result.className = "solve-card__result" + (tone ? " solve-card__result--" + tone : "");
    st.result.textContent = text;
  }

  function paintTimeline(st) {
    const states = Array.isArray(st.data?.states) && st.data.states.length
      ? st.data.states : [{ state: st.data?.state || "SPAWNING", ts: st.data?.born }];
    fill(st.timeline, [...states].reverse().map((item) => el("li", { class: "solve-timeline__row" }, [
      el("span", { class: "solve-timeline__state mono", text: item.state || "?" }),
      el("span", { class: "solve-timeline__when", text: fmtAgo(item.ts) }),
      item.error ? el("span", { class: "solve-timeline__error", text: item.error }) : null,
    ])));
  }

  function toggleTimeline(st) {
    setTimeline(st, !st.expanded);
  }

  function setTimeline(st, expanded) {
    st.expanded = expanded;
    st.timeline.hidden = !expanded;
    for (const toggle of [st.chip, st.toggle]) {
      toggle.setAttribute("aria-expanded", String(expanded));
      toggle.title = expanded ? "Hide state timeline" : "Show state timeline";
    }
    st.node.classList.toggle("is-expanded", expanded);
    if (expanded) paintTimeline(st);
  }

  function renderCardControls(st) {
    const hasStage = !!(st.data && st.data.geo && st.data.bg_url);
    const liveCard = !!(st.data && st.data.state === "LIVE" && st.data.pid);
    st.go.disabled = !!st.busy || !liveCard || disposed;
    st.skip.disabled = !!st.busy || !hasStage || disposed;
    st.abandon.disabled = !!st.busy || disposed;
    st.node.classList.toggle("is-stale", !st.data || st.data.state !== "LIVE");
  }

  async function submit(st) {
    if (!st.data || st.busy || !st.data.pid || st.data.state !== "LIVE") return;
    st.busy = true;
    renderCardControls(st);
    setResult(st, "warn", "dragging on the live page…");
    try {
      const res = await api.post(BASE + "/solve",
        { sid: st.sid, pid: st.data.pid, dx: st.dx }, { signal: controller.signal });
      if (disposed) return;
      if (res && res.ok) {
        setResult(st, "ok", `PASSED ${res.code} · landed ${res.dx} css px · hole ${res.hole_pct}%`
          + (res.library ? ` · library solved ${res.library.solved}` : ""));
      } else if (res && res.env) {
        setResult(st, "warn", `${res.code}: position not judged (risk-control) — nothing recorded`);
      } else if (res && res.error) {
        setResult(st, "bad", res.error);
      } else {
        setResult(st, "bad", `wrong position (${res?.code || "NONE"}) · landed ${res?.dx ?? "?"} css px · hole ${res?.hole_pct ?? "?"}% — saved as known-bad, new card follows`);
      }
    } catch (exception) {
      if (disposed || exception.name === "AbortError") return;
      setResult(st, "bad", exception.status === 409 ? "stale card — replaced" : "submit failed: " + exception.message);
    } finally {
      st.busy = false;
      if (!disposed) {
        renderCardControls(st);
        setImmediateRefresh();
      }
    }
  }

  async function act(kind, st) {
    if (st.busy) return;
    st.busy = true;
    renderCardControls(st);
    try {
      await api.post(BASE + "/" + kind, { sid: st.sid }, { signal: controller.signal });
      if (!disposed) toast(kind === "skip" ? "Card skipped" : "Session abandoned", "ok", 1800);
    } catch (exception) {
      if (!disposed && exception.name !== "AbortError") st.err.textContent = exception.message;
    } finally {
      st.busy = false;
      if (!disposed) { renderCardControls(st); setImmediateRefresh(); }
    }
  }

  function buildCard(sess) {
    const sid = sess.sid;
    const email = el("div", { class: "solve-card__email mono truncate" });
    const name = el("div", { class: "solve-card__name muted text-xs" });
    const chip = el("button", { class: "solve-card__state solve-badge-toggle", type: "button" });
    const exit = el("span", { class: "solve-card__exit text-xs faint truncate" });
    const age = el("span", { class: "solve-card__age text-xs" });
    const sub = el("div", { class: "solve-card__sub text-xs" });
    const bgImg = el("img", { class: "solve-stage__bg", alt: "", draggable: false, hidden: true });
    const pieceImg = el("img", { class: "solve-stage__piece", alt: "", draggable: false, hidden: true });
    const pieceWrap = el("div", { class: "solve-piecewrap" }, pieceImg);
    const guide = el("div", { class: "solve-stage__guide" });
    const stageHint = el("div", { class: "solve-stage__hint", text: "loading a puzzle…" });
    const stage = el("div", { class: "solve-stage" }, [bgImg, pieceWrap, guide, stageHint]);
    const placeholder = el("div", { class: "solve-placeholder", hidden: true });
    const err = el("div", { class: "solve-card__err text-err text-xs" });
    const dxVal = el("span", { class: "solve-dx__val mono", text: "0.0" });
    const result = el("div", { class: "solve-card__result", role: "status", "aria-live": "polite" });
    const timeline = el("ol", { class: "solve-timeline", id: "solve-timeline-" + (++cardSeq) });
    const timelineToggle = el("button", {
      class: "solve-toggle solve-timeline-toggle", type: "button", "aria-expanded": "true",
      "aria-controls": timeline.id, title: "Hide state timeline",
    }, [
      el("span", { class: "solve-card__toggle-label", text: "timeline" }),
      el("span", { class: "solve-card__chevron", "aria-hidden": "true", text: "▾" }),
    ]);
    chip.setAttribute("aria-expanded", "true");
    chip.setAttribute("aria-controls", timeline.id);
    chip.title = "Hide state timeline";
    const go = button({ label: "Submit", variant: "primary", onClick: () => submit(st) });
    go.append(el("span", { class: "solve-kbd", text: "⏎" }));
    const skip = button({ label: "Skip", onClick: () => act("skip", st) });
    const abandon = button({ label: "Abandon", variant: "quiet", onClick: () => act("abandon", st) });
    // Fine-tune arrow: a separate draggable handle under the puzzle that nudges
    // the piece exactly like dragging it (same dx), for the last few pixels.
    const fineArrow = el("div", { class: "solve-fine__arrow", role: "slider", tabIndex: 0,
      "aria-label": "Fine-tune piece position", "aria-valuemin": 0, "aria-valuemax": 0,
      "aria-valuenow": 0, title: "Drag to fine-tune" }, [
      el("span", { class: "solve-fine__grip", "aria-hidden": "true", text: "◀ ▬ ▶" }),
    ]);
    const fineTrack = el("div", { class: "solve-fine" }, [fineArrow]);
    const node = el("article", { class: "solve-card", tabIndex: 0, "aria-label": "Captcha card" }, [
      el("div", { class: "solve-card__head" }, [
        el("div", { class: "solve-card__id" }, [email, name]),
        el("div", { class: "solve-card__meta" }, [chip, exit, age]),
      ]),
      sub,
      stage, fineTrack, placeholder, err,
      el("div", { class: "solve-card__row" }, [
        go, skip, abandon, timelineToggle,
        el("span", { class: "spacer" }),
        el("span", { class: "solve-dx text-xs faint" }, [dxVal, " css px"]),
      ]),
      result, timeline,
    ]);

    const st = { sid, node, email, name, chip, exit, age, sub, bgImg, pieceImg, pieceWrap,
      guide, stage, stageHint, placeholder, err, dxVal, result, go, skip, abandon, timeline,
      fineArrow, fineTrack,
      toggle: timelineToggle, data: null, pid: null, dx: 0, drag: null, fineDrag: null,
      busy: false, expanded: true };

    bgImg.addEventListener("load", () => { st.stageHint.hidden = true; });
    bgImg.addEventListener("error", () => {
      st.stageHint.textContent = "could not load the puzzle image";
    });

    chip.addEventListener("click", () => toggleTimeline(st));
    timelineToggle.addEventListener("click", () => toggleTimeline(st));
    node.addEventListener("click", (event) => {
      if (event.target.closest("button, a, input, .solve-stage")) return;
      toggleTimeline(st);
    });

    pieceWrap.addEventListener("pointerdown", (event) => {
      if (!st.data || !st.data.geo || st.busy) return;
      st.drag = { x: event.clientX, v: st.dx, s: stageScale(st) };
      try { pieceWrap.setPointerCapture(event.pointerId); } catch (_) { /* pointer capture is optional */ }
      event.preventDefault();
      event.stopPropagation();
    });
    pieceWrap.addEventListener("pointermove", (event) => {
      if (!st.drag) return;
      move(st, st.drag.v + (event.clientX - st.drag.x) / (st.drag.s || 1));
    });
    const endDrag = () => { st.drag = null; };
    pieceWrap.addEventListener("pointerup", endDrag);
    pieceWrap.addEventListener("pointercancel", endDrag);

    fineArrow.addEventListener("pointerdown", (event) => {
      if (!st.data || !st.data.geo || st.busy) return;
      st.fineDrag = { x: event.clientX, v: st.dx, s: stageScale(st) };
      try { fineArrow.setPointerCapture(event.pointerId); } catch (_) { /* optional */ }
      event.preventDefault();
      event.stopPropagation();
    });
    fineArrow.addEventListener("pointermove", (event) => {
      if (!st.fineDrag) return;
      move(st, st.fineDrag.v + (event.clientX - st.fineDrag.x) / (st.fineDrag.s || 1));
    });
    const endFine = () => { st.fineDrag = null; };
    fineArrow.addEventListener("pointerup", endFine);
    fineArrow.addEventListener("pointercancel", endFine);

    stage.addEventListener("pointerdown", (event) => {
      if (!st.data || !st.data.geo || st.busy) return;
      const rect = stage.getBoundingClientRect();
      const scale = rect.width / st.data.geo.bgw || 1;
      const x = (event.clientX - rect.left) / scale;
      move(st, x - st.data.geo.left - st.data.geo.pw / 2);
    });

    node.addEventListener("keydown", (event) => {
      if (!st.data || st.busy || !st.data.geo || st.data.state !== "LIVE") return;
      if (event.target instanceof HTMLButtonElement) return;
      const step = event.shiftKey ? 5 : 1;
      if (event.key === "ArrowLeft") { move(st, st.dx - step); event.preventDefault(); }
      else if (event.key === "ArrowRight") { move(st, st.dx + step); event.preventDefault(); }
      else if (event.key === "Enter") { submit(st); event.preventDefault(); }
    });

    return st;
  }

  function paintCard(st, sess) {
    const samePid = st.pid === sess.pid;
    st.data = sess;
    st.email.textContent = sess.email || "new signup";
    st.name.textContent = sess.name || "";
    st.exit.textContent = sess.exit || "";
    st.exit.hidden = !sess.exit;
    fill(st.chip, stateBadge(sess.state));
    st.age.textContent = sess.state === "LIVE" ? "expires " + fmtAge(sess.age_left) : "";
    st.age.classList.toggle("text-warn", Number(sess.age_left) < 120);
    const sub = [];
    if (sess.ipv4) sub.push("ipv4 " + sess.ipv4);
    if (sess.library_id) sub.push("lib " + sess.library_id);
    if (sess.wrong_drags || sess.env_fails) sub.push(`wrong ${sess.wrong_drags || 0} · env ${sess.env_fails || 0}`);
    st.sub.textContent = sub.join(" · ");
    st.err.textContent = sess.error || "";
    st.node.setAttribute("aria-label", "Captcha card" + (sess.email ? " for " + sess.email : ""));
    st.node.title = "Current state: " + (sess.state || "unknown");
    if (st.expanded) paintTimeline(st);

    const has = !!(sess.geo && sess.bg_url);
    st.stage.hidden = !has;
    st.placeholder.hidden = has;
    if (!has) {
      st.placeholder.textContent = HINTS[sess.state]
        || (sess.state === "LIVE" ? "preparing the puzzle…" : "");
    }

    if (has) {
      const g = sess.geo;
      // Reserve the real background geometry before the image decodes, so the
      // card never resizes when the puzzle bitmap arrives.
      st.stage.style.aspectRatio = Number(g.bgh) > 0 ? g.bgw + " / " + g.bgh : "";
      if (!samePid && !st.drag) {
        st.dx = 0;
        st.pid = sess.pid;
        setResult(st, "", "");
        st.bgImg.hidden = st.pieceImg.hidden = true;
        st.bgImg.removeAttribute("src");
        st.pieceImg.removeAttribute("src");
        st.stageHint.textContent = "loading a puzzle…";
        st.stageHint.hidden = false;
        dropImages(st.sid, sess.pid);
      }
      ensureImage(st, "bg");
      ensureImage(st, "piece");
      st.stageHint.hidden = !st.bgImg.hidden;
      if (!st.drag) layout(st);
    } else {
      st.pid = null;
      st.stage.style.aspectRatio = "";
      dropImages(st.sid);
      st.bgImg.hidden = st.pieceImg.hidden = true;
      st.bgImg.removeAttribute("src");
      st.pieceImg.removeAttribute("src");
    }
    renderCardControls(st);
  }

  /* --------------------------------------------------------------- slots ---- */
  function slotFor() {
    let slot = slots.find((entry) => entry.sid === null);
    if (!slot) {
      slot = { sid: null, node: el("div", { class: "solve-slot" }), st: null };
      slots.push(slot);
      cardsGrid.append(slot.node);
    }
    return slot;
  }

  function placeCard(sid, sess) {
    const slot = slotFor();
    const st = buildCard(sess);
    slot.sid = sid;
    slot.st = st;
    slot.node.classList.remove("is-empty");
    slot.node.style.minHeight = "";
    fill(slot.node, [st.node]);
    cards.set(sid, st);
    return st;
  }

  function releaseCard(sid) {
    const st = cards.get(sid);
    const slot = slots.find((entry) => entry.sid === sid);
    if (slot) {
      const height = st ? Math.round(st.node.getBoundingClientRect().height) : 0;
      slot.sid = null;
      slot.st = null;
      slot.node.classList.add("is-empty");
      if (height > 0) slot.node.style.minHeight = height + "px";
      fill(slot.node, []);
    }
    cards.delete(sid);
    dropImages(sid);
  }

  function trimSlots() {
    while (slots.length && slots[slots.length - 1].sid === null) {
      slots.pop().node.remove();
    }
  }

  function paintState(data) {
    snapshot = data;
    // Only sessions that actually published a puzzle are cards. A puppet that
    // is still SPAWNING/LOADING (or already CLOSED) has nothing to solve and
    // must not appear as a dummy card in the list.
    const sessions = (Array.isArray(data.sessions) ? data.sessions : [])
      .filter((sess) => sess && sess.pid && sess.bg_url);
    cardsGrid.hidden = !sessions.length;
    cardsEmpty.hidden = !!sessions.length;
    const seen = new Set();
    for (const sess of sessions) {
      seen.add(sess.sid);
      let st = cards.get(sess.sid);
      if (!st) st = placeCard(sess.sid, sess);
      paintCard(st, sess);
    }
    for (const sid of [...cards.keys()]) {
      if (!seen.has(sid)) releaseCard(sid);
    }
    trimSlots();
    if (!sessions.length) {
      fill(cardsEmpty, [
        el("div", { class: "empty__title", text: "No live puzzles" }),
        el("div", { class: "empty__text", text: solverRunning()
          ? "Waiting for the first puzzle…" : "Start Manual solve to open captcha cards." }),
      ]);
    }

    const activated = new Set((data.activated_emails || []).map((email) => String(email).toLowerCase()));
    const rows = (data.finish_q || []).filter((row) => !activated.has(String(row.email || "").toLowerCase()));
    fqCount.textContent = rows.length ? "(" + rows.length + ")" : "";
    fill(fqBody, rows.slice(0, 20).map((row) => el("tr", {}, [
      el("td", { class: "mono", text: row.email || "" }),
      el("td", { text: row.state || "queued" }),
      el("td", { class: "mono", text: row.exit || "—" }),
      el("td", { text: Number(row.eligible_in) > 0 ? fmtAge(row.eligible_in) : "now" }),
      el("td", { class: "num", text: String(row.attempts || 0) }),
    ])));
    fqEmpty.hidden = !!rows.length;
    fqTable.hidden = !rows.length;

    fill(history, (data.history || []).slice(0, 10).map((row) => el("div", { text: historyLine(row) })));

    const stats = data.stats || {};
    const exits = data.exits?.total ?? status?.exits ?? 0;
    sessionLine.textContent = `Session: pool ${sessions.length}/${data.pool_cap ?? "?"}`
      + ` · solved ${stats.solved || 0} · wrong ${stats.wrong || 0}`
      + ` · env fails ${stats.env_fails || 0} · banked ${stats.banked || 0}`
      + ` · finished ${stats.finished || 0} · exits ${exits}`;
    cardsError.hidden = true;
    sessionLine.hidden = false;
  }

  function clearState() {
    snapshot = null;
    for (const sid of [...cards.keys()]) releaseCard(sid);
    trimSlots();
    cardsGrid.hidden = true;
    cardsEmpty.hidden = false;
    fill(cardsEmpty, [
      el("div", { class: "empty__title", text: "No live puzzles" }),
      el("div", { class: "empty__text", text: "Start Manual solve to open captcha cards." }),
    ]);
    fill(fqBody, []);
    fqEmpty.hidden = false;
    fqTable.hidden = true;
    fqCount.textContent = "";
    fill(history, []);
    sessionLine.textContent = status ? "Session: not running." : "";
  }

  /* --------------------------------------------------------------- data ---- */
  async function loadState() {
    try {
      const data = await api.get(BASE + "/state", { signal: controller.signal });
      if (disposed) return;
      paintState(data);
    } catch (exception) {
      if (disposed || exception.name === "AbortError") return;
      clearState();
      cardsError.textContent = "Live puzzle state unavailable: " + exception.message;
      cardsError.hidden = false;
      sessionLine.hidden = true;
    }
  }

  function setImmediateRefresh() {
    refresh().catch(() => {});
  }

  function refresh() {
    if (disposed) return Promise.resolve();
    if (pending) return pending;
    pending = (async () => {
      try {
        const data = await api.get(BASE + "/status", { signal: controller.signal });
        if (disposed) return;
        healthy = true;
        connection.hidden = true;
        paintStatus(data);
        if (data.state === "running") await loadState();
        else clearState();
      } catch (exception) {
        if (disposed || exception.name === "AbortError") return;
        healthy = false;
        connection.textContent = "Manual solve status unavailable: " + exception.message + ". Use Refresh to retry.";
        connection.hidden = false;
        renderControls();
      } finally {
        pending = null;
      }
    })();
    return pending;
  }

  async function saveSettings() {
    if (busy || !hydrated) return;
    busy = "save";
    setError("");
    renderControls();
    try {
      const data = await api.put(BASE + "/config",
        { port: Number(portInput.value) || 0, pool_cap: Number(poolRange.value) || 0,
          ip_sources: [...ipSources] },
        { signal: controller.signal });
      if (disposed) return;
      poolDirty = portDirty = ipDirty = false;
      if (Array.isArray(data.ip_sources)) ipSources = knownSources(data.ip_sources);
      toast("Manual solve settings saved", "ok");
      if (status) {
        status.config = { ...status.config, port: data.port, pool_cap: data.pool_cap };
        if (Array.isArray(data.ip_sources)) status.ip_sources = data.ip_sources;
        status.effective_pool_cap = data.effective_pool_cap;
      }
      paintIpSources();
    } catch (exception) {
      if (!disposed && exception.name !== "AbortError") {
        setError("Settings were not saved: " + exception.message);
        toast("Manual solve settings were not saved", "err");
      }
    } finally {
      busy = "";
      if (!disposed) { renderControls(); setImmediateRefresh(); }
    }
  }

  async function startSolver() {
    if (busy) return;
    busy = "start";
    setError("");
    renderControls();
    try {
      const data = await api.post(BASE + "/start", {}, { signal: controller.signal });
      if (disposed) return;
      paintStatus(data);
      toast("Manual solve started", "ok");
    } catch (exception) {
      if (!disposed && exception.name !== "AbortError") {
        setError("Could not start Manual solve: " + exception.message);
        toast("Manual solve did not start", "err");
      }
    } finally {
      busy = "";
      if (!disposed) { renderControls(); setImmediateRefresh(); }
    }
  }

  async function stopSolver() {
    if (busy) return;
    const ok = await confirmDialog({
      title: "Stop Manual solve?",
      body: "Open captcha cards and their headless browsers are closed. Banked signups stay in the finish queue on disk.",
      okLabel: "Stop", danger: true,
    });
    if (!ok || disposed) return;
    busy = "stop";
    setError("");
    renderControls();
    try {
      const data = await api.post(BASE + "/stop", {}, { signal: controller.signal });
      if (disposed) return;
      paintStatus(data);
      toast("Manual solve stopped", "ok");
    } catch (exception) {
      if (!disposed && exception.name !== "AbortError") {
        setError("Could not stop Manual solve: " + exception.message);
        toast("Manual solve did not stop", "err");
      }
    } finally {
      busy = "";
      if (!disposed) { renderControls(); setImmediateRefresh(); }
    }
  }

  function destroy() {
    if (disposed) return;
    disposed = true;
    controller.abort();
    signal?.removeEventListener("abort", destroy);
    for (const entry of images.values()) if (entry.url) URL.revokeObjectURL(entry.url);
    images.clear();
    cards.clear();
    renderControls();
  }

  signal?.addEventListener("abort", destroy, { once: true });
  if (signal?.aborted) destroy();
  else refresh().catch(() => {});
  return { node, refresh, destroy };
}

export async function mount({ root, signal }) {
  const view = createManualSolve({ signal });
  root.append(view.node);
  return view;
}
