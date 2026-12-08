"""Experiment A: convert source Shapefiles into the format/config matrix.

Three output formats are produced across a matrix of compression, layout and
ordering options, as decided in the assignment brief:

* **GeoParquet** -- uncompressed baseline; zstd L1/L15 and gzip L1/L9 at row
  group 100k; row group 10k vs 500k crossed with original vs Hilbert order; a
  bbox-covering-column variant.
* **GeoArrow (Arrow IPC)** -- uncompressed; lz4_frame L1/L12 and zstd L1/L15;
  record batch 10k vs 500k crossed with original vs Hilbert order. Geometry is
  stored with native GeoArrow encoding (not WKB).
* **FlatGeobuf** -- spatial index on vs off (no internal compression).

This module has two entry points:

``convert-one``
    Perform a single conversion as a *fresh process*, recording read/compute
    (sort)/write stage times via :class:`harness.StageRecorder`. This is what
    the harness wraps with GeoBench.

``run-matrix``
    Driver that iterates the matrix (and repetitions) and runs each conversion
    through :func:`harness.run_benchmarked`, appending rows to a results CSV.

Decisions
---------
* The redundant ``fid`` column is dropped from every layer so the logical data
  is identical across formats and avoids reserved-id collisions (GPKG/FGB).
* Data is EPSG:4326; Hilbert ordering uses :meth:`GeoSeries.hilbert_distance`.
* Writing the full Netherlands point layer (12 GB .dbf, all attributes) is
  memory-heavy; ``--max-rows`` and ``--columns`` allow controlled handling.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[1]
_DATA_ROOT = _REPO.parent
sys.path.insert(0, str(_REPO / "src"))

from harness import StageRecorder, run_benchmarked  # noqa: E402

_REGIONS = {
    "utrecht": _DATA_ROOT / "utrecht" / "utrecht",
    "netherlands": _DATA_ROOT / "netherlands" / "netherlands",
}
_EXT = {"geoparquet": "parquet", "geoarrow": "arrow", "flatgeobuf": "fgb"}


# --------------------------------------------------------------------------- #
# Config matrix                                                                #
# --------------------------------------------------------------------------- #
def _geoparquet_configs() -> list[dict]:
    cfgs: list[dict] = [
        {"id": "gpq_uncompressed", "compression": None, "row_group_size": 100_000,
         "order": "original"},
    ]
    for comp, lvl in [("zstd", 1), ("zstd", 15), ("gzip", 1), ("gzip", 9)]:
        cfgs.append({"id": f"gpq_{comp}{lvl}", "compression": comp,
                     "compression_level": lvl, "row_group_size": 100_000,
                     "order": "original"})
    # Layout x order at a fixed compression (zstd L1).
    for rg in (10_000, 500_000):
        for order in ("original", "hilbert"):
            cfgs.append({"id": f"gpq_rg{rg // 1000}k_{order}", "compression": "zstd",
                         "compression_level": 1, "row_group_size": rg,
                         "order": order})
    cfgs.append({"id": "gpq_bbox", "compression": "zstd", "compression_level": 1,
                 "row_group_size": 100_000, "order": "original",
                 "write_covering_bbox": True})
    for c in cfgs:
        c["fmt"] = "geoparquet"
    return cfgs


def _geoarrow_configs() -> list[dict]:
    cfgs: list[dict] = [
        {"id": "ga_uncompressed", "compression": "uncompressed",
         "chunksize": 100_000, "order": "original"},
    ]
    for comp, lvl in [("lz4", 1), ("lz4", 12), ("zstd", 1), ("zstd", 15)]:
        cfgs.append({"id": f"ga_{comp}{lvl}", "compression": comp,
                     "compression_level": lvl, "chunksize": 100_000,
                     "order": "original"})
    for cs in (10_000, 500_000):
        for order in ("original", "hilbert"):
            cfgs.append({"id": f"ga_rb{cs // 1000}k_{order}", "compression": "zstd",
                         "compression_level": 1, "chunksize": cs, "order": order})
    for c in cfgs:
        c["fmt"] = "geoarrow"
    return cfgs


def _flatgeobuf_configs() -> list[dict]:
    return [
        {"id": "fgb_index", "fmt": "flatgeobuf", "spatial_index": "YES",
         "order": "original"},
        {"id": "fgb_noindex", "fmt": "flatgeobuf", "spatial_index": "NO",
         "order": "original"},
    ]


def all_configs() -> dict[str, dict]:
    """Return the full config matrix keyed by config id."""
    cfgs = _geoparquet_configs() + _geoarrow_configs() + _flatgeobuf_configs()
    return {c["id"]: c for c in cfgs}


# --------------------------------------------------------------------------- #
# Conversion primitives                                                         #
# --------------------------------------------------------------------------- #
def load_layer(region: str, layer: str, *, columns: list[str] | None = None,
               max_rows: int | None = None):
    """Load a source layer as a GeoDataFrame, dropping the redundant ``fid``.

    Parameters
    ----------
    region, layer : str
        Region and layer names.
    columns : list of str, optional
        Attribute columns to read (geometry always included). ``None`` = all.
    max_rows : int, optional
        Read only the first ``max_rows`` features (for memory-bounded testing).
    """
    import geopandas as gpd

    src = _REGIONS[region] / f"{layer}.shp"
    kwargs: dict[str, Any] = {}
    if columns is not None:
        kwargs["columns"] = columns
    if max_rows is not None:
        kwargs["max_features"] = max_rows
    gdf = gpd.read_file(src, engine="pyogrio", **kwargs)
    if "fid" in gdf.columns:
        gdf = gdf.drop(columns=["fid"])
    return gdf


def apply_order(gdf, order: str):
    """Return the GeoDataFrame reordered per ``order`` (``original``/``hilbert``)."""
    if order == "hilbert":
        h = gdf.geometry.hilbert_distance()
        gdf = gdf.iloc[h.argsort(kind="stable").to_numpy()].reset_index(drop=True)
    return gdf


def write_layer(gdf, config: dict, out_path: str | Path) -> None:
    """Write ``gdf`` to ``out_path`` according to ``config``."""
    out_path = str(out_path)
    fmt = config["fmt"]

    if fmt == "geoparquet":
        kwargs: dict[str, Any] = {"compression": config.get("compression")}
        if config.get("compression_level") is not None:
            kwargs["compression_level"] = config["compression_level"]
        if config.get("row_group_size") is not None:
            kwargs["row_group_size"] = config["row_group_size"]
        if config.get("write_covering_bbox"):
            kwargs["write_covering_bbox"] = True
        gdf.to_parquet(out_path, **kwargs)

    elif fmt == "geoarrow":
        import pyarrow as pa
        import pyarrow.feather as feather

        table = pa.table(gdf.to_arrow(geometry_encoding="geoarrow"))
        kwargs = {"compression": config["compression"],
                  "chunksize": config.get("chunksize")}
        if config.get("compression_level") is not None:
            kwargs["compression_level"] = config["compression_level"]
        feather.write_feather(table, out_path, **kwargs)

    elif fmt == "flatgeobuf":
        import pyogrio

        pyogrio.write_dataframe(
            gdf, out_path, driver="FlatGeobuf",
            layer_options={"SPATIAL_INDEX": config["spatial_index"]},
        )

    else:
        raise ValueError(f"unknown format: {fmt}")


# --------------------------------------------------------------------------- #
# Op mode: one conversion with stage timing                                    #
# --------------------------------------------------------------------------- #
def convert_one(region: str, layer: str, config_id: str, out_path: str | Path,
                *, columns: list[str] | None = None,
                max_rows: int | None = None) -> dict:
    """Perform one conversion, recording read/compute/write stages."""
    config = all_configs()[config_id]
    rec = StageRecorder(meta={"tool": "convert", "region": region, "layer": layer,
                              "op": "convert", "fmt": config["fmt"],
                              "config": config_id})
    try:
        with rec.stage("read"):
            gdf = load_layer(region, layer, columns=columns, max_rows=max_rows)
        with rec.stage("compute"):
            gdf = apply_order(gdf, config.get("order", "original"))
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        with rec.stage("write"):
            write_layer(gdf, config, out_path)
        nbytes = os.path.getsize(out_path)
        return rec.finalize(output_rows=len(gdf), output_bytes=nbytes)
    except Exception as exc:  # noqa: BLE001
        import traceback
        return rec.finalize(status="error",
                            error=f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")


# --------------------------------------------------------------------------- #
# Driver: run the matrix through the harness                                   #
# --------------------------------------------------------------------------- #
def run_matrix(region: str, layers: list[str], *, reps: int,
               out_root: Path, csv_path: Path, config_ids: list[str] | None = None,
               wait: float = 3.0, monitor: float = 3.0, sample_interval: float = 0.5,
               keep_files: bool = False, max_rows: int | None = None) -> None:
    """Run the conversion matrix for ``region`` across ``layers`` and ``reps``."""
    configs = all_configs()
    ids = config_ids or list(configs)
    for layer in layers:
        for cid in ids:
            fmt = configs[cid]["fmt"]
            for rep in range(1, reps + 1):
                out_file = out_root / region / layer / f"{cid}.{_EXT[fmt]}"
                run_dir = (_REPO / "results" / "geobench" / "convert"
                           / f"{region}_{layer}_{cid}_r{rep}")
                cmd = [
                    "python", str(Path(__file__).resolve()), "convert-one",
                    "--region", region, "--layer", layer, "--config-id", cid,
                    "--out", str(out_file),
                ]
                if max_rows is not None:
                    cmd += ["--max-rows", str(max_rows)]
                meta = {"tool": "convert", "region": region, "layer": layer,
                        "op": "convert", "fmt": fmt, "config": cid, "rep": rep}
                print(f"[run-matrix] {region}/{layer}/{cid} rep {rep}", flush=True)
                row = run_benchmarked(cmd, meta=meta, outdir=run_dir, wait=wait,
                                      monitor=monitor, sample_interval=sample_interval,
                                      csv_path=csv_path)
                print(f"    status={row.get('status')} "
                      f"write_s={row.get('write_s')} bytes={row.get('output_bytes')}",
                      flush=True)
                if not keep_files and out_file.exists():
                    out_file.unlink()


# --------------------------------------------------------------------------- #
# CLI                                                                          #
# --------------------------------------------------------------------------- #
def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    one = sub.add_parser("convert-one", help="one conversion (op mode)")
    one.add_argument("--region", required=True, choices=list(_REGIONS))
    one.add_argument("--layer", required=True)
    one.add_argument("--config-id", required=True)
    one.add_argument("--out", required=True)
    one.add_argument("--max-rows", type=int, default=None)
    one.add_argument("--columns", default=None,
                     help="comma-separated attribute columns (default: all)")

    mx = sub.add_parser("run-matrix", help="run the matrix through the harness")
    mx.add_argument("--region", required=True, choices=list(_REGIONS))
    mx.add_argument("--layers", default="point,line,polygon")
    mx.add_argument("--reps", type=int, default=3)
    mx.add_argument("--config-ids", default=None,
                    help="comma-separated subset of config ids (default: all)")
    mx.add_argument("--out-root", default=str(_REPO / "data" / "converted"))
    mx.add_argument("--csv", default=str(_REPO / "results" / "raw" / "convert.csv"))
    mx.add_argument("--keep-files", action="store_true")
    mx.add_argument("--max-rows", type=int, default=None)

    ls = sub.add_parser("list", help="list the config matrix")
    ls.add_argument("--region", default=None)

    args = parser.parse_args()

    if args.command == "convert-one":
        cols = args.columns.split(",") if args.columns else None
        res = convert_one(args.region, args.layer, args.config_id, args.out,
                          columns=cols, max_rows=args.max_rows)
        print(res.get("status"), res.get("output_bytes"), res.get("error", ""))
        if res.get("status") != "ok":
            sys.exit(1)

    elif args.command == "run-matrix":
        run_matrix(
            args.region, args.layers.split(","), reps=args.reps,
            out_root=Path(args.out_root), csv_path=Path(args.csv),
            config_ids=args.config_ids.split(",") if args.config_ids else None,
            keep_files=args.keep_files, max_rows=args.max_rows,
        )

    elif args.command == "list":
        configs = all_configs()
        print(f"{len(configs)} configs:")
        for cid, c in configs.items():
            print(f"  {cid:<24} fmt={c['fmt']:<11} "
                  f"{ {k: v for k, v in c.items() if k not in ('id', 'fmt')} }")


if __name__ == "__main__":
    main()
