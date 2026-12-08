"""Experiment A: read-access benchmarks for the converted format matrix.

Measures three read patterns per converted file:

* **full** -- read the whole file into a GeoDataFrame.
* **bbox** -- read only features within a fixed bounding box (Utrecht centre /
  Amsterdam). Uses native spatial pushdown where available (GeoParquet covering
  bbox, FlatGeobuf spatial index) and an in-memory spatial filter otherwise.
* **subset** -- read a subset of attribute columns plus geometry (column
  projection), exercising columnar formats' projection pushdown.

Each read runs as a fresh process under the harness; the read itself is the
timed ``read`` stage, and ``output_rows`` records how many features came back
(a correctness/selectivity check).

The exact read APIs are verified against the installed libraries before the run.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "src"))

from harness import StageRecorder, run_benchmarked  # noqa: E402

# Fixed bounding boxes (EPSG:4326, minx, miny, maxx, maxy).
BBOX = {
    "utrecht": (5.10, 52.08, 5.14, 52.10),       # Utrecht city centre
    "netherlands": (4.85, 52.35, 4.95, 52.40),   # central Amsterdam
}

# Attribute subset per layer (plus geometry) for the column-subset read.
SUBSET_COLS = {
    "point": ["postcode"],
    "line": ["gme_naam"],
    "polygon": ["Hoofdgroep"],
}


# --------------------------------------------------------------------------- #
# Read strategies (format-specific)                                            #
# --------------------------------------------------------------------------- #
def read_full(path: str, fmt: str):
    """Read an entire converted file into a GeoDataFrame."""
    import geopandas as gpd

    if fmt == "geoparquet":
        return gpd.read_parquet(path)
    if fmt == "geoarrow":
        import pyarrow.feather as feather
        return gpd.GeoDataFrame.from_arrow(feather.read_table(path))
    if fmt in ("flatgeobuf", "shapefile"):
        import pyogrio
        return pyogrio.read_dataframe(path)
    raise ValueError(fmt)


def read_bbox(path: str, fmt: str, bbox: tuple):
    """Read features intersecting ``bbox`` (native pushdown where possible)."""
    import geopandas as gpd

    if fmt == "geoparquet":
        try:
            return gpd.read_parquet(path, bbox=bbox)
        except (ValueError, TypeError):
            gdf = gpd.read_parquet(path)
            return gdf.cx[bbox[0]:bbox[2], bbox[1]:bbox[3]]
    if fmt == "geoarrow":
        gdf = read_full(path, fmt)  # Arrow IPC has no spatial index
        return gdf.cx[bbox[0]:bbox[2], bbox[1]:bbox[3]]
    if fmt in ("flatgeobuf", "shapefile"):
        # FlatGeobuf uses its spatial index; Shapefile does a sequential scan.
        import pyogrio
        return pyogrio.read_dataframe(path, bbox=bbox)
    raise ValueError(fmt)


def read_subset(path: str, fmt: str, columns: list[str]):
    """Read only ``columns`` (plus geometry) via column projection."""
    import geopandas as gpd

    if fmt == "geoparquet":
        return gpd.read_parquet(path, columns=[*columns, "geometry"])
    if fmt == "geoarrow":
        import pyarrow.feather as feather
        table = feather.read_table(path, columns=[*columns, "geometry"])
        return gpd.GeoDataFrame.from_arrow(table)
    if fmt in ("flatgeobuf", "shapefile"):
        import pyogrio
        return pyogrio.read_dataframe(path, columns=columns)
    raise ValueError(fmt)


# --------------------------------------------------------------------------- #
# Op mode                                                                      #
# --------------------------------------------------------------------------- #
def read_one(path: str, fmt: str, read_type: str, *, region: str, layer: str) -> dict:
    """Perform one timed read and record the result via the sidecar."""
    rec = StageRecorder(meta={"tool": "read", "region": region, "layer": layer,
                              "op": f"read_{read_type}", "fmt": fmt})
    try:
        with rec.stage("read"):
            if read_type == "full":
                res = read_full(path, fmt)
            elif read_type == "bbox":
                res = read_bbox(path, fmt, BBOX[region])
            elif read_type == "subset":
                res = read_subset(path, fmt, SUBSET_COLS[layer])
            else:
                raise ValueError(read_type)
        return rec.finalize(output_rows=len(res))
    except Exception as exc:  # noqa: BLE001
        import traceback
        return rec.finalize(status="error",
                            error=f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")


def run_matrix(region: str, layer: str, fmt: str, file_path: Path, *, config: str,
               reps: int, csv_path: Path, read_types: list[str],
               wait: float = 3.0, monitor: float = 3.0,
               sample_interval: float = 0.5) -> None:
    """Benchmark the three read types for one converted file across reps."""
    for read_type in read_types:
        for rep in range(1, reps + 1):
            run_dir = (_REPO / "results" / "geobench" / "read"
                       / f"{region}_{layer}_{config}_{read_type}_r{rep}")
            cmd = ["python", str(Path(__file__).resolve()), "read-one",
                   "--file", str(file_path), "--fmt", fmt,
                   "--read-type", read_type, "--region", region, "--layer", layer]
            meta = {"tool": "read", "region": region, "layer": layer,
                    "op": f"read_{read_type}", "fmt": fmt, "config": config,
                    "rep": rep}
            print(f"[read] {region}/{layer}/{config}/{read_type} rep {rep}",
                  flush=True)
            row = run_benchmarked(cmd, meta=meta, outdir=run_dir, wait=wait,
                                  monitor=monitor, sample_interval=sample_interval,
                                  csv_path=csv_path)
            print(f"    status={row.get('status')} read_s={row.get('read_s')} "
                  f"rows={row.get('output_rows')}", flush=True)


def main() -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    one = sub.add_parser("read-one", help="one read (op mode)")
    one.add_argument("--file", required=True)
    one.add_argument("--fmt", required=True, choices=["geoparquet", "geoarrow",
                                                      "flatgeobuf", "shapefile"])
    one.add_argument("--read-type", required=True, choices=["full", "bbox", "subset"])
    one.add_argument("--region", required=True, choices=list(BBOX))
    one.add_argument("--layer", required=True, choices=list(SUBSET_COLS))

    args = parser.parse_args()

    if args.command == "read-one":
        res = read_one(args.file, args.fmt, args.read_type,
                       region=args.region, layer=args.layer)
        print(res.get("status"), res.get("output_rows"), res.get("error", ""))
        if res.get("status") != "ok":
            sys.exit(1)


if __name__ == "__main__":
    main()
