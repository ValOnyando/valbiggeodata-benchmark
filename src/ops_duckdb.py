"""Experiment B geoprocessing operations in DuckDB + spatial (multi-threaded).

Twelve operations identical in semantics to :mod:`ops_geopandas`, each run as a
fresh process: read input(s) from the format under test into in-memory tables
via ``ST_Read``, compute, and ``COPY ... TO`` the result in the same format,
recording read / compute / write stage times.

SQL formulations are adapted from the lecturer-group pilot
(``recovered_run/scripts/run_pipeline_nl.py``): whole-layer convex hull as a
chunked hull-of-hulls (``GROUP BY id % 64``) to bound memory, and the
memory-efficient overlay pattern ``ST_Intersection`` first, then
``ST_Union_Agg`` for clip/difference. DuckDB threads and memory_limit are
recorded for every run.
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
QUAD_SEGS = 8
DRIVER = {"shapefile": "ESRI Shapefile", "geoparquet": "Parquet",
          "geoarrow": "Arrow", "flatgeobuf": "FlatGeobuf"}


def _load_sql(table: str, path: str, cols: str, fmt: str) -> str:
    """CREATE TABLE loading a layer with a standardized ``geometry`` column.

    GeoParquet is read natively with ``read_parquet`` (the geometry column comes
    back as a GEOMETRY type); Shapefile/FlatGeobuf are read with ``ST_Read``
    (GDAL), whose geometry column ``geom`` is aliased to ``geometry``. DuckDB's
    bundled GDAL has no Parquet driver, hence the split.
    """
    pre = f"{cols}, " if cols else ""
    if fmt == "geoparquet":
        return f"CREATE TABLE {table} AS SELECT {pre}geometry FROM read_parquet('{path}')"
    return f"CREATE TABLE {table} AS SELECT {pre}geom AS geometry FROM ST_Read('{path}')"


def _compute(con, op: str, inputs: list[str], fmt: str, nbatches: int = 1) -> str:
    """Run the op's load+compute SQL; return the name of the result table.

    ``nbatches`` > 1 processes the point/line-buffer side in that many batches
    (partitioned by a generated row id) and accumulates results, so the heavy
    overlays and the convex hull bound their peak disk-spill / memory to ~1/N of
    the full operation. Batching is exact: each point's full result is computed
    within its batch, and the union of batches equals the single-query result.
    """
    if op == "buffer_point":
        con.execute(_load_sql("src", inputs[0], "postcode", fmt))
        con.execute(f"CREATE TABLE res AS SELECT postcode, "
                    f"ST_Buffer(geometry,{BUFFER_DIST},{QUAD_SEGS}) geometry FROM src")
    elif op == "buffer_line":
        con.execute(_load_sql("src", inputs[0], "gme_naam", fmt))
        con.execute(f"CREATE TABLE res AS SELECT gme_naam, "
                    f"ST_Buffer(geometry,{BUFFER_DIST},{QUAD_SEGS}) geometry FROM src")
    elif op == "buffer_polygon":
        con.execute(_load_sql("src", inputs[0], "Hoofdgroep", fmt))
        con.execute(f"CREATE TABLE res AS SELECT Hoofdgroep, "
                    f"ST_Buffer(geometry,{BUFFER_DIST},{QUAD_SEGS}) geometry FROM src")
    elif op in ("convexhull_pointbuf", "convexhull_linebuf",
                "convexhull_polygonbuf"):
        con.execute(_load_sql("src", inputs[0], "row_number() OVER () id", fmt))
        # Hull-of-hulls (exact, since hull is associative). With nbatches>1 each
        # partial hull is a separate query over 1/N of the rows, so the blocking
        # list() aggregate never materializes all geometries at once (avoids OOM
        # at 9.26M points). nbatches=1 keeps a single chunked query for small data.
        if nbatches > 1:
            con.execute("CREATE TABLE hulls (h GEOMETRY)")
            for k in range(nbatches):
                con.execute("INSERT INTO hulls SELECT "
                            "ST_ConvexHull(ST_Collect(list(geometry))) FROM src "
                            f"WHERE (id % {nbatches}) = {k}")
            con.execute("CREATE TABLE res AS SELECT "
                        "ST_ConvexHull(ST_Collect(list(h))) geometry FROM hulls")
        else:
            n = con.execute("SELECT COUNT(*) FROM src").fetchone()[0]
            nchunks = max(64, n // 20000)
            con.execute(f"CREATE TABLE res AS SELECT "
                        f"ST_ConvexHull(ST_Collect(list(h))) geometry FROM "
                        f"(SELECT ST_ConvexHull(ST_Collect(list(geometry))) h FROM src "
                        f"GROUP BY (id % {nchunks}))")
    elif op == "dissolve_pointbuf":
        con.execute(_load_sql("src", inputs[0], "postcode", fmt))
        con.execute("CREATE TABLE res AS SELECT postcode, "
                    "ST_Union_Agg(geometry) geometry FROM src GROUP BY postcode")
    elif op == "dissolve_linebuf":
        con.execute(_load_sql("src", inputs[0], "gme_naam", fmt))
        con.execute("CREATE TABLE res AS SELECT gme_naam, "
                    "ST_Union_Agg(geometry) geometry FROM src GROUP BY gme_naam")
    elif op == "dissolve_polygon":
        con.execute(_load_sql("src", inputs[0], "Hoofdgroep", fmt))
        con.execute("CREATE TABLE res AS SELECT Hoofdgroep, "
                    "ST_Union_Agg(geometry) geometry FROM src GROUP BY Hoofdgroep")
    elif op == "clip":
        con.execute(_load_sql("a", inputs[0], "row_number() OVER () id, postcode", fmt))
        con.execute(_load_sql("b", inputs[1], "", fmt))
        con.execute("CREATE TABLE res (postcode VARCHAR, geometry GEOMETRY)")
        for k in range(nbatches):
            con.execute("INSERT INTO res SELECT any_value(postcode), "
                        "ST_Union_Agg(ST_Intersection(a.geometry,b.geometry)) "
                        "FROM a JOIN b ON ST_Intersects(a.geometry,b.geometry) "
                        f"WHERE (a.id % {nbatches}) = {k} GROUP BY a.id")
    elif op == "difference":
        con.execute(_load_sql("a", inputs[0], "row_number() OVER () id, postcode", fmt))
        con.execute(_load_sql("b", inputs[1], "", fmt))
        con.execute("CREATE TABLE res (postcode VARCHAR, geometry GEOMETRY)")
        for k in range(nbatches):
            con.execute(
                "INSERT INTO res WITH ov AS (SELECT a.id, "
                "ST_Union_Agg(ST_Intersection(a.geometry,b.geometry)) bgeom "
                "FROM a JOIN b ON ST_Intersects(a.geometry,b.geometry) "
                f"WHERE (a.id % {nbatches}) = {k} GROUP BY a.id) "
                "SELECT a.postcode, CASE WHEN ov.bgeom IS NULL THEN a.geometry "
                "ELSE ST_Difference(a.geometry, ov.bgeom) END "
                f"FROM a LEFT JOIN ov USING(id) WHERE (a.id % {nbatches}) = {k}")
        con.execute("DELETE FROM res WHERE ST_IsEmpty(geometry)")
    elif op == "intersection":
        con.execute(_load_sql("a", inputs[0], "row_number() OVER () id, postcode", fmt))
        con.execute(_load_sql("b", inputs[1], "gme_naam", fmt))
        con.execute("CREATE TABLE res (postcode VARCHAR, gme_naam VARCHAR, "
                    "geometry GEOMETRY)")
        for k in range(nbatches):
            con.execute("INSERT INTO res SELECT postcode, gme_naam, g FROM "
                        "(SELECT a.postcode, b.gme_naam, "
                        "ST_Intersection(a.geometry,b.geometry) g "
                        "FROM a JOIN b ON ST_Intersects(a.geometry,b.geometry) "
                        f"WHERE (a.id % {nbatches}) = {k}) WHERE NOT ST_IsEmpty(g)")
    else:
        raise ValueError(f"unknown op: {op}")
    return "res"


def run_op(op: str, region: str, fmt: str, inputs: list[str], out: str,
           *, threads: int, memory_limit: str, tmp_dir: str | None = None,
           nbatches: int = 1) -> dict:
    """Execute one operation with read/compute/write stage timing."""
    import duckdb

    rec = StageRecorder(meta={"tool": "duckdb", "region": region, "op": op,
                              "fmt": fmt, "duckdb_threads": threads,
                              "duckdb_memory_limit": memory_limit})
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        # Required for correct GDAL COPY TO axis order on EPSG:4326 (lon/lat is
        # stored XY); without it DuckDB v2.0 refuses GDAL writes with an SRS.
        con.execute("SET geometry_always_xy = true")
        con.execute(f"PRAGMA threads={threads}")
        con.execute(f"PRAGMA memory_limit='{memory_limit}'")
        con.execute("SET preserve_insertion_order=false")
        if tmp_dir:
            Path(tmp_dir).mkdir(parents=True, exist_ok=True)
            con.execute(f"SET temp_directory='{tmp_dir}'")

        # Load + compute are both timed as 'compute' here because ST_Read does the
        # read inside the SQL engine; a separate load-only timing is recorded by
        # splitting at the first compute statement would require re-reading. We
        # instead time the whole load+compute as 'compute' and the COPY as
        # 'write'; 'read' is reported as 0 (DuckDB reads lazily within compute).
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        with rec.stage("read"):
            pass  # DuckDB reads lazily inside the compute SQL (ST_Read)
        with rec.stage("compute"):
            res_tbl = _compute(con, op, inputs, fmt, nbatches)
            nrows = con.execute(f"SELECT COUNT(*) FROM {res_tbl}").fetchone()[0]
        with rec.stage("write"):
            if os.path.exists(out):
                os.remove(out)
            if fmt == "geoparquet":
                # DuckDB's bundled GDAL has no Parquet driver; native COPY writes
                # GeoParquet (geometry column) that GeoPandas reads back.
                con.execute(f"COPY (SELECT * FROM {res_tbl}) TO '{out}' "
                            f"(FORMAT parquet)")
            else:
                con.execute(f"COPY (SELECT * FROM {res_tbl}) TO '{out}' "
                            f"WITH (FORMAT GDAL, DRIVER '{DRIVER[fmt]}')")
        nbytes = os.path.getsize(out) if os.path.exists(out) else None
        return rec.finalize(output_rows=nrows, output_bytes=nbytes,
                            duckdb_threads=threads, duckdb_memory_limit=memory_limit)
    except Exception as exc:  # noqa: BLE001
        import traceback
        return rec.finalize(status="error", duckdb_threads=threads,
                            duckdb_memory_limit=memory_limit,
                            error=f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")
    finally:
        con.close()


def main() -> None:
    """CLI: run one DuckDB operation (see module docstring)."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--op", required=True)
    p.add_argument("--region", required=True)
    p.add_argument("--fmt", required=True, choices=list(DRIVER))
    p.add_argument("--in", dest="inputs", required=True, nargs="+")
    p.add_argument("--out", required=True)
    p.add_argument("--threads", type=int, default=8)
    p.add_argument("--memory-limit", default="8GB")
    p.add_argument("--tmp-dir", default=None)
    p.add_argument("--batches", type=int, default=1,
                   help="batch the heavy ops into N parts to bound spill/memory")
    args = p.parse_args()
    res = run_op(args.op, args.region, args.fmt, args.inputs, args.out,
                 threads=args.threads, memory_limit=args.memory_limit,
                 tmp_dir=args.tmp_dir, nbatches=args.batches)
    print(res.get("status"), "rows:", res.get("output_rows"), res.get("error", "")[:200])
    if res.get("status") != "ok":
        sys.exit(1)


if __name__ == "__main__":
    main()
