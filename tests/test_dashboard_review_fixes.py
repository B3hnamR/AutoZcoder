"""Dashboard lifecycle regressions, with all browser traffic intercepted locally."""
from pathlib import Path
from urllib.parse import urlsplit

import pytest


ASSETS = Path(__file__).resolve().parents[1] / "zcode_gateway/dashboard/assets"


@pytest.fixture
def dashboard():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        try:
            browser = runtime.chromium.launch()
        except playwright.Error as exc:
            pytest.skip("Installed Chromium unavailable: " + str(exc))
        page = browser.new_page(viewport={"width": 1280, "height": 1000})
        errors, unexpected, calls = [], [], []
        overrides = {}
        defaults = {
            "/admin/dash/activity": {"activity": {}, "attention": []},
            "/admin/accounts": {"accounts": []},
            "/admin/accounts/campaign_window": {"active": False, "gate": False},
            "/admin/pool/state": {},
            "/admin/claims/claim_all_status": {},
            "/admin/dash/proxy/socks_ready": {},
            "/admin/dash/relays": {"relays": [], "settings": {}},
            "/admin/dash/generator/proxies": {"stats": {}, "lines": []},
            "/admin/dash/generator/mail": {},
            "/admin/dash/generator/mail/deploy-progress": {"running": False, "seq": 0, "lines": [], "steps": {}},
            "/admin/dash/generator/mail/preflight": {"ok": True, "checks": [], "accounts": []},
            "/admin/dash/generator/mail/delivery": {"ok": True},
            "/admin/dash/generator/mail/deploy-cancel": {"ok": True},
            "/admin/dash/generator/status": {"options": {}, "workers": [], "claims": []},
            "/admin/dash/generator/auto": {"config": {}, "status": {"state": "idle"}},
            "/admin/dash/generator/options": {"ok": True},
            "/admin/dash/auth/login/start": {"verification_url": "https://approval.invalid/login"},
            "/admin/dash/auth/login/status": {"state": "waiting"},
            "/admin/dash/auth/login/cancel": {"ok": True},
            "/admin/dash/logs": {"records": []},
            "/admin/dash/server": {"host": "127.0.0.1", "port": 8788,
                                   "endpoints": {"openai": "/v1/chat/completions",
                                                 "anthropic": "/v1/messages",
                                                 "models": "/v1/models"}},
            "/admin/dash/generator/rate-limit": {},
            "/admin/dash/zcode-status": {},
            "/admin/dash/analytics/overview": {"summary": {}},
            "/admin/dash/doctor": {"overall": "ok", "failed": [],
                                   "checks": {"python": {"status": "ok", "detail": "fixture"}}},
            "/admin/dash/reports": {"reports": []},
        }

        def handle(route):
            request = route.request
            path = urlsplit(request.url).path
            if path.startswith("/assets/"):
                target = ASSETS / path.removeprefix("/assets/")
                route.fulfill(body=target.read_text(encoding="utf-8"), content_type=(
                    "text/css" if path.endswith(".css") else "text/javascript"))
            elif path == "/":
                route.fulfill(content_type="text/html", body="""<!doctype html>
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/assets/css/tokens.css">
<link rel="stylesheet" href="/assets/css/base.css">
<link rel="stylesheet" href="/assets/css/layout.css">
<link rel="stylesheet" href="/assets/css/components.css">
<main id="root" style="padding:16px"></main>""")
            else:
                calls.append((request.method, path, request.post_data_json
                              if request.method != "GET" else None))
                if path in overrides:
                    overrides[path](route)
                elif path in defaults:
                    route.fulfill(json=defaults[path])
                else:
                    unexpected.append(request.url)
                    route.abort()

        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", handle)
        page.goto("http://dashboard.test/")
        page.evaluate("""() => {
          window.popups = [];
          window.open = (...args) => { popups.push(args); return null; };
          window.controller = new AbortController();
          window.mountView = async name => {
            const module = await import('/assets/js/views/' + name + '.js');
            const root = document.querySelector('#root');
             const ctx = {root, signal:controller.signal};
             window.view = await module.mount(ctx);
           };
           window.mountProvider = async provider => {
             const module = await import('/assets/js/views/generator/vpn.js');
             const root = document.querySelector('#root');
             root.replaceChildren();
             window.view = await module.mountProvider({root, signal:controller.signal}, provider);
           };
        }""")
        yield page, overrides, defaults, calls
        page.evaluate("window.controller?.abort(); window.view?.destroy?.()")
        assert not errors
        assert not unexpected
        browser.close()


def mount(page, name):
    page.evaluate("name => mountView(name)", name)


def test_every_dashboard_view_module_parses(dashboard):
    """A syntax error in any view module blanks that page, so import them all."""
    page, *_ = dashboard
    names = sorted(path.stem for path in (ASSETS / "js/views").glob("*.js"))
    assert names
    assert page.evaluate(
        "names => Promise.all(names.map((name) => import('/assets/js/views/' + name + '.js')"
        ".then(() => name)))", names) == names



@pytest.fixture
def glm54_settings(dashboard):
    _, _, defaults, _ = dashboard
    settings = {
        "values": {},
        "effective": {"models": {"default_effort": "high", "glm54_reasoning": {
            "enabled": False, "max_effort": "high", "thinking_history": "follow_client",
            "discuss_before_diverging": False,
            "execution_pacing": False,
        }}},
        "choices": {
            "models.default_effort": [{"value": "high", "label": "High"}],
            "models.glm54_reasoning.max_effort": [
                {"value": value, "label": value.title()} for value in ("low", "high", "max")
            ],
            "models.glm54_reasoning.thinking_history": [
                {"value": "follow_client", "label": "Follow client"},
                {"value": "clear", "label": "Clear"},
                {"value": "preserve", "label": "Preserve"},
            ],
        },
        "reasoning_guidance": "Discuss the proposed change first.\n"
                              "<script>window.guidanceInjected = true</script>\n"
                              + "Exact complete provider guidance & client context. " * 80
                              + "\nEnd of guidance.\n",
        "execution_pacing_guidance": "# Execution Pace\n<script>window.pacingInjected = true</script>\n"
                                     + "Act on sufficient evidence & preserve correctness. " * 80,
    }
    defaults["/admin/dash/settings"] = settings
    return settings


@pytest.mark.parametrize('width', [375, 1280])
@pytest.mark.parametrize('clipboard', ['secure', 'fallback', 'failed', 'api_error'])
def test_accounts_copy_saved_password_only_on_click(dashboard, width, clipboard):
    page, overrides, defaults, calls = dashboard
    page.set_viewport_size({'width': width, 'height': 844})
    defaults['/admin/accounts'] = {'accounts': [
        {'id': 'saved account', 'email': 'saved@example.test', 'state': 'ready', 'has_password': True},
        {'id': 'missing', 'email': 'missing@example.test', 'state': 'ready', 'has_password': False},
    ]}
    path = '/admin/accounts/saved%20account/password'
    secret = 'dummy-copy-password-42'
    defaults[path] = {'password': secret}
    if clipboard == 'api_error':
        overrides[path] = lambda route: route.fulfill(status=404, json={'detail': secret})
    if clipboard == 'secure':
        page.evaluate("""() => {
            Object.defineProperty(window, 'isSecureContext', {value: true});
            Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => { window.copiedPassword = text; }}});
        }""")
    else:
        page.evaluate("""failed => {
            document.execCommand = command => {
                if (failed) return false;
                window.copiedPassword = document.activeElement.value;
                return command === 'copy';
            };
        }""", clipboard == 'failed')
    mount(page, 'accounts')
    assert page.get_by_role('button', name='No saved password for this account', exact=True).is_disabled()
    assert not any(c[1].endswith('/password') for c in calls)
    page.get_by_role('button', name='Copy account password', exact=True).click()
    if clipboard == 'api_error':
        page.get_by_text('Could not copy password. A saved password and access from the gateway computer are required.', exact=True).wait_for()
    elif clipboard == 'failed':
        page.get_by_text('Clipboard unavailable; password was not copied.', exact=True).wait_for()
    else:
        page.get_by_text('Password copied.', exact=True).wait_for()
        assert page.evaluate('window.copiedPassword') == secret
    assert [c[:2] for c in calls if c[1].endswith('/password')] == [('GET', path)]
    assert secret not in page.locator('body').inner_text()
    assert page.locator('textarea').count() == 0
    assert page.evaluate("Object.values(localStorage).every(value => !value.includes('dummy-copy-password-42'))")
    assert page.evaluate("Object.values(sessionStorage).every(value => !value.includes('dummy-copy-password-42'))")


@pytest.mark.parametrize("width", [375, 1280])
def test_settings_glm54_controls_save_and_keep_discussion_independent(dashboard, glm54_settings, width):
    page, overrides, _, calls = dashboard
    page.set_viewport_size({"width": width, "height": 844})
    path = "/admin/dash/settings"

    def settings_response(route):
        if route.request.method == "PUT":
            values = route.request.post_data_json["values"]
            glm54_settings["values"].update({
                key: value == "true" if value in ("true", "false") else value
                for key, value in values.items()
            })
            route.fulfill(json={"changed": list(values), "restart_required": False})
        else:
            route.fulfill(json=glm54_settings)

    overrides[path] = settings_response
    mount(page, "settings")
    section = page.locator("#set-glm54-reasoning")
    enabled = section.get_by_role("checkbox", name="Enable reasoning controls", exact=True)
    effort = section.get_by_role("combobox", name="Maximum reasoning effort", exact=True)
    history = section.get_by_role("combobox", name="Thinking history", exact=True)
    discuss = section.get_by_role("checkbox", name="Discuss before diverging", exact=True)
    save = page.get_by_role("button", name="Save changes", exact=True)
    assert not enabled.is_checked()
    assert effort.input_value() == "high" and effort.is_disabled()
    assert history.input_value() == "follow_client" and history.is_disabled()
    assert not discuss.is_checked() and discuss.is_enabled()
    assert effort.locator("option").all_text_contents() == ["Low", "High", "Max"]
    assert history.locator("option").all_text_contents() == ["Follow client", "Clear", "Preserve"]
    assert save.is_disabled()
    assert "without a restart" in section.inner_text()
    assert "without raising lower effort" in section.inner_text()
    assert "Client Disabled maps to Low" in section.inner_text()

    # Guidance can be enabled and saved while the effort/history policy stays off.
    discuss.locator("..").click()
    save.click()
    page.get_by_text("Saved 1 setting(s). Applied immediately.", exact=True).wait_for()
    page.get_by_text("No changes", exact=True).wait_for()
    assert [c[2] for c in calls if c[:2] == ("PUT", path)] == [
        {"values": {"models.glm54_reasoning.discuss_before_diverging": "true"}}
    ]
    assert discuss.is_checked() and discuss.is_enabled()
    assert effort.is_disabled() and history.is_disabled()

    enabled.locator("..").click()
    assert effort.is_enabled() and history.is_enabled()
    effort.select_option("low")
    history.select_option("clear")
    save.click()
    page.get_by_text("Saved 3 setting(s). Applied immediately.", exact=True).wait_for()
    page.get_by_text("No changes", exact=True).wait_for()
    assert [c[2] for c in calls if c[:2] == ("PUT", path)][-1] == {"values": {
        "models.glm54_reasoning.enabled": "true",
        "models.glm54_reasoning.max_effort": "low",
        "models.glm54_reasoning.thinking_history": "clear",
    }}
    assert enabled.is_checked() and discuss.is_checked()
    assert effort.input_value() == "low" and effort.is_enabled()
    assert history.input_value() == "clear" and history.is_enabled()

    effort.select_option("max")
    history.select_option("preserve")
    enabled.locator("..").click()
    assert effort.is_disabled() and history.is_disabled() and discuss.is_enabled()
    save.click()
    page.get_by_text("No changes", exact=True).wait_for()
    assert [c[2] for c in calls if c[:2] == ("PUT", path)][-1] == {"values": {
        "models.glm54_reasoning.enabled": "false",
        "models.glm54_reasoning.max_effort": "max",
        "models.glm54_reasoning.thinking_history": "preserve",
    }}
    assert not enabled.is_checked() and discuss.is_checked()
    assert effort.input_value() == "max" and effort.is_disabled()
    assert history.input_value() == "preserve" and history.is_disabled()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", [375, 1280])
@pytest.mark.parametrize('key,selector,label', [
    ('reasoning_guidance', '[data-reasoning-guidance]', 'Preview discussion guidance prompt'),
    ('execution_pacing_guidance', '[data-execution-pacing-guidance]', 'Preview execution pacing prompt'),
])
def test_settings_glm54_preview_is_complete_safe_and_available_with_controls_off(dashboard, glm54_settings, width, key, selector, label):
    page, _, _, calls = dashboard
    page.set_viewport_size({"width": width, "height": 844})
    mount(page, "settings")
    section = page.locator("#set-glm54-reasoning")
    preview = section.locator(selector)
    assert not preview.is_visible()
    section.get_by_text(label, exact=True).click()
    assert preview.is_visible()
    assert preview.text_content() == glm54_settings[key]
    assert preview.locator("*").count() == 0
    assert page.evaluate("window.guidanceInjected === undefined")
    assert page.evaluate("window.pacingInjected === undefined")
    assert preview.evaluate("node => node.scrollWidth <= node.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.get_by_role("button", name="Save changes", exact=True).is_disabled()
    assert all(method == "GET" for method, *_ in calls)


@pytest.mark.parametrize('width', [375, 1280])
def test_execution_pacing_saves_without_other_switches(dashboard, glm54_settings, width):
    page, overrides, _, calls = dashboard
    page.set_viewport_size({'width': width, 'height': 844})
    path = '/admin/dash/settings'

    def respond(route):
        if route.request.method == 'PUT':
            values = route.request.post_data_json['values']
            glm54_settings['values'].update({key: value == 'true' for key, value in values.items()})
            route.fulfill(json={'changed': list(values), 'restart_required': False})
        else:
            route.fulfill(json=glm54_settings)

    overrides[path] = respond
    mount(page, 'settings')
    section = page.locator('#set-glm54-reasoning')
    pacing = section.get_by_role('checkbox', name='Execution pacing', exact=True)
    assert not pacing.is_checked() and pacing.is_enabled()
    assert 'no hard timer' in section.inner_text()
    for enabled in (True, False):
        pacing.locator('..').click()
        page.get_by_role('button', name='Save changes', exact=True).click()
        page.get_by_text('No changes', exact=True).wait_for()
        assert pacing.is_checked() is enabled
        assert [c[2] for c in calls if c[:2] == ('PUT', path)][-1] == {'values': {
            'models.glm54_reasoning.execution_pacing': str(enabled).lower()}}
        assert not section.get_by_role('checkbox', name='Enable reasoning controls', exact=True).is_checked()
        assert not section.get_by_role('checkbox', name='Discuss before diverging', exact=True).is_checked()
        assert section.get_by_role('combobox', name='Maximum reasoning effort', exact=True).is_disabled()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


@pytest.mark.parametrize('width', [375, 1280])
def test_guide_bounded_review_prompt_is_searchable(dashboard, width):
    page, _, _, _ = dashboard
    page.set_viewport_size({'width': width, 'height': 844})
    mount(page, 'guide')
    page.get_by_role('searchbox', name='Search the Guide').fill('bounded')
    entry = page.locator('.guide-entry').filter(has=page.get_by_text('Bound a large project review', exact=True))
    assert entry.is_visible()
    assert 'do not invent findings to reach five' in entry.inner_text()
    assert entry.locator('button.copyable').is_visible()
    assert 'gateway does not enforce' in entry.inner_text()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_settings_glm54_failed_save_retains_edits_and_dependency_gates(dashboard, glm54_settings):
    page, overrides, _, calls = dashboard
    glm54_settings.pop("reasoning_guidance")
    glm54_settings.pop("execution_pacing_guidance")
    mount(page, "settings")
    section = page.locator("#set-glm54-reasoning")
    assert section.locator("details").count() == 0
    enabled = section.get_by_role("checkbox", name="Enable reasoning controls", exact=True)
    effort = section.get_by_role("combobox", name="Maximum reasoning effort", exact=True)
    history = section.get_by_role("combobox", name="Thinking history", exact=True)
    discuss = section.get_by_role("checkbox", name="Discuss before diverging", exact=True)
    enabled.locator("..").click()
    effort.select_option("low")
    enabled.locator("..").click()
    discuss.locator("..").click()
    overrides["/admin/dash/settings"] = lambda route: route.fulfill(status=503, json={"detail": "offline"})
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.get_by_role("alert").get_by_text("Could not save your changes. offline", exact=True).wait_for()
    assert effort.input_value() == "low" and effort.is_disabled()
    assert history.is_disabled()
    assert discuss.is_checked() and discuss.is_enabled()
    assert enabled.is_enabled()
    assert page.get_by_role("button", name="Save changes", exact=True).is_enabled()
    enabled.locator("..").click()
    assert effort.is_enabled() and history.is_enabled()
    assert len([c for c in calls if c[:2] == ("PUT", "/admin/dash/settings")]) == 1


def test_shell_activity_survives_navigation_and_clears_after_completion(dashboard):
    page, _, defaults, _ = dashboard
    path = "/admin/dash/activity"
    defaults[path] = {"activity": {"inbox": "running"}, "attention": ["routing"]}
    page.set_viewport_size({"width": 375, "height": 844})
    page.evaluate("""async () => {
      document.querySelector('#root').insertAdjacentHTML('beforebegin',
        '<section id="dashboard-activity" class="dashboard-activity" hidden></section>' +
        '<details id="dashboard-attention" class="dashboard-attention" hidden><summary></summary><ul></ul></details>');
      window.activity = await import('/assets/js/core/activity.js');
      activity.start();
    }""")
    bar = page.locator("#dashboard-activity")
    bar.get_by_text("In progress").wait_for()
    assert page.get_by_role("link", name="Review routing").get_attribute("href") == "#/generator/mail"
    page.evaluate("location.hash = '#/doctor'; document.querySelector('#root').textContent = 'Doctor'")
    assert bar.get_by_text("Inbox test").is_visible()
    defaults[path] = {"activity": {"inbox": "done"}, "attention": []}
    bar.get_by_text("Completed").wait_for(timeout=7000)
    assert not page.locator("#dashboard-attention").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate("activity.stop()")
    assert not bar.is_visible()


@pytest.mark.parametrize("width", [375, 1280])
def test_doctor_copies_only_previewed_diagnostics(dashboard, width):
    page, _, defaults, _ = dashboard
    page.set_viewport_size({"width": width, "height": 844})
    defaults["/admin/dash/setup/status"] = {"state": "done", "lines": ["private-installer-output"]}
    defaults["/admin/dash/doctor"] = {
        "version": "3.0.1", "startup": "error", "recent_errors": ["inbox", "private-error"],
        "repairable": False, "sections": [{"title": "App runtime", "items": [
            {"label": "Gateway", "status": "ready", "detail": "private-account-data"},
            {"label": "Microsoft Edge WebView2 Runtime", "status": "error", "detail": "private-token"},
            {"label": "private-label", "status": "ready"},
        ]}],
    }
    page.evaluate("""() => {
      Object.defineProperty(window, 'isSecureContext', {value: true});
      Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => { window.copiedReport = text; }}});
    }""")
    mount(page, "doctor")
    assert not page.get_by_text("Gateway", exact=True).is_visible()
    page.get_by_text("Preview diagnostics", exact=True).click()
    report = page.locator(".doctor-diagnostics-preview")
    preview = report.inner_text()
    assert "App version: 3.0.1" in preview
    assert "Desktop startup: Needs repair" in preview
    assert "Inbox verification failed." in preview
    assert "private-" not in preview
    copy = page.locator(".doctor-diagnostics-footer").get_by_role("button", name="Copy diagnostics")
    report_box, copy_box = report.bounding_box(), copy.bounding_box()
    assert copy_box["y"] > report_box["y"] + report_box["height"]
    copy.click()
    page.get_by_text("Diagnostics copied.", exact=True).wait_for()
    assert page.evaluate("copiedReport") == preview
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", [375, 1280])
def test_doctor_explains_missing_dependencies_and_rechecks_after_repair(dashboard, width):
    page, overrides, defaults, calls = dashboard
    page.set_viewport_size({"width": width, "height": 844})
    status = "/admin/dash/setup/status"
    install = "/admin/dash/setup/install"
    report_path = "/admin/dash/doctor"
    report = {"version": "3.0.1", "repairable": True, "sections": [
        {"title": "App runtime", "items": [{"label": "WebView2", "status": "error",
                                            "detail": "Could not start.", "action": "webview"}]},
        {"title": "Generator runtime", "items": [{"label": "Python", "status": "missing",
                                                  "detail": "No compatible interpreter."}]},
    ]}
    defaults.update({status: {"state": "idle"}, report_path: report})

    def start(route):
        defaults[status] = {"state": "done", "lines": ["Python installed"]}
        report["repairable"] = False
        report["sections"][1]["items"][0].update(status="ready", detail="Interpreter detected.")
        route.fulfill(json={"started": True})

    overrides[install] = start
    mount(page, "doctor")
    page.get_by_role("heading", name="2 checks need attention").wait_for()
    assert page.get_by_role("link", name="Get WebView2 from Microsoft").is_visible()
    assert not any(method == "POST" for method, *_ in calls)
    page.get_by_role("button", name="Install or repair generator tools").click()
    page.get_by_role("heading", name="1 check needs attention").wait_for()
    assert not page.get_by_role("button", name="Install or repair generator tools").is_visible()
    assert page.get_by_text("Installation output", exact=True).is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_doctor_retries_install_status_after_temporary_failure(dashboard):
    page, overrides, defaults, _ = dashboard
    page.clock.install()
    status_path = "/admin/dash/setup/status"
    defaults[status_path] = {"state": "installing"}
    defaults["/admin/dash/doctor"] = {"version": "3.0.1", "sections": [], "repairable": False}
    mount(page, "doctor")
    page.get_by_role("heading", name="Installing generator tools…").wait_for()
    overrides[status_path] = lambda route: route.fulfill(status=503)
    page.clock.run_for(1800)
    page.get_by_role("heading", name="Waiting for installation status").wait_for()
    del overrides[status_path]
    defaults[status_path] = {"state": "done", "lines": ["Installation complete"]}
    page.clock.run_for(1800)
    page.get_by_role("heading", name="Required checks passed").wait_for()


def test_dashboard_sidebar_opens_separate_generator_and_route_pages(dashboard):
    page, _, defaults, calls = dashboard
    defaults.update({
        "/admin/dash/server": {"version": "fixture"},
        "/admin/dash/capabilities": {},
        "/admin/dash/zcode-status": {},
        "/admin/dash/notifications": {"events": []},
        "/admin/dash/update/status": {},
        "/admin/dash/generator/vpn/status": {"psiphon": {}, "surfshark": {}},
    })
    defaults["/admin/dash/generator/status"]["options"] = {
        "custom_ai_url": "https://judge.invalid/v1", "custom_ai_key_set": True,
    }
    shell = ASSETS.parent.joinpath("index.html").read_text(encoding="utf-8").replace("/dash/assets/", "/assets/")
    page.route("**/shell", lambda route: route.fulfill(body=shell, content_type="text/html"))
    page.goto("http://dashboard.test/shell#/proxy")
    title = page.locator("#view-title")
    nav = page.locator("#nav")
    nav.get_by_role("link", name="Proxy pool", exact=True).wait_for()
    assert title.inner_text() == "Proxy pool"
    nav.get_by_role("link", name="Psiphon", exact=True).click()
    page.get_by_role("region", name="Psiphon", exact=True).wait_for()
    assert page.get_by_role("region", name="Surfshark", exact=True).count() == 0
    nav.get_by_role("link", name="Surfshark", exact=True).click()
    page.get_by_role("region", name="Surfshark", exact=True).wait_for()
    assert page.get_by_role("region", name="Psiphon", exact=True).count() == 0
    nav.get_by_text("Generator", exact=True).click()
    nav.get_by_role("link", name="Auto Generate", exact=True).click()
    endpoint = page.get_by_label("Endpoint URL", exact=True)
    page.wait_for_function("document.querySelector('input[type=url]')?.value.includes('judge.invalid')")
    assert title.inner_text() == "Auto Generate"
    assert endpoint.input_value() == "https://judge.invalid/v1"
    endpoint.fill("https://other.invalid/v1")
    page.get_by_role("button", name="Save AI judge", exact=True).click()
    page.get_by_text("AI judge settings saved", exact=True).first.wait_for()
    assert ("POST", "/admin/dash/generator/options", {
        "custom_ai_url": "https://other.invalid/v1", "custom_ai_model": "",
    }) in calls
    page.set_viewport_size({"width": 375, "height": 812})
    page.locator('#nav a[href="#/generator/mail"]').evaluate("link => link.focus()")
    assert not page.evaluate("document.activeElement.closest('.sidebar') !== null")
    page.locator("#nav-toggle").click()
    nav.get_by_role("link", name="Email setup", exact=True).click()
    page.get_by_text("Connect a Cloudflare domain", exact=False).wait_for()
    assert title.inner_text() == "Email setup"
    assert page.locator("#nav-toggle").get_attribute("aria-expanded") == "false"
    assert nav.locator('a[href="#/generator/mail"]').get_attribute("aria-current") == "page"
    page.goto("http://dashboard.test/shell#/generator")
    page.get_by_role("button", name="Start manual signup", exact=True).wait_for()
    assert page.get_by_label("Endpoint URL", exact=True).count() == 0


def test_accounts_empty_pool_does_not_show_a_filter_message(dashboard):
    """An empty pool shows its own empty state, not "No accounts match that filter"."""
    page, overrides, _, _ = dashboard
    mount(page, "accounts")
    page.get_by_text("No accounts yet").wait_for()
    assert not page.get_by_role("button", name="Claim all pending").count()
    assert not page.locator("[data-nomatch]").is_visible()

    overrides["/admin/accounts"] = lambda route: route.fulfill(
        json={"accounts": [{"id": "a1", "email": "a@b.test", "state": "ready"}]})
    page.evaluate("view.refresh()")
    page.get_by_text("a@b.test").wait_for()
    assert not page.locator("[data-nomatch]").is_visible()
    page.locator("input[type=search]").fill("zzz-no-hit")
    assert page.locator("[data-nomatch]").is_visible()


def test_ip_sources_allow_several_providers_and_a_shared_mode(dashboard):
    page, overrides, defaults, calls = dashboard
    defaults["/admin/dash/generator/status"]["options"] = {
        "ip_source": "pool", "ip_sources": ["pool"], "ip_mode": "spread",
        "ip_exits": [{"key": "psiphon:DE", "label": "Psiphon \u00b7 Germany (DE)"}],
        "pool_available": 3, "types_counts": {"all": 3, "socks": 3},
    }
    mount(page, "generator")
    pool = page.get_by_role("checkbox", name="Proxy pool (3)")
    pool.wait_for()
    assert pool.is_checked()
    assert page.get_by_label("Proxy types", exact=True).is_visible()
    assert not page.locator("#generator-pin").is_visible()
    # mode only concerns the bundled networks, not the pool
    mode = page.locator(".ip-line", has_text="Mode")
    assert mode.is_hidden()
    with page.expect_response(lambda response: urlsplit(response.url).path == "/admin/dash/generator/options"):
        page.get_by_role("checkbox", name="Pinned proxy", exact=True).check()
    page.wait_for_timeout(50)
    assert page.locator("#generator-pin").is_visible()
    with page.expect_response(lambda response: urlsplit(response.url).path == "/admin/dash/generator/options"):
        page.get_by_role("checkbox", name="Pinned proxy", exact=True).uncheck()
    page.wait_for_timeout(50)
    assert not page.locator("#generator-pin").is_visible()

    with page.expect_response(lambda response: urlsplit(response.url).path == "/admin/dash/generator/options"):
        page.get_by_role("checkbox", name="Psiphon", exact=True).check()
        page.get_by_role("radio", name="Stay on one").check()
    page.wait_for_timeout(50)
    assert mode.is_visible()
    assert page.get_by_role("radio", name="Random").is_visible()
    pick = page.get_by_label("Exit in use", exact=True)
    pick.wait_for()
    assert pick.input_value() == "psiphon:DE"
    body = [c for c in calls if c[1] == "/admin/dash/generator/options"][-1][2]
    assert body["ip_sources"] == ["pool", "psiphon"]
    assert body["ip_mode"] == "single" and body["ip_pick"] == "psiphon:DE"
    assert body["ip_source"] == "pool"

    with page.expect_response(lambda response: urlsplit(response.url).path == "/admin/dash/generator/options"):
        page.get_by_role("checkbox", name="Psiphon", exact=True).uncheck()
    page.wait_for_timeout(50)
    body = [c for c in calls if c[1] == "/admin/dash/generator/options"][-1][2]
    assert body["ip_sources"] == ["pool"]
    assert mode.is_hidden()
    assert not page.get_by_label("Exit in use", exact=True).is_visible()

    # layout: sources and mode are full-width rows, never a squeezed column
    field = page.locator(".ip-field")
    assert field.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
    rows = page.locator(".ip-line .chip").evaluate_all(
        "nodes => [...new Set(nodes.map(n => Math.round(n.getBoundingClientRect().top)))].length")
    assert rows == 2
    page.set_viewport_size({"width": 1280, "height": 900})
    page.set_viewport_size({"width": 375, "height": 900})
    assert field.evaluate("node => node.scrollWidth <= node.clientWidth + 1")


def test_long_select_value_stays_within_control_and_menu_shows_full_label(dashboard):
    page, _, defaults, _ = dashboard
    defaults["/admin/dash/capabilities"] = {"os": "windows"}
    defaults["/admin/dash/generator/status"]["options"] = {"captcha": "mint", "browser_display": "headless"}
    page.evaluate("import('/assets/js/core/caps.js').then(m => m.load())")
    page.set_viewport_size({"width": 675, "height": 900})
    mount(page, "generator")
    for name, value in [("Captcha", "mint"), ("Browser display", "headless")]:
        select = page.get_by_role("combobox", name=name, exact=True)
        assert select.input_value() == value
        assert select.evaluate("n => n.scrollHeight <= n.clientHeight && n.scrollWidth <= n.clientWidth")
        if select.evaluate("n => getComputedStyle(n).appearance === 'base-select'"):
            full_label = select.locator("option:checked").inner_text()
            assert select.locator("selectedcontent").text_content() == full_label
            select.focus()
            page.keyboard.press("Space")
            assert select.locator("option:checked").is_visible()
            assert select.locator("option:checked").inner_text() == full_label
            page.keyboard.press("Escape")
            assert select.input_value() == value


def test_ip_picker_refreshes_without_saving_a_fallback_or_clearing_the_last_source(dashboard):
    page, _, defaults, calls = dashboard
    options = {"ip_sources": ["psiphon"], "ip_mode": "single", "ip_pick": "psiphon:DE",
               "ip_exits": [{"key": "direct", "label": "My network"}]}
    defaults["/admin/dash/generator/status"]["options"] = options
    mount(page, "generator")
    pick = page.get_by_label("Exit in use", exact=True)
    assert pick.is_disabled()
    source = page.get_by_role("checkbox", name="Psiphon", exact=True)
    source.click()
    page.get_by_text("Keep at least one IP source selected", exact=True).wait_for()
    assert source.is_checked()

    options["ip_exits"].append({"key": "psiphon:NL", "label": "Netherlands"})
    page.evaluate("view.refresh()")
    assert pick.locator("option").all_text_contents() == ["First connected VPN exit", "Netherlands"]
    assert pick.is_enabled()
    options["ip_exits"].append({"key": "psiphon:DE", "label": "Germany"})
    page.evaluate("view.refresh()")
    assert pick.input_value() == "psiphon:DE"
    if pick.evaluate("n => getComputedStyle(n).appearance === 'base-select'"):
        assert pick.locator("selectedcontent").text_content() == "Germany"
    assert all(method != "POST" or not path.endswith("/generator/options") for method, path, _ in calls)



def test_manual_signup_blocks_second_click_while_starting(dashboard):
    page, overrides, defaults, calls = dashboard
    held = []
    mail = "/admin/dash/generator/mail"
    start = "/admin/dash/generator/start"
    overrides[mail] = lambda route: held.append(route)
    defaults["/admin/dash/setup/check"] = {"all_ok": True}
    defaults[start] = {"started": ["worker"]}
    mount(page, "generator")
    button = page.get_by_role("button", name="Start manual signup", exact=True)
    with page.expect_request("**" + mail):
        button.click()
    assert button.is_disabled()
    button.dispatch_event("click")
    held.pop().fulfill(json={"ready": True})
    page.get_by_text("Started 1 worker", exact=True).wait_for()
    assert button.is_enabled()
    assert sum(path == mail for _, path, _ in calls) == 1
    assert sum(path == start for _, path, _ in calls) == 1


@pytest.mark.parametrize("state", ["failed", "killed"])
def test_auto_generate_can_clear_unsuccessful_workers(dashboard, state):
    page, _, defaults, _ = dashboard
    defaults["/admin/dash/generator/auto"]["workers"] = [{"name": "worker-1", "state": state}]
    mount(page, "auto-generate")
    assert page.get_by_role("button", name="Clear finished", exact=True).is_enabled()


def test_generator_sends_missing_dependencies_to_doctor(dashboard):
    page, _, defaults, calls = dashboard
    defaults["/admin/dash/generator/mail"] = {"ready": True}
    defaults["/admin/dash/setup/check"] = {"all_ok": False}
    mount(page, "generator")
    assert not page.get_by_role("button", name="Environment setup").count()
    page.get_by_role("button", name="Start manual signup", exact=True).click()
    page.wait_for_function("location.hash === '#/doctor'")
    assert not page.get_by_role("dialog").count()
    assert not any(path in ("/admin/dash/generator/start", "/admin/dash/setup/install") for _, path, _ in calls)


def test_generator_start_points_to_email_setup_before_launch(dashboard):
    page, _, _, calls = dashboard
    mount(page, "generator")
    manual = page.get_by_text("Manual signup", exact=True).locator("xpath=ancestor::*[contains(@class, 'card')][2]")
    start = page.get_by_role("button", name="Start manual signup", exact=True)
    assert manual.get_by_role("button", name="Start manual signup", exact=True).is_visible()
    assert page.locator(".auto-generate").count() == 0
    start.click()
    page.get_by_text("Finish Email setup before starting.", exact=False).first.wait_for()
    assert page.evaluate("location.hash") == "#/generator/mail"
    assert not any(path == "/admin/dash/generator/start" for _, path, _ in calls)


def test_accounts_actions_reload_visible_results(dashboard):
    page, overrides, defaults, calls = dashboard
    accounts = [{"id": "first", "email": "first@example.test", "state": "ready"}]
    defaults["/admin/accounts"] = {"accounts": accounts}
    defaults["/admin/accounts/first/balance"] = {"quota_refreshed": True}

    def reload_pool(route):
        accounts.append({"id": "second", "email": "second@example.test", "state": "ready"})
        route.fulfill(json={"loaded": 2, "added": 1, "updated": 0})

    overrides["/admin/pool/reload"] = reload_pool
    mount(page, "accounts")
    page.get_by_role("button", name="Refresh quotas", exact=True).click()
    page.get_by_text("All quotas refreshed", exact=True).first.wait_for()
    assert ("POST", "/admin/accounts/first/balance", {}) in calls
    page.get_by_role("button", name="Reload pool", exact=True).click()
    page.get_by_text("second@example.test", exact=True).wait_for()


@pytest.mark.parametrize("status", [0, 401, 500, 503])
def test_proxy_only_404_shows_locator_and_recovers(dashboard, status):
    page, overrides, _, _ = dashboard
    path = "/admin/dash/generator/proxies"
    overrides[path] = lambda route: route.abort() if status == 0 else route.fulfill(
        status=status, json={"detail": "fixture unavailable"})
    mount(page, "proxy")
    assert "Proxy status unavailable" in page.locator("#root").inner_text()
    assert page.get_by_text("Generator folder", exact=True).count() == 0
    del overrides[path]
    page.evaluate("view.refresh()")
    page.get_by_text("Proxy checker", exact=True).wait_for()
    field = page.locator("input[type=number]").first
    field.fill("12")
    overrides[path] = lambda route: route.fulfill(status=503, json={"detail": "offline"})
    page.evaluate("view.refresh()")
    assert field.input_value() == "12"
    assert "Proxy status unavailable" in page.locator("#root").inner_text()


def test_proxy_404_locator_and_aborted_initial_mount_cannot_replace_new_root(dashboard):
    page, overrides, _, calls = dashboard
    path = "/admin/dash/generator/proxies"
    overrides[path] = lambda route: route.fulfill(status=404, json={"detail": "missing scripts"})
    mount(page, "proxy")
    assert "missing scripts" in page.locator("#root").inner_text()
    assert page.locator("#root input[type=text]").count() > 0
    held = []
    overrides[path] = lambda route: held.append(route)
    with page.expect_request(lambda request: urlsplit(request.url).path == path):
        page.evaluate("void (window.pendingMount = mountView('proxy'))")
    page.wait_for_timeout(50)
    assert held
    page.evaluate("controller.abort(); document.querySelector('#root').textContent = 'Next page'")
    held.pop().fulfill(json={"stats": {}})
    page.evaluate("pendingMount")
    assert page.locator("#root").inner_text() == "Next page"
    before = len(calls)
    page.evaluate("view.refresh()")
    assert len(calls) == before


def test_mail_status_failure_keeps_form_and_secrets_through_recovery(dashboard):
    page, overrides, defaults, _ = dashboard
    path = "/admin/dash/generator/mail"
    overrides[path] = lambda route: route.fulfill(status=503, json={"detail": "offline"})
    mount(page, "generator/mail")
    page.get_by_text("Advanced / manual recovery", exact=True).click()
    values = {"mail-new-domain": "typed.example", "mail-cf-token": "private-token",
              "mail-cf-account": "account", "mail-inbox-secret": "private-secret",
              "mail-inbox-url": "https://typed.example/inbox"}
    for field, value in values.items():
        page.locator("#" + field).fill(value)
    page.evaluate("window.originalToken = document.querySelector('#mail-cf-token')")
    page.evaluate("view.refresh()")
    status_error = page.get_by_text("Email status unavailable:", exact=False)
    assert status_error.is_visible()
    defaults[path] = {"inbox_url": "https://server.example/inbox", "cf_token_set": True}
    del overrides[path]
    page.evaluate("view.refresh()")
    assert not status_error.is_visible()
    assert page.evaluate("originalToken === document.querySelector('#mail-cf-token')")
    for field, value in values.items():
        assert page.locator("#" + field).input_value() == value
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("result,clears,message", [
    ({"ok": False, "error": "validation rejected"}, False, "Token was not saved"),
    ({"ok": False, "saved": False, "error": "disk rejected"}, False, "Token was not saved"),
    ({"ok": False, "saved": True, "error": "token saved, verification failed"}, True, "verification failed"),
    ({"ok": True, "saved": True, "verified": False}, True, "verification is pending"),
    ({"ok": True, "saved": True, "verified": True}, True, "Token saved"),
])
def test_mail_credentials_outcomes(dashboard, result, clears, message):
    page, overrides, _, calls = dashboard
    mount(page, "generator/mail")
    page.get_by_text("Advanced / manual recovery", exact=True).click()
    token = page.locator("#mail-cf-token")
    token.fill("private-token")
    overrides["/admin/dash/generator/mail/cf-credentials"] = lambda route: route.fulfill(json=result)
    page.get_by_role("button", name="Save token only", exact=True).click()
    page.wait_for_function("text => document.querySelector('#root').textContent.includes(text)", arg=message)
    assert token.input_value() == ("" if clears else "private-token")
    assert [c for c in calls if c[0] == "POST"][-1][2]["cf_token"] == "private-token"


def test_mail_remove_failure_and_success_do_not_clear_new_token(dashboard):
    page, overrides, defaults, _ = dashboard
    defaults["/admin/dash/generator/mail"] = {"cf_token_set": True}
    mount(page, "generator/mail")
    page.locator(".mail-credentials > summary").click()
    page.get_by_text("Advanced / manual recovery", exact=True).click()
    page.locator("#mail-cf-token").fill("new-unsaved-token")
    path = "/admin/dash/generator/mail/cf-credentials"
    overrides[path] = lambda route: route.fulfill(json={"ok": False, "error": "busy"})
    page.get_by_role("button", name="Remove saved token", exact=True).click()
    page.get_by_text("Token was not removed: busy", exact=True).first.wait_for()
    assert page.locator("#mail-cf-token").input_value() == "new-unsaved-token"
    defaults["/admin/dash/generator/mail"] = {"cf_token_set": False}
    overrides[path] = lambda route: route.fulfill(json={"ok": True})
    page.get_by_role("button", name="Remove saved token", exact=True).click()
    page.wait_for_function("!Array.from(document.querySelectorAll('button')).some(b => b.textContent === 'Remove saved token')")
    assert page.locator("#mail-cf-token").input_value() == "new-unsaved-token"


def test_mail_transport_failure_and_late_save_preserve_unsaved_token(dashboard):
    page, overrides, _, _ = dashboard
    mount(page, "generator/mail")
    page.get_by_text("Advanced / manual recovery", exact=True).click()
    token = page.locator("#mail-cf-token")
    token.fill("first-token")
    path = "/admin/dash/generator/mail/cf-credentials"
    overrides[path] = lambda route: route.fulfill(status=503, json={"detail": "offline"})
    page.get_by_role("button", name="Save token only", exact=True).click()
    page.get_by_text("Token was not saved: offline", exact=True).first.wait_for()
    assert token.input_value() == "first-token"
    held = []
    overrides[path] = lambda route: held.append(route)
    page.get_by_role("button", name="Save token only", exact=True).click()
    page.wait_for_timeout(50)
    token.fill("replacement-not-submitted")
    held.pop().fulfill(json={"ok": True, "saved": True})
    page.get_by_text("Token saved", exact=True).first.wait_for()
    assert token.input_value() == "replacement-not-submitted"


@pytest.mark.parametrize("navigate", [False, True])
@pytest.mark.parametrize("pending_status", [False, True])
def test_login_cancel_or_navigation_stops_pending_requests(dashboard, navigate, pending_status):
    page, overrides, _, calls = dashboard
    page.clock.install()
    held = []
    path = "/admin/dash/auth/login/" + ("status" if pending_status else "start")
    overrides[path] = lambda route: held.append(route)
    mount(page, "accounts")
    page.get_by_role("button", name="Login with Zcode", exact=True).first.click()
    if pending_status:
        page.wait_for_function("popups.length === 1")
        page.clock.run_for(1500)
    page.wait_for_timeout(50)
    assert held
    if navigate:
        page.evaluate("controller.abort(); document.querySelector('#root').textContent = 'Next page'")
    else:
        page.get_by_role("button", name="Cancel", exact=True).click()
    held.pop().fulfill(json={"state": "done", "verification_url": "https://approval.invalid/late"})
    page.clock.run_for(6000)
    assert page.get_by_role("dialog").count() == 0
    assert page.evaluate("popups.length") == int(pending_status)
    assert len([c for c in calls if c[1].endswith("/status") and "/auth/" in c[1]]) == int(pending_status)
    assert len([c for c in calls if c[1].endswith("/cancel")]) == 1
    assert page.get_by_text("Account added", exact=True).count() == 0


def test_generator_destroy_flushes_captured_snapshots_in_order(dashboard):
    page, overrides, _, calls = dashboard
    page.clock.install()
    held = []
    path = "/admin/dash/generator/options"
    overrides[path] = lambda route: held.append(route)
    mount(page, "generator")
    retries = page.get_by_text("Retries", exact=True).locator("..").locator("input")
    retries.fill("3")
    page.clock.run_for(601)
    page.wait_for_timeout(50)
    assert len(held) == 1
    retries.fill("7")
    page.evaluate("controller.abort(); view.destroy(); document.querySelector('#root').textContent = 'Next page'")
    assert len([c for c in calls if c[1] == path]) == 1
    held.pop(0).fulfill(json={"ok": True})
    page.wait_for_function("true")
    page.wait_for_timeout(50)
    assert len(held) == 1
    assert [c[2]["retries"] for c in calls if c[1] == path] == [3, 7]
    held.pop().fulfill(status=503, json={"detail": "offline"})
    page.clock.run_for(2000)
    assert page.locator("#root").inner_text() == "Next page"


def test_generator_autosave_and_offline_status_feedback_persist(dashboard):
    page, overrides, _, _ = dashboard
    page.clock.install()
    mount(page, "generator")
    retries = page.get_by_text("Retries", exact=True).locator("..").locator("input")
    retries.fill("2")
    page.clock.run_for(601)
    page.get_by_text("Saved", exact=True).wait_for()
    overrides["/admin/dash/generator/options"] = lambda route: route.fulfill(json={"ok": False, "error": "rejected"})
    retries.fill("4")
    page.clock.run_for(601)
    page.get_by_text("Options not saved. Edit to retry.", exact=True).wait_for()
    overrides["/admin/dash/generator/status"] = lambda route: route.fulfill(status=503, json={"detail": "offline"})
    page.evaluate("view.refresh()")
    page.clock.run_for(6000)
    assert page.get_by_text("Options not saved. Edit to retry.", exact=True).is_visible()
    assert "Gateway temporarily unavailable" in page.locator("#root").inner_text()
    assert retries.input_value() == "4"
    del overrides["/admin/dash/generator/options"]
    del overrides["/admin/dash/generator/status"]
    retries.fill("5")
    page.clock.run_for(601)
    page.get_by_text("Saved", exact=True).wait_for()
    page.evaluate("view.refresh()")
    assert "Gateway temporarily unavailable" not in page.locator("#root").inner_text()


def test_generator_dirty_warning_until_save_and_pending_load_navigation(dashboard):
    page, overrides, _, _ = dashboard
    page.clock.install()
    mount(page, "generator")
    retries = page.get_by_text("Retries", exact=True).locator("..").locator("input")
    retries.fill("8")
    dispatch = """() => {
      const event = new Event('beforeunload', {cancelable:true});
      window.dispatchEvent(event); return event.defaultPrevented;
    }"""
    assert page.evaluate(dispatch)
    page.clock.run_for(601)
    page.get_by_text("Saved", exact=True).wait_for()
    assert not page.evaluate(dispatch)
    held = []
    overrides["/admin/dash/generator/status"] = lambda route: held.append(route)
    page.evaluate("void (window.pendingRefresh = view.refresh())")
    page.wait_for_timeout(50)
    page.evaluate("controller.abort(); view.destroy(); document.querySelector('#root').textContent = 'Next page'")
    held.pop().fulfill(status=404, json={"detail": "late missing scripts"})
    page.evaluate("pendingRefresh")
    assert page.locator("#root").inner_text() == "Next page"


def test_logs_clear_watermark_survives_polls_filters_and_duplicate_text(dashboard):
    page, _, defaults, _ = dashboard
    page.clock.install(time=1793727000000)
    path = "/admin/dash/logs"

    def record(ts, message):
        return {"ts": ts, "time": "17:30:00", "level": "INFO", "logger": "fixture", "message": message}

    old = record(1793726999, "repeated message")
    defaults[path] = {"records": [old]}
    mount(page, "logs")
    page.get_by_role("button", name="Clear", exact=True).click()
    page.evaluate("view.refresh()")
    assert page.locator(".logpane__line").count() == 0
    defaults[path] = {"records": [old, record(1793727001, "repeated message")]}
    page.evaluate("view.refresh()")
    assert page.locator(".logpane__line").count() == 1
    page.get_by_label("Filter by level").select_option("INFO")
    page.wait_for_function("document.querySelectorAll('.logpane__line').length === 1")
    page.get_by_label("Search logs").fill("repeated")
    page.clock.run_for(301)
    assert page.locator(".logpane__line").count() == 1
    page.get_by_role("button", name="Clear", exact=True).click()
    page.evaluate("view.refresh()")
    assert page.locator(".logpane__line").count() == 0
    defaults[path]["records"].append(record(1793727002, "latest record"))
    page.evaluate("view.refresh()")
    assert page.locator(".logpane__line").count() == 1
    assert "latest record" in page.locator(".logpane").inner_text()

def test_generator_ip_source_card_lists_bundled_exits(dashboard):
    """The IP source card renders Psiphon regions and the Surfshark key form."""
    page, overrides, defaults, calls = dashboard
    vpn = {
        "psiphon": {
            "installed": True, "problem": "", "busy": "", "lastError": "",
            "running": True, "live": 1,
            "config": {"enabled": True, "autoStart": False, "regions": ["NL"],
                       "mode": "spread", "pinned": ""},
            "available": ["DE", "NL"],
            "regionNames": {"DE": "Germany", "NL": "Netherlands"},
            "regions": [{"region": "NL", "state": "ready", "port": 47100,
                         "exitIp": "203.0.113.7", "location": "NL", "since": 0, "error": ""}],
        },
        "surfshark": {
            "installed": True, "problem": "", "busy": "", "lastError": "",
            "running": False, "live": 0,
            "config": {"enabled": True, "autoStart": False, "regions": [],
                       "mode": "spread", "pinned": ""},
            "servers": [], "keys": {"saved": False, "publicKey": ""},
            "updatedAt": 0, "regions": [],
        },
    }
    defaults["/admin/dash/generator/vpn/status"] = vpn
    overrides["/admin/dash/generator/vpn/psiphon/renew"] = lambda route: route.fulfill(json=vpn)
    page.add_style_tag(url="/assets/css/layout.css")
    page.evaluate("mountProvider('psiphon')")
    panel = page.locator(".vpn-card")
    psiphon = panel.get_by_role("region", name="Psiphon", exact=True)
    surfshark = panel.get_by_role("region", name="Surfshark", exact=True)
    assert page.get_by_text("1 of 1 connected").is_visible()
    assert page.get_by_text("203.0.113.7").is_visible()
    assert page.get_by_text("Netherlands").is_visible()
    assert surfshark.count() == 0
    with page.expect_response(lambda response: response.url.endswith("/psiphon/renew")):
        page.get_by_role("button", name="New address").click()
    renew = [c for c in calls if c[1] == "/admin/dash/generator/vpn/psiphon/renew"]
    assert renew and renew[-1][2] == {"region": "NL"}

    overrides["/admin/dash/generator/vpn/psiphon/settings"] = lambda route: route.fulfill(
        status=400, json={"detail": "Test region save rejected"})
    psiphon.get_by_role("checkbox", name="DE", exact=True).check()
    psiphon.get_by_role("button", name="Save regions").click()
    page.get_by_text("Test region save rejected", exact=False).first.wait_for()
    assert psiphon.get_by_role("checkbox", name="DE", exact=True).is_checked()
    assert psiphon.get_by_role("button", name="Save regions").is_visible()

    page.evaluate("mountProvider('surfshark')")
    page.get_by_text("Surfshark key pair").wait_for()
    assert page.get_by_label("Private key", exact=True).get_attribute("type") == "password"
    assert psiphon.count() == 0
    page.set_viewport_size({"width": 375, "height": 812})
    assert panel.evaluate("node => node.scrollWidth <= node.clientWidth")
    page.get_by_text("Public key", exact=True).click()
    assert page.get_by_label("Public key", exact=True).evaluate("node => node === document.activeElement")
    page.keyboard.type("dummy")
    page.evaluate("view.refresh()")
    assert page.get_by_label("Public key", exact=True).evaluate("node => node === document.activeElement")
    assert page.get_by_label("Public key", exact=True).input_value() == "dummy"
    overrides["/admin/dash/generator/vpn/surfshark/keys"] = lambda route: route.fulfill(
        status=400, json={"detail": "Test key save rejected"})
    private = page.get_by_label("Private key", exact=True)
    private.fill("dummy-private")
    page.get_by_role("button", name="Save key pair").click()
    page.get_by_text("Test key save rejected", exact=False).first.wait_for()
    assert private.input_value() == "dummy-private"
    assert page.get_by_label("Public key", exact=True).input_value() == "dummy"

    vpn["surfshark"]["keys"]["saved"] = True
    vpn["surfshark"]["servers"] = [
        {"id": "nl-ams", "country": "Netherlands", "countryCode": "NL", "location": "Amsterdam"},
        {"id": "de-ber", "country": "Germany", "countryCode": "DE", "location": "Berlin"},
    ]
    page.evaluate("view.refresh()")
    search = page.get_by_role("searchbox", name="Search locations")
    search.click()
    page.keyboard.type("Berlin")
    assert search.input_value() == "Berlin"
    assert search.evaluate("node => node === document.activeElement")
    assert not page.get_by_role("region", name="Surfshark").get_by_text("Amsterdam").is_visible()

    search.fill("")
    vpn["surfshark"]["servers"] += [
        {"id": f"us-test-{i}", "country": "United States", "countryCode": "US", "location": f"City {i}"}
        for i in range(30)
    ]
    vpn["surfshark"]["regions"] = [
        {"region": f"us-test-{i}", "place": f"United States · City {i}", "state": "ready"}
        for i in range(12)
    ]
    page.evaluate("view.refresh()")
    for width in (375, 1280):
        page.set_viewport_size({"width": width, "height": 812})
        assert panel.evaluate("node => node.scrollWidth <= node.clientWidth")
        for name in ("Available locations", "Location status"):
            scroll = surfshark.get_by_role("region", name=name, exact=True)
            assert scroll.evaluate("node => node.scrollHeight > node.clientHeight")
            scroll.focus()
            position = scroll.evaluate("node => { node.scrollTop = 80; return node.scrollTop; }")
            assert position > 0
            page.evaluate("view.refresh()")
            assert scroll.evaluate("(node, position) => node.scrollTop === position && node === document.activeElement", position)


def test_relay_card_offers_connected_vpn_exits_as_relays(dashboard):
    page, _, defaults, calls = dashboard
    state = {
        "enabled": True, "strategy": "single", "models": ["GLM-5.4"],
        "vpn_ids": [], "relays": [],
        "vpn_exits": [{"key": "psiphon:DE", "label": "Psiphon · Germany (DE)",
                       "url": "socks5://127.0.0.1:47190"}],
    }
    defaults["/admin/dash/relays"] = state

    def save(route):
        body = route.request.post_data_json
        calls.append(("POST", "/admin/dash/relays/settings", body))
        state["vpn_ids"] = body.get("vpn_ids") or []
        route.fulfill(json={"ok": True, "settings": state})

    page.route("**/admin/dash/relays/settings", save)
    page.evaluate("""async () => {
      const module = await import('/assets/js/views/proxy/relays.js');
      const card = module.createRelaysCard();
      document.querySelector('#root').replaceChildren(card.node);
      window.card = card;
      await card.refresh();
    }""")
    chip = page.get_by_role("checkbox", name="Psiphon · Germany (DE)", exact=True)
    chip.check()
    page.wait_for_function("document.querySelector('.relay-vpns input:checked') !== null")
    assert chip.is_checked()
    last = [entry[2] for entry in calls if entry[1].endswith("/relays/settings")][-1]
    assert last["vpn_ids"] == ["psiphon:DE"]
    assert last["models"] == ["GLM-5.4"]

    chip.uncheck()
    page.wait_for_function("document.querySelector('.relay-vpns input:checked') === null")
    last = [entry[2] for entry in calls if entry[1].endswith("/relays/settings")][-1]
    assert last["vpn_ids"] == []

    state["vpn_exits"] = []
    page.evaluate("window.card.refresh()")
    assert page.get_by_text("No connected VPN exits", exact=False).is_visible()


@pytest.mark.parametrize("typed,domains", [
    ("example.ir", ["example.ir"]),
    ("good.example, MAIL.CO.IR", ["good.example", "mail.co.ir"]),
])
def test_mail_setup_warns_while_typing_but_allows_saving_ir_domains(dashboard, typed, domains):
    page, overrides, defaults, calls = dashboard
    mount(page, "generator/mail")
    before = list(calls)
    field = page.get_by_role("textbox", name="Add signup domains", exact=True)
    field.fill(typed)
    warning = page.get_by_text("Z.ai doesn't allow registrations with .ir domains", exact=False)
    warning.wait_for()
    assert calls == before
    assert field.input_value() == typed
    assert field.get_attribute("aria-invalid") is None

    def deploy(route):
        defaults["/admin/dash/generator/mail"] = {"domains": domains}
        route.fulfill(json={"ok": True, "ready": True})

    overrides["/admin/dash/generator/mail/deploy"] = deploy
    page.get_by_role("button", name="Set up email", exact=True).click()
    page.get_by_text("Not accepted by Z.ai for signups", exact=True).wait_for()
    assert ("POST", "/admin/dash/generator/mail", {"domains": domains}) in calls
    assert not warning.is_visible()


def test_mail_setup_accepts_ir_lookalikes(dashboard):
    page, overrides, _, calls = dashboard
    mount(page, "generator/mail")
    page.locator("#mail-new-domain").fill("example.ir.co")
    assert not page.locator("#mail-domain-warning").inner_text()
    overrides["/admin/dash/generator/mail/deploy"] = lambda route: route.fulfill(
        json={"ok": True, "ready": True, "steps": []})
    with page.expect_response("**/admin/dash/generator/mail/deploy"):
        page.get_by_role("button", name="Set up email", exact=True).click()
    assert page.locator("#mail-new-domain").input_value() == ""
    assert ("POST", "/admin/dash/generator/mail", {"domains": ["example.ir.co"]}) in calls
    assert ("POST", "/admin/dash/generator/mail/deploy") in [(c[0], c[1]) for c in calls]


@pytest.mark.parametrize("width", [375, 1280])
def test_ready_email_setup_puts_domains_first_and_collapses_saved_credentials(dashboard, width):
    page, _, defaults, _ = dashboard
    page.set_viewport_size({"width": width, "height": 844})
    domain = "mail.example.com"
    defaults["/admin/dash/generator/mail"] = {
        "domains": [domain], "active": domain, "domains_in_use": [domain],
        "routing_done": [domain], "routing_in_use_done": True, "ready": True,
        "inbox_url": "https://worker.example/inbox", "inbox_secret_set": True,
        "inbox_ok": True, "cf_auth": "global", "cf_global_key_set": True,
        "cf_email": "operator@example.ir",
    }
    mount(page, "generator/mail")
    assert page.get_by_role("region", name="Verification inbox").get_by_text("Email ready").is_visible()
    saved = page.get_by_role("region", name="Step 4, mail delivery")
    assert saved.get_by_text(domain, exact=True).is_visible()
    assert saved.get_by_text("Used for signups").is_visible()
    assert not page.get_by_label("Cloudflare account email").is_visible()
    page.get_by_role("textbox", name="Add signup domains", exact=True).fill("other.example.com")
    assert page.get_by_role("button", name="Add and configure domains").is_visible()
    page.locator(".mail-credentials > summary").click()
    assert page.get_by_label("Cloudflare account email").input_value() == "operator@example.ir"
    assert not page.locator("#mail-domain-warning").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", [375, 1280])
@pytest.mark.parametrize("failure", ["mx", "routing", "network"])
def test_failed_delivery_blocks_readiness_until_recheck_passes(dashboard, width, failure):
    page, overrides, defaults, _ = dashboard
    page.set_viewport_size({"width": width, "height": 844})
    domain = "mail.example.com"
    defaults["/admin/dash/generator/mail"] = {
        "domains": [domain], "active": domain, "domains_in_use": [domain],
        "routing_done": [domain], "routing_in_use_done": True, "ready": True,
        "inbox_url": "https://worker.example/inbox", "inbox_secret_set": True,
        "inbox_ok": True,
    }
    delivery_path = "/admin/dash/generator/mail/delivery"
    if failure == "network":
        overrides[delivery_path] = lambda route: route.fulfill(status=503)
    else:
        defaults[delivery_path] = {"ok": False, "error": "Delivery check failed",
                                   "catch_all_ok": failure != "routing",
                                   "mx": {"ok": failure != "mx"}}
    mount(page, "generator/mail")
    status = page.get_by_role("region", name="Verification inbox")
    saved = page.get_by_role("region", name="Step 4, mail delivery")
    assert status.get_by_text("Email ready", exact=True).is_visible()
    saved.get_by_role("button", name="Check delivery").click()
    status.get_by_text("Mail delivery needs attention", exact=True).wait_for()
    assert saved.locator(".mail-step__head").get_by_text("Needs attention", exact=True).is_visible()
    assert not status.get_by_text("Email ready", exact=True).count()
    page.evaluate("view.refresh()")
    assert status.get_by_text("Mail delivery needs attention", exact=True).is_visible()
    overrides.pop(delivery_path, None)
    defaults[delivery_path] = {"ok": True}
    saved.get_by_role("button", name="Check delivery").click()
    status.get_by_text("Email ready", exact=True).wait_for()
    assert saved.locator(".mail-step__head").get_by_text("Done", exact=True).is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_delivery_failure_for_unused_domain_keeps_active_domain_ready(dashboard):
    page, _, defaults, _ = dashboard
    active, unused = "active.example.com", "unused.example.com"
    defaults["/admin/dash/generator/mail"] = {
        "domains": [active, unused], "active": active, "domains_in_use": [active],
        "routing_done": [active, unused], "routing_in_use_done": True, "ready": True,
        "inbox_url": "https://worker.example/inbox", "inbox_secret_set": True,
        "inbox_ok": True,
    }
    defaults["/admin/dash/generator/mail/delivery"] = {"ok": False, "error": "Unused domain missing MX"}
    mount(page, "generator/mail")
    saved = page.get_by_role("region", name="Step 4, mail delivery")
    row = saved.locator(".stack--tight").filter(has=page.get_by_text(unused, exact=True)).last
    row.get_by_role("button", name="Check delivery").click()
    saved.get_by_text("Unused domain missing MX", exact=True).wait_for()
    assert page.get_by_role("region", name="Verification inbox").get_by_text("Email ready", exact=True).is_visible()
    assert saved.locator(".mail-step__head").get_by_text("Done", exact=True).is_visible()


@pytest.mark.parametrize("width", [375, 1280])
def test_mail_rotation_can_be_turned_off_with_one_domain_left(dashboard, width):
    page, overrides, _, calls = dashboard
    page.set_viewport_size({"width": width, "height": 844})
    path = "/admin/dash/generator/mail"
    domain = "mail.example.com"
    config = {"domains": [domain], "active": domain, "domains_in_use": [domain],
              "routing_done": [domain], "rotate": True}

    def mail(route):
        if route.request.method == "POST":
            config.update(route.request.post_data_json)
        route.fulfill(json=config)

    overrides[path] = mail
    mount(page, "generator/mail")
    saved = page.get_by_role("region", name="Step 4, mail delivery")
    rotate = saved.get_by_role("checkbox", name="Rotate signup domains")
    assert rotate.is_checked()
    assert saved.get_by_text("Only one domain is routed", exact=False).is_visible()
    rotate.focus()
    rotate.press("Space")
    saved.get_by_text("Used for signups", exact=True).wait_for()
    assert ("POST", path, {"rotate": False}) in calls
    assert not rotate.is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
