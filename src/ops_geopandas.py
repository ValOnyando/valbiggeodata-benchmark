"""Experiment B geoprocessing operations in GeoPandas (Shapely 2 / GEOS).

Twelve operations, identical in semantics to :mod:`ops_duckdb`, each run as a
*fresh process*: read input(s) from the format under test, compute, write the
output in the same format, recording read / compute / write stage times via
:class:`harness.StageRecorder`.

Operations (buffer distance 0.0001 degrees, quadrant segments = 8 to match
DuckDB's ``ST_Buffer`` default):

1-3  buffer point / line / polygon
4-6  convex hull of the point- / line- / polygon-buffer layer (one hull each;
     computed as a chunked hull-of-hulls to bound memory, which is exact because
     ``hull(hull(A) ∪ hull(B)) == hull(A ∪ B)``)
7    dissolve point buffers by postcode
8    dissolve line buffers by gme_naam
9    dissolve raw polygons by Hoofdgroep
10   clip: per point buffer, the union of its intersections with the line
     buffers it meets (point attributes)
11   difference: point buffer minus the union of intersecting line buffers
     (non-overlapping point buffers kept unchanged)
12   intersection: pairwise point-buffer × line-buffer pieces, attributes from
     both, empty pieces dropped

Chained ops read the buffer outputs written by this same tool in the same
format. GeoPandas is single-threaded (the single-threaded baseline vs DuckDB).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "src"))

from harness import StageRecorder  # noqa: E402

BUFFER_DIST = 0.0001
QUAD_SEGS = 8  # Shapely resolution; matches DuckDB ST_Buffer default of 8
KEY = {"point": "postcode", "line": "gme_naam", "polygon": "Hoofdgroep"}


# --------------------------------------------------------------------------- #
# IO                                                                           #
# --------------------------------------------------------------------------- #
def read_layer(path: str, fmt: str):
    """Read a layer from the format under test into a GeoDataFrame."""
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


def write_layer(gdf, path: str, fmt: str) -> None:
    """Write a GeoDataFrame to the format under test."""
    import pyogrio

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    # Drop reserved 'fid' to avoid collisions in some drivers.
    if "fid" in gdf.columns:
        gdf = gdf.drop(columns=["fid"])
    if fmt == "geoparquet":
        gdf.to_parquet(path, compression="zstd", compression_level=1)
    elif fmt == "geoarrow":
        import pyarrow as pa
        import pyarrow.feather as feather
        feather.write_feather(pa.table(gdf.to_arrow(geometry_encoding="geoarrow")),
                              path, compression="zstd", compression_level=1)
    elif fmt == "flatgeobuf":
        pyogrio.write_dataframe(gdf, path, driver="FlatGeobuf",
                                layer_options={"SPATIAL_INDEX": "YES"})
    elif fmt == "shapefile":
        pyogrio.write_dataframe(gdf, path, driver="ESRI Shapefile")
    else:
        raise ValueError(fmt)


# --------------------------------------------------------------------------- #
# Operations                                                                    #
# --------------------------------------------------------------------------- #
def _buffer(gdf, key: str):
    out = gdf[[key, "geometry"]].copy() if key in gdf.columns else gdf[["geometry"]].copy()
    out["geometry"] = gdf.geometry.buffer(BUFFER_DIST, quad_segs=QUAD_SEGS)
    return out


def _convex_hull_all(gdf, nchunks: int = 64):
    """One convex hull over the whole layer, via a chunked hull-of-hulls."""
    import geopandas as gpd
    import shapely

    geoms = gdf.geometry.values
    n = len(geoms)
    groups = (gdf.reset_index(drop=True).index.to_numpy() % nchunks)
    partials = []
    for k in range(min(nchunks, n)):
        chunk = geoms[groups == k]
        if len(chunk):
            partials.append(shapely.convex_hull(shapely.geometrycollections(list(chunk))))
    hull = shapely.convex_hull(shapely.geometrycollections(partials))
    return gpd.GeoDataFrame({"geometry": [hull]}, crs=gdf.crs)


def _dissolve(gdf, key: str):
    return gdf.dissolve(by=key, as_index=False)[[key, "geometry"]]


def _pairwise_intersection(pt_buf, ln_buf):
    """Pairwise point-buffer × line-buffer intersections (both attributes)."""
    import geopandas as gpd

    pt = pt_buf[["postcode", "geometry"]].copy()
    ln = ln_buf[["gme_naam", "geometry"]].copy()
    pt["__pid"] = range(len(pt))
    ov = gpd.overlay(pt, ln, how="intersection", keep_geom_type=False)
    ov = ov[~ov.geometry.is_empty & ov.geometry.notna()]
    return ov


def op_clip(pt_buf, ln_buf):
    """Per point buffer, the union of its intersections with line buffers."""
    ov = _pairwise_intersection(pt_buf, ln_buf)
    diss = ov.dissolve(by="__pid", as_index=False)
    return diss[["postcode", "geometry"]]


def op_difference(pt_buf, ln_buf):
    """Point buffer minus union of intersecting line buffers (others kept)."""
    import geopandas as gpd

    pt2 = pt_buf[["postcode", "geometry"]].copy()
    pt2["__pid"] = range(len(pt2))
    ln = ln_buf[["gme_naam", "geometry"]].copy()
    ovp = gpd.overlay(pt2, ln, how="intersection", keep_geom_type=False)
    ovp = ovp[~ovp.geometry.is_empty & ovp.geometry.notna()]
    union_per_pid = ovp.dissolve(by="__pid", as_index=False)[["__pid", "geometry"]]
    union_per_pid = union_per_pid.rename(columns={"geometry": "bgeom"})
    merged = pt2.merge(union_per_pid, on="__pid", how="left")
    out_geom = []
    for a, b in zip(merged.geometry.values, merged["bgeom"].values):
        if b is None or (hasattr(b, "is_empty") and b.is_empty):
            out_geom.append(a)
        else:
            out_geom.append(a.difference(b))
    res = gpd.GeoDataFrame({"postcode": merged["postcode"].values,
                            "geometry": out_geom}, crs=pt_buf.crs)
    return res[~res.geometry.is_empty & res.geometry.notna()]


def op_intersection(pt_buf, ln_buf):
    """Pairwise point-buffer × line-buffer pieces, attributes from both."""
    ov = _pairwise_intersection(pt_buf, ln_buf)
    return ov[["postcode", "gme_naam", "geometry"]]


# op name -> (list of input layers, function)
def run_op(op: str, region: str, fmt: str, inputs: list[str], out: str):
    """Execute one operation with read/compute/write stage timing."""
    rec = StageRecorder(meta={"tool": "geopandas", "region": region, "op": op,
                              "fmt": fmt})
    try:
        with rec.stage("read"):
            gdfs = [read_layer(p, fmt) for p in inputs]
        with rec.stage("compute"):
            if op == "buffer_point":
                res = _buffer(gdfs[0], "postcode")
            elif op == "buffer_line":
                res = _buffer(gdfs[0], "gme_naam")
            elif op == "buffer_polygon":
                res = _buffer(gdfs[0], "Hoofdgroep")
            elif op in ("convexhull_pointbuf", "convexhull_linebuf",
                        "convexhull_polygonbuf"):
                res = _convex_hull_all(gdfs[0])
            elif op == "dissolve_pointbuf":
                res = _dissolve(gdfs[0], "postcode")
            elif op == "dissolve_linebuf":
                res = _dissolve(gdfs[0], "gme_naam")
            elif op == "dissolve_polygon":
                res = _dissolve(gdfs[0], "Hoofdgroep")
            elif op == "clip":
                res = op_clip(gdfs[0], gdfs[1])
            elif op == "difference":
                res = op_difference(gdfs[0], gdfs[1])
            elif op == "intersection":
                res = op_intersection(gdfs[0], gdfs[1])
            else:
                raise ValueError(f"unknown op: {op}")
        with rec.stage("write"):
            write_layer(res, out, fmt)
        nbytes = os.path.getsize(out) if os.path.exists(out) else None
        return rec.finalize(output_rows=len(res), output_bytes=nbytes)
    except Exception as exc:  # noqa: BLE001
        import traceback
        return rec.finalize(status="error",
                            error=f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")


def main() -> None:
    """CLI: run one GeoPandas operation (see module docstring)."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--op", required=True)
    p.add_argument("--region", required=True)
    p.add_argument("--fmt", required=True)
    p.add_argument("--in", dest="inputs", required=True, nargs="+",
                   help="input file(s) in the format under test")
    p.add_argument("--out", required=True)
    args = p.parse_args()
    res = run_op(args.op, args.region, args.fmt, args.inputs, args.out)
    print(res.get("status"), "rows:", res.get("output_rows"), res.get("error", "")[:200])
    if res.get("status") != "ok":
        sys.exit(1)


if __name__ == "__main__":
    main()
