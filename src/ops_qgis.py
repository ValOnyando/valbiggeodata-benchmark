"""Experiment B (subset) via QGIS `qgis_process` — the desktop-GIS third tool.

QGIS Processing is driven headless through its `qgis_process` CLI (run with
``QT_QPA_PLATFORM=offscreen``). Only the operations whose built-in algorithm
matches our definitions exactly are included — **buffer, convex hull, dissolve**
(the custom pairwise overlays clip/difference/intersection are *not* QGIS
built-ins with our semantics and are left to DuckDB/GeoPandas).

Algorithm mapping (verified against `qgis_process help`):

* buffer  -> ``native:buffer`` (DISTANCE, SEGMENTS=8 to match GEOS quad_segs,
  round cap/join) — area matches DuckDB/GeoPandas to machine precision.
* convex hull (whole layer) -> ``native:minimumboundinggeometry`` TYPE=3
  (``native:convexhull`` is per-feature, so it is *not* used).
* dissolve -> ``native:dissolve`` FIELD=<key> (one multi-feature per key value).

QGIS runs the read -> compute -> write in a single `qgis_process` call, so the
stages are not separable; the whole call is timed as ``compute`` (``read_s``/
``write_s`` are not reported, same limitation as timing a black-box tool). The
op runs as a fresh process wrapped by the harness/GeoBench, which also monitors
the `qgis_process` child.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "src"))

from harness import StageRecorder  # noqa: E402

BUFFER_DIST = 0.0001
SEGMENTS = 8
KEY = {"dissolve_pointbuf": "postcode", "dissolve_linebuf": "gme_naam",
       "dissolve_polygon": "Hoofdgroep"}
SUPPORTED = (["buffer_point", "buffer_line", "buffer_polygon"]
             + ["convexhull_pointbuf", "convexhull_linebuf", "convexhull_polygonbuf"]
             + ["dissolve_pointbuf", "dissolve_linebuf", "dissolve_polygon"])


def _algo(op: str, in_path: str, out_path: str) -> list[str]:
    """Build the qgis_process argument list for an op."""
    if op.startswith("buffer_"):
        return ["run", "native:buffer", f"--INPUT={in_path}",
                f"--DISTANCE={BUFFER_DIST}", f"--SEGMENTS={SEGMENTS}",
                "--END_CAP_STYLE=0", "--JOIN_STYLE=0", "--MITER_LIMIT=2",
                "--DISSOLVE=false", f"--OUTPUT={out_path}"]
    if op.startswith("convexhull_"):
        # TYPE=3 = Convex Hull; no FIELD = one hull over the whole layer.
        return ["run", "native:minimumboundinggeometry", f"--INPUT={in_path}",
                "--TYPE=3", f"--OUTPUT={out_path}"]
    if op.startswith("dissolve_"):
        return ["run", "native:dissolve", f"--INPUT={in_path}",
                f"--FIELD={KEY[op]}", f"--OUTPUT={out_path}"]
    raise ValueError(f"unsupported QGIS op: {op}")


def run_op(op: str, region: str, fmt: str, inputs: list[str], out: str) -> dict:
    """Execute one QGIS op via qgis_process, recording timing + output count."""
    rec = StageRecorder(meta={"tool": "qgis", "region": region, "op": op,
                              "fmt": fmt})
    try:
        if op not in SUPPORTED:
            return rec.finalize(status="error",
                                error=f"op {op} not supported by the QGIS subset")
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        if os.path.exists(out):
            os.remove(out)
        cmd = ["qgis_process", *_algo(op, inputs[0], out)]
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
        # Whole read+compute+write happens inside qgis_process.
        with rec.stage("compute"):
            r = subprocess.run(cmd, capture_output=True, text=True, env=env)
        if r.returncode != 0 or not os.path.exists(out):
            tail = (r.stderr or r.stdout).strip().splitlines()[-5:]
            return rec.finalize(status="error",
                                error=f"qgis_process rc={r.returncode}: "
                                      + " | ".join(tail))
        import pyogrio
        n = pyogrio.read_info(out)["features"]
        nbytes = os.path.getsize(out)
        return rec.finalize(output_rows=n, output_bytes=nbytes)
    except Exception as exc:  # noqa: BLE001
        import traceback
        return rec.finalize(status="error",
                            error=f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")


def main() -> None:
    """CLI: run one QGIS operation (see module docstring)."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--op", required=True)
    p.add_argument("--region", required=True)
    p.add_argument("--fmt", required=True)
    p.add_argument("--in", dest="inputs", required=True, nargs="+")
    p.add_argument("--out", required=True)
    args = p.parse_args()
    res = run_op(args.op, args.region, args.fmt, args.inputs, args.out)
    print(res.get("status"), "rows:", res.get("output_rows"),
          (res.get("error") or "")[:200])
    if res.get("status") != "ok":
        sys.exit(1)


if __name__ == "__main__":
    main()
