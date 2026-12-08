// Email setup: Cloudflare worker + KV + secret, Email Routing, inbox check.
//
// The routing step can come back needing confirmation when a domain already
// has a non-placeholder catch-all: replacing it silently would divert the
// user's real mail, so it is always an explicit choice.

import { el, fill } from "../../core/dom.js";
import { api } from "../../core/api.js";
import { toast } from "../../core/toast.js";
import { card, button, badge } from "../../core/ui.js";

// Hostname labels plus a letter TLD or an IDN (punycode) TLD such as xn--p1ai.
const DOMAIN_RE = /^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$/;

const IR_TLD_RE = /\.ir\.?$/i;
const IR_WARNING = "Z.ai doesn't allow registrations with .ir domains. You can still save yours, but use a different domain for Z.ai signups.";

function parseDomains(value) {
  return value.trim().split(/[,\s]+/).filter(Boolean).map(d => d.toLowerCase().replace(/^@/, ""));
}

const CF_PERMISSIONS = [
  ["Account", "Workers Scripts", "Edit"],
  ["Account", "Workers KV Storage", "Edit"],
  ["Account", "Account Settings", "Read"],
  ["Zone", "Zone", "Read"],
  ["Zone", "DNS", "Edit"],
  ["Zone", "Email Routing Rules", "Edit"],
  ["Zone", "Zone Settings", "Edit"],
];

export function createMailCard() {
  const state = {
    deploying: false,
    message: "",
    log: "",
    inboxMessage: "",
    review: new Map(),        // domain -> {existing_rule, expected_rule, worker}
    errors: new Map(),
    deferred: new Set(),
    advancedOpen: false,
    testing: false,
    ready: false,
    credentialsInitialized: false,
    savingRotation: false,
    auth: "token",            // "token" (scoped API token) | "global" (Global API key)
    authChosen: false,
  };

  // What the selected sign-in method sends. Empty fields keep the saved value.
  function credentialBody() {
    if (state.auth === "global") {
      return { cf_global_key: fields.globalKey.value.trim(), cf_email: fields.cfEmail.value.trim() };
    }
    return { cf_token: fields.token.value.trim() };
  }

  // Clear only what was actually sent: a value typed while the request was in
  // flight is a newer, unsaved entry and must survive.
  function clearCredentialFields(sent) {
    if (fields.token.value.trim() === (sent.cf_token || "")) fields.token.value = "";
    if (fields.globalKey.value.trim() === (sent.cf_global_key || "")) fields.globalKey.value = "";
  }

  const body = el("div", { class: "mail-setup stack" });
  const node = card({
    title: "Email setup",
    desc: "Connect a Cloudflare domain to the verification inbox.",
    body,
  });

  /* ------------------------------------------------------------ parts --- */

  function tokenHelp() {
    const table = el("table", { class: "table table--plain" }, [
      el("thead", {}, el("tr", {}, [
        el("th", { text: "Scope" }), el("th", { text: "Permission" }), el("th", { text: "Access" }),
      ])),
      el("tbody", {}, CF_PERMISSIONS.map(([scope, perm, access]) => el("tr", {}, [
        el("td", { text: scope }), el("td", { text: perm }), el("td", { text: access }),
      ]))),
    ]);

    return el("details", { class: "help-details" }, [
      el("summary", { text: "How to create a Cloudflare token" }),
      el("ol", { class: "help-list" }, [
        el("li", {}, [
          el("span", { text: "Open " }),
          el("a", { href: "https://dash.cloudflare.com/profile/api-tokens", target: "_blank", rel: "noopener",
                    text: "My Profile > API Tokens" }),
          el("span", { text: ", choose Create Token > Create Custom Token > Get started." }),
        ]),
        el("li", {}, [el("span", { text: "Name it anything, then add these permissions:" }),
                      el("div", { class: "table-wrap" }, table)]),
        el("li", { text: "Account Resources: include your account. Zone Resources: include the mail zones, or All zones." }),
        el("li", { text: "Leave IP filtering empty unless you need it. Renew the saved token before it expires." }),
        el("li", { text: "Choose Continue to summary > Create Token, then paste it above. It is shown only once." }),
      ]),
    ]);
  }

  function routingRow(domain, m) {
    const done = (m.routing_done || []).includes(domain);
    const review = state.review.get(domain);
    const error = state.errors.get(domain);
    const deferred = state.deferred.has(domain);

    const statusText = review ? "Confirmation needed" : done ? "Routing configured" : "Routing pending";
    const statusClass = review ? "text-warn" : done ? "text-ok" : "muted";
    const inUse = (m.domains_in_use || []).includes(domain);
    const isActive = m.active === domain;
    const multi = (m.domains || []).length > 1;

    const header = el("div", { class: "mail-domain-row" }, [
      el("div", { class: "mail-domain-name" }, [
        el("strong", { text: domain }),
        el("span", { class: "text-sm " + statusClass, text: statusText }),
        IR_TLD_RE.test(domain) ? el("span", { class: "text-sm text-warn", text: "Not accepted by Z.ai for signups" }) : null,
      ]),
      inUse ? badge(m.rotate ? "In rotation" : "Used for signups", "accent") : null,
      multi && !m.rotate && !isActive
        ? button({ label: "Use for signups", disabled: state.deploying,
                   onClick: () => setActive(domain) })
        : null,
      review && deferred
        ? button({ label: "Review change", disabled: state.deploying,
                   onClick: () => { state.deferred.delete(domain); paint(m); } })
        : null,
    ]);

    if (!review || deferred) {
      return el("div", { class: "stack--tight" }, [
        header,
        error ? el("p", { class: "field__error", role: "alert", text: error }) : null,
      ]);
    }

    const detail = el("div", { class: "routing-review", role: "group", "aria-label": "Routing change for " + domain }, [
      el("div", { class: "kv" }, [
        el("div", { class: "kv__key", text: "Now" }),
        el("div", { class: "kv__val", text: ruleDestination(review.existing_rule) }),
        el("div", { class: "kv__key", text: "After setup" }),
        el("div", { class: "kv__val", text: "Verification inbox (worker " + review.worker + ")" }),
      ]),
      el("p", { class: "text-warn text-sm", text:
        "Your current destination stops receiving unmatched mail on this domain. Named-address rules are unchanged." }),
      el("div", { class: "row" }, [
        button({ label: "Keep current routing", disabled: state.deploying,
                 onClick: () => keepRouting(domain) }),
        button({ label: "Replace routing", variant: "primary", disabled: state.deploying,
                 onClick: () => autoRoute(domain, true) }),
      ]),
      el("details", { class: "help-details" }, [
        el("summary", { text: "Technical details" }),
        el("div", { class: "field__help", text: "Current rule" }),
        el("pre", { class: "code", text: JSON.stringify(review.existing_rule, null, 2) }),
        el("div", { class: "field__help", text: "Proposed rule" }),
        el("pre", { class: "code", text: JSON.stringify(review.expected_rule, null, 2) }),
      ]),
    ]);

    return el("div", { class: "stack--tight" }, [
      header, detail,
      error ? el("p", { class: "field__error", role: "alert", text: error }) : null,
    ]);
  }

  function ruleDestination(rule) {
    const actions = rule?.actions || [];
    const values = actions.flatMap((a) => a.value || []);
    if (!values.length) return "Not forwarded";
    return values.join(", ");
  }

  /* ---------------------------------------------------------- actions --- */

  function rememberRouting(results) {
    for (const result of results || []) {
      const domain = result.domain;
      if (!domain) continue;
      if (result.needs_confirmation) {
        state.review.set(domain, result);
        state.deferred.delete(domain);
      } else if (result.error) {
        state.review.delete(domain);
        state.deferred.delete(domain);
        state.errors.set(domain, result.error);
      } else if (result.ok) {
        state.review.delete(domain);
        state.errors.delete(domain);
        state.deferred.delete(domain);
      }
    }
  }

  async function deploy() {
    if (state.deploying || state.testing) return;
    const added = parseDomains(fields.domains.value);
    const account = fields.account.value.trim();
    const creds = credentialBody();
    domainError.textContent = "";
    emailError.textContent = "";
    setupError.textContent = "";
    if (added.some(d => !DOMAIN_RE.test(d))) {
      domainError.textContent = "Enter domain names without URLs or email addresses.";
      fields.domains.focus();
      return;
    }
    if (state.auth === "global" && creds.cf_global_key && !creds.cf_email) {
      emailError.textContent = "Enter the Cloudflare account email that owns this Global API key.";
      fields.cfEmail.focus();
      return;
    }

    state.deploying = true;
    state.message = "Setting up email…";
    state.log = "";
    state.errors.clear();
    // Setup re-checks every unrouted domain and reports fresh results; an old
    // review would otherwise outlive the rule it described.
    state.review.clear();
    state.deferred.clear();
    await refresh();

    try {
      const current = await api.get("/admin/dash/generator/mail");
      if (!added.length && !current.domains?.length) {
        domainError.textContent = "Enter at least one Cloudflare domain.";
        fields.domains.focus();
        return;
      }
      if (added.length || !current.domains?.includes(current.active)) {
        await api.post("/admin/dash/generator/mail", {
          domains: [...new Set([...(current.domains || []), ...added])],
        });
        fields.domains.value = "";
        updateDomainWarning();
      }
      const r = await api.post("/admin/dash/generator/mail/deploy", {
        ...creds, cf_account_id: account,
      });
      state.log = (r.steps || []).join("\n");
      rememberRouting(r.routing);
      if (r.ok) {
        toast(r.ready ? "Email setup complete" : "Worker deployed; review routing and inbox readiness",
              r.ready ? "ok" : "warn");
        clearCredentialFields(creds);
        state.message = r.ready ? "" : "Worker deployed; email setup still needs attention.";
      } else {
        state.message = "";
        setupError.textContent = r.error || "Setup did not finish.";
      }
    } catch (e) {
      state.message = "";
      setupError.textContent = "Could not set up email. " + e.message;
    } finally {
      state.deploying = false;
      await refresh();
    }
  }

  async function autoRoute(domain, replaceExisting = false) {
    state.deploying = true;
    await refresh();
    try {
      const r = await api.post("/admin/dash/generator/mail/routing-auto", {
        domain, replace_existing: replaceExisting,
        ...(replaceExisting ? {
          confirmation_fingerprint: state.review.get(domain)?.confirmation_fingerprint,
        } : {}),
      });
      for (const res of r.results || []) {
        const d = res.domain || domain;
        if (res.needs_confirmation) {
          // The rule changed since it was reviewed: show the new one right away.
          state.review.set(d, res);
          state.deferred.delete(d);
        } else if (res.error) {
          state.review.delete(d);
          state.errors.set(d, res.error);
        } else {
          state.review.delete(d);
          state.errors.delete(d);
          state.deferred.delete(d);
        }
      }
      toast(r.ok ? "Routing configured" : "Routing needs attention", r.ok ? "ok" : "warn");
    } catch (e) {
      state.errors.set(domain, e.message);
    } finally {
      state.deploying = false;
      await refresh();
    }
  }

  function keepRouting(domain) {
    state.review.delete(domain);
    state.deferred.delete(domain);
    state.errors.set(domain, "Routing left unchanged. Verification mail will not arrive until a catch-all points at the worker.");
    refresh();
  }

  async function saveToken() {
    const creds = credentialBody();
    const account = fields.account.value.trim();
    if (!creds.cf_token && !creds.cf_global_key && !account) { toast("Enter a token or key first", "warn"); return; }
    try {
      const r = await api.post("/admin/dash/generator/mail/cf-credentials", { ...creds, cf_account_id: account });
      if (!r || r.saved === false || (!r.ok && r.saved !== true)) {
        throw new Error(r?.error || "Token was not saved.");
      }
      clearCredentialFields(creds);
      const unverified = !r.ok || r.verified === false;
      state.message = unverified
        ? (r.error || "Token saved, but Cloudflare verification is pending. Retry verification before setup.")
        : "Token saved";
      toast(state.message, unverified ? "warn" : "ok");
      await refresh();
    } catch (e) {
      state.message = "Token was not saved: " + e.message;
      messageLine.textContent = state.message;
      messageLine.hidden = false;
      toast(state.message, "err");
    }
  }

  async function clearToken() {
    try {
      const r = await api.post("/admin/dash/generator/mail/cf-credentials", { cf_token: "", clear: true });
      if (!r?.ok) throw new Error(r?.error || "Saved token was not removed.");
      state.message = "Saved token removed";
      toast(state.message, "ok");
      await refresh();
    } catch (e) {
      state.message = "Token was not removed: " + e.message;
      messageLine.textContent = state.message;
      messageLine.hidden = false;
      toast(state.message, "err");
    }
  }

  async function testInbox() {
    if (state.testing || state.deploying) return;
    state.testing = true;
    state.inboxMessage = "Testing…";
    inboxLine.textContent = state.inboxMessage;
    testBtn.disabled = deployBtn.disabled = true;
    try {
      const r = await api.get("/admin/dash/generator/mail/test");
      state.inboxMessage = r.ok ? "Worker inbox answered." : (r.error || "Inbox did not answer.");
      toast(state.inboxMessage, r.ok ? "ok" : "err");
    } catch (e) {
      state.inboxMessage = e.message;
    } finally {
      state.testing = false;
      await refresh();
    }
  }

  async function saveManual() {
    try {
      await api.post("/admin/dash/generator/mail", {
        inbox_url: fields.inboxUrl.value.trim(),
        inbox_secret: fields.inboxSecret.value.trim(),
      });
      fields.inboxSecret.value = "";
      toast("Inbox settings saved", "ok");
      await refresh();
    } catch (e) { toast("save: " + e.message, "err"); }
  }

  async function setActive(domain) {
    try {
      await api.post("/admin/dash/generator/mail", { active: domain });
      toast("Signups now use " + domain, "ok");
      await refresh();
    } catch (e) { toast(e.message, "err"); }
  }

  async function setRotate(on) {
    state.savingRotation = rotateInput.disabled = true;
    try {
      await api.post("/admin/dash/generator/mail", { rotate: on });
      toast(on ? "Signups rotate across routed domains" : "Signups use one domain", "ok");
      await refresh();
    } catch (e) {
      rotateInput.checked = !on;
      toast(e.message, "err");
    } finally {
      state.savingRotation = false;
      rotateInput.disabled = state.deploying;
    }
  }

  async function removeDomain(domain) {
    try {
      const current = await api.get("/admin/dash/generator/mail");
      await api.post("/admin/dash/generator/mail", {
        domains: (current.domains || []).filter(d => d !== domain),
      });
      toast("Domain removed", "ok");
      await refresh();
    } catch (e) { toast("remove: " + e.message, "err"); }
  }

  async function markRoutingDone(domain) {
    try {
      await api.post("/admin/dash/generator/mail/routing", { domain, done: true });
      toast("Marked as routed", "ok");
      await refresh();
    } catch (e) { toast(e.message, "err"); }
  }

  /* ------------------------------------------------------------ paint --- */

  // Inputs are created once and never replaced, so a repaint cannot wipe a
  // half-typed domain, token or secret.
  const fields = {
    domains: el("textarea", {
      class: "textarea", id: "mail-new-domain", rows: 2, spellcheck: false,
      autocapitalize: "none", placeholder: "example.com, another-domain.com",
      "aria-describedby": "mail-domain-help mail-domain-warning",
    }),
    token: el("input", { class: "input", id: "mail-cf-token", type: "password", autocomplete: "off" }),
    globalKey: el("input", { class: "input", id: "mail-cf-global-key", type: "password", autocomplete: "off" }),
    cfEmail: el("input", { class: "input", id: "mail-cf-email", type: "email", autocomplete: "off",
                           placeholder: "you@example.com" }),
    account: el("input", { class: "input", id: "mail-cf-account", type: "text", autocomplete: "off" }),
    inboxUrl: el("input", { class: "input input--mono", id: "mail-inbox-url", type: "text" }),
    inboxSecret: el("input", { class: "input", id: "mail-inbox-secret", type: "password", autocomplete: "off" }),
  };
  const domainWarning = el("p", { class: "mail-domain-warning text-sm text-warn", id: "mail-domain-warning", role: "status" });
  const domainError = el("p", { class: "field__error", id: "mail-domain-error", role: "alert" });
  const emailError = el("p", { class: "field__error", id: "mail-cf-email-error", role: "alert" });
  const setupError = el("p", { class: "field__error", role: "alert" });
  fields.domains.setAttribute("aria-describedby", "mail-domain-help mail-domain-warning mail-domain-error");
  fields.cfEmail.setAttribute("aria-describedby", "mail-cf-email-error");
  fields.domains.addEventListener("input", () => { domainError.textContent = ""; });
  fields.cfEmail.addEventListener("input", () => { emailError.textContent = ""; });
  function updateDomainWarning() {
    const next = parseDomains(fields.domains.value).some(d => IR_TLD_RE.test(d)) ? IR_WARNING : "";
    if (domainWarning.textContent !== next) domainWarning.textContent = next;
  }
  fields.domains.addEventListener("input", () => {
    updateDomainWarning();
    updateDeployLabel();
  });

  const authInputs = {};
  const authChoice = el("div", { class: "row", role: "radiogroup", "aria-label": "Cloudflare sign-in method" },
    [["token", "API token (recommended)"], ["global", "Global API key"]].map(([value, label]) => {
      const input = el("input", { type: "radio", name: "mail-cf-auth", value, checked: value === state.auth });
      input.addEventListener("change", () => { if (input.checked) { state.authChosen = true; setAuth(value); } });
      authInputs[value] = input;
      return el("label", { class: "chip" }, [input, el("span", { text: label })]);
    }));
  const tokenPanel = el("div", { class: "stack--tight" });
  const globalPanel = el("div", { class: "stack--tight", hidden: true }, [
    el("div", { class: "field" }, [
      el("label", { class: "field__label", for: "mail-cf-email", text: "Cloudflare account email" }),
      fields.cfEmail,
      emailError,
      el("p", { class: "field__help", text: "Only used to sign in to Cloudflare, not for Z.ai signups." }),
    ]),
    el("div", { class: "field" }, [
      el("label", { class: "field__label", for: "mail-cf-global-key", text: "Global API key" }),
      fields.globalKey,
      el("div", { class: "field__help", text:
        "Cloudflare > My Profile > API keys > Global API key > View. It has full access to your whole Cloudflare account, so only use it on a server you trust. An API token with just the permissions it needs is safer." }),
    ]),
  ]);

  function setAuth(value) {
    state.auth = value;
    authInputs[value].checked = true;
    tokenPanel.hidden = value !== "token";
    globalPanel.hidden = value !== "global";
  }

  const statusLine = el("div", { class: "text-sm", role: "status" });
  const statusError = el("p", { class: "field__error", role: "alert", hidden: true });
  const messageLine = el("p", { class: "text-sm" });
  const routingBox = el("div", { class: "mail-domain-list" });
  const logBox = el("pre", { class: "code", hidden: true });
  const inboxLine = el("span", { class: "muted text-xs", role: "status" });
  const domainList = el("div", { class: "stack--tight" });
  const tokenNote = el("div", { class: "field__help" });
  const clearBtnSlot = el("span");
  const credentialsSummary = el("span", { class: "muted text-sm" });
  const credentials = el("details", { class: "help-details mail-credentials", open: true }, [
    el("summary", {}, ["Cloudflare credentials", credentialsSummary]),
    el("div", { class: "stack mail-credentials-body" }, [
      authChoice, tokenPanel, globalPanel, tokenNote,
    ]),
  ]);
  const savedDomains = el("section", { class: "mail-section stack--tight", "aria-label": "Saved signup domains", hidden: true }, [
    el("h3", { text: "Saved signup domains" }),
  ]);

  const rotateInput = el("input", { class: "switch__input", type: "checkbox", id: "mail-rotate",
                                    "aria-describedby": "mail-rotate-help" });
  rotateInput.addEventListener("change", () => setRotate(rotateInput.checked));
  const rotateHelp = el("p", { class: "field__help", id: "mail-rotate-help", role: "status" });
  const rotateField = el("div", { class: "mail-rotation field", hidden: true }, [
    el("label", { class: "switch" }, [
      rotateInput, el("span", { class: "switch__track" }),
      el("span", { class: "text-sm", text: "Rotate signup domains" }),
    ]),
    rotateHelp,
  ]);
  savedDomains.append(rotateField, routingBox);

  const deployBtn = button({ label: "Set up email", variant: "primary", onClick: deploy });
  const testBtn = button({ label: "Test worker inbox", onClick: testInbox });

  function updateDeployLabel() {
    const label = state.deploying ? "Setting up email…"
      : !state.ready ? "Set up email"
      : fields.domains.value.trim() ? "Add and configure domains" : "Run setup again";
    deployBtn.querySelector("span").textContent = label;
    deployBtn.setAttribute("aria-label", label);
    deployBtn.title = label;
  }

  function paint(m) {
    const doms = m.domains || [];
    const credentialsSaved = !!m.inbox_url && m.inbox_secret_set === true;
    const inboxVerified = credentialsSaved && m.inbox_ok === true;
    const inUse = m.domains_in_use || [];
    const routingDone = m.routing_in_use_done === true;
    const needsConfirmation = inUse.some((d) => state.review.has(d));
    const ready = inboxVerified && routingDone && !needsConfirmation && m.ready !== false;
    state.ready = ready;

    const status = state.deploying ? "Setting up email…"
      : needsConfirmation ? "Routing change needs approval"
      : ready ? "Email ready"
      : !doms.length ? "Email not set up yet"
      : !credentialsSaved ? "Verification inbox not set up yet"
      : !inboxVerified && !routingDone ? "Inbox and domain routing need setup"
      : !inboxVerified ? "Inbox test needed"
      : !inUse.length ? (m.rotate ? "No routed domain yet; finish routing for at least one"
                                  : "Choose a domain for signups")
      : "Inbox verified; domain routing pending";

    fill(statusLine, el("b", { text: status }));
    statusLine.className = "text-sm " + (ready ? "text-ok" : needsConfirmation ? "text-warn" : "muted");

    messageLine.textContent = state.message;
    messageLine.hidden = !state.message;

    if (!state.authChosen && m.cf_auth) { state.authChosen = true; setAuth(m.cf_auth); }
    fields.globalKey.placeholder = m.cf_global_key_set
      ? "Key saved; leave empty to keep it" : "37-character Global API key";
    if (m.cf_email && document.activeElement !== fields.cfEmail && !fields.cfEmail.value) {
      fields.cfEmail.value = m.cf_email;
    }
    fields.token.placeholder = m.cf_token_set
      ? "Token saved; leave empty to keep it" : "Paste your Cloudflare API token";
    const savedCredential = m.cf_token_set ? "API token saved" : m.cf_global_key_set ? "Global API key saved" : "";
    credentialsSummary.textContent = savedCredential || "Not saved";
    tokenNote.textContent = savedCredential ? "Leave the saved token or key blank to keep it." : "";
    tokenNote.hidden = !savedCredential;
    if (!state.credentialsInitialized) {
      if (!credentials.contains(document.activeElement)) credentials.open = !savedCredential;
      state.credentialsInitialized = true;
    }

    fields.account.placeholder = m.cf_account_id
      ? "Account saved; leave empty to keep it" : "Only needed if your token sees several accounts";
    fields.inboxSecret.placeholder = m.inbox_secret_set
      ? "Secret saved; leave empty to keep it" : "Filled automatically after setup";
    // Do not fight the user's cursor; only adopt the server value when idle.
    if (document.activeElement !== fields.inboxUrl && fields.inboxUrl.value === fields.inboxUrl.defaultValue) {
      fields.inboxUrl.value = m.inbox_url || "";
      fields.inboxUrl.defaultValue = fields.inboxUrl.value;
    }

    fill(clearBtnSlot, (m.cf_token_set || m.cf_global_key_set)
      ? button({ label: "Remove saved token", variant: "quiet", onClick: clearToken })
      : null);

    fill(routingBox, doms.map((d) => routingRow(d, m)));
    savedDomains.hidden = !doms.length;
    rotateField.hidden = doms.length < 2 && !m.rotate;
    rotateInput.checked = m.rotate === true;
    const mode = !m.rotate ? "Use one domain. Select it below."
      : inUse.length > 1 ? `Each signup picks randomly from ${inUse.length} routed domains.`
      : inUse.length === 1 ? "Only one domain is routed, so all signups use it."
      : "No routed domains yet. Finish routing before starting signups.";
    if (rotateHelp.textContent !== mode) rotateHelp.textContent = mode;
    rotateInput.disabled = state.deploying || state.savingRotation;
    fill(domainList, doms.map((d) => el("div", { class: "row row--tight" }, [
      el("span", { class: "mono text-sm", text: d }),
      button({ label: "Mark routing done", onClick: () => markRoutingDone(d) }),
      button({ label: "Remove", variant: "quiet", onClick: () => removeDomain(d) }),
    ])));

    logBox.textContent = state.log;
    logBox.hidden = !state.log;
    inboxLine.textContent = state.inboxMessage;

    testBtn.hidden = !credentialsSaved;
    testBtn.disabled = deployBtn.disabled = state.deploying || state.testing;
    updateDeployLabel();
    for (const f of Object.values(fields)) f.disabled = state.deploying;
  }

  function build() {
    fill(tokenPanel, [
      el("div", { class: "field" }, [
        el("label", { class: "field__label", for: "mail-cf-token", text: "Cloudflare API token" }),
        fields.token,
      ]),
      tokenHelp(),
    ]);
    fill(body, [
      el("section", { class: "mail-overview", "aria-label": "Verification inbox" }, [
        el("div", { class: "stack--tight" }, [
          statusLine,
          el("p", { class: "field__help", text: "The inbox test checks that the worker responds. Send a real email to confirm delivery." }),
          inboxLine,
        ]),
        testBtn,
      ]),
      statusError,
      savedDomains,
      el("section", { class: "mail-section stack", "aria-label": "Add signup domains" }, [
        el("div", { class: "field" }, [
          el("label", { class: "mail-section-title", for: "mail-new-domain", text: "Add signup domains" }),
          el("p", { class: "field__help", id: "mail-domain-help", text:
            "Enter domains managed in Cloudflare, not full email addresses. Separate them with commas or new lines. Z.ai does not accept .ir domains for signups." }),
          fields.domains, domainWarning, domainError,
        ]),
        credentials,
        el("div", { class: "row mail-actions" }, [
          deployBtn,
          el("span", { class: "field__help", text: "First setup takes 1–2 minutes. Retries reuse the saved worker." }),
        ]),
        setupError, messageLine,
        logBox,
      ]),
      el("details", { class: "help-details", open: state.advancedOpen,
        on: { toggle: (e) => { state.advancedOpen = e.target.open; } } }, [
        el("summary", { text: "Advanced / manual recovery" }),
        el("div", { class: "stack" }, [
          el("div", { class: "field" }, [
            el("label", { class: "field__label", for: "mail-cf-account", text: "Cloudflare account ID (optional)" }),
            fields.account,
            el("p", { class: "field__help", text: "Cloudflare home > your account > Copy account ID. Leave empty unless setup asks." }),
          ]),
          el("div", { class: "row" }, [
            button({ label: "Save token only", onClick: saveToken }),
            clearBtnSlot,
          ]),
          el("div", { class: "field" }, [
            el("label", { class: "field__label", for: "mail-inbox-url", text: "Worker inbox URL" }),
            fields.inboxUrl,
          ]),
          el("div", { class: "field" }, [
            el("label", { class: "field__label", for: "mail-inbox-secret", text: "Inbox secret" }),
            fields.inboxSecret,
          ]),
          el("div", { class: "row" }, [
            button({ label: "Save inbox settings", onClick: saveManual }),
          ]),
          el("p", { class: "field__help", text:
            "Manual fallback: in Cloudflare > your domain > Email > Email Routing, enable routing and point the catch-all at the deployed worker." }),
          domainList,
        ]),
      ]),
    ]);
  }

  async function refresh() {
    try {
      const m = await api.get("/admin/dash/generator/mail");
      statusError.hidden = true;
      paint(m);
      return state.deploying || state.testing ? { ...m, ready: false } : m;
    } catch (e) {
      statusError.textContent = "Email status unavailable: " + e.message + ". Use Refresh to retry; your entries are kept.";
      statusError.hidden = false;
      testBtn.disabled = deployBtn.disabled = state.deploying || state.testing;
      inboxLine.textContent = state.inboxMessage;
      for (const f of Object.values(fields)) f.disabled = state.deploying;
    }
  }

  build();
  return { node, refresh };
}

export async function mount({ root }) {
  const view = createMailCard();
  root.append(view.node);
  await view.refresh();
  return view;
}
