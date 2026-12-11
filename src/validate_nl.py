"""Cross-validate Netherlands Experiment B outputs in-engine with DuckDB.

Computes feature count and total area for each op output with DuckDB
(``SUM(ST_Area(...))`` over ``read_parquet``), which streams the geometries and
never materializes millions of polygons in Python memory (unlike the GeoPandas
path in :mod:`validate`, which OOMs at NL scale). Compares the DuckDB and
GeoPandas variant of each op (count exact, area within 1e-6) and writes
``results/validation_nl.csv``.
"""

from __future__ import annotations

import csv
import os
from pathlib import Path

import duckdb

_REPO = Path(__file__).resolve().parents[1]
_BASE = _REPO / "outputs" / "exp_b" / "netherlands"
_OPS = ["buffer_point", "buffer_line", "buffer_polygon",
        "convexhull_pointbuf", "convexhull_linebuf", "convexhull_polygonbuf",
        "dissolve_pointbuf", "dissolve_linebuf", "dissolve_polygon",
        "clip", "difference", "intersection"]
_TOL = 1e-6


def _metrics(con, path: str):
    """Return (count, total_area) for a GeoParquet file via DuckDB."""
    try:
        return con.execute(
            f"SELECT COUNT(*), SUM(ST_Area(geometry)) FROM read_parquet('{path}')"
        ).fetchone()
    except duckdb.Error:
        return con.execute(
            "SELECT COUNT(*), SUM(ST_Area(ST_GeomFromWKB(geometry))) "
            f"FROM read_parquet('{path}')"
        ).fetchone()


def main() -> None:
    """CLI: DuckDB in-engine cross-validation -> validation_nl.csv."""
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial;")
    con.execute("PRAGMA threads=4")

    data = {}
    for op in _OPS:
        for tool in ("duckdb", "geopandas"):
            p = _BASE / tool / "geoparquet" / f"{op}.parquet"
            if p.exists():
                data[(op, tool)] = _metrics(con, str(p))
                print(f"  {tool}/{op}: {data[(op, tool)]}", flush=True)

    rows = []
    for op in _OPS:
        d = data.get((op, "duckdb"))
        g = data.get((op, "geopandas"))
        row = {"region": "netherlands", "op": op,
               "duckdb_n": d[0] if d else "", "duckdb_area": d[1] if d else "",
               "geopandas_n": g[0] if g else "",
               "geopandas_area": g[1] if g else "", "count_match": "",
               "area_rel_diff": "", "pass": "", "note": ""}
        if d and g:
            ra = d[1] or 0.0
            area_rel = abs((d[1] or 0) - (g[1] or 0)) / abs(ra) if ra else 0.0
            row["count_match"] = d[0] == g[0]
            row["area_rel_diff"] = area_rel
            row["pass"] = bool(d[0] == g[0] and area_rel <= _TOL)
        else:
            row["note"] = ("DuckDB only (GeoPandas exceeded RAM+swap)"
                           if d and not g else "single variant")
        rows.append(row)

    out = _REPO / "results" / "validation_nl.csv"
    with open(out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    npass = sum(1 for r in rows if r["pass"] is True)
    both = sum(1 for r in rows if r["pass"] in (True, False))
    print(f"\ncross-validated (both tools): {npass}/{both} pass -> {out}")
    for r in rows:
        tag = ("PASS" if r["pass"] is True else "FAIL" if r["pass"] is False
               else "single")
        print(f"  {r['op']:<22} {tag:<7} count_match={r['count_match']} "
              f"area_rel_diff={r['area_rel_diff']}")


if __name__ == "__main__":
    main()
