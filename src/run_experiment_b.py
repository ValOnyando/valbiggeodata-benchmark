"""Orchestrate Experiment B: run the 12 geoprocessing ops per tool and format.

For each (region, tool, format) the 12 ops run in dependency order, chaining the
buffer outputs. Two modes:

* ``--bench`` wraps each op with the GeoBench harness (results -> results/raw/ops.csv).
* default (direct) runs each op as a plain subprocess for a fast correctness
  pass whose outputs feed ``validate.py``.

Op outputs are written to ``outputs/exp_b/<region>/<tool>/<fmt>/<op>.<ext>`` so
chained ops and validation can read them.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "src"))

import convert  # noqa: E402  (for source dirs)
from harness import run_benchmarked  # noqa: E402

_EXT = {"geoparquet": "parquet", "geoarrow": "arrow", "flatgeobuf": "fgb",
        "shapefile": "shp"}
_OPS_MODULE = {"duckdb": "ops_duckdb.py", "geopandas": "ops_geopandas.py",
               "qgis": "ops_qgis.py"}

# op -> input keys ('src:<layer>' = source layer in the format under test;
# 'op:<name>' = a prior op's output)
OPS = [
    ("buffer_point", ["src:point"]),
    ("buffer_line", ["src:line"]),
    ("buffer_polygon", ["src:polygon"]),
    ("convexhull_pointbuf", ["op:buffer_point"]),
    ("convexhull_linebuf", ["op:buffer_line"]),
    ("convexhull_polygonbuf", ["op:buffer_polygon"]),
    ("dissolve_pointbuf", ["op:buffer_point"]),
    ("dissolve_linebuf", ["op:buffer_line"]),
    ("dissolve_polygon", ["src:polygon"]),
    ("clip", ["op:buffer_point", "op:buffer_line"]),
    ("difference", ["op:buffer_point", "op:buffer_line"]),
    ("intersection", ["op:buffer_point", "op:buffer_line"]),
]


def src_path(region: str, layer: str, fmt: str, cloud_config: str) -> Path:
    """Resolve the source layer path in the format under test."""
    if fmt == "shapefile":
        return convert._REGIONS[region] / f"{layer}.shp"
    return _REPO / "data" / "converted" / region / layer / f"{cloud_config}.{_EXT[fmt]}"


def out_path(region: str, tool: str, fmt: str, op: str) -> Path:
    """Return the output path for one op under outputs/exp_b."""
    return (_REPO / "outputs" / "exp_b" / region / tool / fmt
            / f"{op}.{_EXT[fmt]}")


def resolve_inputs(keys: list[str], region: str, tool: str, fmt: str,
                   cloud_config: str) -> list[str]:
    """Resolve an op's input paths (source layer or prior op outputs)."""
    paths = []
    for k in keys:
        kind, name = k.split(":", 1)
        if kind == "src":
            paths.append(str(src_path(region, name, fmt, cloud_config)))
        else:
            paths.append(str(out_path(region, tool, fmt, name)))
    return paths


def run_matrix(region: str, tools: list[str], fmts: list[str], *, reps: int,
               cloud_config: str, bench: bool, csv_path: Path,
               threads: int, memory_limit: str, tmp_dir: str,
               wait: float, monitor: float, sample_interval: float,
               ops_filter: list[str] | None = None, batches: int = 1) -> int:
    """Run the op matrix; return the number of failed ops."""
    failures = 0
    ops = [(o, k) for o, k in OPS if not ops_filter or o in ops_filter]
    for tool in tools:
        module = str(_REPO / "src" / _OPS_MODULE[tool])
        for fmt in fmts:
            for rep in range(1, reps + 1):
                for op, keys in ops:
                    inputs = resolve_inputs(keys, region, tool, fmt, cloud_config)
                    out = out_path(region, tool, fmt, op)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    cmd = ["python", module, "--op", op, "--region", region,
                           "--fmt", fmt, "--in", *inputs, "--out", str(out)]
                    if tool == "duckdb":
                        cmd += ["--threads", str(threads),
                                "--memory-limit", memory_limit,
                                "--tmp-dir", tmp_dir, "--batches", str(batches)]
                    label = f"{region}/{tool}/{fmt}/{op} r{rep}"
                    print(f"[exp-b] {label}", flush=True)
                    if bench:
                        meta = {"tool": tool, "region": region, "op": op,
                                "fmt": fmt, "config": cloud_config, "rep": rep}
                        if tool == "duckdb":
                            meta.update(duckdb_threads=threads,
                                        duckdb_memory_limit=memory_limit)
                        run_dir = (_REPO / "results" / "geobench" / "exp_b"
                                   / f"{region}_{tool}_{fmt}_{op}_r{rep}")
                        row = run_benchmarked(cmd, meta=meta, outdir=run_dir,
                                              wait=wait, monitor=monitor,
                                              sample_interval=sample_interval,
                                              csv_path=csv_path)
                        ok = row.get("status") == "ok"
                        print(f"    status={row.get('status')} "
                              f"compute_s={row.get('compute_s')} "
                              f"rows={row.get('output_rows')}", flush=True)
                    else:
                        r = subprocess.run(cmd, capture_output=True, text=True)
                        ok = r.returncode == 0 and out.exists()
                        print(f"    rc={r.returncode} "
                              f"{(r.stdout or r.stderr).strip()[:160]}", flush=True)
                    if not ok:
                        failures += 1
    return failures


def main() -> None:
    """CLI: run the Experiment B op matrix (see module docstring)."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--region", required=True, choices=list(convert._REGIONS))
    p.add_argument("--tools", default="duckdb,geopandas")
    p.add_argument("--fmts", default="geoparquet,shapefile")
    p.add_argument("--cloud-config", default="gpq_zstd1",
                   help="Exp A config id for the cloud format source files")
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--ops", default=None,
                   help="comma-separated subset of ops to run (default: all 12)")
    p.add_argument("--bench", action="store_true",
                   help="wrap each op with the GeoBench harness")
    p.add_argument("--csv", default=str(_REPO / "results" / "raw" / "ops.csv"))
    p.add_argument("--threads", type=int, default=8)
    p.add_argument("--memory-limit", default="8GB")
    p.add_argument("--batches", type=int, default=1,
                   help="batch heavy DuckDB ops into N parts (bounds spill/memory)")
    p.add_argument("--tmp-dir", default=str(_REPO / "outputs" / "duckdb_tmp"))
    p.add_argument("--wait", type=float, default=2.0)
    p.add_argument("--monitor", type=float, default=2.0)
    p.add_argument("--sample-interval", type=float, default=0.5)
    args = p.parse_args()

    failures = run_matrix(
        args.region, args.tools.split(","), args.fmts.split(","),
        reps=args.reps, cloud_config=args.cloud_config, bench=args.bench,
        csv_path=Path(args.csv), threads=args.threads,
        memory_limit=args.memory_limit, tmp_dir=args.tmp_dir,
        wait=args.wait, monitor=args.monitor, sample_interval=args.sample_interval,
        ops_filter=args.ops.split(",") if args.ops else None, batches=args.batches,
    )
    print(f"\n=== Experiment B done: {failures} failed op(s) ===")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
