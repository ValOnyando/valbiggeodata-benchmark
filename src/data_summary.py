"""Profile the source Shapefiles and write an append-only data summary.

For every (region, layer) this records the facts a benchmark report must cite:
coordinate reference system, geometry type, feature count, attribute fields
(and whether the expected dissolve key is present), component file sizes, MD5
checksums, and an optional geometry-validity scan.

Design notes
------------
* Metadata (CRS, counts, fields, bounds) comes from :func:`pyogrio.read_info`,
  which uses the Shapefile header and ``fast_feature_count`` -- so it is cheap
  even for the 9.26M-feature Netherlands point layer.
* MD5 is computed by streaming the file in chunks, so the 12 GB
  ``point.dbf`` is hashed without loading it into memory.
* The validity scan loads geometry only (no attributes). Point layers are
  skipped because points/multipoints are always valid, which avoids pulling
  millions of Netherlands point geometries into RAM.
* Output is append-only to ``results/data_summary.csv`` (CLAUDE.md rule 2:
  never overwrite a results file). Each row carries a run_id and timestamp.

Run
---
    python src/data_summary.py                      # all regions, default opts
    python src/data_summary.py --region utrecht
    python src/data_summary.py --no-md5 --validity none
    python src/data_summary.py --validity all        # also validate points
"""

from __future__ import annotations

import argparse
import csv
import datetime as _dt
import hashlib
import uuid
from pathlib import Path
from typing import Any

import pyogrio

# Repository layout: this file lives in <repo>/src.
_REPO = Path(__file__).resolve().parents[1]
_DATA_ROOT = _REPO.parent  # .../BigGeoData, which holds utrecht/ and netherlands/

# Source layout: <root>/<region>/<region>/<layer>.<ext>
_REGIONS = {
    "utrecht": _DATA_ROOT / "utrecht" / "utrecht",
    "netherlands": _DATA_ROOT / "netherlands" / "netherlands",
}

# Expected dissolve/group key per layer (matched case-insensitively; the actual
# field name as stored is recorded separately, e.g. polygon uses "Hoofdgroep").
_KEY_FIELD = {"point": "postcode", "line": "gme_naam", "polygon": "hoofdgroep"}

_COMPONENTS = ("shp", "dbf", "shx", "prj", "cpg")

_CSV_FIELDS = [
    "run_id",
    "timestamp_utc",
    "region",
    "layer",
    "status",
    "geom_type",
    "crs",
    "n_features",
    "n_fields",
    "key_field_expected",
    "key_field_actual",
    "key_field_present",
    "field_names",
    "encoding",
    "dbf_last_update",
    "xmin",
    "ymin",
    "xmax",
    "ymax",
    "shp_bytes",
    "dbf_bytes",
    "shx_bytes",
    "prj_bytes",
    "cpg_bytes",
    "total_bytes",
    "md5_shp",
    "md5_dbf",
    "md5_shx",
    "md5_prj",
    "n_invalid",
    "validity_status",
    "prj_wkt",
    "error",
]


def md5_file(path: Path, chunk: int = 8 << 20) -> str:
    """Return the hex MD5 digest of a file, read in chunks.

    Parameters
    ----------
    path : Path
        File to hash.
    chunk : int, optional
        Read-buffer size in bytes (default 8 MiB).

    Returns
    -------
    str
        Hex MD5 digest, or ``""`` if the file does not exist.
    """
    if not path.exists():
        return ""
    h = hashlib.md5()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _size(path: Path) -> int:
    """Return file size in bytes, or 0 if absent."""
    return path.stat().st_size if path.exists() else 0


def count_invalid(shp: Path) -> int:
    """Count invalid geometries in a layer (geometry-only load).

    Parameters
    ----------
    shp : Path
        Path to the ``.shp`` file.

    Returns
    -------
    int
        Number of features whose geometry fails ``is_valid``.
    """
    # Import here so the cheap metadata path does not require geopandas/shapely.
    gdf = pyogrio.read_dataframe(shp, columns=[], read_geometry=True)
    valid = gdf.geometry.is_valid
    return int((~valid).sum())


def profile_layer(
    region: str,
    layer: str,
    base: Path,
    *,
    do_md5: bool,
    validity: str,
) -> dict[str, Any]:
    """Profile a single (region, layer) and return one CSV row.

    Parameters
    ----------
    region, layer : str
        Region and layer names.
    base : Path
        Directory holding the ``<layer>.*`` components.
    do_md5 : bool
        Whether to compute MD5 checksums (slow for multi-GB ``.dbf``).
    validity : {"none", "nonpoint", "all"}
        Validity-scan policy. ``nonpoint`` skips point/multipoint layers.

    Returns
    -------
    dict
        Row keyed by :data:`_CSV_FIELDS`.
    """
    now = _dt.datetime.now(_dt.timezone.utc).isoformat()
    row: dict[str, Any] = {k: "" for k in _CSV_FIELDS}
    row.update(
        run_id=uuid.uuid4().hex[:12],
        timestamp_utc=now,
        region=region,
        layer=layer,
        status="ok",
    )

    shp = base / f"{layer}.shp"
    if not shp.exists():
        row["status"] = "missing"
        row["error"] = f"not found: {shp}"
        return row

    try:
        info = pyogrio.read_info(shp)
        fields = list(info.get("fields", []))
        expected = _KEY_FIELD.get(layer, "")
        actual = next(
            (f for f in fields if f.lower() == expected.lower()), ""
        )
        bounds = info.get("total_bounds") or (None, None, None, None)

        comp = {e: base / f"{layer}.{e}" for e in _COMPONENTS}
        sizes = {e: _size(p) for e, p in comp.items()}

        row.update(
            geom_type=info.get("geometry_type", ""),
            crs=str(info.get("crs", "")),
            n_features=info.get("features", ""),
            n_fields=len(fields),
            key_field_expected=expected,
            key_field_actual=actual,
            key_field_present=bool(actual),
            field_names="|".join(fields),
            encoding=info.get("encoding", ""),
            dbf_last_update=(info.get("layer_metadata") or {}).get(
                "DBF_DATE_LAST_UPDATE", ""
            ),
            xmin=bounds[0],
            ymin=bounds[1],
            xmax=bounds[2],
            ymax=bounds[3],
            shp_bytes=sizes["shp"],
            dbf_bytes=sizes["dbf"],
            shx_bytes=sizes["shx"],
            prj_bytes=sizes["prj"],
            cpg_bytes=sizes["cpg"],
            total_bytes=sum(sizes.values()),
            prj_wkt=(
                comp["prj"].read_text(encoding="utf-8", errors="replace").strip()
                if comp["prj"].exists()
                else ""
            ),
        )

        if do_md5:
            row.update(
                md5_shp=md5_file(comp["shp"]),
                md5_dbf=md5_file(comp["dbf"]),
                md5_shx=md5_file(comp["shx"]),
                md5_prj=md5_file(comp["prj"]),
            )

        geom = str(info.get("geometry_type", "")).lower()
        is_point = "point" in geom
        if validity == "none" or (validity == "nonpoint" and is_point):
            row["validity_status"] = (
                "skipped-points-valid" if is_point else "skipped"
            )
            row["n_invalid"] = 0 if is_point else ""
        else:
            row["n_invalid"] = count_invalid(shp)
            row["validity_status"] = "scanned"

    except Exception as exc:  # noqa: BLE001 - record failure as a row
        row["status"] = "error"
        row["error"] = f"{type(exc).__name__}: {exc}"

    return row


def write_rows(rows: list[dict[str, Any]], out: Path) -> None:
    """Append rows to the summary CSV, writing a header if new."""
    out.parent.mkdir(parents=True, exist_ok=True)
    new = not out.exists()
    with out.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=_CSV_FIELDS)
        if new:
            writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    """Parse arguments, profile the requested layers, append to the CSV."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--region",
        choices=[*_REGIONS, "all"],
        default="all",
        help="region to profile (default: all)",
    )
    parser.add_argument(
        "--layers",
        default="point,line,polygon",
        help="comma-separated layers (default: point,line,polygon)",
    )
    parser.add_argument(
        "--validity",
        choices=["none", "nonpoint", "all"],
        default="nonpoint",
        help="validity scan policy (default: nonpoint = skip point layers)",
    )
    md5 = parser.add_mutually_exclusive_group()
    md5.add_argument("--md5", dest="md5", action="store_true", default=True)
    md5.add_argument("--no-md5", dest="md5", action="store_false")
    parser.add_argument(
        "--out",
        type=Path,
        default=_REPO / "results" / "data_summary.csv",
        help="output CSV (append-only; default: results/data_summary.csv)",
    )
    args = parser.parse_args()

    regions = list(_REGIONS) if args.region == "all" else [args.region]
    layers = [s.strip() for s in args.layers.split(",") if s.strip()]

    rows: list[dict[str, Any]] = []
    for region in regions:
        base = _REGIONS[region]
        for layer in layers:
            print(f"profiling {region}/{layer} ...", flush=True)
            row = profile_layer(
                region, layer, base, do_md5=args.md5, validity=args.validity
            )
            rows.append(row)
            print(
                f"  status={row['status']} geom={row['geom_type']} "
                f"n={row['n_features']} key={row['key_field_actual']!r} "
                f"invalid={row['n_invalid']} total_bytes={row['total_bytes']}",
                flush=True,
            )

    write_rows(rows, args.out)
    print(f"\nappended {len(rows)} row(s) to {args.out}")


if __name__ == "__main__":
    main()
