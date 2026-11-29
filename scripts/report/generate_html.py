#!/usr/bin/env python3
"""Generate a self-contained HTML report from Auto Generate logs.

No third-party dependencies. Every string is redacted before it reaches the
HTML so the report is safe to share as a support attachment.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from pathlib import Path

JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
PASSWORD_RE = re.compile(r"(?im)^(Password:\s*).+$")
CAPTCHA_PARAM_RE = re.compile(r"(?i)(captcha_verify_param:\s*).+$")
QUERY_KEY_RE = re.compile(r"(?i)([?&]k=)[^&\s\"']+")
CF_TOKEN_RE = re.compile(r"\bcfat_[A-Za-z0-9_-]{8,}\b")
BEARER_RE = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._-]{8,}")
TOKEN_JSON_RE = re.compile(r"(?i)(\"token\"\s*:\s*\")[^\"]+(\")")


def redact(text: str) -> str:
    """Remove credentials from a log line before it is written to a report."""
    if not text:
        return ""
    text = JWT_RE.sub("[REDACTED_JWT]", text)
    text = PASSWORD_RE.sub(r"\1[REDACTED]", text)
    text = CAPTCHA_PARAM_RE.sub(r"\1[REDACTED]", text)
    text = QUERY_KEY_RE.sub(r"\1[REDACTED]", text)
    text = CF_TOKEN_RE.sub("[REDACTED_CF_TOKEN]", text)
    text = BEARER_RE.sub(r"\1[REDACTED]", text)
    text = TOKEN_JSON_RE.sub(r"\1[REDACTED]\2", text)
    return text


def classify(text: str) -> str:
    if "fully created" in text:
        return "qualified"
    if "SIGNUP_RATE_LIMITED" in text:
        return "rate_limited"
    if "Start Plan already active" in text or "Start Plan claimed" in text:
        return "start_plan"
    if "finish_signup: status=200" in text:
        return "token_issued"
    if "Captcha solved!" not in text:
        return "captcha_timeout"
    return "timeout"


def parse_worker_log(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8", errors="replace")
    safe = redact(raw)
    lines = [line.strip() for line in safe.splitlines() if line.strip()]
    email = ""
    for line in lines:
        if line.startswith("Email: "):
            email = line.split("Email: ", 1)[1].strip()
            break
    finish = re.findall(r"finish_signup: status=(\d+)", safe)
    return {
        "id": path.stem,
        "file": path.name,
        "email": email,
        "category": classify(safe),
        "captcha_solved": safe.count("Captcha solved!"),
        "finish_status": finish[-1] if finish else "",
        "last_lines": lines[-5:],
    }


def load_progress(data_dir: Path) -> dict:
    path = data_dir / "auto_generate_progress.json"
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _esc(value) -> str:
    return html.escape(redact(str(value if value is not None else "")))


def build_html(report: dict) -> str:
    status = report.get("status") or "unknown"
    reason = report.get("reason") or ""
    counts = report.get("counts") or {}
    workers = report.get("workers") or []
    events = report.get("events") or []
    config = report.get("config") or {}

    cards = "".join(
        '<div class="card"><span class="k">%s</span><span class="v">%s</span></div>'
        % (_esc(key), _esc(value))
        for key, value in (
            ("Status", status), ("Reason", reason or "-"),
            ("Attempts", counts.get("attempts", 0)),
            ("Qualified", counts.get("qualified", 0)),
            ("Failed", counts.get("failed", 0)),
        )
    )

    rows = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            _esc(w.get("file", "")), _esc(w.get("email", "")),
            _esc(w.get("category", "")), _esc(w.get("finish_status", "")),
            _esc(w.get("captcha_solved", 0)),
        )
        for w in workers
    ) or '<tr><td colspan="5">No worker logs found.</td></tr>'

    timeline = "".join(
        '<li><time>%s</time> %s</li>' % (
            _esc(time.strftime("%H:%M:%S", time.localtime(float(e.get("ts", 0))))),
            _esc(e.get("message", "")),
        )
        for e in events[-40:]
    ) or "<li>No events recorded.</li>"

    config_rows = "".join(
        "<li><code>%s</code>: %s</li>" % (_esc(key), _esc(value))
        for key, value in config.items()
    )

    detail_blocks = "".join(
        "<details><summary>%s</summary><pre>%s</pre></details>" % (
            _esc(w.get("file", "")),
            _esc("\n".join(w.get("last_lines", []))),
        )
        for w in workers
    )

    return """<!doctype html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Auto Generate Report</title>
<style>
:root{color-scheme:dark;--bg:#0e1116;--panel:#161b22;--ink:#e6edf3;--muted:#8b949e;--line:#30363d;--accent:#58a6ff;--warn:#f0883e;--ok:#3fb950}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.6 system-ui,"Segoe UI",Tahoma,sans-serif}
main{max-width:1100px;margin:0 auto;padding:28px}h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:26px 0 10px;color:var(--accent)}
.sub{color:var(--muted);margin-bottom:20px}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px}.k{display:block;color:var(--muted);font-size:12px}.v{font-size:18px;font-weight:700}
table{width:100%%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:right;font-size:12px}th{color:var(--muted)}
ul{padding-right:20px}li{margin:4px 0}time{color:var(--muted);font-family:monospace;margin-left:8px}
code,pre{font-family:ui-monospace,Consolas,monospace}pre{background:#0b0f14;border:1px solid var(--line);border-radius:8px;padding:10px;overflow:auto;direction:ltr;text-align:left}
details{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:8px 12px;margin:6px 0}summary{cursor:pointer;color:var(--warn)}
footer{color:var(--muted);font-size:11px;margin-top:30px;border-top:1px solid var(--line);padding-top:12px}
@media print{body{background:#fff;color:#000}.card,table,details{background:#fff;border-color:#ccc}pre{background:#f6f6f6;color:#000}}
</style></head><body><main>
<h1>گزارش Auto Generate</h1>
<div class="sub">Run: %s &middot; produced %s</div>
<div class="cards">%s</div>
<h2>وضعیت ورکرها</h2><table><thead><tr><th>لاگ</th><th>ایمیل</th><th>دسته</th><th>finish</th><th>کپچا</th></tr></thead><tbody>%s</tbody></table>
<h2>زمانлайн</h2><ul>%s</ul>
<h2>تنظیمات اجرا</h2><ul>%s</ul>
<h2>آخرین خطوط لاگها</h2>%s
<footer>Every value is redacted before rendering. Safe to share as a support attachment.</footer>
</main></body></html>""" % (
        _esc(report.get("run_id", "")),
        _esc(time.strftime("%Y-%m-%d %H:%M:%S")),
        cards, rows, timeline, config_rows, detail_blocks,
    )


def generate(data_dir: Path, run_id: str = "", out_dir: Path | None = None) -> Path:
    data_dir = data_dir.expanduser().resolve()
    out_dir = (out_dir or data_dir / "reports").expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    logs_dir = data_dir / "logs" / "workers"
    pattern = f"auto-{run_id}*.log" if run_id else "auto-*.log"
    logs = sorted(logs_dir.glob(pattern)) if logs_dir.is_dir() else []
    workers = [parse_worker_log(p) for p in logs]

    progress = load_progress(data_dir)
    if run_id and progress.get("id") and not str(progress["id"]).startswith(run_id):
        progress = {}
    counts = dict(progress.get("counts") or {})
    if not counts:
        for category in ("qualified", "token_issued", "start_plan",
                         "rate_limited", "captcha_timeout", "timeout"):
            counts[category] = sum(1 for w in workers if w["category"] == category)

    report = {
        "run_id": run_id or progress.get("id", "latest"),
        "status": progress.get("status", "unknown"),
        "reason": progress.get("reason", ""),
        "counts": counts,
        "config": progress.get("config", {}),
        "events": progress.get("events", []),
        "workers": workers,
    }
    target = out_dir / ("run_%s.html" % re.sub(r"[^A-Za-z0-9_-]", "_", str(report["run_id"])))
    target.write_text(build_html(report), encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True,
                        help="generator-data folder")
    parser.add_argument("--run-id", default="", help="optional Auto Generate run id")
    parser.add_argument("--out", type=Path, default=None, help="output folder")
    args = parser.parse_args(argv)
    try:
        path = generate(args.data_dir, args.run_id, args.out)
    except OSError as exc:
        print(f"report failed: {exc}", file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
