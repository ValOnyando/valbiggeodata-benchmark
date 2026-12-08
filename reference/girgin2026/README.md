# Benchmarking Geospatial Buffer Operations: Impact of File Formats, Spatial Tools, and Parallelization

This repository contains code, benchmark scripts, and execution records evaluating the **computational performance, file size optimization, and parallel scaling of vector buffer operations** on large point datasets.

While vector buffering is conceptually an "embarrassingly parallel" operation, practical performance is heavily constrained by underlying file I/O overheads, geometry segment density, single-threaded CPU bottlenecks, and spatial data driver limits. This study benchmarks these operational trade-offs across **QGIS**, **GeoPandas**, and **Dask-GeoPandas** using **ESRI Shapefile**, **GeoPackage**, and **GeoParquet**.


## Benchmark Methodology & Key Findings

### 1. Geometry Complexity & Segment Resolution

Vector buffer functions generate polygon representations using discrete curve approximation. A critical driver of processing time and polygon vertex count is the **segment resolution parameter**:

* **QGIS Default**: `segments = 5` (creates a 5-point quadrant approximation / lower polygon density).
* **GeoPandas Default**: `resolution = 16` (creates a 16-point quadrant approximation / higher spatial fidelity).

When comparing QGIS directly to GeoPandas with matching geometric outputs (`segments = 16`), QGIS total buffering duration increases significantly (from **~35.37s** to **~39.40s** for 683k points). Checksum verification (MD5) confirms that setting equivalent segment parameters yields spatially identical polygon outputs.

### 2. Attribute Field Overhead & String Length Trimming

Shapefiles might have overly conservative string buffer lengths (e.g., `String 254` or `String 80` for attributes like a 6-character postal code).

Setting **`RESIZE=YES`** in QGIS dataset exports prunes DBF attribute fields down to actual string lengths, yielding significant storage savings without data loss.

### 3. File Format Efficiency & GeoParquet Optimization

Transitioning from unoptimized Shapefiles to sorted, ZSTD-compressed **GeoParquet** reduces total data volume by **~99%**, while accelerating file reading by **>11×**.

* **GeoParquet Best Practices**: Using the [`geoparquet-io` (`gpio`)](https://geoparquet.io/) utility enables spatial re-ordering (Hilbert curve ordering), row-group optimization, and ZSTD compression.
* **Spatial Sorting Visualized**: When color-mapped by feature ID, spatially ordered GeoParquet files exhibit clean spatial clustering along Hilbert space-filling curves, enhancing I/O throughput during bounding box queries.


## Dataset & Storage Footprint Breakdown

Benchmarks utilize datasets derived from the **Basic Register of Addresses and Buildings (BAG)** via PDOK (Netherlands):

1. **Utrecht Sub-region (`point.*`)**: 683,349 point features (WGS84 / EPSG:4326).
2. **National Netherlands (`big_point.*`)**: 9,259,036 point features (WGS84 / EPSG:4326).

### Format Size Comparison (Utrecht Dataset)

| Format / Configuration | Total Size | Size Relative to Raw SHP | Notes / Driver Settings |
| --- | --- | --- | --- |
| **ESRI Shapefile (Raw)** | **894.8 MB** | $100.0\%$ | Original multi-file `.shp` component set |
| **ESRI Shapefile (Resized)** | **110.1 MB** | $12.3\%$ | Exported with `RESIZE=YES` in QGIS |
| **GeoPackage (Resized, with spatial index)** | **115.1 MB** | $12.9\%$ | Default SQLite-backed spatial table |
| **GeoParquet (QGIS Export)** | **27.0 MB** | $3.0\%$ | Default Snappy compression from QGIS 3.44.10 |
| **GeoParquet (`gpio` ZSTD)** | **14.8 MB** | $1.7\%$ | Spatial Hilbert ordering + ZSTD compression, GeoParquet v1.1 |
| **GeoParquet v2.0 (`gpio` ZSTD)** | **9.2 MB** | $1.0\%$ | Removes redundant bounding box columns |

**Note on GeoParquet 2.0 Compatibility:**

GeoParquet 2.0 files generated during optimization (e.g., via `gpio convert --geoparquet-version 2.0`) were not supported by the tested version of QGIS (v3.44.10) and failed to open. Standard GeoParquet v1.1 files should be used for workflows requiring QGIS integration until native v2.0 driver support is added in future QGIS releases.


## Performance Benchmarks: Buffer Operation Runtimes

Buffer operations were executed at a $0.0001^\circ$ distance (~10 m) using a quadrant resolution of 16 segments, except the default QGIS run.

All reported average runtimes and standard deviations are calculated across 6 independent trials per test case using a trimmed mean approach. Specifically, the minimum and maximum execution times were excluded, and the statistics were computed over the remaining 4 middle runs ($N = 4$) to eliminate outliers and transient OS background noise.

The benchmark was conducted on a Lenovo ThinkPad L13 Yoga Gen 4 (model 21FSS0AT00) running Microsoft Windows 11 Pro (version 10.0.22631, build 22631). The system is an x64-based PC equipped with an AMD Ryzen 7 PRO 7730U processor with 8 physical cores and 16 logical processors. It has 32 GB of installed RAM, of which 30.8 GB is available as total physical memory.

### 1. Stage-Wise Comparison (Utrecht Dataset: 683k Points)

| Execution Method & Format | Read (s) | Buffer (s) | Write (s) | **Total (s)** |
| --- | --- | --- | --- | --- |
| **QGIS 3.44.10** (SHP, default seg=5) | — | — | — | **$35.05 \pm 0.11$** |
| **QGIS 3.44.10** (SHP, matched seg=16) | — | — | — | **$39.00 \pm 0.14$** |
| **GeoPandas** (SHP) | $5.54 \pm 0.03$ | $7.87 \pm 0.06$ | $13.22 \pm 0.11$ | **$26.63 \pm 0.07$** |
| **GeoPandas** (Parquet) | $0.50 \pm 0.01$ | $8.17 \pm 0.06$ | $6.31 \pm 0.08$ | **$15.01 \pm 0.14$** |
| **Dask-GeoPandas** (SHP) | — | — | — | **$22.61 \pm 0.05$** |
| **Dask-GeoPandas** (Parquet Directory) | — | — | — | **$9.88 \pm 0.85$** |
| **Dask-GeoPandas** (`.compute()` to single Parquet file) | — | — | — | **$19.15 \pm 0.17$** |

**Key takeaway on GeoPandas single-core limitation**:

GeoPandas delegates geometry calculations to Shapely and GEOS. Standard GeoPandas buffer loops run single-threaded on a single CPU core. Dask-GeoPandas distributes these chunked tasks across available logical cores.

### 2. Large Scale Stress Benchmark (National Dataset: 9.25M Points)

| Platform & Target Format | Duration | Size |
| --- | --- | --- |
| **QGIS 3.44.10** $\rightarrow$ Shapefile | **FAILED** (after $226.80\text{s}$) | Exceeded 4 GB DBF file size limit |
| **QGIS 3.44.10** $\rightarrow$ GeoPackage | **442.59 s** | **13.24 GB** |
| **Dask-GeoPandas** (160 partitions) $\rightarrow$ GeoParquet | **97.52 s** | **212.4 MB** |

**Note on the number of partitions:**

Using 16 partitions resulted in a memory-exceeded error during the writing phase, despite the system having 32 GB of RAM.


## Repository Script Inventory

The following Python scripts demonstrate the progressive optimization of buffer routines from baseline single-threaded shapefile scripts to parallel GeoParquet pipelines:

* **`buffer.py`**: Minimal 3-line baseline buffer workflow using GeoPandas with shapefiles as input and output.
* **`buffer_geopandas.py`**: Benchmarks isolated **Read**, **Buffer**, and **Write** timings when buffering shapefiles with GeoPandas.
* **`buffer_geopandas_parquet.py`**: Benchmarks GeoPandas I/O and buffering performance using Parquet inputs and outputs.
* **`buffer_dask_geopandas.py`**: Parallelized buffer workflow reading shapefile inputs into 16 partitions using Dask-GeoPandas.
* **`buffer_dask_geopandas_parquet.py`**: Parallelized buffer workflow reading Parquet inputs into 16 partitions using Dask-GeoPandas. 
* **`buffer_dask_geopandas_parquet.py`**: Parallelized buffer workflow reading Parquet inputs into 16 partitions using Dask-GeoPandas. Stores output as a Parquet directory.
* **`buffer_dask_geopandas_parquet_single.py`**: Parallelized buffer workflow reading Parquet inputs into 16 partitions using Dask-GeoPandas. Stores output as a single Parquet file.
* **`big_buffer_dask_geopandas_parquet.py`**: Scaled implementation executing parallel partitions across the 9.25 million feature national dataset. Stores output as a Parquet directory.

The ESRI Shapefile inputs are compressed into ZIP archives to conserve storage. Before executing any Shapefile-based benchmark scripts (e.g., `buffer_geopandas.py` or `buffer_dask_geopandas.py`), ensure you extract the corresponding `.zip` archives into the active working directory so the scripts can locate the `.shp`, `.dbf`, `.shx`, and associated component files.


## Environment Specification

Replicate the Python runtime environment using Conda and the included `environment.yaml`:

```yaml
name: buffer
channels:
  - conda-forge
dependencies:
  - python=3.12
  - geopandas
  - dask
  - distributed
  - pip
  - pip:
      - dask-geopandas
```

### Installation

```bash
conda env create -f environment.yaml
conda activate buffer
```


## Practical Recommendations

1. **Format Selection**: Avoid legacy Shapefiles for medium-to-large vector buffer workflows. Shapefiles suffer from strict 2GB/4GB component caps, large string paddings, and high I/O latency.
2. **Parallel CPU Utilization**: Use **Dask-GeoPandas** to bypass Python single-thread bottlenecks during CPU-heavy GEOS calculations.
3. **Partitioned I/O Strategy**: When buffering large vector datasets, write partitioned GeoParquet directories during parallel computation, then consolidate into unified single files post-processing using `gpio`:

```bash
gpio extract point_buffer_dask_geopandas.parquet consolidated.parquet
gpio convert consolidated.parquet point_buffer.parquet
```