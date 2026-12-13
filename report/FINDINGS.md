# Benchmark Findings Pack

*Audience: the report author. This is the complete, accurate picture of what was
run and what was found. Numbers are from the committed result CSVs
(`results/raw/*.csv`, `results/validation*.csv`). Figures are in
`report/figures/`. Nothing here is simulated.*

---

## 1. What was benchmarked

Two experiments, two regions (Utrecht, Netherlands), and three engines: DuckDB
with its spatial extension (multi-threaded SQL); GeoPandas (single-threaded
Shapely 2 / GEOS); and QGIS `qgis_process` (a headless desktop-GIS baseline
run on a subset of ops). Every run was wrapped by GeoBench for per-core CPU,
memory and disk I/O.

- Experiment A, storage formats and access: GeoParquet, GeoArrow (Arrow IPC),
  FlatGeobuf, across a 21-config matrix per layer (compression, row-group /
  record-batch layout, original vs Hilbert order, bbox covering column, spatial
  index). Plus the original Shapefile as a read baseline. Metrics: write time,
  size, compression ratio, full / bbox / column-subset read time, peak RSS, CPU,
  disk I/O. Utrecht x3 reps (median), Netherlands x1.
- Experiment B, geoprocessing: 12 operations (buffer, convex hull, dissolve,
  clip, difference, intersection) x 2 tools x 2 formats (Shapefile and the best
  cloud format, GeoParquet) x 2 regions. Fresh process per op, read/compute/write
  timed separately, DuckDB threads and memory_limit recorded, cross-tool
  validation on feature count + total area (tol 1e-6).
- Experiment B, third tool (QGIS, GeoParquet): `qgis_process` run headless
  (`QT_QPA_PLATFORM=offscreen`) on the 9 non-overlay ops it maps cleanly
  (buffer x3, convex hull x3, dissolve x3; `native:buffer`,
  `native:minimumboundinggeometry TYPE=3`, `native:dissolve`), both regions,
  equivalent parameters (buffer 0.0001 degree, 8 segments). The 3 overlay ops
  (clip/difference/intersection) are out of scope for QGIS by design, because
  their pairwise semantics do not map to a single `qgis_process` algorithm. QGIS
  is a "what a desktop GIS user would get" baseline, not a full matrix.

## 2. Environment (report Section 3)

Intel Core i7-1195G7 (4 physical / 8 logical cores, 2.9 GHz), 16 GB RAM, 512 GB
NVMe SSD. Ubuntu 24.04 on WSL2 (kernel 6.18), `.wslconfig` memory 12 GB
(about 11.7 GiB usable), swap 48 GB. Memory is the binding constraint. Versions:
DuckDB 2.0.1 + spatial, GeoPandas 1.2.1, Shapely 2.2.0 / GEOS 3.14.1, pyogrio
0.13, pyarrow 26.0.1, GDAL 3.13.3, QGIS 4.2.3 (`qgis_process`, headless),
Python 3.12. Full provenance in `results/sysinfo_*.json`.

Data: EPSG:4326. Feature counts (verified): Utrecht point/line/polygon
683,349 / 74,131 / 7,788; Netherlands 9,259,036 / 1,101,626 / 156,610. Zero
invalid geometries. NL `point.dbf` = 12.0 GB, `line.dbf` = 7.9 GB (decimal GB;
both beyond the 2 GB Shapefile spec). Source MD5s in `results/source_checksums.csv`
(utrecht.zip 28b46399…, netherlands.zip a540c427…).

---

## 3. Experiment A: storage and access

### 3.1 Best cloud format decision: GeoParquet, zstd level 1

Netherlands point layer (the scalability-defining case):

| Format / config | Size | Write | Full read | Bbox read | Subset read |
|---|---:|---:|---:|---:|---:|
| GeoParquet uncompressed | 274 MB | n/a | n/a | n/a | n/a |
| GeoParquet zstd1 | 142 MB | 5.9 s | 6.5 s | 6.9 s | 6.4 s |
| GeoParquet zstd15 | 114 MB | 26.3 s | 5.9 s | 7.9 s | 5.7 s |
| GeoParquet gzip9 | 135 MB | 37.7 s | 8.8 s | 9.1 s | 9.3 s |
| GeoArrow zstd1 | 173 MB | 23.5 s | 6.3 s | 7.2 s | 4.9 s |
| GeoArrow zstd15 | 119 MB | 39.7 s | 6.8 s | 6.9 s | 5.6 s |
| FlatGeobuf (index) | 1587 MB | 155.6 s | 63.1 s | 2.9 s | 21.4 s |
| FlatGeobuf (no index) | 1192 MB | 57.2 s | n/a | n/a | n/a |
| Shapefile (baseline) | n/a | n/a | 101.7 s | 16.7 s | 28.3 s |

Headline: cloud-optimised formats read about 15x faster than Shapefile on a
full read (6.5 s against 101.7 s). Among them GeoParquet zstd1 is the best
working format (fastest compressed write 5.9 s, near-fastest read, good 142 MB
size); zstd15 is about 20% smaller but writes about 4.5x slower, so it is the
archival choice. GeoArrow is competitive on read but larger and slower to write,
and DuckDB's bundled GDAL has no Arrow driver, so GeoArrow cannot be a cross-tool
Experiment B format. FlatGeobuf wins bbox reads (2.9 s via its spatial index)
but is an order of magnitude larger and slowest on full read, so it suits
spatially-selective access rather than full-layer geoprocessing. Experiment B
therefore uses Shapefile (baseline) against GeoParquet zstd1 (best cloud).

### 3.2 Other Experiment A findings
- The bbox covering column is wasteful for points (a point's bbox is itself):
  NL/Utrecht point bbox-parquet is larger than the plain compressed file.
- GeoArrow `lz4_frame` L12 is a write-time trap (269 s on NL points for no
  size gain against zstd).
- Complex polygons barely compress (NL polygon about 1.1 to 1.4x only).
- Utrecht x3 reps: cold first read about 2 to 3x the warm reads (logged); medians
  used.
- Nuance to footnote: GeoParquet covering-bbox pushdown returns 100 features for
  the Utrecht-centre bbox against 96 for `.cx`/pyogrio, a difference in
  bbox-filter selectivity, not an error.

Data: `results/raw/convert.csv` (252 rows), `results/raw/read.csv` (792 rows).
Figures: `01_compression_nl_point.png`, `02_read_speed_nl_point.png`.

---

## 4. Experiment B: geoprocessing

### 4.1 Correctness (validation)
- Utrecht: 48/48 pass. All 12 ops x 2 tools x 2 formats agree on feature
  count (exact) and total area (rel diff under 2e-16, far under 1e-6). Buffer
  vertex counts identical (both use GEOS). `results/validation.csv`.
- Netherlands: 6/6 common ops pass, cross-validated in-engine with DuckDB
  (areas via `ST_Area`, streaming, since the GeoPandas validator OOMs at 9.26 M).
  buffer_point/line/polygon and convexhull point/line/polygon all match DuckDB and
  GeoPandas (feature count exact, area rel diff under 2.2e-14). The dissolves and
  the DuckDB-only overlays are not cross-checked (GeoPandas produced no overlay
  outputs; some DuckDB output files were cleared during the disk crunch, though
  their result rows are in `ops.csv`). `results/validation_nl.csv`.
- QGIS agrees too. On Utrecht all 9 QGIS ops match DuckDB/GeoPandas on feature
  count and area (under 2.5e-15). At NL scale the 6 QGIS ops that completed
  (buffer x3, dissolve x3) match the other two tools exactly on output feature
  count (for example dissolve_pointbuf = 462,119 groups, dissolve_linebuf = 355,
  dissolve_polygon = 14 across all three). Three independent engines, same answer.

### 4.2 Utrecht op timings: DuckDB vs GeoPandas vs QGIS (GeoParquet, median of 3)

| Op | DuckDB (s) | GeoPandas (s) | QGIS (s) | DuckDB speedup |
|---|---:|---:|---:|---:|
| buffer_point | 1.6 | 3.6 | 14.6 | 2.3x |
| buffer_line | 1.8 | 2.0 | 5.8 | 1.1x |
| buffer_polygon | 3.2 | 3.3 | 5.7 | 1.0x |
| convexhull_pointbuf | 2.5 | 2.3 | 23.3 | 0.9x |
| convexhull_linebuf | 0.4 | 0.3 | 6.0 | 0.7x |
| convexhull_polygonbuf | 0.4 | 0.2 | 4.8 | 0.5x |
| dissolve_pointbuf | 6.5 | 19.8 | 29.5 | 3.0x |
| dissolve_linebuf | 4.8 | 8.4 | 11.6 | 1.7x |
| dissolve_polygon | 3.8 | 6.2 | 9.2 | 1.6x |
| clip | 11.6 | 35.5 | n/a | 3.1x |
| difference | 22.7 | 60.1 | n/a | 2.6x |
| intersection | 14.5 | 21.4 | n/a | 1.5x |

DuckDB's multithreading dominates the heavy ops (overlays, big dissolves:
2.5 to 3x); on trivial ops its fixed startup overhead makes GeoPandas marginally
faster. QGIS is the slowest engine on every Utrecht op (1.8x for buffer_polygon
up to 15x for convexhull_linebuf, against DuckDB), because it pays a fresh process
plus full QGIS/provider initialisation on each `qgis_process` call and runs
single-threaded. That is the realistic cost of the desktop-GIS workflow, and it is
the right baseline to compare the programmatic engines against. Figure
`03_ops_utrecht_duckdb_vs_geopandas.png`.

### 4.3 Netherlands op timings (GeoParquet, 1 rep): the scale story

| Op | DuckDB (s) | GeoPandas (s) | QGIS (s) | output features |
|---|---:|---:|---:|---:|
| buffer_point | 29 | 148 | 165 | 9,259,036 |
| buffer_line | 18 | 45 | 78 | 1,101,626 |
| buffer_polygon | 108 | 127 | 168 | 156,610 |
| convexhull_pointbuf | 81 (batched) | 411 | OOM-killed | 1 |
| convexhull_linebuf | 15 | 7.6 | 979 | 1 |
| convexhull_polygonbuf | 17 | 6.6 | 1443 | 1 |
| dissolve_pointbuf | 546 | 796 | 904 | 462,119 |
| dissolve_linebuf | 111 | 185 | 172 | 355 |
| dissolve_polygon | 508 | 352 | 316 | 14 |
| clip | 1463 | exceeded RAM+swap | n/a | 6,187,363 |
| difference | 1252 | exceeded RAM+swap | n/a | 9,249,946 |
| intersection | 634 | exceeded RAM+swap | n/a | 8,770,043 |

DuckDB completes all 12 (12/12); GeoPandas completes 9/12, since the three
pairwise overlays exceed RAM+swap. GeoPandas handled buffers, hulls and dissolves
at NL scale by thrashing through swap (for example buffer_point 148 s against
DuckDB 29 s; it hit about 10.7 GB RSS plus 6 GB swap). The overlays each produce
6 to 9 million geometry pieces; GeoPandas must hold inputs, the spatial-join
intermediate and that result in RAM at once (tens of GB), which is infeasible on
11.7 GB. Figure `06_ops_nl_duckdb_vs_geopandas.png`.

QGIS at NL scale (8/9 of its subset completed) is not uniformly the slowest here,
unlike Utrecht. On the few-group dissolves it is competitive and even wins: QGIS
was fastest on dissolve_polygon (316 s against DuckDB 508 / GeoPandas 352) and
beat GeoPandas on dissolve_linebuf (172 s against 185). But its whole-layer hulls
are very slow (line 979 s, polygon 1443 s, i.e. 65 to 85x DuckDB's 15/17 s), and
it hit the same memory wall as GeoPandas on `convexhull_pointbuf`: `qgis_process`
was OOM-killed (SIGKILL, rc = -9) after 92 minutes at 11.5 GB peak RSS, right at
the 11.7 GiB ceiling. The whole-layer convex hull of 9.26 M point-buffers
(`native:minimumboundinggeometry`) materialises every vertex in memory. Its memory
profile explains the split: QGIS buffered the 9.26 M points with only 0.8 GB (it
streams features one at a time), but every whole-layer op climbed to the ceiling
and spilled to swap. Output counts match DuckDB/GeoPandas exactly. The OOM is
recorded as an `error` row (rule 4). This is a clean third data point for the
memory-is-binding story: two of three engines cannot do the big whole-layer hull
in 11.7 GB; only DuckDB's batched, spill-to-disk execution can.

### 4.4 Scaling Utrecht to Netherlands (DuckDB, feature count x13.5)
buffer_point 1.6 to 29 s (about 18x); dissolve_pointbuf 6.5 to 546 s (about 84x);
clip 11.6 to 1463 s (about 126x); difference 22.7 to 1252 s (about 55x);
intersection 14.5 to 634 s (about 44x). The pairwise overlays scale far worse than
linearly (join cost grows super-linearly). Figure `05_scaling_duckdb_ut_vs_nl.png`.

### 4.5 Format limits at scale
- Shapefile 4 GB ceiling: the `.shp`/`.dbf` address content with 32-bit offsets,
  a roughly 2 GB spec cap (GDAL stretches to about 4 GB = 4,294,966,780 B). NL
  `buffer_point`'s output .shp exceeds this at the write step (both tools). The
  dependent ops (point-buffer hull and dissolve) did not fail at their own write;
  their input, the point buffers, could not be written in the first place, so they
  cannot run. The three overlays are impossible for both reasons (missing input
  and multi-GB output). The small-output ops fit (NL buffer_line .shp 1.06 GB,
  buffer_polygon 1.17 GB, dissolves). Recorded as `error` rows. GeoParquet has no
  such limit.
- So NL Shapefile = 6 ops OK + 6 impossible (the point-buffer chain plus overlays),
  for each tool.

---

## 5. The headline findings (for analysis and interpretation)

1. Format storage/access: cloud-optimised GeoParquet reads about 15x faster than
   Shapefile at NL scale, compresses about 2x better, and (unlike Shapefile's 4 GB
   cap) can actually store 9 M-feature outputs. FlatGeobuf is the exception for
   bbox-only access (spatial index).
2. Engine scalability: DuckDB (multi-threaded + disk spill) completes every
   NL op including the pairwise overlays; GeoPandas (single-threaded, in-memory)
   cannot do the NL overlays, because it exhausts RAM+swap. The memory wall is the
   binding constraint, exactly as predicted.
3. Technique matters: the heaviest DuckDB ops only complete on this hardware
   with batching (process the point-buffer side in 16 parts, bounding peak
   disk-spill to about 1/N; exact because the union of batches equals the single
   query) and threads=4 / memory_limit=8 GB + disk spill. The non-batched
   convex hull of 9.26 M buffers OOMs even at 8 GB (kept as evidence).
4. Programmatic engines against desktop GIS: adding QGIS (`qgis_process`) as a
   third tool shows what a GIS analyst's point-and-click workflow actually costs.
   It is the slowest engine on every Utrecht op (1.8 to 15x DuckDB, from per-call
   process/provider startup and single-threading). At NL scale it is not uniformly
   slowest (it wins dissolve_polygon at 316 s and beats GeoPandas on
   dissolve_linebuf), but it hits the same memory wall as GeoPandas, OOM-killed
   on the 9.26 M-point whole-layer convex hull. Correctness is identical to the two
   programmatic engines (counts/areas match). So the cloud-native, multi-threaded
   stack is not only faster than desktop GIS; at this scale it does jobs the desktop
   tool cannot finish at all, on the same machine.

---

## 6. Measurement, provenance, transparency

- GeoBench (the lecturer's tool) is used as the raw collector; its summary/HTML
  aggregation is broken (schema mismatch: `report.py` reads keys the collectors
  never write), so `src/harness.py` aggregates the raw `result.json` itself
  (per-core CPU %, peak RSS, disk read/write, cpu user/sys), deriving success
  from the op's stage sidecar plus exit code. This is a transparency point worth
  stating, not hiding.
- GeoBench's process monitor needed a one-line patch to tolerate sub-second ops
  (it raced between `is_running()` and `as_dict()`); documented in `harness.py`.
- All results are append-only CSVs under `results/raw/`; raw GeoBench JSON
  under `results/geobench/`.
- One real incident: a GeoBench monitor race crashed the first Utrecht reads at
  38/567; fixed (commit `49e11f2`), the run redone cleanly (567/567).

## 7. Limitations (stated explicitly)

- Network and energy not measured (local runs), stated as a limitation.
- Warm-cache reads: WSL cannot drop the OS cache without root, so read times
  are warm (first rep logged separately). GeoBench's `clear_cache` degrades
  gracefully but does not drop cache on WSL without root.
- The GeoPandas NL overlays were stopped, not run to a hard OOM-kill: they were
  exhausting RAM+swap and growing the swap file on the small C: drive, so they
  were stopped before a disk crash. Framed honestly as "exceeded RAM+swap," and
  justified quantitatively (the 6 to 9 M-piece output cannot fit alongside inputs
  in 11.7 GB). On a larger-RAM machine they might complete.
- Single machine, Netherlands x1 rep (too large to repeat); Utrecht x3.
- DuckDB and GeoPandas use different GEOS builds, but buffer outputs matched
  exactly on Utrecht (validation), so this did not affect correctness.
- Disk constraint on WSL: the vhdx grows with DuckDB spill and does not
  shrink mid-session; the heaviest NL overlays needed sparse-vhdx, pilot-data
  deletion and batching to fit. This is itself a scalability/operational finding.

## 8. Figures (in `report/figures/`)
1. `01_compression_nl_point.png`: size by format
2. `02_read_speed_nl_point.png`: read time cloud against Shapefile (log)
3. `03_ops_utrecht_duckdb_vs_geopandas.png`: Utrecht op timings (DuckDB,
   GeoPandas and QGIS; QGIS on the buffer/hull/dissolve subset)
4. `04_percore_timeline_nl_convert.png`: per-core CPU heatmap and memory (load
   against write phases) during NL conversion
5. `05_scaling_duckdb_ut_vs_nl.png`: scaling Utrecht to NL
6. `06_ops_nl_duckdb_vs_geopandas.png`: NL op timings (DuckDB, GeoPandas and
   QGIS; GeoPandas overlay and QGIS point-hull "exceeded RAM+swap" marked)

Screenshots (in `report/figures/screenshots/`): Task Manager logical-processor
CPU and Memory, VmmemWSL, htop per-core (DuckDB all-cores against GeoPandas
single-core), tee live run. These are controlled-environment evidence; the
per-core heatmap (fig 04) is the precise data version.

## 9. Pointers
- Code: `src/` (sysinfo, harness, convert, read_bench, ops_duckdb, ops_geopandas,
  run_experiment_a/b, validate, validate_nl, make_figures). Reproduce via
  `pixi install`, `scripts/download_data.sh` and the run scripts (see README).
- Results: `results/raw/{convert,read,ops}.csv`, `results/validation*.csv`,
  `results/data_summary.csv`, `results/source_checksums.csv`.
- Repo: ValOnyando/valbiggeodata-benchmark.
