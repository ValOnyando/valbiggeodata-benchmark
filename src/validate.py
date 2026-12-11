"""Validate Experiment B op outputs across tools and formats.

For every operation output, compute feature count, total area and invalid-geometry
count, then compare the (tool, format) variants of each (region, op): feature
counts must match exactly and total areas within a relative tolerance (default
1e-6). Results are written to ``results/validation.csv``.

Expected output layout (written by the Experiment B runner)::

    outputs/exp_b/<region>/<tool>/<fmt>/<op>.<ext>

Run
---
    python src/validate.py                      # scan outputs/exp_b
    python src/validate.py --root <dir> --tol 1e-6
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_EXT = {"geoparquet": "parquet", "geoarrow": "arrow", "flatgeobuf": "fgb",
        "shapefile": "shp"}


def read_any(path: Path, fmt: str):
    """Read an output file in the given format into a GeoDataFrame."""
    import geopandas as gpd

    if fmt == "geoparquet":
        return gpd.read_parquet(path)
    if fmt == "geoarrow":
        import pyarrow.feather as feather
        return gpd.GeoDataFrame.from_arrow(feather.read_table(path))
    import pyogrio
    return pyogrio.read_dataframe(path)


def metrics(gdf) -> dict:
    """Return feature count, total area and invalid-geometry count."""
    geom = gdf.geometry
    return {
        "n_features": int(len(gdf)),
        "total_area": float(geom.area.sum()),
        "n_invalid": int((~geom.is_valid).sum()),
    }


def scan(root: Path) -> list[dict]:
    """Compute metrics for every op output under ``root``."""
    rows = []
    for region_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        region = region_dir.name
        for tool_dir in sorted(p for p in region_dir.iterdir() if p.is_dir()):
            tool = tool_dir.name
            for fmt_dir in sorted(p for p in tool_dir.iterdir() if p.is_dir()):
                fmt = fmt_dir.name
                ext = _EXT.get(fmt, "*")
                for f in sorted(fmt_dir.glob(f"*.{ext}")):
                    op = f.stem
                    try:
                        m = metrics(read_any(f, fmt))
                        rows.append({"region": region, "op": op, "tool": tool,
                                     "fmt": fmt, "status": "ok", **m})
                    except Exception as exc:  # noqa: BLE001
                        rows.append({"region": region, "op": op, "tool": tool,
                                     "fmt": fmt, "status": "error",
                                     "n_features": None, "total_area": None,
                                     "n_invalid": None, "error": str(exc)[:200]})
    return rows


def compare(rows: list[dict], tol: float) -> list[dict]:
    """Flag each variant against the reference variant of its (region, op)."""
    from collections import defaultdict

    groups = defaultdict(list)
    for r in rows:
        groups[(r["region"], r["op"])].append(r)

    out = []
    for (region, op), variants in sorted(groups.items()):
        oks = [v for v in variants if v["status"] == "ok"]
        ref = next((v for v in oks if v["tool"] == "geopandas"), oks[0] if oks else None)
        for v in variants:
            rec = dict(v)
            if ref and v["status"] == "ok":
                cnt_ok = v["n_features"] == ref["n_features"]
                ra = ref["total_area"]
                area_rel = abs(v["total_area"] - ra) / abs(ra) if ra else (
                    0.0 if v["total_area"] == 0 else float("inf"))
                rec["ref"] = f"{ref['tool']}/{ref['fmt']}"
                rec["count_match"] = cnt_ok
                rec["area_rel_diff"] = area_rel
                rec["pass"] = bool(cnt_ok and area_rel <= tol)
            else:
                rec["ref"] = ref and f"{ref['tool']}/{ref['fmt']}"
                rec["count_match"] = ""
                rec["area_rel_diff"] = ""
                rec["pass"] = False
            out.append(rec)
    return out


def main() -> None:
    """CLI: scan op outputs, compare variants, write validation.csv."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", default=str(_REPO / "outputs" / "exp_b"))
    p.add_argument("--tol", type=float, default=1e-6)
    p.add_argument("--out", default=str(_REPO / "results" / "validation.csv"))
    args = p.parse_args()

    root = Path(args.root)
    if not root.exists():
        print(f"no outputs at {root}")
        sys.exit(1)
    rows = compare(scan(root), args.tol)

    fields = ["region", "op", "tool", "fmt", "status", "n_features", "total_area",
              "n_invalid", "ref", "count_match", "area_rel_diff", "pass", "error"]
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    n_pass = sum(1 for r in rows if r.get("pass"))
    n_fail = [r for r in rows if not r.get("pass")]
    print(f"validation: {n_pass}/{len(rows)} pass -> {args.out}")
    for r in n_fail:
        print(f"  FAIL {r['region']}/{r['op']} {r['tool']}/{r['fmt']} "
              f"status={r['status']} count_match={r.get('count_match')} "
              f"area_rel_diff={r.get('area_rel_diff')}")


if __name__ == "__main__":
    main()
