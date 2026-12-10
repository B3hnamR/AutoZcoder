"""Manual solve: the dashboard card solver's process manager.

The gateway owns exactly ONE child process running the manual-solve service
(zcode_gateway/solve_app) with the generator's Python. This module owns its
lifecycle (start/stop/crash/orphan), the process record (solver.json), the RAM
based pool recommendation and the loopback HTTP calls into the child.

No FastAPI here: zcode_gateway/api_dash.py wires the HTTP surface on top and
zcode_gateway/app.py stops the child on gateway shutdown.
"""
from __future__ import annotations

import collections
import json
import math
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .process_env import external_process_env
from .vpn import free_port

SERVICE_APP = "autozcoder-manual-solve"
SOLVER_PORT_BASE = 8811            # first port offered when the configured one is 0
RECORD_NAME = "solver.json"
SERVICE_LOG = "service.log"

PER_BROWSER_GB = 0.7               # measured cost of one Chrome + its page
OS_RESERVE_FRACTION = 0.25
OS_RESERVE_MIN_GB = 2.0
GATEWAY_RESERVE_GB = 2.0           # gateway, solver parent, Playwright driver, finisher
SAFETY_FRACTION = 0.75
AVAILABLE_RESERVE_GB = 1.0        # slack kept free so a busy host never swaps
MIN_CAP, MAX_CAP = 1, 16

HEALTH_TIMEOUT_S = 20.0
HEALTH_POLL_S = 0.25
STOP_GRACE_S = 8.0
LOG_ROTATE_BYTES = 5 * 1024 * 1024
LOG_TAIL_LINES = 40
MEMINFO = "/proc/meminfo"


class SolverError(RuntimeError):
    """A manual-solve operation failed with an operator-readable reason."""


# ---- memory / pool size --------------------------------------------------------------------------------
def detect_memory() -> dict:
    """Total and available RAM in GiB (1024**3 bytes); available is None when unknown.

    psutil is an optional accelerator (not a dependency): /proc/meminfo on
    Linux, sysconf on macOS/BSD, GlobalMemoryStatusEx on Windows otherwise.
    """
    total = available = None
    try:
        import psutil
        vm = psutil.virtual_memory()
        total, available = float(vm.total), float(vm.available)
    except Exception:
        total = available = None
    if not total:
        if sys.platform.startswith("linux"):
            try:
                info = {}
                with open(MEMINFO, encoding="ascii", errors="ignore") as fh:
                    for line in fh:
                        key, _, rest = line.partition(":")
                        if key in ("MemTotal", "MemAvailable"):
                            info[key] = int(rest.strip().split()[0]) * 1024
                total = info.get("MemTotal")
                available = info.get("MemAvailable")
            except (OSError, ValueError, IndexError):
                total = available = None
        elif sys.platform == "win32":
            try:
                import ctypes

                class _MemoryStatus(ctypes.Structure):
                    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

                status = _MemoryStatus()
                status.dwLength = ctypes.sizeof(_MemoryStatus)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                    total, available = float(status.ullTotalPhys), float(status.ullAvailPhys)
            except Exception:
                total = available = None
        else:
            try:
                total = float(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"))
            except (ValueError, OSError, AttributeError):
                total = None
    if not total:
        return {"total_gb": 0.0, "available_gb": None}
    return {"total_gb": round(total / 1024 ** 3, 2),
            "available_gb": round(available / 1024 ** 3, 2) if available else None}


def recommend_pool_cap(total_gb=None, available_gb=None, exits=None) -> dict:
    """How many signup browsers fit: {cap, total_gb, available_gb, budget_gb, warning}.

    total_gb=None detects the machine. exits (when known) only warns: each
    browser needs its own exit, so more exits cannot raise the RAM cap.
    """
    if total_gb is None:
        mem = detect_memory()
        total_gb, available_gb = mem["total_gb"], mem["available_gb"]
    total_gb = float(total_gb or 0.0)
    warnings: list[str] = []
    if total_gb <= 0:
        return {"cap": MIN_CAP, "total_gb": 0.0, "available_gb": available_gb,
                "budget_gb": 0.0, "warning": "memory could not be detected; using 1 browser"}
    os_reserve = max(OS_RESERVE_MIN_GB, total_gb * OS_RESERVE_FRACTION)
    budget = max(0.0, total_gb - os_reserve - GATEWAY_RESERVE_GB) * SAFETY_FRACTION
    cap = max(MIN_CAP, min(MAX_CAP, int(math.floor(budget / PER_BROWSER_GB))))
    # What is free RIGHT NOW can only lower the answer: other apps already
    # hold the rest, so a total-RAM-only recommendation overbooks the host.
    # Callers re-read this every time they ask (e.g. the button click).
    available_cap = None
    if available_gb is not None:
        available_cap = int(math.floor(
            max(0.0, float(available_gb) - AVAILABLE_RESERVE_GB) / PER_BROWSER_GB))
        cap = max(MIN_CAP, min(cap, available_cap))
    if available_gb is not None and available_gb < GATEWAY_RESERVE_GB + 2 * PER_BROWSER_GB:
        warnings.append(f"Only {float(available_gb):.2f} GB free right now; close other apps "
                        "before running many browsers.")
    if total_gb < 4:
        warnings.append("This machine is below the practical minimum for browser signups.")
    if exits is not None and int(exits) < cap:
        warnings.append(f"Only {int(exits)} exits are connected, so at most {int(exits)} browsers "
                        "can run (each browser needs its own exit).")
    return {"cap": cap, "total_gb": round(total_gb, 2),
            "available_gb": round(float(available_gb), 2) if available_gb is not None else None,
            "available_cap": available_cap,
            "budget_gb": round(budget, 2), "warning": " ".join(warnings)}


# ---- host probing --------------------------------------------------------------------------------------
def find_chrome() -> str | None:
    """Cheap path probe for Google Chrome (the solver pins channel='chrome')."""
    candidates: list[Path] = []
    if os.name == "nt":
        for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    elif sys.platform == "darwin":
        candidates.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
        candidates.append(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium"):
            found = shutil.which(name)
            if found:
                candidates.append(Path(found))
    for path in candidates:
        try:
            if path.is_file():
                return str(path)
        except OSError:
            continue
    return None


def solve_app_dir() -> Path:
    """The solve_app package on disk (PyInstaller unpacks data to sys._MEIPASS)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "zcode_gateway" / "solve_app"


def read_exits(path) -> list[dict]:
    """Exit snapshot entries the solver can use (dicts with a proxy)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict) and e.get("proxy")]


def write_exits(path, exits) -> None:
    """Atomically write the exits.json snapshot the solver reads."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}.{threading.get_ident():x}")
    tmp.write_text(json.dumps(list(exits), indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(handle)
            return bool(ok) and code.value == 259    # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _kill_pid(pid: int) -> None:
    """Kill a solver we only know by pid (an orphan from a previous gateway)."""
    if not pid or pid <= 0:
        return
    try:
        if os.name == "nt":
            from .generator import _child_kwargs
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=5, **_child_kwargs())
            return
        import signal
        try:
            pgid = os.getpgid(pid)
        except OSError:
            pgid = None
        if pgid == pid:
            os.killpg(pid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except Exception:
        pass


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        # The solver's HTTPServer listens with SO_REUSEADDR, so a lingering
        # TIME_WAIT socket from a just-stopped child is not "in use" for it
        # either; probing without the option reported a false conflict.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", int(port)))
        except OSError:
            return False
    return True


def _default_spawn(argv, cwd, env, kwargs):
    return subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, **kwargs)


# ---- manager -------------------------------------------------------------------------------------------
class ManualSolveManager:
    """Owns one solver child process and its on-disk record, thread-safely."""

    def __init__(self, cfg, data_dir, *, gateway_port: int = 0, python_exe: str = "",
                 generator_dir="", mail_config="", gateway_url="", gateway_token="",
                 gateway_ca="", service_dir=None, spawn=None, max_session_s=None,
                 finish_gap=None):
        self.cfg = cfg                          # ManualSolveConfig (port/pool_cap/dry_run)
        self.data_dir = Path(data_dir)
        self.gateway_port = int(gateway_port or 0)
        self.python_exe = python_exe or ""
        self.generator_dir = str(generator_dir or "")
        self.mail_config = str(mail_config or "")
        self.gateway_url = str(gateway_url or "")
        self.gateway_token = str(gateway_token or "")
        self.gateway_ca = str(gateway_ca or "")
        self.service_dir = Path(service_dir) if service_dir else solve_app_dir()
        self.max_session_s = max_session_s
        self.finish_gap = finish_gap

        self._spawn = spawn or _default_spawn
        self._clock = time.time
        self._lock = threading.RLock()
        self._op_lock = threading.Lock()
        self._log_lock = threading.Lock()

        self._state = "stopped"                 # stopped|orphan|starting|running|stopping|crashed|failed
        self._detail = ""
        self._pid: int | None = None
        self._port: int | None = None
        self._since: float | None = None
        self._exit_code: int | None = None
        self._cap: int | None = None
        self._proc = None
        self._token = ""
        self._record: dict | None = None
        self._tail = collections.deque(maxlen=200)
        self.stop_grace_s = STOP_GRACE_S
        self.health_timeout_s = HEALTH_TIMEOUT_S
        self.data_dir.mkdir(parents=True, exist_ok=True)

    # -- paths / record
    @property
    def record_path(self) -> Path:
        return self.data_dir / RECORD_NAME

    @property
    def log_path(self) -> Path:
        return self.data_dir / SERVICE_LOG

    @property
    def exits_path(self) -> Path:
        return self.data_dir / "exits.json"

    def _read_record(self) -> dict | None:
        try:
            data = json.loads(self.record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _write_record(self, record: dict) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.record_path.with_name(
            self.record_path.name + f".tmp.{os.getpid()}.{threading.get_ident():x}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(record, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.record_path)
        finally:
            tmp.unlink(missing_ok=True)

    def _remove_record(self) -> None:
        try:
            self.record_path.unlink()
        except OSError:
            pass
        with self._lock:
            self._record = None

    # -- child HTTP
    def _solver_http(self, method, path, body=None, port=None, token=None, timeout=30):
        """(status, content-type, body bytes) from the loopback solver.

        Raises SolverError only when the child cannot be reached; HTTP error
        statuses are returned to the caller (the proxy passes them through).
        """
        port = port or self._port
        token = token if token is not None else self._token
        if not port:
            raise SolverError("the manual solve service is not running")
        data = json.dumps(body or {}).encode() if method == "POST" else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{int(port)}{path}", method=method, data=data,
            headers={"X-Solve-Token": token or "", "Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as resp:
                return resp.status, resp.headers.get("Content-Type", ""), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Content-Type", ""), exc.read()
        except (urllib.error.URLError, OSError) as exc:
            raise SolverError(f"the manual solve service is not reachable: {exc}") from exc

    def _health(self, port, token, timeout=2.0):
        try:
            code, _ctype, raw = self._solver_http("GET", "/api/health", port=port,
                                                 token=token, timeout=timeout)
        except SolverError:
            return None
        if code != 200:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        return data if data.get("app") == SERVICE_APP else None

    def request(self, method, path, body=None, timeout=30):
        """Proxy one call to the running solver; SolverError when it is down."""
        with self._lock:
            state, port, token, detail = self._state, self._port, self._token, self._detail
        if state != "running" or not port:
            raise SolverError(detail or "the manual solve service is not running")
        return self._solver_http(method, path, body=body, port=port, token=token, timeout=timeout)

    def is_running(self) -> bool:
        with self._lock:
            return self._state == "running"

    # -- port
    def _choose_port(self) -> int:
        configured = int(getattr(self.cfg, "port", 0) or 0)
        if configured:
            # A child stopped a moment ago may still be releasing the port;
            # give it a short grace before declaring a real conflict.
            deadline = time.time() + 5
            while not _port_free(configured):
                if time.time() >= deadline:
                    raise SolverError(
                        f"port {configured} is in use; change manual_solve.port")
                time.sleep(0.1)
            return configured
        try:
            return free_port(SOLVER_PORT_BASE, avoid={self.gateway_port} if self.gateway_port else set())
        except RuntimeError as exc:
            raise SolverError(str(exc)) from exc

    # -- child env / spawn
    def _child_env(self, port: int, token: str, cap: int) -> dict:
        overrides = {
            "SOLVE_PORT": str(port),
            "SOLVE_DATA_DIR": str(self.data_dir),
            "SOLVE_GENERATOR_DIR": self.generator_dir,
            "SOLVE_MAIL_CONFIG": self.mail_config,
            "SOLVE_CONTROL_TOKEN": token,
            "SOLVE_GATEWAY_URL": self.gateway_url,
            "SOLVE_GATEWAY_CA": self.gateway_ca,
            "SOLVE_GATEWAY_TOKEN": self.gateway_token,
            "SOLVE_POOL_CAP": str(cap),
            "SOLVE_CONSENT_AUTO": "1",
            "SOLVE_DRY_RUN": "1" if getattr(self.cfg, "dry_run", False) else "0",
            "PYTHONUNBUFFERED": "1",
        }
        if self.max_session_s is not None:
            overrides["SOLVE_MAX_SESSION_S"] = str(int(self.max_session_s))
        if self.finish_gap is not None:
            overrides["SOLVE_FINISH_GAP"] = str(int(self.finish_gap))
        return external_process_env(overrides)

    def _spawn_child(self, argv, env):
        from .generator import _child_kwargs
        return self._spawn(argv, str(self.data_dir), env, _child_kwargs())

    def _force_stop(self, proc) -> None:
        if proc is None:
            return
        if proc.poll() is None:
            from .generator import _kill_tree
            _kill_tree(proc)
        try:
            proc.wait(timeout=5)
        except Exception:
            pass

    # -- log
    def _rotate_log(self) -> None:
        try:
            if self.log_path.stat().st_size > LOG_ROTATE_BYTES:
                os.replace(self.log_path, str(self.log_path) + ".1")
        except OSError:
            pass

    def _start_pump(self, proc) -> None:
        stream = getattr(proc, "stdout", None)
        if stream is None:
            return
        threading.Thread(target=self._pump, args=(stream,), daemon=True,
                         name="manual-solve-log").start()

    def _pump(self, stream) -> None:
        try:
            for line in stream:
                if isinstance(line, bytes):
                    line = line.decode("utf-8", "replace")
                with self._log_lock:
                    with open(self.log_path, "a", encoding="utf-8") as fh:
                        fh.write(line)
                with self._lock:
                    self._tail.append(line.rstrip("\n"))
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _log_tail(self, limit: int = LOG_TAIL_LINES) -> list[str]:
        with self._lock:
            tail = list(self._tail)[-limit:]
        if tail:
            return tail
        try:
            with open(self.log_path, encoding="utf-8", errors="replace") as fh:
                return [ln.rstrip("\n") for ln in collections.deque(fh, maxlen=limit)]
        except OSError:
            return []

    # -- process monitoring
    def _monitor(self, proc) -> None:
        try:
            code = proc.wait()
        except Exception:
            return
        with self._lock:
            if self._proc is not proc:
                return
            self._proc = None
            self._exit_code = code
            if self._state == "stopping":
                self._state = "stopped"
                self._detail = ""
            elif self._state in ("starting", "running"):
                self._state = "crashed"
                self._detail = f"the solver exited with code {code}"

    def _wait_healthy(self, port: int, token: str):
        deadline = time.time() + self.health_timeout_s
        while time.time() < deadline:
            proc = self._proc
            if proc is not None and proc.poll() is not None:
                return None
            health = self._health(port, token, timeout=1.0)
            if health:
                return health
            time.sleep(HEALTH_POLL_S)
        return None

    # -- orphan handling
    def _find_orphan(self, record: dict | None = None) -> dict | None:
        """The pidfile names a live solver this gateway does not own, or None."""
        record = record if record is not None else self._read_record()
        if not record:
            return None
        try:
            pid = int(record.get("pid") or 0)
            port = int(record.get("port") or 0)
        except (TypeError, ValueError):
            return None
        token = str(record.get("token") or "")
        with self._lock:
            own_pid = self._pid
        if not pid or pid == own_pid or not _pid_alive(pid) or not port or not token:
            return None
        return record if self._health(port, token, timeout=1.0) else None

    def _reap(self, record: dict, proc=None) -> None:
        """Shut a solver down (HTTP first, then the process tree) and drop its record."""
        try:
            port = int(record.get("port") or 0)
            pid = int(record.get("pid") or 0)
        except (TypeError, ValueError):
            port = pid = 0
        token = str(record.get("token") or "")
        if port and token:
            try:
                self._solver_http("POST", "/api/shutdown", body={}, port=port,
                                  token=token, timeout=2)
            except SolverError:
                pass
        deadline = time.time() + self.stop_grace_s
        while time.time() < deadline:
            if proc is not None:
                if proc.poll() is not None:
                    break
            elif not _pid_alive(pid):
                break
            time.sleep(0.1)
        if proc is not None:
            self._force_stop(proc)
        elif _pid_alive(pid):
            _kill_pid(pid)
        self._remove_record()

    # -- public lifecycle
    def start(self) -> dict:
        if not self._op_lock.acquire(blocking=False):
            return self.status()
        try:
            with self._lock:
                if self._state in ("starting", "running"):
                    return self.status()
                self._detail = ""
                self._exit_code = None
            record = self._read_record()
            if record:
                if self._find_orphan(record):
                    self._reap(record)
                else:
                    self._remove_record()
            try:
                port = self._choose_port()
            except SolverError as exc:
                with self._lock:
                    self._state = "failed"
                    self._detail = str(exc)
                return self.status()
            if not self.python_exe:
                with self._lock:
                    self._state = "failed"
                    self._detail = "generator Python not found; open Environment setup"
                return self.status()
            cap = self.effective_pool_cap()
            token = secrets.token_hex(16)
            self._rotate_log()
            env = self._child_env(port, token, cap)
            argv = [self.python_exe, str(self.service_dir / "service.py"), "--port", str(port)]
            with self._lock:
                self._state = "starting"
                self._detail = ""
                self._port = port
                self._cap = cap
                self._token = token
                self._since = self._clock()
                self._pid = None
            try:
                proc = self._spawn_child(argv, env)
            except (OSError, ValueError) as exc:
                with self._lock:
                    self._state = "failed"
                    self._detail = f"could not start the solver: {exc}"
                return self.status()
            record = {"pid": proc.pid, "port": port, "token": token, "started": self._since}
            with self._lock:
                self._proc = proc
                self._pid = proc.pid
                self._record = record
                self._write_record(record)
            self._start_pump(proc)
            threading.Thread(target=self._monitor, args=(proc,), daemon=True,
                             name="manual-solve-monitor").start()
            if not self._wait_healthy(port, token):
                proc_exited = proc.poll() is not None
                self._force_stop(proc)
                with self._lock:
                    self._proc = None
                    self._state = "failed"
                    self._detail = ("the solver exited during startup"
                                    if proc_exited else
                                    f"the solver did not answer within {int(self.health_timeout_s)}s")
                self._remove_record()
                return self.status()
            try:
                self._solver_http("POST", "/api/view", body={"tab": "solver"},
                                  port=port, token=token)
                self._solver_http("POST", "/api/pool_cap", body={"cap": cap},
                                  port=port, token=token)
            except SolverError as exc:
                self._force_stop(proc)
                with self._lock:
                    self._proc = None
                    self._state = "failed"
                    self._detail = f"the solver did not accept its configuration: {exc}"
                self._remove_record()
                return self.status()
            with self._lock:
                if self._state == "starting":
                    self._state = "running"
                    self._detail = ""
            return self.status()
        finally:
            self._op_lock.release()

    def stop(self) -> dict:
        if not self._op_lock.acquire(blocking=False):
            return self.status()
        try:
            with self._lock:
                state, proc, record = self._state, self._proc, self._record
            if state == "stopped":
                orphan = self._find_orphan()
                if not orphan:
                    return self.status()
                record = orphan
            with self._lock:
                self._state = "stopping"
            if record is None:
                record = self._read_record()
            if record:
                self._reap(record, proc if proc is not None and proc.poll() is None else None)
            elif proc is not None:
                self._force_stop(proc)
            with self._lock:
                self._state = "stopped"
                self._detail = ""
                self._proc = None
                self._record = None
                self._pid = self._port = None
                self._exit_code = None
            return self.status()
        finally:
            self._op_lock.release()

    def shutdown(self) -> None:
        """Gateway shutdown hook (runs off the event loop via asyncio.to_thread)."""
        try:
            self.stop()
        except Exception:
            pass

    def set_pool_cap(self, cap: int) -> int:
        """Clamp 0..16 into the config and apply it live when the solver runs."""
        cap = max(0, min(MAX_CAP, int(cap)))
        self.cfg.pool_cap = cap
        effective = self.effective_pool_cap()
        with self._lock:
            running = self._state == "running"
            port, token = self._port, self._token
        if running and port:
            self._solver_http("POST", "/api/pool_cap", body={"cap": effective},
                              port=port, token=token)
            with self._lock:
                self._cap = effective
        return effective

    # -- status
    def _exits_available(self):
        """Exit count for the recommendation; None before the first start."""
        if not self.exits_path.exists():
            return None
        return len(read_exits(self.exits_path))

    def _recommendation(self) -> dict:
        return recommend_pool_cap(exits=self._exits_available())

    def effective_pool_cap(self) -> int:
        configured = int(getattr(self.cfg, "pool_cap", 0) or 0)
        if configured > 0:
            return max(MIN_CAP, min(MAX_CAP, configured))
        return int(self._recommendation()["cap"])

    def status(self) -> dict:
        with self._lock:
            state, detail = self._state, self._detail
            pid, port, since, exit_code = self._pid, self._port, self._since, self._exit_code
        if state in ("stopped", "crashed", "failed"):
            orphan = self._find_orphan()
            if orphan:
                with self._lock:
                    self._state = state = "orphan"
                    self._detail = detail = "a solver from a previous gateway run is still running"
                    pid, port = orphan.get("pid"), orphan.get("port")
        if state == "running" and port:
            token = self._token
            if self._health(port, token, timeout=2.0) is None:
                detail = detail or "the solver is not answering health checks (unresponsive)"
        recommendation = self._recommendation()
        configured = int(getattr(self.cfg, "pool_cap", 0) or 0)
        effective = max(MIN_CAP, min(MAX_CAP, configured)) if configured else recommendation["cap"]
        if state == "running":
            with self._lock:
                effective = self._cap or effective
        chrome = find_chrome()
        exits = self._exits_available()
        return {
            "state": state,
            "detail": detail,
            "pid": pid, "port": port, "since": since, "exit_code": exit_code,
            "config": {"port": int(getattr(self.cfg, "port", 0) or 0),
                       "pool_cap": configured,
                       "dry_run": bool(getattr(self.cfg, "dry_run", False)),
                       "ip_sources": list(getattr(self.cfg, "ip_sources", []) or [])},
            "effective_pool_cap": effective,
            "recommendation": recommendation,
            "chrome": {"ok": bool(chrome), "path": chrome or ""},
            "exits": exits if exits is not None else 0,
            "log_tail": self._log_tail(),
        }
