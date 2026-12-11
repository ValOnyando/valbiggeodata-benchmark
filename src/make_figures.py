"""Generate the report figures from the benchmark result CSVs.

Figures are written to ``report/figures/``. Styling follows the dataviz palette
(categorical hues assigned in fixed order by entity, recessive grid, titles that
state what the figure shows, no dual-axis). Each figure degrades gracefully if
its source rows are missing.

Run
---
    python src/make_figures.py
"""

from __future__ import annotations

import csv
import json
import statistics
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

_REPO = Path(__file__).resolve().parents[1]
_FIG = _REPO / "report" / "figures"
_FIG.mkdir(parents=True, exist_ok=True)

# Validated categorical palette (dataviz skill), assigned by entity in fixed order.
BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
MAGENTA, GREEN = "#ee7fac", "#008a17"
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"
TOOL_COLOR = {"duckdb": BLUE, "geopandas": ORANGE}
FMT_COLOR = {"geoparquet": BLUE, "geoarrow": ORANGE, "flatgeobuf": AQUA,
             "shapefile": YELLOW}

plt.rcParams.update({
    "figure.dpi": 120, "savefig.dpi": 120, "font.size": 10,
    "axes.edgecolor": TEXT2, "axes.labelcolor": TEXT, "text.color": TEXT,
    "xtick.color": TEXT2, "ytick.color": TEXT2, "axes.titlecolor": TEXT,
    "font.family": "DejaVu Sans",
})


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _load(name):
    p = _REPO / "results" / "raw" / name
    return list(csv.DictReader(open(p))) if p.exists() else []


def _style(ax):
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def fig_compression(conv):
    """NL point file size by format/config."""
    rows = {(r["config"]): r for r in conv
            if r["region"] == "netherlands" and r["layer"] == "point"
            and r["status"] == "ok"}
    cfgs = [("gpq_uncompressed", "GeoParquet\nuncompressed", BLUE),
            ("gpq_zstd1", "GeoParquet\nzstd1", BLUE),
            ("gpq_zstd15", "GeoParquet\nzstd15", BLUE),
            ("ga_zstd1", "GeoArrow\nzstd1", ORANGE),
            ("ga_zstd15", "GeoArrow\nzstd15", ORANGE),
            ("fgb_noindex", "FlatGeobuf\nno index", AQUA),
            ("fgb_index", "FlatGeobuf\nindex", AQUA)]
    data = [(lab, _f(rows[c]["output_bytes"]) / 1e6, col)
            for c, lab, col in cfgs if c in rows]
    if not data:
        return
    fig, ax = plt.subplots(figsize=(8, 4.2))
    labs, vals, cols = zip(*data)
    bars = ax.bar(range(len(labs)), vals, color=cols, width=0.68)
    for b, v in zip(bars, vals):
        ax.text(b.get_x() + b.get_width() / 2, v, f"{v:,.0f}",
                ha="center", va="bottom", fontsize=8, color=TEXT)
    ax.set_xticks(range(len(labs)))
    ax.set_xticklabels(labs, fontsize=8)
    ax.set_ylabel("file size (MB)")
    ax.set_title("Netherlands point layer (9.26M features): file size by format",
                 fontsize=11, loc="left")
    _style(ax)
    fig.tight_layout()
    fig.savefig(_FIG / "01_compression_nl_point.png")
    plt.close(fig)


def fig_read_speed(read):
    """NL point read time by format and access pattern (cloud vs Shapefile)."""
    want = [("geoparquet", "gpq_zstd1", "GeoParquet", BLUE),
            ("geoarrow", "ga_zstd1", "GeoArrow", ORANGE),
            ("flatgeobuf", "fgb_index", "FlatGeobuf", AQUA),
            ("shapefile", "shp_original", "Shapefile", YELLOW)]
    types = [("read_full", "full"), ("read_bbox", "bbox"), ("read_subset", "subset")]

    def med(fmt, cfg, op):
        v = [_f(r["read_s"]) for r in read if r["region"] == "netherlands"
             and r["layer"] == "point" and r["fmt"] == fmt and r["config"] == cfg
             and r["op"] == op and r["status"] == "ok" and _f(r["read_s"])]
        return statistics.median(v) if v else None

    fig, ax = plt.subplots(figsize=(8, 4.2))
    n = len(want)
    w = 0.8 / n
    for i, (fmt, cfg, lab, col) in enumerate(want):
        vals = [med(fmt, cfg, op) or 0 for op, _ in types]
        xs = [j + (i - (n - 1) / 2) * w for j in range(len(types))]
        ax.bar(xs, vals, width=w * 0.92, color=col, label=lab)
    ax.set_yscale("log")
    ax.set_xticks(range(len(types)))
    ax.set_xticklabels([t[1] for t in types])
    ax.set_ylabel("read time (s, log scale)")
    ax.set_xlabel("access pattern")
    ax.set_title("Netherlands point layer: read time by format "
                 "(Shapefile ~15x slower on full read)", fontsize=11, loc="left")
    ax.legend(frameon=False, fontsize=9, ncol=4, loc="upper center",
              bbox_to_anchor=(0.5, 1.0))
    _style(ax)
    fig.tight_layout()
    fig.savefig(_FIG / "02_read_speed_nl_point.png")
    plt.close(fig)


def fig_ops_utrecht(ops):
    """Utrecht op compute time, DuckDB vs GeoPandas (median of 3)."""
    order = ["buffer_point", "buffer_line", "buffer_polygon",
             "convexhull_pointbuf", "convexhull_linebuf", "convexhull_polygonbuf",
             "dissolve_pointbuf", "dissolve_linebuf", "dissolve_polygon",
             "clip", "difference", "intersection"]

    def med(op, tool):
        v = [_f(r["compute_s"]) for r in ops if r["region"] == "utrecht"
             and r["fmt"] == "geoparquet" and r["op"] == op and r["tool"] == tool
             and r["status"] == "ok" and _f(r["compute_s"])]
        return statistics.median(v) if v else None

    present = [op for op in order if med(op, "duckdb") and med(op, "geopandas")]
    if not present:
        return
    fig, ax = plt.subplots(figsize=(8, 6))
    y = range(len(present))
    h = 0.26
    tools = [("duckdb", BLUE, "DuckDB", h), ("geopandas", ORANGE, "GeoPandas", 0),
             ("qgis", AQUA, "QGIS (buffer/hull/dissolve)", -h)]
    for tool, col, lab, off in tools:
        ys, xs = [], []
        for i, op in enumerate(present):
            v = med(op, tool)
            if v:
                ys.append(i + off)
                xs.append(v)
                ax.text(v, i + off, f" {v:.1f}", va="center", fontsize=6, color=TEXT2)
        if xs:
            ax.barh(ys, xs, height=h * 0.92, color=col, label=lab)
    ax.set_yticks(list(y))
    ax.set_yticklabels(present, fontsize=8)
    ax.invert_yaxis()
    ax.set_xlabel("compute time (s)")
    ax.set_title("Utrecht op compute time: DuckDB vs GeoPandas vs QGIS "
                 "(GeoParquet, median)", fontsize=10.5, loc="left")
    ax.legend(frameon=False, fontsize=8)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(_FIG / "03_ops_utrecht_duckdb_vs_geopandas.png")
    plt.close(fig)


def fig_ops_nl(ops):
    """Netherlands op compute time, DuckDB vs GeoPandas vs QGIS.

    GeoPandas overlays that exceeded RAM+swap are marked; QGIS covers the
    buffer/convex-hull/dissolve subset only (no overlays by design).
    """
    order = ["buffer_point", "buffer_line", "buffer_polygon",
             "convexhull_pointbuf", "convexhull_linebuf", "convexhull_polygonbuf",
             "dissolve_pointbuf", "dissolve_linebuf", "dissolve_polygon",
             "clip", "difference", "intersection"]

    def val(op, tool):
        rows = [r for r in ops if r["region"] == "netherlands"
                and r["fmt"] == "geoparquet" and r["op"] == op and r["tool"] == tool]
        ok = [_f(r["compute_s"]) for r in rows if r["status"] == "ok" and _f(r["compute_s"])]
        if ok:
            return min(ok), "ok"            # the completing (batched) run
        if rows:
            return None, "error"
        return None, "none"

    present = [op for op in order if val(op, "duckdb")[1] == "ok"]
    if not present:
        return
    fig, ax = plt.subplots(figsize=(8.4, 6))
    y = range(len(present))
    h = 0.26
    ax.set_xscale("log")
    ax.set_xlim(5, 2500)                      # fixed so "did not complete" text sits inside
    xanno = 5.6                               # just right of the left spine
    # (tool, colour, legend label, vertical offset in units of h)
    series = [("duckdb", BLUE, "DuckDB", 1),
              ("geopandas", ORANGE, "GeoPandas", 0),
              ("qgis", AQUA, "QGIS (buffer/hull/dissolve)", -1)]
    for i, op in enumerate(present):
        for tool, colour, lab, off in series:
            v, status = val(op, tool)
            yi = i + off * h
            if status == "ok":
                ax.barh(yi, v, height=h, color=colour,
                        label=lab if i == 0 else None)
                ax.text(v, yi, f" {v:.0f}", va="center", fontsize=7, color=TEXT2)
            elif status == "error":
                ax.text(xanno, yi, f"{lab.split(' ')[0]}: did not complete "
                        "(exceeded RAM+swap)", va="center", fontsize=7,
                        color="#dc3c3d")
            # status == "none": tool not run for this op (QGIS: overlays by design)
    ax.set_yticks(list(y))
    ax.set_yticklabels(present, fontsize=8)
    ax.invert_yaxis()
    ax.set_xlabel("compute time (s, log scale)")
    ax.set_title("Netherlands op compute time: DuckDB vs GeoPandas vs QGIS\n"
                 "(GeoPandas exceeds RAM+swap on the overlays; "
                 "QGIS: buffer/hull/dissolve only)", fontsize=10,
                 loc="left")
    ax.legend(frameon=False, fontsize=9)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(_FIG / "06_ops_nl_duckdb_vs_geopandas.png")
    plt.close(fig)


def fig_scaling(ops):
    """Utrecht vs Netherlands DuckDB compute time for shared ops (scaling)."""
    show = ["buffer_point", "dissolve_pointbuf", "clip"]

    def med(region, op):
        v = [_f(r["compute_s"]) for r in ops if r["region"] == region
             and r["fmt"] == "geoparquet" and r["op"] == op and r["tool"] == "duckdb"
             and r["status"] == "ok" and _f(r["compute_s"])]
        return statistics.median(v) if v else None

    data = [(op, med("utrecht", op), med("netherlands", op)) for op in show]
    data = [d for d in data if d[1] and d[2]]
    if not data:
        return
    fig, ax = plt.subplots(figsize=(7, 4.2))
    labs = [d[0] for d in data]
    ut = [d[1] for d in data]
    nl = [d[2] for d in data]
    x = range(len(labs))
    w = 0.38
    ax.bar([i - w / 2 for i in x], ut, width=w, color=AQUA, label="Utrecht (683k pts)")
    ax.bar([i + w / 2 for i in x], nl, width=w, color=BLUE,
           label="Netherlands (9.26M pts)")
    for i, (u, n) in enumerate(zip(ut, nl)):
        ax.text(i - w / 2, u, f"{u:.1f}", ha="center", va="bottom", fontsize=7)
        ax.text(i + w / 2, n, f"{n:.0f}", ha="center", va="bottom", fontsize=7)
    ax.set_yscale("log")
    ax.set_xticks(list(x))
    ax.set_xticklabels(labs)
    ax.set_ylabel("DuckDB compute time (s, log scale)")
    ax.set_title("Scaling: DuckDB compute time, Utrecht vs Netherlands",
                 fontsize=11, loc="left")
    ax.legend(frameon=False, fontsize=9)
    _style(ax)
    fig.tight_layout()
    fig.savefig(_FIG / "05_scaling_duckdb_ut_vs_nl.png")
    plt.close(fig)


def fig_memory(ops):
    """Netherlands peak process RSS by op, DuckDB vs GeoPandas, vs the RAM ceiling."""
    order = ["buffer_point", "buffer_line", "buffer_polygon",
             "convexhull_pointbuf", "dissolve_pointbuf", "dissolve_linebuf",
             "dissolve_polygon", "clip", "difference", "intersection"]

    def rss(op, tool):
        v = [_f(r["peak_rss_mb"]) for r in ops if r["region"] == "netherlands"
             and r["fmt"] == "geoparquet" and r["op"] == op and r["tool"] == tool
             and r["status"] == "ok" and _f(r["peak_rss_mb"])]
        return max(v) / 1000 if v else None

    present = [op for op in order if rss(op, "duckdb") or rss(op, "geopandas")]
    if not present:
        return
    fig, ax = plt.subplots(figsize=(8, 5.2))
    h = 0.38
    for i, op in enumerate(present):
        d, g = rss(op, "duckdb"), rss(op, "geopandas")
        if d:
            ax.barh(i + h / 2, d, height=h, color=BLUE,
                    label="DuckDB" if i == 0 else None)
        gov = op in ("clip", "difference", "intersection")
        if g:
            ax.barh(i - h / 2, g, height=h, color=ORANGE,
                    label="GeoPandas" if i == 0 else None)
        elif gov:
            ax.text(0.2, i - h / 2, "  GeoPandas: exceeded RAM+swap (no result)",
                    va="center", fontsize=7, color="#dc3c3d")
    ax.axvline(11.7, color=TEXT2, ls="--", lw=1)
    ax.text(11.7, len(present) - 0.4, " 11.7 GB RAM", fontsize=7, color=TEXT2,
            ha="left", va="top")
    ax.set_yticks(range(len(present)))
    ax.set_yticklabels(present, fontsize=8)
    ax.invert_yaxis()
    ax.set_xlabel("peak process RSS (GB)")
    ax.set_title("Netherlands peak memory by op: both tools hit the RAM ceiling; "
                 "DuckDB spills to disk & completes", fontsize=10, loc="left")
    ax.legend(frameon=False, fontsize=9)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(_FIG / "07_memory_nl.png")
    plt.close(fig)


def fig_validation():
    """Cross-tool area agreement vs the 1e-6 tolerance (Utrecht + Netherlands)."""
    pts = []  # (label, area_rel_diff)
    vcsv = _REPO / "results" / "validation.csv"
    if vcsv.exists():
        for r in csv.DictReader(open(vcsv)):
            if r.get("tool") == "duckdb" and r.get("fmt") == "geoparquet" \
                    and r.get("area_rel_diff") not in (None, ""):
                d = _f(r["area_rel_diff"])
                if d is not None:
                    pts.append(("UT " + r["op"], max(d, 1e-18)))
    vnl = _REPO / "results" / "validation_nl.csv"
    if vnl.exists():
        for r in csv.DictReader(open(vnl)):
            if r.get("area_rel_diff") not in (None, ""):
                d = _f(r["area_rel_diff"])
                if d is not None:
                    pts.append(("NL " + r["op"], max(d, 1e-18)))
    if not pts:
        return
    fig, ax = plt.subplots(figsize=(8, max(4, 0.26 * len(pts))))
    labs = [p[0] for p in pts]
    vals = [p[1] for p in pts]
    ax.scatter(vals, range(len(pts)), color=GREEN, s=18, zorder=3)
    ax.axvline(1e-6, color="#dc3c3d", ls="--", lw=1.2)
    ax.text(1e-6, len(pts), " tolerance 1e-6", color="#dc3c3d", fontsize=8,
            ha="left", va="bottom")
    ax.set_xscale("log")
    ax.set_xlim(1e-18, 1e-4)
    ax.set_yticks(range(len(pts)))
    ax.set_yticklabels(labs, fontsize=6)
    ax.invert_yaxis()
    ax.set_xlabel("total-area relative difference, DuckDB vs GeoPandas (log)")
    ax.set_title("Validation: DuckDB vs GeoPandas total-area agreement, all far "
                 "below 1e-6 (Utrecht 48/48 + NL 6/6 pass)", fontsize=9.5,
                 loc="left")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(_FIG / "08_validation.png")
    plt.close(fig)


def fig_percore():
    """Per-core CPU timeline of the NL point load-once conversion."""
    src = _REPO / "results/geobench/convert_once/netherlands_point/result.json"
    if not src.exists():
        return
    d = json.load(open(src))
    sm = d["main"]["system_metrics"]
    data = sm["data"]
    refs_mem = sm["refs"].get("memory_virtual_used", 0) or 0
    t0 = data[0]["timestamp"]
    times, percore, mem = [], [[] for _ in range(8)], []
    for a, b in zip(data[:-1], data[1:]):
        dt = b["timestamp"] - a["timestamp"]
        if dt <= 0:
            continue
        times.append(b["timestamp"] - t0)
        for c in range(len(b["cpu_times_user"])):
            du = b["cpu_times_user"][c] - a["cpu_times_user"][c]
            ds = b["cpu_times_system"][c] - a["cpu_times_system"][c]
            di = b["cpu_times_idle"][c] - a["cpu_times_idle"][c]
            tot = du + ds + di
            percore[c].append(100 * (du + ds) / tot if tot > 0 else 0)
        mem.append((refs_mem + (b.get("memory_virtual_used") or 0)) / 1e9)
    import numpy as np
    from matplotlib.colors import LinearSegmentedColormap

    # Light smoothing to reveal the phase structure (per-interval CPU% is spiky).
    def smooth(v, k=5):
        if len(v) < k:
            return v
        c = np.convolve(v, np.ones(k) / k, mode="same")
        return c

    ncores = len(percore)
    mat = np.array([smooth(percore[c]) for c in range(ncores)])
    cmap = LinearSegmentedColormap.from_list(
        "cpu", ["#ffffff", "#9dc8f7", "#257de0", "#0e3d7e"])

    # Two stacked panels sharing the time axis (never a dual-axis chart).
    fig, (ax, axm) = plt.subplots(2, 1, figsize=(8, 5.0), sharex=True,
                                  gridspec_kw={"height_ratios": [2.0, 1]})
    im = ax.imshow(mat, aspect="auto", cmap=cmap, vmin=0, vmax=100,
                   extent=[times[0], times[-1], ncores - 0.5, -0.5],
                   interpolation="nearest")
    ax.set_yticks(range(ncores))
    ax.set_yticklabels([f"core {c}" for c in range(ncores)], fontsize=8)
    ax.set_ylabel("logical core")
    cb = fig.colorbar(im, ax=ax, pad=0.01, fraction=0.04)
    cb.set_label("CPU %", fontsize=8)
    ax.set_title("NL point conversion (load-once): load = 1 core, "
                 "compressed writes = many cores", fontsize=11, loc="left")
    axm.plot(times, mem, color=ORANGE, lw=2)
    axm.fill_between(times, mem, color=ORANGE, alpha=0.12)
    axm.set_ylabel("memory (GB)")
    axm.set_xlabel("elapsed time (s)")
    axm.set_ylim(0, 12)
    axm.spines["top"].set_visible(False)
    axm.spines["right"].set_visible(False)
    axm.grid(axis="y", color=GRID, linewidth=0.8)
    axm.set_axisbelow(True)
    fig.tight_layout()
    fig.savefig(_FIG / "04_percore_timeline_nl_convert.png")
    plt.close(fig)


def main():
    """Generate all report figures from the result CSVs."""
    conv, read, ops = _load("convert.csv"), _load("read.csv"), _load("ops.csv")
    fig_compression(conv)
    fig_read_speed(read)
    fig_ops_utrecht(ops)
    fig_ops_nl(ops)
    fig_scaling(ops)
    fig_memory(ops)
    fig_validation()
    fig_percore()
    made = sorted(p.name for p in _FIG.glob("*.png"))
    print(f"figures in {_FIG}:")
    for m in made:
        print("  ", m)


if __name__ == "__main__":
    main()
