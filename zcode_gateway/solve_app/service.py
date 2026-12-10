#!/usr/bin/env python3
"""AutoZCoder manual-solve service: a headless captcha puppet pool for the dashboard.

One Puppet thread = ONE headless real-Chrome (own Playwright sync instance, own
proxy exit) sitting on the chat.z.ai sign-up captcha with a FRESH identity.
Every live puzzle is a card in the AutoZCoder dashboard, and the operator's drag
is applied to the SAME page that produced it (the hole re-randomizes per
session, so dx is only valid there).

The service is a BACKGROUND service owned by the gateway: leaving the dashboard
neither stops it nor abandons its puppets.

Live (same page, right now)          Deferred (paced replay, Finisher thread)
  drag -> server verdict               POST /api/v1/auths/finish_signup  (~5/IP/h limiter)
  POST /api/v1/auths/signup             FINISH-FIRST: finish_signup takes the SAME one-time token
  mailbox poll for the verify token    and verifies while finishing; a 429 leaves the token
                                       intact and the account re-queueable.

Isolation: own port bound to 127.0.0.1, own process, never imports
zcode_gateway. The gateway HTTP API and the consent flow live in the
stdlib-only `host` adapter. Every route except GET / requires the per-process
X-Solve-Token header.

Env contract (set by zcode_gateway.manual_solve.ManualSolveManager):
  SOLVE_PORT, SOLVE_DATA_DIR, SOLVE_GENERATOR_DIR, SOLVE_MAIL_CONFIG,
  SOLVE_CONTROL_TOKEN, SOLVE_GATEWAY_URL, SOLVE_GATEWAY_CA, SOLVE_GATEWAY_TOKEN,
  SOLVE_POOL_CAP, SOLVE_CONSENT_AUTO, SOLVE_DRY_RUN, SOLVE_MAX_SESSION_S,
  SOLVE_FINISH_GAP
"""
import hmac, io, json, logging, os, queue, random, re, signal, string, subprocess, sys, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(__file__))       # solve_app package (host, puzzle_library)
DATA_DIR = os.environ["SOLVE_DATA_DIR"]                    # runtime state, see the spec §5.6
sys.path.insert(0, APP_DIR)
sys.path.insert(0, os.environ["SOLVE_GENERATOR_DIR"])       # captcha_solver, fingerprint
import host                                                # noqa: E402

from PIL import Image                                   # noqa: E402
from playwright.sync_api import sync_playwright         # noqa: E402
import captcha_solver as cs                             # noqa: E402
from puzzle_library import PuzzleLibrary                # noqa: E402

PORT = int(os.environ.get('SOLVE_PORT', '8811'))
POOL_CAP = int(os.environ.get('SOLVE_POOL_CAP', os.environ.get('POOL_CAP', '8')))
MAX_SESSION_S = int(os.environ.get('SOLVE_MAX_SESSION_S', os.environ.get('MAX_SESSION_S', '600')))
FINISH_GAP = int(os.environ.get('SOLVE_FINISH_GAP', os.environ.get('FINISH_GAP', '900')))
# The server's own retry_after_seconds is honoured up to this ceiling; anything
# longer is clamped so a bogus/absurd number cannot park a row for days.
FINISH_BACKOFF_MAX = int(os.environ.get('SOLVE_FINISH_BACKOFF_MAX', '21600'))   # 6 h
STATE_HISTORY_MAX = 50   # per-card state timeline entries kept in public()
DRY_RUN = os.environ.get('SOLVE_DRY_RUN', '') not in ('', '0', 'false', 'False')
# Consent is driven headlessly by host.consent() against the gateway's own
# device flow; the activator remains available as a fallback backend.
CONSENT_AUTO = os.environ.get('SOLVE_CONSENT_AUTO', '1') not in ('', '0', 'false', 'False')
FINISH_PER_HOUR = 4
# Per-process secret required (as X-Solve-Token) on every route except GET /.
# Missing is a hard error: an unauthenticated control surface must never start.
CONTROL_TOKEN = os.environ['SOLVE_CONTROL_TOKEN']
STARTED = time.time()

HERE = DATA_DIR
ACT_DIR = os.path.join(HERE, 'activator')


def activator_cap():
    """Activator pool size: cap.json (UI) > ACTIVATOR_CAP env > 8."""
    try:
        return max(0, min(16, int(json.load(open(os.path.join(ACT_DIR, 'cap.json')))['cap'])))
    except (OSError, ValueError, KeyError):
        return max(0, min(16, int(os.environ.get('ACTIVATOR_CAP', '8'))))
LIB = os.path.join(HERE, 'puzzle-library')
OWN_LEDGER = os.path.join(HERE, 'exit-ledger.json')
STATE_PATH = os.path.join(HERE, 'state.json')
FINISH_Q_PATH = os.path.join(HERE, 'finish_q.json')
ACCOUNTS = os.path.join(HERE, 'accounts.txt')
RECOVERY = os.path.join(HERE, 'recovery.txt')
LOG_PATH = os.path.join(HERE, 'service.log')
MAIL_CONFIG = os.environ['SOLVE_MAIL_CONFIG']

AVATAR_DATA_URI = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwC"
                   "AAAAC0lEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
SIGNUP_CAPTCHA_SCENE = os.environ.get('ZAI_SIGNUP_CAPTCHA_SCENE', '36qgs6xb')

FIRST_NAMES = [
    'James', 'Mary', 'Robert', 'Patricia', 'John', 'Jennifer', 'Michael', 'Linda',
    'David', 'Elizabeth', 'William', 'Barbara', 'Richard', 'Susan', 'Joseph', 'Jessica',
    'Thomas', 'Sarah', 'Charles', 'Karen', 'Christopher', 'Nancy', 'Daniel', 'Margaret',
    'Matthew', 'Lisa', 'Anthony', 'Betty', 'Mark', 'Sandra', 'Donald', 'Ashley',
    'Steven', 'Kimberly', 'Paul', 'Emily', 'Andrew', 'Donna', 'Joshua', 'Michelle',
    'Kenneth', 'Carol', 'Kevin', 'Amanda', 'Brian', 'Dorothy', 'George', 'Melissa',
    'Edward', 'Deborah', 'Ronald', 'Stephanie', 'Timothy', 'Rebecca', 'Jason', 'Sharon',
    'Jeffrey', 'Laura', 'Ryan', 'Cynthia', 'Jacob', 'Kathleen', 'Gary', 'Amy',
    'Nicholas', 'Shirley', 'Eric', 'Angela', 'Jonathan', 'Helen', 'Stephen', 'Anna',
    'Larry', 'Brenda', 'Justin', 'Pamela', 'Scott', 'Nicole', 'Brandon', 'Emma',
    'Benjamin', 'Samantha', 'Samuel', 'Katherine', 'Gregory', 'Christine', 'Frank', 'Debra',
    'Alexander', 'Rachel', 'Raymond', 'Catherine', 'Patrick', 'Carolyn', 'Jack', 'Janet',
    'Dennis', 'Ruth', 'Jerry', 'Maria', 'Tyler', 'Heather', 'Aaron', 'Diane',
    'Henry', 'Virginia', 'Douglas', 'Julie', 'Jose', 'Joyce', 'Peter', 'Victoria',
    'Adam', 'Olivia', 'Nathan', 'Kelly', 'Zachary', 'Christina', 'Walter', 'Lauren',
    'Kyle', 'Joan', 'Harold', 'Evelyn', 'Carl', 'Judith', 'Arthur', 'Andrea',
    'Gerald', 'Hannah', 'Roger', 'Megan', 'Keith', 'Cheryl', 'Jeremy', 'Jacqueline',
    'Terry', 'Martha', 'Lawrence', 'Gloria', 'Sean', 'Teresa', 'Christian', 'Ann',
    'Ethan', 'Sara', 'Austin', 'Madison', 'Joe', 'Frances', 'Albert', 'Kathryn',
    'Jesse', 'Janice', 'Willie', 'Jean', 'Billy', 'Abigail', 'Bryan', 'Alice',
    'Bruce', 'Judy', 'Jordan', 'Sophia', 'Dylan', 'Grace', 'Noah', 'Denise',
    'Alan', 'Amber', 'Ralph', 'Doris', 'Gabriel', 'Marilyn', 'Logan', 'Danielle',
    'Wayne', 'Beverly', 'Vincent', 'Isabella', 'Eugene', 'Theresa', 'Randy', 'Diana',
    'Harry', 'Natalie', 'Philip', 'Brittany', 'Louis', 'Charlotte', 'Bobby', 'Marie',
    'Johnny', 'Kayla', 'Mason', 'Alexis', 'Eduardo', 'Lori',
]
LAST_NAMES = [
    'Smith', 'Johnson', 'Williams', 'Brown', 'Jones', 'Garcia', 'Miller', 'Davis',
    'Rodriguez', 'Martinez', 'Hernandez', 'Lopez', 'Gonzalez', 'Wilson', 'Anderson',
    'Thomas', 'Taylor', 'Moore', 'Jackson', 'Martin', 'Lee', 'Perez', 'Thompson',
    'White', 'Harris', 'Sanchez', 'Clark', 'Ramirez', 'Lewis', 'Robinson', 'Walker',
    'Young', 'Allen', 'King', 'Wright', 'Scott', 'Torres', 'Nguyen', 'Hill',
    'Flores', 'Green', 'Adams', 'Nelson', 'Baker', 'Hall', 'Rivera', 'Campbell',
    'Mitchell', 'Carter', 'Roberts', 'Gomez', 'Phillips', 'Evans', 'Turner', 'Diaz',
    'Parker', 'Cruz', 'Edwards', 'Collins', 'Reyes', 'Stewart', 'Morris', 'Morales',
    'Murphy', 'Cook', 'Rogers', 'Gutierrez', 'Ortiz', 'Morgan', 'Cooper', 'Peterson',
    'Bailey', 'Reed', 'Kelly', 'Howard', 'Ramos', 'Kim', 'Cox', 'Ward',
    'Richardson', 'Watson', 'Brooks', 'Chavez', 'Wood', 'James', 'Bennett', 'Gray',
    'Mendoza', 'Ruiz', 'Hughes', 'Price', 'Alvarez', 'Castillo', 'Sanders', 'Patel',
    'Myers', 'Long', 'Ross', 'Foster', 'Jimenez', 'Powell', 'Jenkins', 'Perry',
    'Russell', 'Sullivan', 'Bell', 'Coleman', 'Butler', 'Henderson', 'Barnes', 'Gonzales',
    'Fisher', 'Vasquez', 'Simmons', 'Romero', 'Jordan', 'Patterson', 'Alexander', 'Hamilton',
    'Graham', 'Reynolds', 'Griffin', 'Wallace', 'Moreno', 'West', 'Cole', 'Hayes',
    'Bryant', 'Herrera', 'Gibson', 'Ellis', 'Tran', 'Medina', 'Aguilar', 'Stevens',
    'Murray', 'Ford', 'Castro', 'Marshall', 'Owens', 'Harrison', 'Fernandez', 'Mcdonald',
    'Woods', 'Washington', 'Kennedy', 'Wells', 'Vargas', 'Henry', 'Chen', 'Freeman',
    'Webb', 'Tucker', 'Guzman', 'Burns', 'Crawford', 'Olson', 'Simpson', 'Porter',
    'Hunter', 'Gordon', 'Mendez', 'Silva', 'Shaw', 'Snyder', 'Mills', 'Pearson',
]

# ---- fetch/XHR hooks -> window.__verifyLog -------------------------------------------------------------
INIT_JS = r"""
(function () {
  window.__verifyLog = window.__verifyLog || [];
  function cap(txt) {
    try {
      if (!txt || txt.indexOf('VerifyCode') === -1) return;
      var j = JSON.parse(txt), r = j && (j.Result || j.result);
      if (r && (r.VerifyCode || r.verifyCode)) window.__verifyLog.push({code: r.VerifyCode || r.verifyCode, ok: r.VerifyResult === true, t: Date.now()});
    } catch (e) {}
  }
  var of = window.fetch;
  if (of) window.fetch = function () { return of.apply(this, arguments).then(function (res) { try { res.clone().text().then(cap); } catch (e) {} return res; }); };
  var os = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function () { var s = this; this.addEventListener('load', function () { try { if (s.responseType === '' || s.responseType === 'text') cap(s.responseText); } catch (e) {} }); return os.apply(this, arguments); };
  function track() { var p = document.querySelector('#aliyunCaptcha-puzzle'); if (p) window.__lastPieceX = p.getBoundingClientRect().x; requestAnimationFrame(track); }
  requestAnimationFrame(track);
})();
"""

# ---- captcha verify hook (codes AND __verifyParam on T001/T006) -----------------------------------------
VERIFY_HOOK = r"""
(function () {
  var SCENE = __SCENE__;
  var PASS_CODES = ['T001', 'T006'];
  function b64(s) { try { return btoa(unescape(encodeURIComponent(s))); } catch (e) { return null; } }
  function capture(txt) {
    try {
      if (!txt || (txt.indexOf('securityToken') === -1 && txt.indexOf('VerifyCode') === -1)) return;
      var j = JSON.parse(txt);
      var r = j && (j.Result || j.result);
      if (!r) return;
      var code = r.VerifyCode || r.verifyCode || '';
      if (code) { (window.__verifyLog = window.__verifyLog || []).push({code: code, ok: r.VerifyResult === true}); }
      if (!r.securityToken) return;
      if (r.VerifyResult === true || PASS_CODES.indexOf(code) !== -1) {
        window.__verifyResp = r;
        var scene = (window.__aliyunCaptchaOptions && window.__aliyunCaptchaOptions.SceneId) || SCENE;
        if (!scene || !r.certifyId) return;
        window.__verifyParam = b64(JSON.stringify({
          certifyId: r.certifyId, sceneId: scene, isSign: true, securityToken: r.securityToken
        }));
      }
    } catch (e) {}
  }
  var of = window.fetch;
  if (of) {
    window.fetch = function () {
      return of.apply(this, arguments).then(function (res) {
        try { res.clone().text().then(capture).catch(function () {}); } catch (e) {}
        return res;
      });
    };
  }
  var ox = XMLHttpRequest.prototype.open;
  var os = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function () { this.__u = arguments[1]; return ox.apply(this, arguments); };
  XMLHttpRequest.prototype.send = function () {
    var self = this;
    this.addEventListener('load', function () {
      try { if (self.responseType === '' || self.responseType === 'text') capture(self.responseText); } catch (e) {}
    });
    return os.apply(this, arguments);
  };
})();
""".replace('__SCENE__', json.dumps(SIGNUP_CAPTCHA_SCENE))

# ---- captcha options hook (captures the real SceneId) ---------------------------------------------------
OPTIONS_HOOK = r"""
(function () {
  var current = window.initAliyunCaptcha;
  function wrap(fn) {
    return function (opts) {
      try {
        if (opts && (opts.SceneId || opts.sceneId)) {
          window.__aliyunCaptchaOptions = {
            SceneId: opts.SceneId || opts.sceneId,
            prefix: opts.prefix || opts.Prefix || ''
          };
        }
      } catch (e) {}
      return fn.apply(this, arguments);
    };
  }
  try {
    Object.defineProperty(window, 'initAliyunCaptcha', {
      configurable: true,
      get: function () { return current; },
      set: function (fn) {
        current = typeof fn === 'function' ? wrap(fn) : fn;
      }
    });
  } catch (e) {}
})();
"""

SELECTORS = {
    'continue_with_email': 'button:has-text("Continue with Email")',
    'email_input': 'input[name="email"]',
    'password_input': 'input[type="password"]',
    'create_account_button': 'button:has-text("Create Account")',
    'signin_button': 'button:has-text("Sign in")',
}

# Puzzle signature polled every 2s while a card is pending: any change = the hole was re-randomized.
# Puzzle signature polled every 2s while a card is pending: any change = the hole
# was re-randomized (or the site swapped the puzzle). Fingerprint the PIXELS, not
# the URL: Aliyun can serve a refreshed puzzle from an identical URL, so a
# src-tail fingerprint never fired and a user solved an 8-minute-old picture
# that was no longer on the page (drag landed perfectly -> F015). A 16x16
# grayscale sample of the bg hashed to a string catches every refresh.
# Puzzle signature polled every 2s while a card is pending: a change = the hole
# was re-randomized / the site swapped the puzzle. Hash the DECODED BYTES of
# the src, not canvas pixels: getImageData on Aliyun's animated (transform-
# composited) widget is non-deterministic and cycled 3-4 hashes on a byte-
# identical image (library_id unchanged) — churning a new card every 2s and
# resetting the user's drag. src.length + a rolling hash over the src string
# is deterministic and catches any real change of image.
SIG_JS = """() => { const bg=document.querySelector('#aliyunCaptcha-img'); const p=document.querySelector('#aliyunCaptcha-puzzle');
  const slider=document.querySelector('#aliyunCaptcha-sliding-slider');
  const fh=(img)=>{ if(!img||!img.src) return null; const s=img.src; let h=5381;
    for(let i=0;i<s.length;i+=97){ h=((h^s.charCodeAt(i))*33)>>>0; } return s.length+':'+h.toString(36); };
  return {bg: fh(bg), piece: fh(p), pieceSrcLen: p&&p.src? p.src.length:0,
          slider: !!slider&&slider.offsetParent!==null, widget: !!document.querySelector('[id^="aliyunCaptcha"]')}; }"""

_PAGE_POST_JS = """
    async (a) => {
        try {
            const r = await fetch(a.path, {
                method: 'POST',
                headers: Object.assign({'Content-Type': 'application/json'}, a.headers || {}),
                body: JSON.stringify(a.body),
            });
            let t = '';
            try { t = await r.text(); } catch (e) {}
            return { status: r.status, body: t, url: r.url };
        } catch (e) { return { status: -1, body: String(e) }; }
    }
"""


# ---- logging / atomic files ---------------------------------------------------------------------------
_LOG_LOCK = threading.Lock()
_SECRETS = []   # values that must never reach the log or the UI


def remember_secret(v):
    if v and len(v) >= 8:
        _SECRETS.append(v)


def scrub(s):
    s = str(s)
    for v in _SECRETS:
        s = s.replace(v, '***')
    return s


def log(event, **kw):
    kw.update(event=event, ts=time.strftime('%Y-%m-%d %H:%M:%S'))
    line = scrub(json.dumps(kw, default=str))
    with _LOG_LOCK:
        with open(LOG_PATH, 'a') as f:
            f.write(line + '\n')
    print(line, flush=True)


_ATOMIC_LOCK = threading.Lock()


def atomic_write(path, data):
    # The tmp name was path.tmp.<pid>: the SAME name for every thread of the
    # process, so two threads writing state.json raced — the first os.replace
    # moved the file and the second crashed (FileNotFoundError .tmp.73086),
    # killing the service. Serialise per path and make the tmp name unique.
    tmp = f'{path}.tmp.{os.getpid()}.{threading.get_ident():x}'
    with _ATOMIC_LOCK:
        with open(tmp, 'w') as f:
            f.write(data)
        os.replace(tmp, path)


def atomic_json(path, obj):
    atomic_write(path, json.dumps(obj, indent=1))


# ---- pure helpers (unit-tested in test_dx.py) ----------------------------------------------------------
def piece_center_screen(piece_bytes, geo):
    """Piece centre in css px relative to the bg's left edge (oracle_test.py verbatim)."""
    pz = Image.open(io.BytesIO(piece_bytes)).convert('RGBA')
    bb = pz.getbbox() or (0, 0, pz.width, pz.height)
    return float(geo['left']) + ((bb[0] + bb[2]) / 2.0) * (geo['pw'] / pz.width)


def piece_crop(piece_bytes, geo):
    """The REAL piece inside the full-height strip, in css px of the page:
    {x, y, w, h}. Aliyun's #aliyunCaptcha-puzzle is the whole 300px-tall canvas
    with the piece riding inside it; the UI must draw only the piece, at its
    true row, or it shows a 720px-tall ghost with the piece in the wrong place."""
    pz = Image.open(io.BytesIO(piece_bytes)).convert('RGBA')
    # getbbox() uses alpha>0, which includes the 1px anti-aliased fringe and
    # made the crop 1-2px larger than the truly opaque piece (crop y=105 vs
    # opaque y=106; h=34 vs 32). Threshold at 128 so the wrapper IS the piece,
    # pixel-exact — at 1:1 a 1px offset is a visible misplacement.
    # PIL only (no numpy): the solver must not gain a dependency for this.
    bb = pz.getchannel('A').point(lambda a: 255 if a > 128 else 0).getbbox() \
        or pz.getbbox() or (0, 0, pz.width, pz.height)
    sx = float(geo['pw']) / pz.width
    sy = float(geo['ph']) / pz.height
    return {'x': float(geo['left']) + bb[0] * sx, 'y': float(geo['top']) + bb[1] * sy,
            'w': (bb[2] - bb[0]) * sx, 'h': (bb[3] - bb[1]) * sy}


def dx_for(hole_pct, bgw, piece_bytes, geo):
    """css px the piece must move so its centre lands at hole_pct (% of bg width)."""
    return hole_pct / 100.0 * bgw - piece_center_screen(piece_bytes, geo)


def clamp_dx(dx, geo):
    """Physical track: the piece cannot leave the bg on either side."""
    lo, hi = -float(geo['left']), float(geo['bgw'] - geo['pw'] - geo['left'])
    return max(lo, min(hi, float(dx)))


def make_password(n=16):
    """n chars from letters+digits+symbols with at least one digit, one upper and one
    lower case, shuffled. z.ai rejects a password without a digit (PASSWORD_TOO_WEAK
    '密码需包含数字'). Plain random.choices over the 68-char alphabet yields no digit
    7.8% of the time — that threw away 2 human solves on 2026-12-02."""
    required = [random.choice(string.digits), random.choice(string.ascii_uppercase), random.choice(string.ascii_lowercase)]
    rest = random.choices(string.ascii_letters + string.digits + '!@#$%*', k=max(0, n - len(required)))
    chars = required + rest
    random.shuffle(chars)
    return ''.join(chars)


def new_identity(domain):
    """Fresh catch-all address + password + name for one signup identity."""
    local = 'zai' + ''.join(random.choices(string.ascii_lowercase + string.digits, k=10))
    email = f'{local}@{domain}'
    password = make_password(16)
    name = f'{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}'
    return {'email': email, 'password': password, 'name': name}


class Pacer:
    """finish_signup pacing per exit: >= gap seconds between finishes AND <= per_hour in any rolling hour.
    WARP exits are keyed by their PUBLIC IPv4 (many socks ports share ~3 IPv4s); psiphon/webshare by ledger key."""

    def __init__(self, gap=FINISH_GAP, per_hour=FINISH_PER_HOUR, clock=None):
        self.gap, self.per_hour, self.clock = gap, per_hour, (clock or time.time)
        self.events = {}   # key -> [ts, ...] (last hour)

    def record(self, key, ts=None):
        ts = ts if ts is not None else self.clock()
        ev = self.events.setdefault(key, []).copy()
        ev.append(ts)
        self.events[key] = [t for t in ev if ts - t < 3600]
        return ts

    def eligible_at(self, key, ts=None):
        """Earliest time a finish on `key` is allowed."""
        ts = ts if ts is not None else self.clock()
        ev = sorted(t for t in self.events.get(key, []) if ts - t < 3600)
        if len(ev) >= self.per_hour:
            ts = max(ts, ev[0] + 3600)       # the oldest call has to leave the window
            ev = [t for t in ev if ts - t < 3600]
        last = ev[-1] if ev else None
        return ts if last is None else max(ts, last + self.gap)

    def ok(self, key, ts=None):
        return self.eligible_at(key, ts) <= (ts if ts is not None else self.clock())


# ---- exits ---------------------------------------------------------------------------------------------
def enumerate_exits(ledger, probe=True):
    """Usable exits from the gateway's exits.json snapshot.

    Reading the snapshot, alias-aware ledger filtering and the optional probe
    live in the stdlib-only host adapter; the gateway writes the snapshot from
    its connected VPN exits / proxy pool before every start.
    """
    return host.enumerate_exits(ledger, probe)


def public_ipv4(proxy_url, kind):
    """The exit's public IPv4, probed through the proxy by host."""
    return host.public_ipv4(proxy_url, kind)


# ---- mail (verification link from the inbox) -----------------------------------------------------------
def mail_config():
    """(domains, inbox_url, inbox_secret) from the gateway's mail_config.json.

    Every routing-confirmed domain (the gateway's rotate list) is used,
    falling back to the active domain."""
    return host.mail_config()


def verification_link(inbox_url, secret, email):
    url = inbox_url + '?to=' + urllib.parse.quote(email, safe='') + '&k=' + urllib.parse.quote(secret, safe='')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=15) as r:
        j = json.load(r)
    link = j.get('link') if isinstance(j, dict) else None
    if not link:
        return None
    m = re.search(r'[?&]token=([^&\s"\'<>]+)', link)
    return m.group(1) if m else None


def poll_verify_token(inbox_url, secret, email, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            tok = verification_link(inbox_url, secret, email)
            if tok:
                return tok
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)
    return None


# Chromium network errors that blame the EXIT, not the page: a proxy that
# cannot carry TLS (interception, dead tunnel) will fail every browser we put
# behind it, so the exit is retired instead of retried.
_EXIT_FAULTS = (
    ('ERR_CERT_AUTHORITY_INVALID', 'exit intercepts TLS (untrusted certificate)'),
    ('ERR_CERT_', 'exit intercepts TLS (certificate error)'),
    ('ERR_TUNNEL_CONNECTION_FAILED', 'exit cannot tunnel to the target'),
    ('ERR_PROXY_CONNECTION_FAILED', 'exit refused the connection'),
    ('ERR_EMPTY_RESPONSE', 'exit returned an empty response'),
    ('ERR_CONNECTION_', 'exit connection failed'),
)


def exit_fault(error):
    """The exit-blaming reason for a browser error, or None when it is not the exit's fault."""
    text = str(error or '')
    for needle, reason in _EXIT_FAULTS:
        if needle in text:
            return reason
    return None


def _post_through(proxy_url, kind, path, payload, headers=None, cookie_jar=None):
    """POST to chat.z.ai via the chosen exit (curl). Returns (status, body).

    cookie_jar: when given, curl writes the reply's Set-Cookie values there
    (Netscape jar format) so the caller can keep the session grant.
    """
    import tempfile
    flag = '--socks5-hostname' if kind == 'socks' else '-x'
    target = f'127.0.0.1:{proxy_url.rsplit(":", 1)[-1]}' if kind == 'socks' else proxy_url
    hdr = {'Content-Type': 'application/json'}
    hdr.update(headers or {})
    with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, dir=HERE) as f:
        json.dump(payload, f)
        body_path = f.name
    cmd = ['curl', '-s', '-m', '30', '-w', '\nHTTP:%{http_code}', flag, target,
           '-X', 'POST', 'https://chat.z.ai' + path, '-H', 'Content-Type: application/json',
           '--data-binary', '@' + body_path]
    if cookie_jar:
        cmd += ['-c', cookie_jar]
    for k, v in hdr.items():
        if k.lower() != 'content-type':
            cmd += ['-H', f'{k}: {v}']
    r = subprocess.run(cmd, capture_output=True, text=True)
    os.unlink(body_path)
    out = r.stdout
    body, marker, code = out.rpartition('\nHTTP:')
    if not marker:
        return -1, out
    try:
        code = int(code.strip())
    except ValueError:
        code = -1
    return code, body


def read_cookie_jar(path, name):
    """One cookie value from a curl Netscape jar ('' when absent)."""
    try:
        for line in open(path, encoding='utf-8', errors='replace'):
            if line.startswith('#') and not line.startswith('#HttpOnly_'):
                continue
            fields = line.rstrip('\n').split('\t')
            if len(fields) >= 7 and fields[5] == name:
                return fields[6]
    except OSError:
        pass
    return ''


def _lib_call(fn, *a, **kw):
    """PuzzleLibrary write with OSError backoff (atomic os.replace inside; shared with the production loop)."""
    for i in range(3):
        try:
            return fn(*a, **kw)
        except OSError:
            if i == 2:
                raise
            time.sleep(1)


def session_token_from_body(body):
    """The session token the SPA would store, from a signin response body.

    The captured successful trace proved the authorize Bearer is EXACTLY
    data.token (byte-for-byte), so that path is first; the others are tolerated
    shapes from older builds.
    """
    try:
        b = json.loads(body) if isinstance(body, str) else (body or {})
    except Exception:  # noqa: BLE001
        return ''
    for path in (('data', 'token'), ('token',), ('data', 'user', 'token'), ('user', 'token')):
        v = b
        for k in path:
            v = v.get(k) if isinstance(v, dict) else None
        if isinstance(v, str) and v:
            return v
    return ''


def oauth_form_from_url(vurl):
    """The authorize POST fields, parsed from the gateway's verification URL."""
    import urllib.parse as _up
    q = _up.parse_qs(_up.urlsplit(vurl).query)
    if not (q.get('client_id') and q.get('redirect_uri') and q.get('state')):
        return {}
    return {'client_id': q['client_id'][0], 'redirect_uri': q['redirect_uri'][0],
            'state': q['state'][0], 'response_type': (q.get('response_type') or ['code'])[0],
            'action': 'approve'}


def _signup_payload(name, email, password, captcha_param):
    """JSON body for POST /api/v1/auths/signup."""
    return {
        'name': name,
        'email': email,
        'password': password,
        'profile_image_url': AVATAR_DATA_URI,
        'sso_redirect': None,
        'captcha_verify_param': captcha_param,
    }


def rate_limit_detail(body):
    """(retry_after_seconds, scope) from a SIGNUP_RATE_LIMITED reply, else (None, '').

    The body carries the whole story:
    {"detail":{"code":"SIGNUP_RATE_LIMITED","retriable":true,
     "retry_after_seconds":36505,"scope":"signup:ip","message":"…"}}
    Tolerates the detail nested under data and JSON-escaped bodies."""
    try:
        j = json.loads(body) if isinstance(body, str) else (body or {})
    except Exception:  # noqa: BLE001
        return None, ''
    if not isinstance(j, dict):
        return None, ''
    det = j.get('detail')
    if not isinstance(det, dict):
        data = j.get('data')
        det = data.get('detail') if isinstance(data, dict) else None
    if not isinstance(det, dict) or det.get('code') != 'SIGNUP_RATE_LIMITED':
        return None, ''
    try:
        retry_after = int(det.get('retry_after_seconds') or 0)
    except (TypeError, ValueError):
        retry_after = 0
    return (retry_after or None), str(det.get('scope') or '')


def signup_error_kind(status, body):
    """Classify a finish_signup/signup reply: 'ip_limited' | 'email_cooldown' | None (+ retry_after seconds).
    The per-email limiter message is Chinese ('此邮箱'); tolerate JSON-escaped (\\uXXXX) bodies too."""
    b = body or ''
    if 'SIGNUP_RATE_LIMITED' in b:
        retry_after, _scope = rate_limit_detail(b)
        if retry_after is None:
            m = re.search(r'retry_after_seconds["\':\s]+(\d+)', b)
            retry_after = int(m.group(1)) if m else None
        return 'ip_limited', retry_after
    try:
        b_decoded = json.dumps(json.loads(b), ensure_ascii=False) if b.startswith('{') else b
    except Exception:  # noqa: BLE001
        b_decoded = b
    if '此邮箱' in b_decoded:
        return 'email_cooldown', None
    return None, None


# ---- app state ----------------------------------------------------------------------------------------
class App(threading.Thread):
    """SessionManager: owns the Puppet threads, the finish queue and the state snapshot."""

    def __init__(self):
        super().__init__(daemon=True)
        self.lock = threading.RLock()
        self.puppets = {}            # sid -> Puppet
        self.pool_cap = POOL_CAP
        self.dry_run = DRY_RUN
        self._rp = None
        self.finish_q = self._load_finish_q()
        self._adopt_orphaned_consents()
        self._reconcile_recovery()
        self.pacer = Pacer()
        self.stats = {'solved': 0, 'wrong': 0, 'env_fails': 0, 'passed': 0, 'banked': 0, 'finished': 0,
                      'finish_429': 0, 'respawns': 0, 'spawn_fail': 0, 'mail_fail': 0}
        self.ledger = self._load_ledger()
        self.exits_cache = ([], set(), 0.0)
        self.history = []
        self.sids = 0
        self._activated_cache = (0.0, set())  # emails in the gateway pool, cached (activator GET polls 1/s)
        # ONE consent at a time. The gateway keeps a SINGLE CLI device flow and
        # login/start is idempotent: every window that starts while one is
        # pending receives the SAME verification_url, and the approved code is
        # single-use. Ten parallel windows therefore produced ONE account and
        # nine page-title successes that never reached the pool (measured
        # 2026-12-09: 28 "activated", 9 in the pool). Serializing the flow is
        # what gives each window its own account.
        self.consent_lock = threading.Lock()
        # Lazy solve pool: puppets are only spawned while the UI's "live puzzles"
        # tab is open (POST /api/view). Activators are independent of this.
        self.view_paused = True
        self.stop_evt = threading.Event()
        self.lib = PuzzleLibrary(LIB)
        self.finisher = None
        os.makedirs(HERE, exist_ok=True)
        self.domains, self.inbox_url, self.inbox_secret = mail_config()
        self._dom_rr = 0
        remember_secret(self.inbox_secret)
        self.ipv4_cache = {}   # warp ledger key -> public IPv4 (probed once per port)
        self.pending_excludes = set()

    def next_domain(self) -> str:
        """Round-robin over the routing-confirmed mail domains, so signups do
        not concentrate on one domain. Single-domain configs return that one."""
        with self.lock:
            d = self.domains[self._dom_rr % len(self.domains)]
            self._dom_rr += 1
            return d

    # -- persistence
    def _load_ledger(self):
        """The OWN ledger (exit-ledger.json): the only place this service's finish
        blocks and uses live. A missing/unreadable file starts empty.

        Blocks learned the hard way must survive restarts: a 429 on an exit must
        never come back 'clean' after a restart.
        """
        try:
            d = json.load(open(OWN_LEDGER))
            if isinstance(d, dict) and 'blocked' in d:
                d.setdefault('uses', {})
                return d
        except Exception:  # noqa: BLE001
            pass
        return {'blocked': {}, 'uses': {}}

    def _load_finish_q(self):
        try:
            return json.load(open(FINISH_Q_PATH)).get('queue', [])
        except Exception:  # noqa: BLE001
            return []

    def in_pool(self, email):
        """Step 7 of the chain — the ONLY definition of 'created': the email is listed
        by GET /admin/accounts, read with the gateway's internal token. Unknown on
        error -> False (retry later)."""
        try:
            d = self._rp_module().api('/admin/accounts', timeout=20)
            accounts = d.get('accounts', []) if isinstance(d, dict) else d
            return any(str(a.get('email', '')).lower() == email.lower() for a in accounts)
        except Exception as e:  # noqa: BLE001
            log('in_pool_check_error', email=email, error=f'{type(e).__name__}: {str(e)[:100]}')
            return False

    def _adopt_orphaned_consents(self):
        """A row left in 'consenting' by a DEAD process has no worker thread and is
        excluded from the due list — it would sit forever. On startup every such row
        goes back to finished_needs_consent so the finisher re-checks in_pool() and
        either removes it (already landed) or re-runs consent. Idempotent."""
        n = 0
        for r in self.finish_q:
            if r.get('state') == 'consenting':
                r['state'] = 'finished_needs_consent'
                r['not_before'] = 0.0
                n += 1
        if n:
            log('orphaned_consents_adopted', count=n)

    def _rp_module(self):
        """The host adapter: consent() and the gateway pool reader."""
        return host

    def _pool_emails(self):
        """Lowercased emails currently listed by GET /admin/accounts, or None if the
        pool could not be read. None is NOT 'empty': an unreadable pool must abort the
        reconcile (an empty set looks like 'nothing is done yet' and would re-queue
        every already-landed account — this happened live on 2026-12-02 00:21)."""
        try:
            d = self._rp_module().api('/admin/accounts', timeout=30)
            accounts = d.get('accounts', []) if isinstance(d, dict) else d
            emails = {str(a.get('email', '')).lower() for a in accounts}
            return emails or None       # an empty pool is not a usable truth source either
        except Exception as e:  # noqa: BLE001
            log('pool_emails_error', error=f'{type(e).__name__}: {str(e)[:100]}')
            return None

    def _activated_emails_blocking(self):
        """Emails LISTED BY the gateway pool (= the account really exists). None on error.

        Pool membership is the definition of ACTIVATED — a plan is granted
        asynchronously 0–25 min later, so `has_plan` is the wrong signal: it hid
        nothing for the first half hour and never hid an account whose consent
        silently failed. Step 7 of the global rule is the pool."""
        try:
            d = self._rp_module().api('/admin/accounts', timeout=20)
            arr = d.get('accounts', []) if isinstance(d, dict) else d
            return {str(a.get('email', '')).lower() for a in arr}
        except Exception as e:  # noqa: BLE001
            log('activated_emails_error', error=f'{type(e).__name__}: {str(e)[:80]}')
            return None

    def activated_emails(self):
        """Cached set of emails already in the gateway pool. The read of
        /admin/accounts runs in a background thread when stale, so /api/state
        (polled every 1s) never blocks on the gateway. This is the link between
        the solver and accounts activated OUTSIDE it (e.g. the manual window), so
        they stop showing as 'needs activation'."""
        with self.lock:
            at, s = getattr(self, '_activated_cache', (0.0, set()))
        if time.time() - at > 30 and not getattr(self, '_activated_refreshing', False):
            self._activated_refreshing = True
            def _go():
                try:
                    s2 = self._activated_emails_blocking()
                    log('activated_refresh', n=(len(s2) if s2 is not None else -1))
                    if s2 is not None:
                        with self.lock:
                            self._activated_cache = (time.time(), s2)
                finally:
                    self._activated_refreshing = False
            threading.Thread(target=_go, daemon=True, name='activated-refresh').start()
        return s

    def wait_in_pool(self, email, timeout=90.0):
        """Block until the email is listed by the gateway, or the timeout.

        The page title is NOT proof: a shared device flow answers
        'Authorization Successful' for every approver while only one code is
        usable. Only `GET /admin/accounts` decides that the account exists."""
        want = email.strip().lower()
        t0 = time.time()
        while time.time() - t0 < timeout:
            pool = self._pool_emails()
            if pool and want in pool:
                with self.lock:
                    self._activated_cache = (time.time(), set(pool))
                return True
            time.sleep(2.0)
        return False

    def mark_in_pool(self, email):
        """The account is confirmed in the gateway: drop its rows from the queue.

        Step 7 (the pool) is the one lawful removal — the same rule the finisher
        uses. Removing here keeps the finish table honest the moment a manual
        activation lands instead of waiting for a plan."""
        want = email.strip().lower()
        with self.lock:
            keep = [r for r in self.finish_q if str(r.get('email', '')).strip().lower() != want]
            removed = len(self.finish_q) - len(keep)
            if removed:
                self.finish_q[:] = keep
                self.stats['finished'] = self.stats.get('finished', 0) + removed
                self.save_finish_q()
            pool = set(getattr(self, '_activated_cache', (0.0, set()))[1])
            pool.add(want)
            self._activated_cache = (time.time(), pool)
        if removed:
            self.push_history({'ts': time.time(), 'email': want, 'event': 'in_pool'})
        return removed

    def _reconcile_recovery(self):
        """SAFETY NET. recovery.txt is the durable record of every account that
        passed its captcha and signed up (email:pw:verify-token:...). It was
        write-only: if finish_q.json was lost or corrupted, every account in it
        was orphaned — a human solve wasted. On startup, re-queue any recovery
        row whose verify token is still live and which is not already finished
        (in accounts.txt) or already queued. Idempotent."""
        try:
            queued = {r['email'].strip().lower() for r in self.finish_q}
            # step 7 is the ONLY truth: anything already listed by the gateway is done,
            # however it got there (finisher, by hand, by the production worker). The
            # accounts.txt check alone would re-queue accounts landed by hand and burn
            # their spent verify tokens into 400 loops — caught on a live dry run.
            in_pool = self._pool_emails()
            if in_pool is None:
                log('recovery_reconcile_aborted', reason='pool unreadable - refusing to guess what is done')
                return
            chat = {}   # email -> chat token, for accounts that finished but never reached the pool
            if os.path.exists(ACCOUNTS):
                for l in open(ACCOUNTS):
                    parts = l.strip().split(':', 2)
                    if len(parts) == 3:
                        chat[parts[0].strip().lower()] = parts[2].strip()
            added = 0
            # (a) finished (has a chat token) but NOT in the pool -> only consent is missing
            for email, tok in chat.items():
                if email in queued or email in in_pool:
                    continue
                self.finish_q.append({'email': email, 'password': '', 'name': self._name_from_log(email) or email.split('@')[0],
                                     'token': '', 'chat_token': tok, 'not_before': 0.0, 'attempts': 0,
                                     'queued_at': time.time(), 'enqueued_at': time.time(),
                                     'state': 'finished_needs_consent', 'failed_exits': []})
                queued.add(email); added += 1
            # (b) signed up (verify token) but never finished -> needs a finish
            for l in (open(RECOVERY) if os.path.exists(RECOVERY) else []):
                parts = l.rstrip('\n').split(':', 3)
                if len(parts) < 3:
                    continue
                email, pw, tok = parts[0].strip().lower(), parts[1], parts[2].strip()
                if not tok.startswith('verify-') or email in chat or email in queued or email in in_pool:
                    continue
                name = self._name_from_log(email) or email.split('@')[0]
                self.finish_q.append({'email': email, 'password': pw, 'name': name, 'token': tok,
                                     'not_before': 0.0, 'attempts': 0, 'queued_at': time.time(),
                                     'enqueued_at': time.time(), 'state': 'reconciled', 'failed_exits': []})
                queued.add(email); added += 1
            if added:
                log('recovery_reconciled', added=added, queue=len(self.finish_q))
        except Exception as e:  # noqa: BLE001
            log('recovery_reconcile_error', error=f'{type(e).__name__}: {str(e)[:120]}')

    def _name_from_log(self, email):
        try:
            with open(LOG_PATH) as f:
                for l in f:
                    if email in l and '"name"' in l:
                        import re as _re
                        m = _re.search(r'"name": "([^"]+)"', l)
                        if m:
                            return m.group(1)
        except Exception:  # noqa: BLE001
            pass
        return None

    def save_finish_q(self):
        with self.lock:
            atomic_json(FINISH_Q_PATH, {'queue': self.finish_q})

    def ledger_block(self, key, hours, reason):
        with self.lock:
            self.ledger.setdefault('blocked', {})[key] = {'until': time.time() + hours * 3600, 'reason': reason[:120]}
            atomic_json(OWN_LEDGER, self.ledger)

    def ledger_success(self, key):
        with self.lock:
            u = self.ledger.setdefault('uses', {}).setdefault(key, {'n': 0, 'last': 0})
            u['n'] += 1
            u['last'] = time.time()
            atomic_json(OWN_LEDGER, self.ledger)

    def exits(self):
        """Cached ~30s: (usable exits, blocked keys)."""
        with self.lock:
            ex, blocked, at = self.exits_cache
        if time.time() - at > 30:
            ex, blocked = enumerate_exits(self.ledger)
            with self.lock:
                self.exits_cache = (ex, blocked, time.time())
        return ex, blocked

    def pick_exit(self, exclude=()):
        """Least-recently-used exit, captcha tier order (psiphon > webshare > WARP)."""
        ex, _ = self.exits()
        busy = {p.exit['key'] for p in list(self.puppets.values()) if p.exit}
        with self.lock:
            uses = self.ledger.get('uses') or {}
        cand = [e for e in ex if e['key'] not in busy and e['key'] not in exclude]
        if not cand:
            cand = [e for e in ex if e['key'] not in exclude] or ex
        if not cand:
            return None

        def rank(e):
            u = uses.get(e['key']) or {}
            return (e['tier'], int(u.get('n') or 0), float(u.get('last') or 0), random.random())
        cand.sort(key=rank)
        return cand[0]

    def finish_key(self, exit_):
        """Pacing identity for finish_signup: the public IPv4 for WARP (probed), the ledger key otherwise."""
        if exit_['key'].startswith('warp'):
            ip = self.ipv4_cache.get(exit_['key']) or exit_.get('ipv4')
            return f'warp4:{ip}' if ip else exit_['key']
        return exit_['key']

    def pick_finish_exit(self, exclude=()):
        """A CLEAN exit for finish_signup (need not be the captcha exit), paced per finish_key.
        `exclude` = finish_keys this account already failed on; never reused for it.
        Returns (exit, finish_key) or (None, None). Tier order psiphon > webshare > WARP: the IPv4 probe
        only runs for WARP, and only for the few top-ranked ports (cached per port afterwards)."""
        ex, blocked = self.exits()
        now = time.time()
        with self.lock:
            uses = dict(self.ledger.get('uses') or {})

        def rank(e):
            u = uses.get(e['key']) or {}
            return (e['tier'], int(u.get('n') or 0), float(u.get('last') or 0), random.random())
        # BLOCKED CHECK IS NON-NEGOTIABLE. The finisher sent 2 of the user's solves
        # through psi-port47989 / 47968, both 429-blocked until 05:45 in the OWN
        # ledger — the key check below was against the shared ledger's namespace,
        # not the own one, so blocked psiphon exits looked clean. Check BOTH the
        # key and every alias of it, and skip anything blocked anywhere.
        own_blocked = {k for k, b in (self.ledger.get('blocked') or {}).items()
                       if float(b.get('until') or 0) > now}
        def is_blocked(e):
            k = e['key']
            port = e['proxy'].rsplit(':', 1)[-1]
            aliases = {k, f'psi-port{port}', f'xs:{e["proxy"]}', f'xs:http://{e["proxy"].split("//",1)[-1]}'}
            if k.startswith('psi-'):
                aliases.add(k)
            for a in aliases:
                if a in own_blocked or a in blocked:
                    return True
            return False
        ordered = sorted((e for e in ex if not is_blocked(e)), key=rank)
        if exclude:
            ordered = [e for e in ordered if self.finish_key(e) not in exclude] or ordered
        # psiphon/webshare are keyed without a probe: evaluate them all first
        for e in ordered:
            if not e['key'].startswith('warp'):
                key = self.finish_key(e)
                if not self.pacer.ok(key, now):
                    continue
                # a real POST, not a GET: socks exits 95.216.8.124 / 121.169.46.116
                # answered the GET probe then dropped the signup POST (status 0).
                st, _ = _post_through(e['proxy'], e['kind'], '/api/v1/auths/', {}, {'x-region': 'overseas'})
                if st and st > 0:
                    return e, key
                log('finish_exit_dropped_post', exit=e['label'], status=st)
        # WARP: probe a bounded number of ports for their shared public IPv4
        probed = 0
        for e in ordered:
            if not e['key'].startswith('warp'):
                continue
            if e['key'] not in self.ipv4_cache:
                if probed >= 12:
                    break
                self.ipv4_cache[e['key']] = public_ipv4(e['proxy'], e['kind'])
                probed += 1
            key = self.finish_key(e)
            if self.pacer.ok(key, now):
                return e, key
        return None, None

    def enqueue_finish(self, ident, token):
        row = {'email': ident['email'], 'password': ident['password'], 'name': ident['name'], 'token': token,
               'not_before': time.time() + 65, 'attempts': 0, 'queued_at': time.time(), 'state': 'queued'}
        with self.lock:
            remember_secret(token)
            self.finish_q.append(row)
            with open(RECOVERY, 'a') as f:
                f.write(f"{ident['email']}:{ident['password']}:{token}:signup_ok\n")
            self.stats['banked'] += 1
        self.save_finish_q()
        log('banked', email=ident['email'], name=ident['name'])

    def push_history(self, row):
        with self.lock:
            self.history = ([row] + self.history)[:30]

    def bump(self, k, n=1):
        with self.lock:
            self.stats[k] = self.stats.get(k, 0) + n

    # -- manager loop
    def spawn(self, exit_, exclude=()):
        with self.lock:
            self.sids += 1
            sid = f's{self.sids}'
            puppet = Puppet(sid, self, exit_, exclude)
            self.puppets[sid] = puppet
        puppet.start()
        return puppet

    def start_activator(self, email, password):
        """Spawn one login-mode puppet; its captcha becomes a normal card in the UI."""
        if email.lower() in self.activated_emails():
            self.act_save(email, state='ACTIVATED', note='already in gateway pool')
            return None, 'already activated (in gateway pool)'
        cap = activator_cap()
        with self.lock:
            live = sum(1 for p in self.puppets.values() if p.mode == 'login' and p.is_alive())
        if live >= cap:
            self.act_save(email, state='PENDING', note='activator cap reached')
            return None, f'activator cap reached ({cap})'
        exit_ = self.pick_exit()
        if not exit_:
            self.act_save(email, state='PENDING', note='no exit available')
            return None, 'no exit available'
        with self.lock:
            self.sids += 1
            sid = f's{self.sids}'
            puppet = Puppet(sid, self, exit_, mode='login',
                            account={'email': email, 'password': password})
            self.puppets[sid] = puppet
        self.act_save(email, state='AWAITING_CAPTCHA', sid=sid, exit=exit_.get('label'))
        puppet.start()
        return sid, exit_.get('label')

    # -- activator persistence: a queued activation is never lost on restart ----------
    def act_records(self):
        out = {}
        try:
            names = os.listdir(ACT_DIR)
        except OSError:
            names = []
        for n in names:
            if not n.endswith('.json') or n == 'cap.json':
                continue
            try:
                d = json.load(open(os.path.join(ACT_DIR, n)))
            except (OSError, ValueError):
                continue
            if d.get('email'):
                out[d['email']] = d
        return out

    def act_save(self, email, **kw):
        os.makedirs(ACT_DIR, exist_ok=True)
        p = os.path.join(ACT_DIR, email.replace('@', '_at_').replace('/', '_') + '.json')
        try:
            d = json.load(open(p))
        except (OSError, ValueError):
            d = {'email': email}
        d.update(kw)
        d['updated'] = time.time()
        atomic_json(p, d)

    def act_sync(self):
        """On start: nothing is removed. Anything that was awaiting a captcha but has
        no live puppet goes back to PENDING, and every finished row with a token is
        queued too (so a restart never loses an un-consented account)."""
        recs = self.act_records()
        live = {p.identity['email'].lower() for p in self.puppets.values()
                if p.mode == 'login' and p.is_alive() and p.identity and p.identity.get('email')}
        for email, d in recs.items():
            if d.get('state') in ('AWAITING_CAPTCHA', 'LIVE') and email.lower() not in live:
                self.act_save(email, state='PENDING')
        for r in list(self.finish_q):
            e = (r.get('email') or '').lower()
            if e and e not in recs:
                self.act_save(e, state='PENDING', source='finish_q')
        # Mark anything listed by the gateway pool (incl. accounts activated by
        # hand in the manual window) as ACTIVATED, and demote a stale ACTIVATED
        # record whose consent never created an account — the page title lied.
        activated = self._activated_emails_blocking()
        if activated is not None:
            for email, d in self.act_records().items():
                if email.lower() in activated and d.get('state') != 'ACTIVATED':
                    self.act_save(email, state='ACTIVATED', note='in gateway pool')
                elif email.lower() not in activated and d.get('state') == 'ACTIVATED':
                    self.act_save(email, state='PENDING',
                                  note='marked activated but the gateway has no account — retry')
            # A row whose account the gateway already lists is DONE (step 7): the
            # queue mirrors the pool instead of waiting for a plan or a consent
            # thread that will never run for a manually activated account.
            for r in list(self.finish_q):
                e = str(r.get('email') or '').strip().lower()
                if e and e in activated:
                    self.mark_in_pool(e)
        log('activator_sync', records=len(self.act_records()), activated=len(activated or ()))

    def run(self):
        log('service_start', port=PORT, pool_cap=self.pool_cap, dry_run=self.dry_run)
        atomic_json(OWN_LEDGER, self.ledger)
        self.finisher = Finisher(self)
        self.finisher.start()
        self.act_sync()
        self.spawn_tick()
        while not self.stop_evt.is_set():
            self.stop_evt.wait(12)
            self.spawn_tick()

    def stop(self):
        """Graceful exit: stop spawning and abandon every live puppet."""
        self.stop_evt.set()
        with self.lock:
            puppets = list(self.puppets.values())
        for puppet in puppets:
            try:
                puppet.cmd(('abandon', None, None))
            except Exception:  # noqa: BLE001
                pass

    def spawn_tick(self):
        """Keep POOL_CAP puppets alive on distinct exits; drop the dead ones.
        Paused while the UI is not on the live-puzzles tab (view_paused)."""
        with self.lock:
            alive = {sid: p for sid, p in self.puppets.items() if p.is_alive()}
            self.puppets = alive
            cap = 0 if self.view_paused else self.pool_cap
            excludes = set(getattr(self, 'pending_excludes', set()))
            # an excluded exit is skipped for ONE spawn cycle only, so it re-enters the pool later
            self.pending_excludes = set()
        need = cap - len(alive)
        if need <= 0:
            return
        for _ in range(need):
            ex = self.pick_exit(exclude=excludes)
            if not ex:
                log('no_exit', blocked=len(self.exits()[1]))
                break
            self.spawn(ex)
            excludes = set()      # only the first replacement must avoid the flagged exit
            time.sleep(2)      # stagger launches

    def snapshot(self):
        """What the UI polls: sessions + finish queue + stats + library (no secrets, no images)."""
        with self.lock:
            puppets = list(self.puppets.values())
            fq = [dict(r) for r in self.finish_q]
            stats = dict(self.stats)
            hist = list(self.history)
            cap, dry = self.pool_cap, self.dry_run
            fq_public = [{'email': r['email'], 'name': r['name'], 'not_before': r['not_before'],
                          'attempts': r.get('attempts', 0), 'queued_at': r.get('queued_at', r.get('enqueued_at', 0)),
                          'exit': r.get('exit_key'), 'state': r.get('state', 'queued')} for r in fq]
        now = time.time()
        for r in fq_public:
            r['eligible_in'] = int(max(0.0, r['not_before'] - now))
        sessions = [p.public(now) for p in puppets]
        # non-blocking: /api/state is polled every second by the UI; it must never
        # wait on the live exit probe. Serve the cached list and refresh it in a
        # background thread if stale.
        with self.lock:
            ex, blocked, at = self.exits_cache
        if time.time() - at > 30 and not getattr(self, '_exits_refreshing', False):
            self._exits_refreshing = True
            def _refresh():
                try:
                    self.exits()
                finally:
                    self._exits_refreshing = False
            threading.Thread(target=_refresh, daemon=True).start()
        activated = sorted(self.activated_emails())
        state = {'now': now, 'ver': BUILD_VER, 'pool_cap': cap, 'dry_run': dry, 'max_session_s': MAX_SESSION_S,
                 'finish_gap': FINISH_GAP, 'sessions': sessions, 'finish_q': fq_public, 'stats': stats,
                 'history': hist, 'library': PuzzleLibrary(LIB).stats(),
                 'exits': {'total': len(ex), 'blocked': len(blocked)},
                 'activated_emails': activated}
        atomic_json(STATE_PATH, state)
        return state

    # -- HTTP-facing actions
    def solve(self, sid, pid, dx):
        p = self.puppets.get(sid)
        if not p:
            return 404, {'error': 'no such session'}
        return p.submit(pid, dx)

    def skip(self, sid):
        p = self.puppets.get(sid)
        if p:
            p.cmd(('skip', None, None))

    def abandon(self, sid):
        p = self.puppets.get(sid)
        if p:
            p.cmd(('abandon', None, None))

    # -- finish signup (dry-run aware)
    LEGACY_FINISH_STATUS = (400, 404, 405, 422)   # the server does not know session_mode

    def do_finish(self, row, exit_):
        """POST verify_email then finish_signup through `exit_`.

        Returns (status, body, refresh_cookie). finish_signup is asked for a
        token_v2 web session (the mode chat.z.ai issues now) and falls back
        ONCE to the legacy route when the server answers as if it does not know
        the parameter. The `__Secure-owui_refresh` grant minted by the reply is
        kept for the consent step: it upgrades a legacy session in place
        instead of burning the account. Dry-run: pretends 200.
        """
        if self.dry_run:
            time.sleep(0.5)
            return 200, json.dumps({'user': {'token': 'dry-run'}}), ''
        # verify_email FIRST, then finish_signup — the generator worker's proven
        # sequence. finish_signup rejects an unverified
        # token with 400 'invalid verification token'; every finish in the first
        # queue failed that way. Verified live: verify_email 200 -> finish 429
        # (per-email cooldown, token ACCEPTED). The 429 no longer strands the
        # account: the token is verified, so the retry just waits it out.
        st_v, body_v = _post_through(exit_['proxy'], exit_['kind'], '/api/v1/auths/verify_email',
                                     {'username': row['name'], 'email': row['email'], 'token': row['token']},
                                     {'x-region': 'overseas'})
        if st_v not in (200, 201) and 'already' not in (body_v or '').lower():
            log('verify_email_failed', email=row['email'], status=st_v, body=str(body_v)[:120])
            return st_v, body_v, ''
        payload = {'username': row['name'], 'email': row['email'], 'token': row['token'],
                   'password': row['password'], 'profile_image_url': AVATAR_DATA_URI,
                   'sso_redirect': None}
        import tempfile
        fd, jar = tempfile.mkstemp(prefix='finish-cookie-', suffix='.jar', dir=HERE)
        os.close(fd)
        try:
            st, body = _post_through(exit_['proxy'], exit_['kind'],
                                     '/api/v1/auths/finish_signup?session_mode=token_v2', payload,
                                     # The official client posts this from the page, so the
                                     # browser supplies Origin/Referer; a bare curl POST
                                     # without them is refused as CSRF_ORIGIN_REJECTED.
                                     {'x-region': 'overseas', 'x-webui-csrf': '1',
                                      'origin': 'https://chat.z.ai',
                                      'referer': 'https://chat.z.ai/'}, cookie_jar=jar)
            grant = read_cookie_jar(jar, '__Secure-owui_refresh')
            if st in self.LEGACY_FINISH_STATUS:
                log('finish_v2_unsupported', email=row['email'], status=st)
                st, body = _post_through(exit_['proxy'], exit_['kind'],
                                         '/api/v1/auths/finish_signup', payload,
                                         {'x-region': 'overseas'}, cookie_jar=jar)
                # keep the grant captured before the retry unless it rotated
                grant = read_cookie_jar(jar, '__Secure-owui_refresh') or grant
            return st, body, grant
        finally:
            try:
                os.unlink(jar)
            except OSError:
                pass


# ---- Puppet --------------------------------------------------------------------------------------------
class Puppet(threading.Thread):
    daemon = True

    def __init__(self, sid, app, exit_, exclude=(), mode='signup', account=None):
        super().__init__(name=f'puppet-{sid}', daemon=True)
        self.sid, self.app, self.exit, self.exclude = sid, app, exit_, exclude
        self.mode = mode                 # 'signup' (create) | 'login' (activate existing)
        self.account = account or {}     # {email, password} for login mode
        self.activated = False
        self.q = queue.Queue()
        self.lock = threading.RLock()
        self.state = 'SPAWNING'
        self.pid = None            # puzzle id, bumped on every re-publish
        self.card = None           # {pid, geo, bg_url, piece_url, ...} (no bytes)
        self.identity = None          # {email,password,name} (NOT `ident`: threading.Thread owns that name)
        self.card_lock = threading.RLock()
        self.images = {}           # pid -> (bg bytes, piece bytes)
        self.images_lock = threading.RLock()
        self.born = time.time()
        self.state_history = [{'state': self.state, 'ts': self.born}]  # oldest-first, bounded
        self.wrong_drags = 0
        self.env_fails = 0
        self.signup_posted = False
        self.closed = False
        self.error = None
        self.ipv4 = None
        self._last_sig = None
        self._solver = None
        self._pw = None
        self._browser = None
        self._ctx = None
        self._page = None
        self._device_id = None
        self._signup_attempts = []  # timestamps of aborted SPA signup POSTs
        self._captured_param = None  # captcha_verify_param from the SPA's aborted signup body
        self._signin_status = None   # status of the SPA's own signin (login mode)
        self._signin_body = ''       # body of the SPA's own signin response
        self._data = None
        self._geo = None
        self._start_x = None
        self._lib = PuzzleLibrary(LIB)
        self._rp = None

    def cmd(self, c):
        if c[0] == 'abandon':
            # set immediately: the browser/setup loops check `closed` and bail,
            # instead of finishing a 40 s captcha load before honouring it
            self.closed = True
        self.q.put(c)

    def public(self, now):
        with self.card_lock:
            card = dict(self.card) if self.card else None
            err = self.error
            state = self.state
            states = [dict(item) for item in self.state_history]
        for item in states:
            if item.get('error'):
                item['error'] = scrub(item['error'])
        age = int(now - self.born)
        return {'sid': self.sid, 'state': state, 'states': states, 'pid': card and card['pid'],
                'mode': self.mode, 'activated': self.activated,
                'email': self.identity and self.identity['email'], 'name': self.identity and self.identity['name'],
                'exit': self.exit and self.exit['label'], 'exit_key': self.exit and self.exit['key'],
                'age': age, 'age_left': max(0, MAX_SESSION_S - age), 'ipv4': self.ipv4,
                'wrong_drags': self.wrong_drags, 'env_fails': self.env_fails,
                'signup_posted': self.signup_posted, 'error': scrub(err) if err else None,
                'bg_url': card and card['bg_url'], 'piece_url': card and card['piece_url'],
                'geo': card and card['geo'], 'born': self.born, 'library_id': card and card.get('library_id')}

    def _set(self, state, error=None):
        with self.card_lock:
            changed = state != self.state
            self.state = state
            if error is not None:
                self.error = error
            elif state == 'LIVE':
                self.error = None
            if changed:
                entry = {'state': state, 'ts': time.time()}
                if error is not None:
                    entry['error'] = error
                self.state_history.append(entry)
                del self.state_history[:-STATE_HISTORY_MAX]

    def _signature(self):
        try:
            return self._page.evaluate(SIG_JS)
        except Exception:  # noqa: BLE001
            return None

    def _publish(self, data, geo):
        pid = (self.pid or 0) + 1
        self.pid = pid
        with self.images_lock:
            self.images[pid] = (data['bg_bytes'], data['shadow_bytes'])
            for k in [k for k in self.images if k < pid - 2]:
                del self.images[k]
        lib_id = self._lib.key(data['bg_bytes'], data['shadow_bytes'])[:10]
        # The piece image is a full-height strip: only its alpha bbox is the
        # actual piece. Publish that bbox with the card so every UI (the
        # solver's page and the dashboard) clips to the identical shape
        # instead of falling back to the whole strip.
        geo = dict(geo)
        geo['crop'] = piece_crop(data['shadow_bytes'], geo)
        self.card = {'pid': pid, 'geo': geo, 'bg_url': f'/img/{self.sid}/{pid}/bg.png',
                     'piece_url': f'/img/{self.sid}/{pid}/piece.png', 'library_id': lib_id}
        self._last_sig = self._signature()
        if pid > 1:
            # A new puzzle is a new card: the previous card's states (its
            # DRAGGING/LIVE cycles) are not this card's history. Keep the
            # first card's SPAWNING/LOADING, which really led to it.
            with self.card_lock:
                self.state_history = []
        self._set('LIVE')
        self.app.push_history({'ts': time.time(), 'sid': self.sid, 'email': self.identity['email'],
                               'event': 'card', 'pid': pid, 'library_id': lib_id})
        log('card', sid=self.sid, email=self.identity['email'], exit=self.exit['label'], pid=pid, library_id=lib_id)

    def image(self, pid, which):
        with self.images_lock:
            pair = self.images.get(pid)
        return (pair or (None, None))[0 if which == 'bg' else 1]

    def submit(self, pid, dx):
        """HTTP thread -> this Puppet's queue -> wait for the verdict. 409 when the card's pid is stale."""
        with self.card_lock:
            stale = (pid != self.pid) or (self.state != 'LIVE')
            cur_pid = self.pid
        if stale:
            return 409, {'error': 'stale pid', 'current_pid': cur_pid}
        if self.q.qsize() >= 1:
            return 409, {'error': 'a drag is already in progress', 'current_pid': cur_pid}
        out = queue.Queue()
        self.q.put(('solve', (pid, float(dx)), out))
        try:
            res = out.get(timeout=60)
        except queue.Empty:
            return 504, {'error': 'drag timed out', 'pid': pid}
        code = 200 if 'error' not in res else 409
        return code, res

    # ---- browser plumbing (all Playwright calls happen on THIS thread) -------------------------------
    def _geometry(self):
        """Bounding boxes of the background, the piece and the piece's offset."""
        return self._page.evaluate("""() => {
            const bg = document.querySelector('#aliyunCaptcha-img').getBoundingClientRect();
            const p = document.querySelector('#aliyunCaptcha-puzzle').getBoundingClientRect();
            return {bgw: bg.width, bgh: bg.height, pw: p.width, ph: p.height, left: p.x - bg.x, top: p.y - bg.y, px: p.x};
        }""")

    def _route(self, route):
        """ABORT the SPA's own signup POST so it never posts behind our back; keep its captcha_verify_param
        (the authoritative, single-use token) and remember that it tried.
        OUR OWN in-page post is let through: it sets _post_own first. Without this
        the route aborted the service's own signup too -> 'Failed to fetch' -> a
        perfect T001 solve (zaif8iomfhje1, 21:33:52) never created its account."""
        if getattr(self, '_post_own', False):
            try:
                route.continue_()
            except Exception:  # noqa: BLE001
                pass
            return
        self._signup_attempts.append(time.time())
        try:
            body = route.request.post_data_json or {}
            tok = str(body.get('captcha_verify_param') or '')
            if tok:
                self._captured_param = tok
        except Exception:  # noqa: BLE001
            pass
        log('signin_aborted' if self.mode == 'login' else 'signup_aborted', sid=self.sid, email=self.identity and self.identity['email'])
        try:
            route.abort()
        except Exception:  # noqa: BLE001
            pass

    def _on_response(self, resp):
        """Capture the device id the app sends (our in-page POST must carry it too)."""
        try:
            if '/api/v1/auths/signin' in resp.url:
                self._signin_status = resp.status
                try:
                    self._signin_body = resp.text()
                except Exception:  # noqa: BLE001
                    self._signin_body = ''
            if '/api/v1/auths' in resp.url and not self._device_id:
                did = (resp.request.headers or {}).get('x-device-id')
                if did:
                    self._device_id = did
        except Exception:  # noqa: BLE001
            pass

    def open_signup_captcha_for(self, page, email, pw, name):
        """Fill the signup form with the REAL identity. True when the puzzle is up."""
        page.goto('https://chat.z.ai/auth', wait_until='domcontentloaded', timeout=60000)
        page.locator(SELECTORS['continue_with_email']).first.click(timeout=45000)
        time.sleep(1)
        page.locator('button:visible, a:visible').filter(has_text=re.compile(r'^\s*sign\s*up\s*$', re.I)).first.click(timeout=20000)
        page.locator('input[name="name"]:visible, input[placeholder="Enter Your Full Name"]:visible').first.fill(name, timeout=20000)
        page.locator(SELECTORS['email_input']).first.fill(email)
        page.locator(SELECTORS['password_input']).first.fill(pw)
        page.locator(SELECTORS['create_account_button']).first.click(timeout=45000)
        deadline = time.time() + 40
        while time.time() < deadline:
            if self.closed:
                raise SystemExit
            for sel in ('#aliyunCaptcha-captcha-text', '#aliyunCaptcha-captcha-wrapper', '#aliyunCaptcha-captcha-img'):
                try:
                    el = page.locator(sel)
                    if el.count() and el.first.is_visible():
                        el.first.click(timeout=2000)
                except Exception:  # noqa: BLE001
                    pass
            try:
                if page.locator('#aliyunCaptcha-img').is_visible():
                    return True
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1.5)
        return False

    def open_login_captcha_for(self, page, email, pw, name=''):
        """Log in with the account's OWN credentials; True when the slider is up."""
        page.goto('https://chat.z.ai/auth', wait_until='domcontentloaded', timeout=60000)
        page.locator(SELECTORS['continue_with_email']).first.click(timeout=45000)
        time.sleep(1)
        page.locator(SELECTORS['email_input']).first.fill(email)
        page.locator(SELECTORS['password_input']).first.fill(pw)
        page.locator(SELECTORS['signin_button']).first.click(timeout=45000)
        deadline = time.time() + 40
        while time.time() < deadline:
            if self.closed:
                raise SystemExit
            for sel in ('#aliyunCaptcha-captcha-text', '#aliyunCaptcha-captcha-wrapper', '#aliyunCaptcha-captcha-img'):
                try:
                    el = page.locator(sel)
                    if el.count() and el.first.is_visible():
                        el.first.click(timeout=2000)
                except Exception:  # noqa: BLE001
                    pass
            try:
                if page.locator('#aliyunCaptcha-img').is_visible():
                    return True
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1.5)
        return False

    def load_puzzle(self):
        """CaptchaSolver(logger, {})._get_captcha_data -> bytes + geometry -> publish a new card."""
        for _ in range(12):
            if self.closed:
                raise SystemExit
            data = self._solver._get_captcha_data(self._page)
            if data:
                geo = self._geometry()
                # The widget can be in the DOM before it has LAID OUT: _geometry
                # then returns all zeros (bgw=0, pw=0) and the card is unrenderable
                # (S=avail/0 -> NaN styles -> no draggable piece). Never publish a
                # zero-size puzzle; retry on the next tick instead.
                if not (float(geo.get('bgw') or 0) > 100 and float(geo.get('pw') or 0) > 0
                        and float(geo.get('ph') or 0) > 0):
                    self._data = None
                    return
                # the UI draws only the REAL piece (alpha bbox), at its true row
                try:
                    geo['crop'] = piece_crop(data['shadow_bytes'], geo)
                except Exception:  # noqa: BLE001 — cosmetic; never block a card
                    pass
                self._data, self._geo, self._start_x = data, geo, geo['px']
                # Clear the verdict AND the token: a stale/used __verifyParam must
                # never be replayed (the token is single-use; upstream
                # invite_claim clears it before every solve for the same reason).
                self._page.evaluate("() => { window.__verifyLog = []; window.__verifyParam = null; window.__verifyResp = null; }")
                self._publish(data, geo)
                return True
            time.sleep(1.5)
        return False

    def drag_to(self, dx):
        """Drag the slider in a feedback loop (3 stable reads <= 1.2px), release, poll the verdict."""
        pg = self._page
        box = pg.locator('#aliyunCaptcha-sliding-slider').bounding_box()
        sx, sy = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        goal = self._start_x + dx
        pg.mouse.move(sx, sy); time.sleep(random.uniform(0.15, 0.3)); pg.mouse.down(); time.sleep(random.uniform(0.15, 0.25))
        mouse_x, slope, last_px, last_mx, ok_reads = sx, 0.6, self._start_x, sx, 0
        for _ in range(140):
            cur = pg.evaluate("() => { const p = document.querySelector('#aliyunCaptcha-puzzle'); return p ? p.getBoundingClientRect().x : null }")
            if cur is None:
                break
            if abs(mouse_x - last_mx) > 2 and abs(cur - last_px) > 0.3:
                slope = max(0.15, min(3.0, (cur - last_px) / (mouse_x - last_mx)))
            last_px, last_mx = cur, mouse_x
            err = goal - cur
            if abs(err) <= 1.2:
                ok_reads += 1
                if ok_reads >= 3:
                    break
                time.sleep(0.05); continue
            ok_reads = 0
            step = max(-14.0, min(14.0, err / slope))
            n = max(2, min(7, int(abs(step))))
            for k in range(1, n + 1):
                pg.mouse.move(mouse_x + step * k / n, sy + random.uniform(-0.4, 0.4)); time.sleep(random.uniform(0.012, 0.03))
            mouse_x += step; time.sleep(random.uniform(0.04, 0.09))
        time.sleep(random.uniform(0.15, 0.3)); final_x = last_px; pg.mouse.up()
        verdict = None; t0 = time.time()
        while time.time() - t0 < 9:
            vl = pg.evaluate("() => window.__verifyLog || []")
            if vl:
                verdict = vl[-1]
                break
            time.sleep(0.2)
        return verdict, final_x

    def crosscheck(self, dx):
        """Clamp, drag, derive hole_pct from the LANDED position, record the verdict."""
        d = self._data
        if not d:
            return {'error': 'no puzzle loaded', 'code': 'NONE'}
        bg_w = float(d.get('bg_css_width') or self._geo['bgw'])
        lo, hi = -float(self._geo['left']), float(self._geo['bgw'] - self._geo['pw'] - self._geo['left'])
        dx = max(lo, min(hi, float(dx)))
        self._page.evaluate("() => { window.__verifyLog = []; window.__verifyParam = null; }")
        verdict, final_x = self.drag_to(dx)
        landed_dx = float(final_x - self._start_x) if final_x is not None else 0.0
        hole_pct = (piece_center_screen(d['shadow_bytes'], self._geo) + landed_dx) / bg_w * 100.0
        code = (verdict or {}).get('code')
        ok = bool((verdict or {}).get('ok')) or code in ('T001', 'T006')
        reason = {'source': 'human-webui', 'verdict': code, 'dx': round(float(dx), 1), 'pid': self.pid,
                  'sid': self.sid, 'email': self.identity['email']}
        if ok:
            _lib_call(self._lib.record_solved, d['bg_bytes'], d['shadow_bytes'], hole_pct, reason)
            self.app.bump('solved')
            self.env_fails = 0          # judged + passed: the environment is fine
        elif code == 'F001' or code is None:
            # risk-control / no verdict: the position was never judged -> do NOT poison failed_pcts
            self.app.bump('env_fails')
            self.env_fails += 1
            reason['note'] = 'position not judged'
        else:
            _lib_call(self._lib.record_failed, d['bg_bytes'], d['shadow_bytes'], hole_pct, code, reason)
            self.app.bump('wrong')
            self.wrong_drags += 1
        res = {'ok': ok, 'code': code or 'NONE', 'hole_pct': round(hole_pct, 1), 'dx': round(landed_dx, 1),
               'requested_dx': round(float(dx), 1), 'env': code == 'F001' or code is None, 'pid': self.pid,
               'library': PuzzleLibrary(LIB).stats()}
        self.app.push_history({'ts': time.time(), 'sid': self.sid, 'email': self.identity['email'], **res})
        log('verdict', sid=self.sid, email=self.identity['email'], code=res['code'], requested_dx=res['requested_dx'],
            landed_dx=res['dx'], hole_pct=res['hole_pct'])
        return res

    def _captcha_param(self):
        """The authoritative token: the app's own captured body > our hook's __verifyParam > element value."""
        if self._captured_param:
            return self._captured_param
        try:
            return self._page.evaluate(
                "() => window.__verifyParam"
                " || window.__captchaParam"
                " || (document.querySelector('#aliyunCaptcha-verify-param')||{}).value"
                " || null;")
        except Exception:  # noqa: BLE001
            return None

    def _page_post(self, path, payload, extra_headers=None):
        """In-page fetch: same cookies and same device id as the SPA."""
        return self._page.evaluate(_PAGE_POST_JS, {'path': path, 'body': payload, 'headers': extra_headers or {}})

    def do_signup(self):
        """LIVE right after T001. The SPA's POST is aborted by our route; wait <=5s for a 2nd attempt, else post once."""
        param = self._captcha_param()
        if not param:
            log('signup_skip', sid=self.sid, reason='no captcha param')
            return None
        headers = {'x-region': 'overseas'}
        if self._device_id:
            headers['x-device-id'] = self._device_id
        t0 = time.time()
        while time.time() - t0 < 5:
            if len(self._signup_attempts) >= 2:
                break
            time.sleep(0.25)
            param = self._captcha_param() or param
        self._post_own = True          # let OUR signup through the abort route
        try:
            r = self._page_post('/api/v1/auths/signup', _signup_payload(self.identity['name'], self.identity['email'],
                                                                       self.identity['password'], param), headers)
        finally:
            self._post_own = False
        log('signup', sid=self.sid, email=self.identity['email'], status=r['status'], body=str(r['body'])[:160])
        if int(r.get('status') or 0) in (200, 201):
            # Does the signup itself leave this window logged in? The body is only
            # {"success":true} (31/31 live signups), but the response could still
            # set a session cookie. If /auths/ answers the NEW email here, the same
            # window can approve the OAuth consent and no second captcha is needed;
            # if it answers guest/empty, signin (captcha-gated) is unavoidable.
            who = ''
            try:
                who = self._page.evaluate(
                    "fetch('/api/v1/auths/', {credentials: 'include'})"
                    ".then(r=>r.json()).then(d=>d.email||'').catch(()=>'')")
            except Exception as e:  # noqa: BLE001
                log('signup_session_error', sid=self.sid, error=f'{type(e).__name__}: {str(e)[:80]}')
            log('signup_session', sid=self.sid, email=self.identity['email'],
                who=str(who or '')[:48],
                email_match=(who or '').lower() == self.identity['email'].lower())
        return r['status']

    def do_login_and_activate(self):
        """T001 on the login slider.

        Preferred: the SPA performs its OWN signin (the route is not aborted in
        login mode), which stores the session in localStorage/cookies exactly like
        the visible window. Fallback: post signin ourselves with the captcha param.
        Then approve the ZCode OAuth flow in the same page.
        """
        sess = ''
        # PROVEN by a headed manual run (2026-12-09, zai0ivguv5xoc): after a real
        # slider solve the SPA does NOT auto-submit; the human clicks "Sign in"
        # once and the SPA posts `?session_mode=token_v2` with the SAME token our
        # hook computed (window.__verifyParam was BYTE-IDENTICAL to the SPA's
        # captcha_verify_param). Clicking "Sign in" a SECOND time here re-arms a
        # fresh captcha and invalidates the token -> the old code then posted a
        # dead token and got `400 captcha verification failed`. So: never
        # re-click; post ourselves with the hook token. NEVER trust a bare
        # localStorage token (guest-token trap); only the signin response's
        # data.token counts. Give the SPA a brief chance to submit on its own.
        for _ in range(6):
            if self._signin_status in (200, 201) and self._signin_body:
                sess = session_token_from_body(self._signin_body)
                if sess:
                    break
            if self._signin_status and self._signin_status >= 400:
                break
            time.sleep(0.5)
        log('spa_signin', sid=self.sid, status=self._signin_status, got_token=bool(sess))
        if not sess:
            param = self._captcha_param()
            if not param:
                log('signin_skip', sid=self.sid, reason='no captcha param')
                return False
            headers = {'x-region': 'overseas', 'x-webui-csrf': '1'}   # trace: signin carries both
            if self._device_id:
                headers['x-device-id'] = self._device_id
            self._post_own = True
            try:
                r = self._page_post('/api/v1/auths/signin?session_mode=token_v2',
                                    {'email': self.identity['email'],
                                     'password': self.identity['password'],
                                     'captcha_verify_param': param}, headers)
            finally:
                self._post_own = False
            log('signin', sid=self.sid, email=self.identity['email'], status=r['status'],
                url=str(r.get('url') or '')[:80], param_len=len(param), body=str(r['body'])[:200])
            if int(r.get('status') or 0) not in (200, 201):
                return False
            sess = session_token_from_body(r['body'])
        key = host.GATEWAY_TOKEN
        base = host.GATEWAY_URL
        if not (sess and key):
            log('activate_skip', sid=self.sid, reason=f'session={bool(sess)} key={bool(key)}')
            return False
        # The SPA stores the session in localStorage; we aborted its signin POST, so
        # it never did. Write the same keys the app writes, otherwise the consent
        # page renders as logged-out no matter how valid the server session is.
        try:
            self._page.evaluate(
                "t => { localStorage.setItem('token', t); localStorage.setItem('token_v2', t);"
                " localStorage.setItem('web_session_mode','token_v2'); }", sess)
            who = self._page.evaluate(
                "t => fetch('/api/v1/auths/', {headers: {Authorization: 'Bearer ' + t}})"
                ".then(r=>r.json()).then(d=>d.email||'').catch(()=>'')", sess)
            log('activate_session', sid=self.sid,
                email_match=(who or '').lower() == self.identity['email'].lower())
        except Exception as e:  # noqa: BLE001
            log('activate_session_error', sid=self.sid, error=f'{type(e).__name__}: {str(e)[:100]}')

        def gw(path, method='GET'):
            req = urllib.request.Request(base + path, headers={'Authorization': 'Bearer ' + key},
                                         method=method, data=b'' if method == 'POST' else None)
            with urllib.request.urlopen(req, timeout=30) as rr:
                return json.load(rr)
        # SERIALIZE the whole consent. The gateway holds ONE DeviceLogin and
        # login/start answers the SAME flow (same verification_url, same
        # single-use code) to every caller while it is pending. Ten windows
        # approving in parallel therefore created ONE account and nine
        # "Authorization Successful" pages with nothing behind them. Holding
        # this lock around cancel→start→approve→callback means every window
        # gets its own fresh flow and its own account.
        with self.app.consent_lock:
            if self.closed:
                return False
            log('activate_consent_slot', sid=self.sid, email=self.identity['email'])
            return self._consent_gateway(sess, key, base, gw)

    def _consent_gateway(self, sess, key, base, gw):
        """Approve the ZCode CLI flow, then prove the account is IN THE POOL.

        The page title is not proof. The single-use code belongs to the flow,
        so a title of 'Authorization Successful' can still leave no account.
        Only `GET /admin/accounts` listing the email ends this method with True.
        """
        email = self.identity['email']
        try:
            gw('/admin/dash/auth/login/cancel', 'POST')
        except Exception:  # noqa: BLE001
            pass
        # login/cancel returns before the poll task necessarily notices, and
        # login/start is idempotent while a flow is still pending — starting too
        # early would hand back the flow we just cancelled. Wait for a terminal
        # state (>=1 poll), then start a genuinely fresh one.
        for _ in range(16):
            try:
                st = str((gw('/admin/dash/auth/login/status') or {}).get('state') or '')
            except Exception:  # noqa: BLE001
                st = ''
            if st in ('', 'idle', 'cancelled', 'done', 'error', 'expired'):
                break
            time.sleep(0.5)
        vurl = gw('/admin/dash/auth/login/start', 'POST')['verification_url']
        # First do exactly what the visible window does: navigate the (now signed-in)
        # page to the authorize URL, tick the terms checkbox, click Continue. This
        # carries the browser's session cookies, which the bare HTTP POST lacks.
        try:
            self._page.goto(vurl, wait_until='domcontentloaded')
            try:
                box = self._page.wait_for_selector('button[data-slot="checkbox-control"]', timeout=15000)
            except Exception:  # noqa: BLE001
                box = None
            if box:
                box.click()
                time.sleep(0.8)
            clicked = False
            for _ in range(12):
                cont = [b for b in self._page.query_selector_all('button')
                        if (b.inner_text() or '').strip() == 'Continue' and not b.is_disabled()]
                if cont:
                    cont[0].click()
                    clicked = True
                    break
                time.sleep(0.5)
            time.sleep(6)
            ok_page = 'Authorization Successful' in (self._page.title() or '')
            log('activate_page', sid=self.sid, url=(self._page.url or '')[:70], box=bool(box),
                clicked=clicked, ok=ok_page, title=(self._page.title() or '')[:40])
            if ok_page:
                if self.app.wait_in_pool(email, timeout=45):
                    log('activated', sid=self.sid, email=email, via='consent-page')
                    return True
                log('activate_page_unconfirmed', sid=self.sid, email=email,
                    reason='page says Authorization Successful but the pool has no account')
        except Exception as e:  # noqa: BLE001
            log('activate_page_error', sid=self.sid, error=f'{type(e).__name__}: {str(e)[:120]}')
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(vurl).query)
        form = urllib.parse.urlencode(oauth_form_from_url(vurl)).encode()
        req = urllib.request.Request(
            'https://chat.z.ai/api/oauth/authorize', data=form, method='POST',
            headers={'authorization': 'Bearer ' + sess,
                     'content-type': 'application/x-www-form-urlencoded',
                     'x-region': 'overseas', 'origin': 'https://chat.z.ai',
                     'user-agent': 'Mozilla/5.0'})
        try:
            # carry the browser's session cookies: the bare Bearer token is not
            # enough for this endpoint ("User not logged in")
            cks = [c for c in self._ctx.cookies() if 'chat.z.ai' in (c.get('domain') or '')]
            if cks:
                req.add_header('cookie', '; '.join(f"{c['name']}={c['value']}" for c in cks))
                log('activate_cookies', sid=self.sid, n=len(cks))
        except Exception:  # noqa: BLE001
            pass
        with urllib.request.urlopen(req, timeout=30) as rr:
            d = json.load(rr)
        m = re.search(r'code=(code-[0-9a-fA-F]+)', str(d.get('redirect_url') or d))
        if not m:
            log('activate_no_code', sid=self.sid, resp=str(d)[:160])
            return False
        cb = q['redirect_uri'][0]
        cb += ('&' if '?' in cb else '?') + 'code=' + m.group(1) + '&state=' + q['state'][0]
        try:
            urllib.request.urlopen(urllib.request.Request(cb, headers={'user-agent': 'Mozilla/5.0'}), timeout=30).read()
        except Exception as e:  # noqa: BLE001
            log('activate_callback', sid=self.sid, error=str(e)[:120])
        if self.app.wait_in_pool(email, timeout=60):
            log('activated', sid=self.sid, email=email)
            return True
        log('activate_callback_unconfirmed', sid=self.sid, email=email,
            reason='callback sent but the gateway pool has no account')
        return False

    def poll_mail(self):
        return poll_verify_token(self.app.inbox_url, self.app.inbox_secret, self.identity['email'], timeout=90)

    def _close_browser(self):
        for closer in (self._browser, self._pw):
            try:
                if closer:
                    closer.close() if closer is self._browser else closer.stop()
            except Exception:  # noqa: BLE001
                pass
        self._browser = self._pw = self._ctx = self._page = None

    def run(self):
        """The Puppet's main loop: launch -> open captcha -> LIVE (2s sig poll) -> commands -> bank -> CLOSED."""
        try:
            self._run()
        except Exception as e:  # noqa: BLE001
            self._set('CLOSED', f'{type(e).__name__}: {str(e)[:120]}')
            log('puppet_died', sid=self.sid, error=f'{type(e).__name__}: {str(e)[:160]}')
            reason = exit_fault(str(e))
            if reason and self.exit:
                # Same policy the rest of the app applies to a proxy that cannot
                # carry traffic: retire it for a while instead of respawning on
                # it forever (measured: one dead proxy served 142 deaths).
                self.app.ledger_block(self.exit['key'], 1.0, reason)
                log('exit_retired', sid=self.sid, exit=self.exit['label'], reason=reason)
        finally:
            self._close_browser()
            self._set('CLOSED')
            self.app.push_history({'ts': time.time(), 'sid': self.sid, 'event': 'closed',
                                   'email': self.identity and self.identity['email']})

    def _run(self):
        if self.mode == 'login':
            self.identity = {'email': self.account.get('email', ''),
                             'password': self.account.get('password', ''),
                             'name': self.account.get('name') or ''}
        else:
            self.identity = new_identity(self.app.next_domain())
        self._solver = cs.CaptchaSolver(logging.getLogger('puppet'), {})
        # FINGERPRINT — the production workers' identity stack, verbatim. A bare
        # headless Chrome with a fixed 1280x860 viewport is flagged by Aliyun's
        # risk engine on the FIRST drag: every solve came back F001 (risk
        # control), never T001, regardless of placement. make_identity builds a
        # coherent Chrome identity (UA / viewport / hardware / locale / tz
        # matched to the exit's country); base_script + noise_script install the
        # navigator/webgl/screen/canvas spoof the production loop runs with.
        # (SOLVE_GENERATOR_DIR is already on sys.path from the header.)
        import fingerprint as _fp
        self.fp_ident = _fp.make_identity(proxy_url=self.exit["proxy"])
        log('fp', sid=self.sid, chrome=self.fp_ident['chrome_major'],
            vp=f"{self.fp_ident['viewport']['width']}x{self.fp_ident['viewport']['height']}",
            cc=self.fp_ident['country'], tz=self.fp_ident['timezone_id'])
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True, channel='chrome',
                                                 proxy={'server': self.exit['proxy']})
        self._ctx = self._browser.new_context(viewport=self.fp_ident['viewport'],
                                              user_agent=self.fp_ident['user_agent'],
                                              locale=self.fp_ident['locale'],
                                              timezone_id=self.fp_ident['timezone_id'])
        self._ctx.add_init_script(_fp.base_script(self.fp_ident))
        self._ctx.add_init_script(_fp.noise_script(self.fp_ident))
        self._ctx.add_init_script(INIT_JS)
        self._ctx.add_init_script(VERIFY_HOOK)
        self._ctx.add_init_script(OPTIONS_HOOK)
        if self.mode != 'login':
            # LOGIN mode: LET the SPA perform its own signin (it stores the session
            # in localStorage/cookies exactly like the visible window). Aborting it
            # left the consent page logged out even when the server session existed.
            self._ctx.route(re.compile(r'/api/v1/auths/signup'), self._route)
        self._page = self._ctx.new_page()
        self._page.on('response', self._on_response)
        self.ipv4 = public_ipv4(self.exit['proxy'], self.exit['kind'])
        log('spawned', sid=self.sid, email=self.identity['email'], exit=self.exit['label'], ipv4=self.ipv4)
        self._set('LOADING')
        opener = self.open_login_captcha_for if self.mode == 'login' else self.open_signup_captcha_for
        for attempt in range(3):
            if opener(self._page, self.identity['email'], self.identity['password'], self.identity['name']):
                break
            time.sleep(3)
        else:
            self.app.bump('spawn_fail')
            log('captcha_did_not_open', sid=self.sid, exit=self.exit['label'])
            return
        if not self.load_puzzle():
            self.app.bump('spawn_fail')
            return
        while True:
            self._tick()

    def _tick(self):
        """One loop turn: serve a command if any, else poll the puzzle signature every 2s."""
        if self.closed:
            raise SystemExit
        try:
            cmd, arg, out = self.q.get(timeout=2.0)
        except queue.Empty:
            cmd = None
        if cmd is None:
            self._poll_sig()
            return
        if cmd == 'solve':
            pid, dx = arg
            if pid != self.pid or self.state != 'LIVE':
                out.put({'error': 'stale pid', 'current_pid': self.pid})
                return
            self._set('DRAGGING')
            try:
                res = self.crosscheck(dx)
            except Exception as e:  # noqa: BLE001
                res = {'error': f'{type(e).__name__}: {str(e)[:120]}', 'code': 'NONE'}
            out.put(res)
            self._after_verdict(res)
            return
        if cmd == 'skip':
            self._refresh()
            out.put({'ok': True})
            return
        if cmd == 'abandon':
            self.closed = True
            out.put({'ok': True})
            raise SystemExit
        if out:
            out.put({'error': 'unknown command'})

    def _poll_sig(self):
        """2s signature poll while a card is pending: changed -> new card (new pid); widget gone -> reopen."""
        if time.time() - self.born > MAX_SESSION_S and self.mode != 'login':
            # a login/activation puppet is human-paced: never expire it on time
            self._respawn(fresh_email=not self.signup_posted)
            return
        sig = self._signature()
        if sig is None:
            return
        if not sig.get('widget'):
            if self.signup_posted:
                return
            self._reopen()
            return
        # Compare ONLY the bg pixel hash: that is what identifies a puzzle. The
        # whole-dict compare churned a new card every 2s on an UNCHANGED image
        # (same library_id, pid 54->55->57->58) because the piece fp / slider /
        # widget fields flap while the page animates — and every churn reset the
        # user's drag to 0.
        if sig and self._last_sig and sig.get('bg') and self._last_sig.get('bg') \
                and sig['bg'] != self._last_sig['bg']:
            log('puzzle_expired', sid=self.sid, old_pid=self.pid,
                old_bg=self._last_sig['bg'][:24], new_bg=sig['bg'][:24],
                flapped=[k for k in ('piece', 'slider', 'widget') if sig.get(k) != self._last_sig.get(k)])
            self._refresh()
            return
        self._last_sig = sig

    def _refresh(self):
        """Fetch the current puzzle as a NEW card (new pid). Reopens the captcha if the widget is gone."""
        self._set('LOADING')
        for _ in range(3):
            if not self._widget_alive():
                self._reopen()
            if self.load_puzzle():
                return
            time.sleep(2)
        self.app.bump('spawn_fail')
        self._respawn(fresh_email=not self.signup_posted)

    def _widget_alive(self):
        try:
            return bool(self._page.evaluate("() => !!document.querySelector('[id^=\"aliyunCaptcha\"]')"))
        except Exception:  # noqa: BLE001
            return False

    def _reopen(self):
        """Widget gone: reopen the captcha on the same page/identity (3 tries)."""
        opener = self.open_login_captcha_for if self.mode == 'login' else self.open_signup_captcha_for
        for _ in range(3):
            if opener(self._page, self.identity['email'], self.identity['password'], self.identity['name']):
                return True
            time.sleep(3)
        return False

    def _after_verdict(self, res):
        """State transitions after a drag: T001 -> signup -> mail -> BANKED; F015 -> new card; F001 -> env fail."""
        code = res.get('code')
        if res.get('error'):
            self._set('LOADING', res['error'])
            time.sleep(2)
            self._refresh()
            return
        if code in ('T001', 'T006'):
            if self.mode == 'login':
                self._set('LOGIN')
                ok = self.do_login_and_activate()
                self.activated = ok
                with self.card_lock:
                    self.card = None
                    self.pid = None
                self._set('ACTIVATED' if ok else 'LOGIN_FAILED')
                if ok:
                    # Step 7 confirmed by do_login_and_activate (pool membership):
                    # the row has done its job and leaves the finish queue now.
                    self.app.mark_in_pool(self.identity['email'])
                self.app.act_save(self.identity['email'], state='ACTIVATED' if ok else 'LOGIN_FAILED',
                                  note=None if ok else 'signin/authorize failed — the gateway has no account, retry',
                                  error=None if ok else 'signin/authorize failed')
                self.app.push_history({'ts': time.time(), 'email': self.identity['email'],
                                       'event': 'activated' if ok else 'activate_failed', 'sid': self.sid})
                # one-shot: stop the puppet instead of re-publishing cards forever
                self.closed = True
                raise SystemExit
            self._set('SIGNUP')
            st = self.do_signup()
            if st not in (200, 201):
                # the param is single-use: the account was not created, nothing to bank. Fresh identity.
                log('signup_failed', sid=self.sid, status=st)
                self._respawn(fresh_email=True)
                return
            self.signup_posted = True
            self._set('MAIL')
            token = self.poll_mail()
            if not token:
                self.app.bump('mail_fail')
                self._save_recovery(self.identity['email'], self.identity['password'], None, 'signup_ok|no_token')
                self._respawn(fresh_email=True)
                return
            self.app.enqueue_finish(self.identity, token)
            self._set('BANKED')
            time.sleep(1)
            self.closed = True
            raise SystemExit
        if code == 'F015':
            time.sleep(2)
            self.env_fails = 0          # a POSITION verdict: the environment is fine
            self._refresh()
            return
        if code == 'F008':
            self._respawn(fresh_email=not self.signup_posted)
            return
        # F001 / None: env fail. 3 consecutive -> respawn on a DIFFERENT exit.
        if self.env_fails >= 3:
            self._respawn(fresh_email=not self.signup_posted, different_exit=True)
            return
        time.sleep(2)
        self._refresh()

    def _save_recovery(self, email, pw, token, state):
        try:
            with open(RECOVERY, 'a') as f:
                f.write(f'{email}:{pw}:{token or ""}:{state}\n')
        except OSError:
            pass

    def _respawn(self, fresh_email=True, different_exit=False):
        """Close this browser; the SessionManager spawns a replacement (always a fresh identity).
        different_exit: this exit looks flagged (3x env fail) -> it is excluded from the next pick."""
        if self.mode == 'login':
            # an activator is one-shot: no replacement signup puppet
            self.closed = True
            raise SystemExit
        self.app.bump('respawns')
        if different_exit:
            with self.app.lock:
                self.app.pending_excludes = getattr(self.app, 'pending_excludes', set())
                self.app.pending_excludes.add(self.exit['key'])
        self.closed = True
        raise SystemExit


# ---- Finisher -------------------------------------------------------------------------------------------
# A row whose finish_signup succeeded: the account exists, only the OAuth
# consent (step 7) is missing. 'consent_pending' is the short lived state
# between the finish reply and the consent slot; 'finished_needs_consent' is
# the parked retry state after a consent attempt could not complete.
CONSENT_PENDING_STATES = ('consent_pending', 'finished_needs_consent')
CONSENT_RETRY_S = 5      # a created account waits this long for the single consent slot


class Finisher(threading.Thread):
    daemon = True

    def __init__(self, app):
        super().__init__(name='finisher', daemon=True)
        self.app = app

    def run(self):
        while True:
            try:
                # Drain: every due row gets its shot while a clean exit is available.
                # One row per tick meant ~1 finish/min with 26 idle exits and 20+ rows
                # due (2026-12-02 01:21) — the capacity was there, the loop wasn't
                # using it. _tick returns True when it did work; stop when it didn't.
                for _ in range(64):
                    if not self._tick():
                        break
            except Exception as e:  # noqa: BLE001
                log('finisher_error', error=f'{type(e).__name__}: {str(e)[:160]}')
            time.sleep(5)

    def _tick(self):
        app = self.app
        now = time.time()
        with app.lock:
            # due rows first; a row that has failed fewer times wins so no single
            # account can starve the others. Rows waiting on consent come first:
            # the account is already created, this is the last step to the pool.
            due = sorted((r for r in app.finish_q
                          if r['not_before'] <= now and r.get('state') != 'consenting'),
                         key=lambda r: (r.get('state') not in CONSENT_PENDING_STATES,
                                        r.get('attempts', 0), r.get('enqueued_at', 0)))
        if not due:
            return False
        finish_rows = [r for r in due if r.get('state') not in CONSENT_PENDING_STATES]
        # A created account waiting on consent goes first, but it must not block
        # the drain: after _tick_consent it becomes 'consenting' (excluded from
        # due), and if a consent is already running it stays parked. Either way
        # skip past it to the next row that needs a FINISH.
        for r in due:
            if r.get('state') in CONSENT_PENDING_STATES:
                self._tick_consent(r)
                break                        # one consent at a time
        if not finish_rows:
            return False
        row = finish_rows[0]
        # never reuse an exit this account already failed on
        exit_, key = app.pick_finish_exit(exclude=set(row.get('failed_exits') or ()))
        if not exit_:
            return False
        row['attempts'] = row.get('attempts', 0) + 1
        row['state'] = 'finishing'
        row['exit_key'] = exit_['key']
        row.setdefault('failed_exits', [])
        log('finish_start', email=row['email'], exit=exit_['label'], finish_key=key, attempt=row['attempts'])
        st, body, refresh_cookie = app.do_finish(row, exit_)
        app.pacer.record(key)
        det, retry_after = signup_error_kind(st, body)
        if st in (200, 201):
            self._success(row, body, exit_, key, refresh_cookie)
            return True
        # ---- every failure below RE-QUEUES. The verify token is only consumed
        # by a 200 finish (verify_email is idempotent, finish_signup only burns
        # the token on success), so a failed finish never strands the account.
        # The row is never dropped: it retries with backoff until it lands.
        row.setdefault('failed_exits', []).append(key)
        if det == 'ip_limited':
            app.bump('finish_429')
            _ra, scope = rate_limit_detail(body)
            wait = min(FINISH_BACKOFF_MAX, retry_after) if retry_after else FINISH_GAP
            wait = max(1, wait)
            app.ledger_block(key, wait / 3600,
                             f'signup_rate_limited (finish_signup 429, solve-app, scope={scope or "unknown"})')
            row['not_before'] = time.time() + wait
            row['state'] = 'requeued_429'
            log('finish_429', email=row['email'], exit=exit_['label'],
                retry_after=retry_after, scope=scope, wait=wait)
        elif det == 'email_cooldown':
            row['not_before'] = time.time() + 75
            row['state'] = 'requeued_cooldown'
            log('finish_email_cooldown', email=row['email'])
        else:
            # status 0 = the exit dropped the real finish POST. It answered the GET/405
            # probe, so the probe cannot catch it: retire it in the ledger for 6h so
            # it cannot eat another account's 15-min backoff. The row itself retries
            # on a different exit right away (the exit was the fault, not the account).
            if st == 0:
                app.ledger_block(key, 6.0, 'dropped finish POST (status 0)')
                row['not_before'] = time.time() + 5
                row['state'] = 'requeued_error'
                log('finish_error_requeue', email=row['email'], status=st, attempt=row['attempts'],
                     exit_retired=key, body=str(body)[:80])
            else:
                # 5xx / unexpected: exponential backoff, capped
                backoff = min(FINISH_GAP * 4, 30 * (2 ** min(row['attempts'], 6)))
                row['not_before'] = time.time() + backoff
                row['state'] = 'requeued_error'
                log('finish_error_requeue', email=row['email'], status=st, attempt=row['attempts'],
                    body=str(body)[:80])
        with app.lock:
            app.save_finish_q()
        return True

    _consent_inflight = set()              # emails whose consent thread is running
    _consent_inflight_lock = threading.Lock()

    def _tick_consent(self, row):
        """The account is CREATED (finish_signup 200). Step 7 is the only definition
        of 'in the pool': GET /admin/accounts must list the email. Until it does,
        the row stays in the queue with its chat token and consent is retried.

        consent() drives the gateway's OAuth flow and can take minutes. It runs
        on its OWN thread: the finisher thread must keep finishing. One consent
        at a time: host.consent() takes an exclusive file lock anyway, so
        parallel threads would only queue on it."""
        app = self.app
        email = row['email']
        if app.dry_run or app.in_pool(email):    # dry-run: simulated; or already landed (e.g. by hand)
            self._finish_in_pool(row)
            return
        if not CONSENT_AUTO:
            # Headless consent cannot log in (the OAuth page needs an interactive
            # session with a captcha). The ACTIVATOR does consent with a human
            # captcha solve; this row waits for it and is removed by the in_pool
            # check above once the gateway lists the email.
            self._park_consent(row, 0.0)
            return
        with self._consent_inflight_lock:
            busy = bool(self._consent_inflight)   # one consent at a time
            if not busy:
                self._consent_inflight.add(email)
        if busy:
            # the gateway holds one device flow; retry soon, never hammer
            self._park_consent(row, CONSENT_RETRY_S)
            return
        row['consent_attempts'] = row.get('consent_attempts', 0) + 1
        row['state'] = 'consenting'
        with app.lock:
            app.save_finish_q()
        threading.Thread(target=self._consent_worker, args=(row,), daemon=True, name='consent').start()

    def _consent_worker(self, row):
        app = self.app
        email = row['email']
        backoff = 120
        try:
            self._consent(row, row['chat_token'])
            if app.in_pool(email):
                self._finish_in_pool(row)
                return
            backoff = min(600, 60 * (2 ** min(row.get('consent_attempts', 1), 4)))
            log('consent_retry_scheduled', email=email, in_=backoff, attempt=row.get('consent_attempts'))
        except Exception as e:  # noqa: BLE001
            log('consent_worker_error', email=email, error=f'{type(e).__name__}: {str(e)[:160]}')
        finally:
            with self._consent_inflight_lock:
                self._consent_inflight.discard(email)
            # The account exists; only consent is missing. Park it for a retry
            # (never drop it) once this attempt has completed or failed.
            self._park_consent(row, backoff)

    def _finish_in_pool(self, row):
        """Step 7 confirmed: the one lawful removal of a row from the queue."""
        app = self.app
        with app.lock:
            if row in app.finish_q:
                app.finish_q.remove(row)
            app.stats['finished'] += 1
            app.save_finish_q()
        app.push_history({'ts': time.time(), 'email': row['email'], 'event': 'in_pool'})
        log('in_pool', email=row['email'], consent_attempts=row.get('consent_attempts'))

    def _success(self, row, body, exit_, key, refresh_cookie=''):
        app = self.app
        token = session_token_from_body(body)
        if not token:
            # never drop: the account exists and its verify token is intact.
            row['not_before'] = time.time() + FINISH_GAP
            row['state'] = 'requeued_no_token'
            with app.lock:
                app.save_finish_q()
            log('finish_no_token_requeue', email=row['email'], body=str(body)[:80])
            return
        remember_secret(token)
        with app.lock:
            with open(ACCOUNTS, 'a') as f:
                f.write(f"{row['email']}:{row['password']}:{token}\n")
            # the row STAYS in the queue until the account is in the pool (step 7).
            # chat_token is kept separately: row['token'] stays the verify token
            # so a reconcile/restart can never mistake one for the other.
            row['chat_token'] = token
            if refresh_cookie:
                row['refresh_cookie'] = refresh_cookie
            row['state'] = 'consent_pending'
            row['not_before'] = 0.0
            app.save_finish_q()
            # Do NOT import the chat token here. It is not a ZCode API token (the
            # plan/balance endpoints answer 401 for it), so importing it only adds
            # a DEAD account to the pool. The account is registered by the OAuth
            # consent, and the gateway adds it with a real token + plan.
        app.ledger_success(key)
        app.push_history({'ts': time.time(), 'email': row['email'], 'event': 'finished', 'exit': exit_['label']})
        log('finished', email=row['email'], exit=exit_['label'], finish_key=key)
        # Same pass, same row: chain the consent immediately instead of parking
        # the account and waiting for a later queue pass. Consent still runs on
        # its own thread (it takes minutes) and one at a time; the worker parks
        # the row only after it completes or fails.
        self._tick_consent(row)

    def _park_consent(self, row, delay):
        """Put a created account back in the retry bucket (never dropped)."""
        with self.app.lock:
            if row in self.app.finish_q:
                row['state'] = 'finished_needs_consent'
                row['not_before'] = time.time() + delay
                self.app.save_finish_q()

    def _consent(self, row, token):
        """host.consent() (shared consent.lock), with the session grant kept.

        Does NOT poll for the account to become 'ready': that can take minutes
        while z.ai is not offering Start Plan, with the account already IN THE
        POOL. Step 7 is "listed by /admin/accounts"; the finisher checks that
        with in_pool()."""
        app = self.app
        try:
            rp = app._rp_module()
            # the grant global is per account: clear it so a later consent can
            # never inherit the previous account's rotated value
            try:
                rp.LAST_REFRESH_COOKIE = ''
            except Exception:  # noqa: BLE001
                pass
            cdone = rp.consent(
                row['email'], token, refresh_cookie=row.get('refresh_cookie') or '')
            # /auths/refresh rotates the grant: persist the new one (if the
            # consent step refreshed a legacy session) so a retry can too.
            rotated = getattr(rp, 'LAST_REFRESH_COOKIE', '') or ''
            if rotated and rotated != row.get('refresh_cookie'):
                with app.lock:
                    row['refresh_cookie'] = rotated
                    app.save_finish_q()
            app.push_history({'ts': time.time(), 'email': row['email'], 'event': 'consent', 'ok': bool(cdone)})
            log('consent', email=row['email'], consent_done=bool(cdone))
        except Exception as e:  # noqa: BLE001
            log('consent_error', email=row['email'], error=f'{type(e).__name__}: {str(e)[:160]}')



# ---- HTTP -----------------------------------------------------------------------------------------------
APP = None
SERVER = None
STOP = threading.Event()
BUILD_VER = str(int(time.time()))   # image cache-buster: changes on every service start


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence the default stderr access log
        pass

    def _token_ok(self):
        """The per-process control token: every route except GET / requires it."""
        supplied = self.headers.get('X-Solve-Token') or ''
        return bool(CONTROL_TOKEN) and hmac.compare_digest(supplied, CONTROL_TOKEN)

    def _send(self, obj, code=200, ctype='application/json', extra=None):
        body = obj if isinstance(obj, bytes) else (obj if isinstance(obj, str) else json.dumps(obj)).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        # Never cache unless the caller says otherwise (/img/ is immutable per pid).
        if not any(k.lower() == 'cache-control' for k in (extra or {})):
            self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split('?', 1)[0]
        if path == '/':
            return self._send(b'Manual solve service is running. Use the AutoZCoder dashboard.',
                              ctype='text/plain; charset=utf-8')
        if not self._token_ok():
            return self._send({'error': 'unauthorized'}, 401)
        if path == '/api/health':
            return self._send({'app': 'autozcoder-manual-solve', 'ok': True, 'pid': os.getpid(),
                               'port': PORT, 'started': STARTED})
        if path == '/api/state':
            return self._send(APP.snapshot())
        if path == '/api/activator':
            now = time.time()
            with APP.lock:
                live = [p.public(now) for p in APP.puppets.values() if p.mode == 'login']
            live_by = {str(x.get('email') or '').lower(): x for x in live}
            recs = APP.act_records()
            # An account LISTED BY the gateway pool is ACTIVATED (a plan follows
            # asynchronously): it must never appear as an activator candidate
            # again. A record that says ACTIVATED while the pool has no such
            # email is the page-title trap — show it as PENDING so it can be
            # retried on a fresh device flow.
            activated = APP.activated_emails()
            accounts = []
            for email, d in sorted(recs.items()):
                l = live_by.get(email.lower()) or {}
                state = l.get('state') or d.get('state') or 'PENDING'
                if email.lower() in activated and not l:
                    continue                    # already activated -> not a candidate
                if not l and state == 'ACTIVATED':
                    state = 'PENDING'
                accounts.append({'email': email, 'state': state,
                                 'sid': l.get('sid') or d.get('sid'),
                                 'pid': l.get('pid'),
                                 'error': l.get('error') or d.get('error')})
            return self._send({'cap': activator_cap(), 'activators': live, 'accounts': accounts})
        m = re.fullmatch(r'/img/([^/]+)/(\d+)/(bg|piece)\.png', path)
        if m:
            data = APP.puppets.get(m.group(1)).image(int(m.group(2)), m.group(3)) if APP.puppets.get(m.group(1)) else None
            if data is None:
                return self._send({'error': 'no such image'}, 404)
            return self._send(data, ctype='image/png', extra={'Cache-Control': 'public, max-age=31536000, immutable'})
        return self._send({'error': 'not found'}, 404)

    def do_POST(self):
        path = self.path.split('?', 1)[0]
        n = int(self.headers.get('Content-Length') or 0)
        try:
            body = json.loads(self.rfile.read(n) or b'{}')
        except Exception:  # noqa: BLE001
            body = {}
        if not self._token_ok():
            return self._send({'error': 'unauthorized'}, 401)
        if path == '/api/shutdown':
            self._send({'ok': True})
            STOP.set()
            threading.Thread(target=SERVER.shutdown, daemon=True).start()
            return
        if path == '/api/solve':
            code, res = APP.solve(str(body.get('sid')), body.get('pid'), body.get('dx'))
            return self._send(res, code)
        if path == '/api/skip':
            APP.skip(str(body.get('sid'))); return self._send({'ok': True})
        if path == '/api/abandon':
            APP.abandon(str(body.get('sid'))); return self._send({'ok': True})
        if path == '/api/pool_cap':
            n_cap = max(0, min(16, int(body.get('cap', APP.pool_cap))))
            with APP.lock:
                APP.pool_cap = n_cap
            log('pool_cap', cap=n_cap)
            return self._send({'ok': True, 'cap': n_cap})
        if path == '/api/view':
            # The UI tells us which tab is open. Only the live-puzzles tab keeps
            # the signup pool running; leaving it closes the signup puppets.
            tab = str(body.get('tab') or '')
            with APP.lock:
                APP.view_paused = tab != 'solver'
                if APP.view_paused:
                    for p in list(APP.puppets.values()):
                        if p.mode != 'login':
                            p.cmd(('abandon', None, None))
            log('view', tab=tab, paused=APP.view_paused)
            return self._send({'ok': True, 'paused': APP.view_paused})
        if path == '/api/activator':
            # Spawn INTERNAL login puppets (single email or a selected batch). Each
            # one becomes a captcha card; after T001 the service signs in and
            # approves the OAuth flow over HTTP. Spawns beyond the cap are queued
            # as PENDING (persisted), never dropped.
            emails = body.get('emails')
            if not isinstance(emails, list):
                emails = [body.get('email')]
            results = []
            for raw in emails:
                email = str(raw or '').strip().lower()
                if not email:
                    continue
                row = next((r for r in APP.finish_q if (r.get('email') or '').lower() == email), None)
                pw = (row.get('password') if row else '') or ''
                src = 'finish_q' if pw else ''
                if not pw:
                    for label, p in (('accounts-to-consent', os.path.join(ACT_DIR, 'accounts-to-consent.txt')),
                                    ('accounts.txt', os.path.join(HERE, 'accounts.txt')),
                                    ('recovery.txt', os.path.join(HERE, 'recovery.txt'))):
                        try:
                            for line in open(p, encoding='utf-8'):
                                parts = line.strip().split(':')
                                if len(parts) >= 2 and parts[0].strip().lower() == email:
                                    pw, src = parts[1], label
                                    break
                        except OSError:
                            pass
                        if pw:
                            break
                if not pw:
                    APP.act_save(email, state='NO_PASSWORD')
                    results.append({'email': email, 'error': 'no password on file'})
                    continue
                sid, info = APP.start_activator(email, pw)
                results.append({'email': email, 'sid': sid, 'exit': info,
                                'password_source': src} if sid else {'email': email, 'error': info})
            log('activator_batch', n=len(results), spawned=sum(1 for r in results if r.get('sid')))
            return self._send({'ok': True, 'results': results})
        if path == '/api/activator_cap':
            base = os.path.join(HERE, 'activator')
            os.makedirs(base, exist_ok=True)
            cap = max(0, min(16, int(body.get('cap', 3))))
            atomic_json(os.path.join(base, 'cap.json'), {'cap': cap})
            return self._send({'ok': True, 'cap': cap})
        if path == '/api/activator_close':
            email = str(body.get('email') or '').strip().lower()
            d = os.path.join(HERE, 'activator', email.replace('@', '_at_').replace('/', '_'))
            try:
                pid = int(json.load(open(os.path.join(d, 'status.json'))).get('pid') or 0)
                os.kill(pid, 15)
                return self._send({'ok': True, 'closed': pid})
            except (OSError, ValueError):
                return self._send({'error': 'no live activator for this account'}, 404)
        return self._send({'error': 'not found'}, 404)


def main():
    global APP, SERVER
    os.makedirs(HERE, exist_ok=True)
    APP = App()
    APP.start()
    SERVER = ThreadingHTTPServer(('127.0.0.1', PORT), H)

    def _stop(signum, frame):
        STOP.set()
        # shutdown() must not run on the serve_forever thread
        threading.Thread(target=SERVER.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print(f'[manual-solve] http://127.0.0.1:{PORT}  pool_cap={POOL_CAP} dry_run={DRY_RUN}  (library: {LIB})', flush=True)
    try:
        SERVER.serve_forever()
    finally:
        APP.stop()
        SERVER.server_close()


if __name__ == '__main__':
    main()
