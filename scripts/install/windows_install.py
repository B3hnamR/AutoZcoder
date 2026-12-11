#!/usr/bin/env python3
"""Non-destructive installer for the portable ZcodeGateway.exe.

The upstream exe is portable and writes config/accounts/logs beside itself.
This helper puts the exe in a stable folder and keeps data in a separate
folder via the ZGW_DATA_DIR environment variable.

Nothing is deleted or moved: existing files are copied, never overwritten.
Run with --dry-run to see the plan without touching the filesystem.
"""

from __future__ import annotations

import argparse
import filecmp
import os
import shutil
import sys
from pathlib import Path

DATA_ITEMS = (
    "config.yaml",
    "accounts",
    "generator-data",
    "logs",
    "gateway.db",
    "gateway.db-shm",
    "gateway.db-wal",
    "mail-worker",
    "pool.json",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True,
                        help="Path to ZcodeGateway.exe")
    parser.add_argument("--target", type=Path,
                        default=Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ZcodeGateway",
                        help="Installation root (default: %%LOCALAPPDATA%%/ZcodeGateway)")
    parser.add_argument("--data-dir", type=Path, default=None,
                        help="Data folder (default: <target>/data)")
    parser.add_argument("--portable", action="store_true",
                        help="Do not set ZGW_DATA_DIR; keep data beside the exe")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the plan only")
    return parser


def copy_if_missing_source(source: Path, destination: Path, dry_run: bool) -> bool:
    """Copy a file or directory only when the destination does not exist."""
    if not source.exists():
        return False
    if destination.exists():
        return False
    if dry_run:
        return True
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, destination, dirs_exist_ok=False)
    else:
        shutil.copy2(source, destination)
    return True


def install(exe: Path, target: Path, data_dir: Path | None = None,
            portable: bool = False, dry_run: bool = False) -> dict:
    """Install the exe and prepare an isolated data directory."""
    exe = exe.expanduser().resolve()
    target = target.expanduser().resolve()
    if not exe.is_file():
        raise FileNotFoundError(f"executable not found: {exe}")
    if "zcodegateway" not in exe.name.lower():
        raise ValueError("expected a ZcodeGateway executable")

    app_bin = target / "app"
    data = data_dir.expanduser().resolve() if data_dir else target / "data"
    launcher = target / "ZcodeGateway.cmd"

    if not dry_run:
        app_bin.mkdir(parents=True, exist_ok=True)
        data.mkdir(parents=True, exist_ok=True)

    exe_copy = app_bin / exe.name
    copied_exe = False
    if not exe_copy.exists() or (exe_copy.is_file() and not filecmp.cmp(exe, exe_copy, shallow=False)):
        copied_exe = True
        if not dry_run:
            shutil.copy2(exe, exe_copy)

    migrated = []
    if not portable:
        for name in DATA_ITEMS:
            source = exe.parent / name
            destination = data / name
            if copy_if_missing_source(source, destination, dry_run):
                migrated.append(name)

    if not dry_run:
        if portable:
            launcher.write_text(
                '@echo off\n"%s" %%*\n' % exe_copy,
                encoding="ascii",
            )
        else:
            launcher.write_text(
                '@echo off\nset "ZGW_DATA_DIR=%s"\n"%s" %%*\n' % (data, exe_copy),
                encoding="ascii",
            )
        (target / "README.txt").write_text(
            "ZcodeGateway installed.\n"
            "Use ZcodeGateway.cmd to start the gateway.\n"
            "Data folder: %s\n"
            "Portable mode: %s\n" % (data, portable),
            encoding="utf-8",
        )

    return {
        "exe": str(exe_copy),
        "data": str(data) if not portable else str(exe_copy.parent),
        "launcher": str(launcher),
        "copied_exe": copied_exe,
        "migrated": migrated,
        "dry_run": dry_run,
    }


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = install(args.exe, args.target, args.data_dir,
                         portable=args.portable, dry_run=args.dry_run)
    except (OSError, ValueError) as exc:
        print(f"install failed: {exc}", file=sys.stderr)
        return 1
    for key, value in result.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
