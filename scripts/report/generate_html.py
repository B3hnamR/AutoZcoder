#!/usr/bin/env python3
"""CLI wrapper around :mod:`zcode_gateway.run_report`.

Kept as a standalone script so it can be used without starting the gateway:

    python scripts/report/generate_html.py --data-dir generator-data
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from zcode_gateway.run_report import (  # noqa: E402
    build_html,
    classify,
    generate,
    list_reports,
    load_progress,
    parse_worker_log,
    redact,
)

__all__ = [
    "redact", "classify", "parse_worker_log", "load_progress",
    "build_html", "generate", "list_reports",
]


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
