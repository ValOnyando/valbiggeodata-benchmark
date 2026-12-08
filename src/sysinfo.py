"""Collect session metadata and provenance for the BigGeoData benchmark.

Captures hardware, operating-system, WSL-memory, git and package-version
information so that every results file can be traced to the exact environment
that produced it (lecturer's benchmarking rules: controlled environment,
listed dependencies, versioned code, provenance).

The script is deliberately dependency-light: system facts are gathered with
standard-library ``subprocess`` calls and ``/proc`` reads, and package versions
are probed with :mod:`importlib.metadata`, so it still runs (degrading
gracefully) before the full pixi environment is installed.

Run
---
    python src/sysinfo.py                 # prints summary, writes JSON
    python src/sysinfo.py --out PATH      # custom output path

Output
------
A JSON document written to ``results/sysinfo_<timestamp>.json`` (append-only;
never overwrites an existing file) plus a human-readable summary on stdout.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import platform
import shutil
import subprocess
from importlib import metadata as _md
from pathlib import Path
from typing import Any

# Packages whose versions matter for reproducibility (CLAUDE.md "Session metadata").
_PACKAGES = [
    "duckdb",
    "geopandas",
    "shapely",
    "pyogrio",
    "pyarrow",
    "gdal",
    "GDAL",
    "fiona",
    "pandas",
    "numpy",
    "psutil",
    "matplotlib",
    "geobench",
]


def _run(cmd: list[str]) -> str:
    """Run a command and return its stdout, or an error marker.

    Parameters
    ----------
    cmd : list of str
        Command and arguments to execute.

    Returns
    -------
    str
        Captured stdout stripped of trailing whitespace, or a short
        ``"<unavailable: ...>"`` marker if the command is missing or fails.
    """
    if shutil.which(cmd[0]) is None:
        return f"<unavailable: {cmd[0]} not found>"
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=30, check=False
        )
        return (out.stdout or out.stderr).strip()
    except (subprocess.SubprocessError, OSError) as exc:  # pragma: no cover
        return f"<unavailable: {exc}>"


def _read_text(path: str) -> str:
    """Read a text file, returning an error marker on failure."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError as exc:
        return f"<unavailable: {exc}>"


def collect_hardware() -> dict[str, Any]:
    """Collect CPU, memory and swap facts.

    Returns
    -------
    dict
        Keys ``lscpu``, ``nproc``, ``free_h``, ``meminfo`` and ``swaps``.
    """
    return {
        "lscpu": _run(["lscpu"]),
        "nproc": _run(["nproc"]),
        "free_h": _run(["free", "-h"]),
        "meminfo": _read_text("/proc/meminfo"),
        "swaps": _read_text("/proc/swaps"),
    }


def collect_os() -> dict[str, Any]:
    """Collect operating-system and kernel identification."""
    return {
        "platform": platform.platform(),
        "system": platform.system(),
        "release": platform.release(),
        "version": platform.version(),
        "machine": platform.machine(),
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "os_release": _read_text("/etc/os-release"),
        "kernel": _run(["uname", "-a"]),
    }


def collect_git() -> dict[str, Any]:
    """Collect the current git commit and working-tree state."""
    return {
        "commit": _run(["git", "rev-parse", "HEAD"]),
        "branch": _run(["git", "rev-parse", "--abbrev-ref", "HEAD"]),
        "status": _run(["git", "status", "--porcelain"]),
        "describe": _run(["git", "describe", "--tags", "--always", "--dirty"]),
    }


def collect_packages() -> dict[str, str]:
    """Probe installed versions of the packages that matter for this benchmark.

    Returns
    -------
    dict
        Mapping of distribution name to version string, or ``"<not installed>"``.
    """
    versions: dict[str, str] = {}
    for name in _PACKAGES:
        if name in versions or name.lower() in {k.lower() for k in versions}:
            continue
        try:
            versions[name] = _md.version(name)
        except _md.PackageNotFoundError:
            versions[name] = "<not installed>"
    return versions


def collect() -> dict[str, Any]:
    """Assemble the full session-metadata document."""
    now = _dt.datetime.now(_dt.timezone.utc)
    return {
        "timestamp_utc": now.isoformat(),
        "hardware": collect_hardware(),
        "os": collect_os(),
        "git": collect_git(),
        "packages": collect_packages(),
    }


def _summary(doc: dict[str, Any]) -> str:
    """Build a short human-readable summary for stdout."""
    pkgs = doc["packages"]
    lines = [
        f"timestamp (UTC) : {doc['timestamp_utc']}",
        f"kernel          : {doc['os']['kernel']}",
        f"python          : {doc['os']['python_version']} "
        f"({doc['os']['python_implementation']})",
        f"git commit      : {doc['git']['commit']}",
        f"nproc           : {doc['hardware']['nproc']}",
        "packages        :",
    ]
    lines += [f"    {name:<12} {ver}" for name, ver in pkgs.items()]
    return "\n".join(lines)


def main() -> None:
    """Parse arguments, collect metadata, write JSON and print a summary."""
    parser = argparse.ArgumentParser(description=__doc__)
    default_dir = Path(__file__).resolve().parents[1] / "results"
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="output JSON path (default: results/sysinfo_<timestamp>.json)",
    )
    args = parser.parse_args()

    doc = collect()

    if args.out is None:
        stamp = _dt.datetime.now().strftime("%Y%m%dT%H%M%S")
        out = default_dir / f"sysinfo_{stamp}.json"
    else:
        out = args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():  # append-only discipline: never overwrite (CLAUDE.md rule 2)
        raise SystemExit(f"refusing to overwrite existing file: {out}")
    out.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    print(_summary(doc))
    print(f"\nwritten: {out}")


if __name__ == "__main__":
    main()
