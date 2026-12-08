"""Orchestrate Experiment A for one region: convert (keep files) then read.

Phase 1 runs the conversion matrix (keeping the output files) and appends write
metrics to ``results/raw/convert.csv``. Phase 2 benchmarks full / bbox / subset
reads for each kept file and appends to ``results/raw/read.csv``.

Both phases run every config x layer x rep through the GeoBench-wrapped harness.

Caveat
------
On WSL the OS cache cannot be dropped without root, and conversion warms the
cache for the subsequent reads, so the first read rep is not a true cold read.
The rep index is recorded so rep 1 can be inspected; treat read times as
warm-cache. See the report's limitations.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "src"))

import convert  # noqa: E402
import read_bench  # noqa: E402


def _run_shapefile_baseline(region: str, layers: list[str], read_types: list[str],
                            *, reps: int, read_csv: Path, wait: float, monitor: float,
                            sample_interval: float) -> None:
    """Benchmark full/bbox/subset reads of the original source Shapefiles."""
    print("\n########## SHAPEFILE READ BASELINE ##########", flush=True)
    for layer in layers:
        src = convert._REGIONS[region] / f"{layer}.shp"
        if not src.exists():
            print(f"  [skip] missing source: {src}", flush=True)
            continue
        read_bench.run_matrix(
            region, layer, "shapefile", src, config="shp_original", reps=reps,
            csv_path=read_csv, read_types=read_types, wait=wait, monitor=monitor,
            sample_interval=sample_interval,
        )


def main() -> None:
    """Run both phases of Experiment A for a region."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", required=True, choices=list(convert._REGIONS))
    parser.add_argument("--layers", default="point,line,polygon")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--monitor", type=float, default=2.0)
    parser.add_argument("--wait", type=float, default=2.0)
    parser.add_argument("--sample-interval", type=float, default=0.5,
                        help="during-run sampling interval in seconds")
    parser.add_argument("--config-ids", default=None)
    parser.add_argument("--read-types", default="full,bbox,subset")
    parser.add_argument("--out-root", default=str(_REPO / "data" / "converted"))
    parser.add_argument("--convert-csv",
                        default=str(_REPO / "results" / "raw" / "convert.csv"))
    parser.add_argument("--read-csv",
                        default=str(_REPO / "results" / "raw" / "read.csv"))
    parser.add_argument("--max-rows", type=int, default=None)
    parser.add_argument("--columns", default=None,
                        help="comma-separated attribute columns to load (default: all)")
    parser.add_argument("--load-once", action="store_true",
                        help="load each layer once and write all configs "
                             "(memory-bound regions, e.g. Netherlands)")
    parser.add_argument("--skip-convert", action="store_true",
                        help="reuse existing converted files; run reads only")
    parser.add_argument("--shapefile-baseline", action="store_true",
                        help="also benchmark reads of the original source Shapefiles")
    parser.add_argument("--shapefile-only", action="store_true",
                        help="benchmark ONLY the Shapefile read baseline, nothing else")
    args = parser.parse_args()

    layers = [s.strip() for s in args.layers.split(",") if s.strip()]
    read_types = [s.strip() for s in args.read_types.split(",") if s.strip()]
    configs = convert.all_configs()
    ids = args.config_ids.split(",") if args.config_ids else list(configs)
    out_root = Path(args.out_root)

    print(f"=== Experiment A: {args.region} | layers={layers} | reps={args.reps} "
          f"| {len(ids)} configs | monitor={args.monitor} wait={args.wait} ===",
          flush=True)

    cols = args.columns.split(",") if args.columns else None

    if args.shapefile_only:
        _run_shapefile_baseline(
            args.region, layers, read_types, reps=args.reps,
            read_csv=Path(args.read_csv), wait=args.wait, monitor=args.monitor,
            sample_interval=args.sample_interval,
        )
        print("\n=== Shapefile baseline complete ===", flush=True)
        return

    if not args.skip_convert:
        print("\n########## PHASE 1: CONVERSIONS ##########", flush=True)
        if args.load_once:
            convert.run_matrix_once(
                args.region, layers, out_root=out_root,
                csv_path=Path(args.convert_csv), config_ids=ids,
                wait=args.wait, monitor=args.monitor,
                sample_interval=args.sample_interval, keep_files=True,
                max_rows=args.max_rows, columns=cols,
            )
        else:
            convert.run_matrix(
                args.region, layers, reps=args.reps, out_root=out_root,
                csv_path=Path(args.convert_csv), config_ids=ids,
                wait=args.wait, monitor=args.monitor,
                sample_interval=args.sample_interval, keep_files=True,
                max_rows=args.max_rows,
            )

    print("\n########## PHASE 2: READS ##########", flush=True)
    for layer in layers:
        for cid in ids:
            fmt = configs[cid]["fmt"]
            f = out_root / args.region / layer / f"{cid}.{convert._EXT[fmt]}"
            if not f.exists():
                print(f"  [skip] missing converted file: {f}", flush=True)
                continue
            read_bench.run_matrix(
                args.region, layer, fmt, f, config=cid, reps=args.reps,
                csv_path=Path(args.read_csv), read_types=read_types,
                wait=args.wait, monitor=args.monitor,
                sample_interval=args.sample_interval,
            )

    if args.shapefile_baseline:
        _run_shapefile_baseline(
            args.region, layers, read_types, reps=args.reps,
            read_csv=Path(args.read_csv), wait=args.wait, monitor=args.monitor,
            sample_interval=args.sample_interval,
        )

    print("\n=== Experiment A complete ===", flush=True)


if __name__ == "__main__":
    main()
