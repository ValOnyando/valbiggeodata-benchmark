# Benchmarking Geospatial Data Format and Geoprocessing Performance

Big Geodata Processing 2026-1B — ITC, University of Twente. Individual assignment,
Vallary Onyando.

This repository benchmarks (A) **storage formats** and (B) **geoprocessing
operations** for vector geodata, on two regions (Utrecht and the whole
Netherlands) using two engines (**DuckDB + spatial**, multi-threaded SQL; and
**GeoPandas**, single-threaded Shapely 2 / GEOS). Every run is wrapped by
**GeoBench** for system/process CPU (per core), memory and disk I/O, with a
custom aggregator over its raw output.

## Quick start (reproduce)

```bash
pixi install                      # pinned environment (pixi.lock)
bash scripts/download_data.sh     # fetch + MD5-verify the source data
pixi run python src/sysinfo.py    # record environment provenance
# Experiment A (storage/access):
pixi run python src/run_experiment_a.py --region utrecht --reps 3 --shapefile-baseline
pixi run python src/run_experiment_a.py --region netherlands --reps 1 --load-once --shapefile-baseline
# Experiment B (geoprocessing) correctness + timing:
pixi run python src/run_experiment_b.py --region utrecht --bench         # 12 ops x 2 tools x 2 formats x 3 reps
pixi run python src/run_experiment_b.py --region netherlands --tools duckdb --fmts geoparquet --bench \
    --threads 4 --memory-limit 8GB --batches 16                          # NL overlays need batching
pixi run python src/run_experiment_b.py --region utrecht --tools qgis --fmts geoparquet \
    --ops buffer_point,convexhull_pointbuf,dissolve_pointbuf              # QGIS desktop-GIS baseline (9-op subset)
pixi run python src/validate.py            # Utrecht cross-tool/format
pixi run python src/validate_nl.py         # Netherlands (in-engine, low memory)
# Figures + notebook:
pixi run python src/make_figures.py        # -> report/figures/*.png
pixi run jupyter nbconvert --to notebook --execute notebooks/analysis.ipynb
```

## Repository layout

```
src/   sysinfo.py data_summary.py harness.py make_figures.py
       convert.py read_bench.py run_experiment_a.py             # Experiment A
       ops_duckdb.py ops_geopandas.py ops_qgis.py              # Experiment B tools
       run_experiment_b.py                                     # Experiment B driver
       validate.py validate_nl.py                               # correctness
scripts/  download_data.sh  reclaim_space.sh  reclaim_space_windows.ps1
results/raw/*.csv        append-only result rows (convert, read, ops)
results/geobench/        raw GeoBench JSON per run (gitignored)
results/validation*.csv  cross-tool/format correctness (Utrecht + NL)
report/FINDINGS.md       full results pack;  report/figures/*.png  (8 figures)
notebooks/analysis.ipynb loads CSVs, builds tables, renders figures
data/converted/          converted format matrix (gitignored)
reference/               girgin2026 case study; pilot/ DuckDB SQL reference
```

## Environment / hardware

Intel Core i7-1195G7 (4 cores / 8 threads, 2.9 GHz), 16 GB RAM, 512 GB NVMe SSD.
Ubuntu 24.04 on WSL2 (kernel 6.18), `.wslconfig` **memory=12 GB** (≈11 GiB
usable), swap 48 GB. Memory is the binding constraint. Key package versions
(see `src/sysinfo.py` output): DuckDB 2.0.1 + spatial, GeoPandas 1.2.1,
Shapely 2.2.0 / GEOS 3.14.1, pyogrio 0.13, pyarrow 26, GDAL 3.13, QGIS 4.2.3.

## Data

Utrecht and Netherlands point/line/polygon Shapefiles (EPSG:4326), from
`https://data.crib.utwente.nl/bgp/{utrecht,netherlands}.zip`
(MD5 in `results/source_checksums.csv`). Feature counts: Utrecht
683,349 / 74,131 / 7,788; Netherlands 9,259,036 / 1,101,626 / 156,610.
All geometries valid. The Netherlands `point.dbf` is ~12 GB — beyond the 2 GB
Shapefile/.dbf spec limit (GDAL reads it anyway; noted as a limitation).

## Experiment A — storage formats and access

Three formats across a 21-config matrix per layer: **GeoParquet** (uncompressed;
zstd L1/L15, gzip L1/L9; row-group 10k/100k/500k × original/Hilbert; bbox
covering column), **GeoArrow / Arrow IPC** (uncompressed; lz4_frame L1/L12, zstd
L1/L15; record-batch 10k/500k × original/Hilbert), **FlatGeobuf** (spatial index
on/off). Per file we record write time, size, compression ratio, full / bbox /
column-subset read time, and CPU / memory / disk I/O. Utrecht ×3 reps (median),
Netherlands ×1. The original **Shapefile** is included as a read baseline.

### Best cloud-optimised configuration → **GeoParquet, zstd level 1**

Netherlands point layer (the scalability-defining case):

| Format / config | Size | Write | Full read | Bbox read | Subset read |
|---|---:|---:|---:|---:|---:|
| **GeoParquet zstd1** | 142 MB | **5.9 s** | 6.5 s | 6.9 s | 6.4 s |
| GeoParquet zstd15 | 114 MB | 26.3 s | 5.9 s | 7.9 s | 5.7 s |
| GeoArrow zstd1 | 173 MB | 23.5 s | 6.3 s | 7.2 s | 4.9 s |
| FlatGeobuf (index) | 1587 MB | 155 s | 63 s | **2.9 s** | 21 s |
| **Shapefile (baseline)** | — | — | **101.7 s** | 16.7 s | 28.3 s |

**Rationale.** Cloud-optimised formats read ~15× faster than Shapefile
(6.5 s vs 101.7 s full read). Among them **GeoParquet zstd1** is the best
*working* format for geoprocessing: the fastest compressed write (5.9 s — the
Experiment B pipeline writes an output per op), near-fastest read, and strong
compression (142 MB). GeoParquet **zstd15** is ~20 % smaller but writes ~4.5×
slower, so it is the better *archival* choice where size dominates. GeoArrow is
competitive on read but larger and slower to write. FlatGeobuf wins **bbox**
reads (2.9 s, via its spatial index) but is an order of magnitude larger and
slowest on full read — ideal only for spatially-selective access, not full-layer
geoprocessing. Experiment B therefore uses **Shapefile** (original baseline) vs
**GeoParquet zstd1** (best cloud-optimised).

Other findings: the bbox covering column is wasteful for point layers (a point's
bbox is itself); heavy codecs like Arrow `lz4_frame` L12 are write-time traps
(269 s on NL points for no size gain); complex NL polygons barely compress.

## Experiment B — geoprocessing (12 operations)

buffer (point/line/polygon, 0.0001°, 8 quadrant segments); convex hull of each
buffer layer; dissolve point/line buffers by postcode / gme_naam and raw
polygons by Hoofdgroep; clip, difference and intersection of point buffers
against line buffers. Each op runs in a **fresh process**: read input(s) from
the format under test → compute → write output in the same format, timing
read / compute / write separately. Chained ops read the buffer outputs written
by the same tool in the same format. DuckDB threads and memory_limit are
recorded. Semantics are identical across tools (verified by `validate.py`:
feature count + total area, relative tolerance 1e-6); buffer vertex counts match
exactly (both use GEOS). The memory-efficient overlay formulation
(`ST_Intersection` first, then `ST_Union_Agg`) is used for clip/difference.

**Results.** Correctness: Utrecht **48/48** and Netherlands **6/6** cross-tool
checks pass (area rel diff ≤ 2.2e-14). Timing (Utrecht, GeoParquet, median of 3):
**DuckDB is 2.5–3× faster on the heavy ops** (dissolve 3.0×, clip 3.1×,
difference 2.6×) via multithreading; comparable on trivial ops. At Netherlands
scale **DuckDB completes all 12 ops** (via disk spill + batching), while
**GeoPandas completes 9/12** — the three pairwise overlays exceed RAM+swap
(single-threaded, no spill). The pairwise overlays scale far worse than linearly
(clip ~126× from Utrecht to NL for 13.5× the data). **Shapefile** hits its **4 GB
file-size limit** on large outputs (NL `buffer_point` and the point-chain +
overlays fail to write; small-output ops fit). GeoParquet has no such limit.
These resource/format limits are recorded as result rows.

**Third tool — QGIS (desktop-GIS baseline).** `qgis_process` (QGIS 4.2.3, run
headless with `QT_QPA_PLATFORM=offscreen`) runs the 9 non-overlay ops it maps
cleanly — buffer, convex hull and dissolve, with equivalent parameters — on both
regions in GeoParquet (`--tools qgis`). The 3 pairwise overlays are out of scope
for QGIS (no single `qgis_process` algorithm matches their semantics). QGIS agrees
with DuckDB and GeoPandas on every output (Utrecht area match ≤ 2.5e-15; NL feature
counts exact). It is the **slowest engine on every Utrecht op** (1.8–15× DuckDB:
per-call process/provider startup + single-threaded); at NL scale it is not
uniformly slowest (it wins dissolve_polygon at 316 s and beats GeoPandas on
dissolve_linebuf), but it hits the **same memory wall** — the whole-layer convex
hull of 9.26 M point buffers was **OOM-killed (rc = −9, 11.5 GB peak)** — so two of
the three engines cannot finish that job on 11.7 GB; only DuckDB's batched,
spill-to-disk execution can.

Full numbers, figures and analysis: **`report/FINDINGS.md`**, the 8 figures in
**`report/figures/`**, and **`notebooks/analysis.ipynb`** (runs end-to-end from
the CSVs). The heaviest NL overlays use `run_experiment_b.py --batches 16`
(bounds DuckDB spill to ~1/N; exact — the union of batches equals the single
query).

## Measurement, provenance, limitations

GeoBench's raw collectors (per-core CPU times, memory, disk I/O, per-process
metrics, idle baseline/endline) are reliable; its summary/HTML aggregation is
not, so `src/harness.py` aggregates the raw `result.json` itself (mean/peak CPU,
peak RSS, disk deltas) and derives success from the op's stage sidecar + exit
code. Limitations: **network and energy are not measured** (local runs); on WSL
the OS cache cannot be dropped without root, so read times are warm-cache (the
first rep is logged separately); GeoBench's process monitor needed a patch to
tolerate sub-second ops. All results are append-only CSVs under `results/raw/`.
```
