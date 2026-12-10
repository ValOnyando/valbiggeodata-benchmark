#!/usr/bin/env python3
"""Big Geodata benchmark pipeline - SPACE-CONSCIOUS variant (DuckDB spatial).
Designed for the large Netherlands dataset on a C: drive with limited free space.

Space-saving measures:
  * Load only the columns each task needs.
  * Drop raw point/line tables right after buffering; drop polygon-buffer right
    after its convex hull (its only consumer).
  * Drop every large RESULT table immediately after recording its row count + timing
    (the benchmark scores success + speed; the count is the proof of success).
  * Cap DuckDB temp spill, and CHECKPOINT after drops to keep the DB file bounded.
  * HARD GUARDRAIL: before each task, check free space on the real Windows C: drive
    (/mnt/c). If it falls below MIN_FREE_GB, abort cleanly and mark the rest SKIPPED.

Usage: run_pipeline_nl.py <region_dir> <db_path> <results_csv> [min_free_gb]
"""
import sys, time, csv, os, shutil
import duckdb

region_dir = sys.argv[1]
db_path    = sys.argv[2]
results_csv= sys.argv[3]
MIN_FREE_GB = float(sys.argv[4]) if len(sys.argv) > 4 else 20.0

# Real constraint is the Windows C: drive that backs the WSL vhdx, NOT df on / .
C_DRIVE = "/mnt/c"
GB = 1024**3

def free_c_gb():
    try:
        return shutil.disk_usage(C_DRIVE).free / GB
    except Exception:
        return shutil.disk_usage("/").free / GB

tmp_dir = os.path.join(os.path.dirname(db_path), "tmp")
os.makedirs(tmp_dir, exist_ok=True)

PT = os.path.join(region_dir, "point.shp")
LN = os.path.join(region_dir, "line.shp")
PY = os.path.join(region_dir, "polygon.shp")

con = duckdb.connect(db_path)
con.execute("INSTALL spatial; LOAD spatial;")
con.execute("PRAGMA threads=8")
con.execute("PRAGMA memory_limit='8GB'")
con.execute(f"SET temp_directory='{tmp_dir}'")
con.execute("SET preserve_insertion_order=false")
# Bound spill so a runaway task errors out instead of filling C:.
spill_cap = max(5, int(free_c_gb() - MIN_FREE_GB - 5))
con.execute(f"SET max_temp_directory_size='{spill_cap}GB'")
print(f"Start: C: free={free_c_gb():.1f}GB, guardrail={MIN_FREE_GB}GB, temp cap={spill_cap}GB", flush=True)

results = []
ABORTED = {"flag": False}

def save():
    with open(results_csv, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["task","status","rows","seconds","c_free_gb_after","note"])
        w.writerows(results)

def record(name, status, n, dt, note=""):
    results.append((name, status, n, round(dt,2), round(free_c_gb(),1), note))
    print(f"[{status:7}] {dt:8.2f}s  rows={n}  Cfree={free_c_gb():6.1f}GB  {name}"
          + (f"  {note}" if note else ""), flush=True)
    save()

def guard():
    f = free_c_gb()
    if f < MIN_FREE_GB:
        ABORTED["flag"] = True
        return False
    return True

def step(name, sql, count_tbl=None):
    if ABORTED["flag"] or not guard():
        record(name, "SKIPPED", None, 0.0, f"C: below {MIN_FREE_GB}GB guardrail")
        return
    t0 = time.perf_counter()
    status, n, note = "OK", None, ""
    try:
        con.execute(sql)
        if count_tbl:
            n = con.execute(f"SELECT COUNT(*) FROM {count_tbl}").fetchone()[0]
    except Exception as e:
        status, note = "FAIL", str(e).replace("\n"," ")[:280]
    record(name, status, n, time.perf_counter()-t0, note)

def drop(*tbls):
    for t in tbls:
        try: con.execute(f"DROP TABLE IF EXISTS {t}")
        except Exception: pass
    try: con.execute("CHECKPOINT")
    except Exception: pass

# ---------- LOAD (recorded separately from scored tasks) ----------
step("load:point",   f"CREATE OR REPLACE TABLE pt AS SELECT row_number() OVER () AS id, postcode,  geom FROM ST_Read('{PT}')", "pt")
step("load:line",    f"CREATE OR REPLACE TABLE ln AS SELECT row_number() OVER () AS id, gme_naam,  geom FROM ST_Read('{LN}')", "ln")
step("load:polygon", f"CREATE OR REPLACE TABLE py AS SELECT row_number() OVER () AS id, hoofdgroep, geom FROM ST_Read('{PY}')", "py")

# ---------- 1-3 BUFFER ----------
step("1.buffer_point",   "CREATE OR REPLACE TABLE pt_buf AS SELECT id, postcode,  ST_Buffer(geom,0.0001) geom FROM pt", "pt_buf")
step("2.buffer_line",    "CREATE OR REPLACE TABLE ln_buf AS SELECT id, gme_naam,  ST_Buffer(geom,0.0001) geom FROM ln", "ln_buf")
step("3.buffer_polygon", "CREATE OR REPLACE TABLE py_buf AS SELECT id, hoofdgroep, ST_Buffer(geom,0.0001) geom FROM py", "py_buf")
# raw point/line no longer needed (all downstream uses the buffers); keep raw py (tasks 9,11,13,15,17 use it)
drop("pt", "ln")

# ---------- 4-6 CONVEX HULL (whole-layer hull; chunked hull-of-hulls to bound memory) ----------
# Collecting all 9.26M geometries at once would OOM; compute 64 partial hulls then the hull of those.
step("4.convexhull_pointbuf",   "CREATE OR REPLACE TABLE ch_pt AS SELECT ST_ConvexHull(ST_Collect(list(h))) geom FROM (SELECT ST_ConvexHull(ST_Collect(list(geom))) h FROM pt_buf GROUP BY (id % 64))", "ch_pt")
step("5.convexhull_linebuf",    "CREATE OR REPLACE TABLE ch_ln AS SELECT ST_ConvexHull(ST_Collect(list(h))) geom FROM (SELECT ST_ConvexHull(ST_Collect(list(geom))) h FROM ln_buf GROUP BY (id % 64))", "ch_ln")
step("6.convexhull_polygonbuf", "CREATE OR REPLACE TABLE ch_py AS SELECT ST_ConvexHull(ST_Collect(list(h))) geom FROM (SELECT ST_ConvexHull(ST_Collect(list(geom))) h FROM py_buf GROUP BY (id % 64))", "ch_py")
drop("py_buf")   # py_buf's only consumer was task 6

# ---------- 7-9 DISSOLVE (big per-group unions; run with fewer threads to cap peak memory) ----------
con.execute("PRAGMA threads=4")
step("7.dissolve_pointbuf_postcode", "CREATE OR REPLACE TABLE dis_pt AS SELECT postcode,  ST_Union_Agg(geom) geom FROM pt_buf GROUP BY postcode", "dis_pt")
step("8.dissolve_linebuf_gmenaam",   "CREATE OR REPLACE TABLE dis_ln AS SELECT gme_naam,  ST_Union_Agg(geom) geom FROM ln_buf GROUP BY gme_naam", "dis_ln")
step("9.dissolve_polygon_hoofdgroep","CREATE OR REPLACE TABLE dis_py AS SELECT hoofdgroep, ST_Union_Agg(geom) geom FROM py    GROUP BY hoofdgroep", "dis_py")
con.execute("PRAGMA threads=8")

# For the big overlay results: record count, then DROP immediately to reclaim space.
def step_drop(name, sql, out_tbl):
    step(name, sql, out_tbl)
    drop(out_tbl)

# ---------- 10-11 CLIP ----------
step_drop("10.clip_pointbuf_linebuf", """
CREATE OR REPLACE TABLE clip_ptln AS
SELECT a.id, any_value(a.postcode) postcode, ST_Union_Agg(ST_Intersection(a.geom,b.geom)) geom
FROM pt_buf a JOIN ln_buf b ON ST_Intersects(a.geom,b.geom) GROUP BY a.id""", "clip_ptln")
step_drop("11.clip_linebuf_polygon", """
CREATE OR REPLACE TABLE clip_lnpy AS
SELECT a.id, any_value(a.gme_naam) gme_naam, ST_Union_Agg(ST_Intersection(a.geom,b.geom)) geom
FROM ln_buf a JOIN py b ON ST_Intersects(a.geom,b.geom) GROUP BY a.id""", "clip_lnpy")

# ---------- 12-13 DIFFERENCE ----------
# NOTE: aggregate ST_Intersection(a,b) (clipped to A, so small) instead of full b.geom -> memory-safe.
step_drop("12.difference_pointbuf_linebuf", """
CREATE OR REPLACE TABLE diff_ptln AS
WITH ov AS (SELECT a.id, ST_Union_Agg(ST_Intersection(a.geom,b.geom)) bgeom FROM pt_buf a JOIN ln_buf b ON ST_Intersects(a.geom,b.geom) GROUP BY a.id)
SELECT a.id, a.postcode, CASE WHEN ov.bgeom IS NULL THEN a.geom ELSE ST_Difference(a.geom, ov.bgeom) END geom
FROM pt_buf a LEFT JOIN ov USING(id)""", "diff_ptln")
step_drop("13.difference_linebuf_polygon", """
CREATE OR REPLACE TABLE diff_lnpy AS
WITH ov AS (SELECT a.id, ST_Union_Agg(ST_Intersection(a.geom,b.geom)) bgeom FROM ln_buf a JOIN py b ON ST_Intersects(a.geom,b.geom) GROUP BY a.id)
SELECT a.id, a.gme_naam, CASE WHEN ov.bgeom IS NULL THEN a.geom ELSE ST_Difference(a.geom, ov.bgeom) END geom
FROM ln_buf a LEFT JOIN ov USING(id)""", "diff_lnpy")

# ---------- 14-15 INTERSECTION ----------
step_drop("14.intersection_pointbuf_linebuf", """
CREATE OR REPLACE TABLE int_ptln AS
SELECT postcode, gme_naam, g geom FROM (
  SELECT a.postcode, b.gme_naam, ST_Intersection(a.geom,b.geom) g
  FROM pt_buf a JOIN ln_buf b ON ST_Intersects(a.geom,b.geom)) WHERE NOT ST_IsEmpty(g)""", "int_ptln")
step_drop("15.intersection_linebuf_polygon", """
CREATE OR REPLACE TABLE int_lnpy AS
SELECT gme_naam, hoofdgroep, g geom FROM (
  SELECT a.gme_naam, b.hoofdgroep, ST_Intersection(a.geom,b.geom) g
  FROM ln_buf a JOIN py b ON ST_Intersects(a.geom,b.geom)) WHERE NOT ST_IsEmpty(g)""", "int_lnpy")

# ---------- 16-17 UNION ----------
step_drop("16.union_pointbuf_linebuf", """
CREATE OR REPLACE TABLE uni_ptln AS
WITH
inter AS (SELECT postcode, gme_naam, g geom FROM (
            SELECT a.postcode, b.gme_naam, ST_Intersection(a.geom,b.geom) g
            FROM pt_buf a JOIN ln_buf b ON ST_Intersects(a.geom,b.geom)) WHERE NOT ST_IsEmpty(g)),
aov AS (SELECT a.id, ST_Union_Agg(ST_Intersection(a.geom,b.geom)) bgeom FROM pt_buf a JOIN ln_buf b ON ST_Intersects(a.geom,b.geom) GROUP BY a.id),
adiff AS (SELECT a.postcode, NULL::VARCHAR gme_naam, CASE WHEN aov.bgeom IS NULL THEN a.geom ELSE ST_Difference(a.geom,aov.bgeom) END geom
          FROM pt_buf a LEFT JOIN aov USING(id)),
bov AS (SELECT b.id, ST_Union_Agg(ST_Intersection(b.geom,a.geom)) ageom FROM ln_buf b JOIN pt_buf a ON ST_Intersects(a.geom,b.geom) GROUP BY b.id),
bdiff AS (SELECT NULL::VARCHAR postcode, b.gme_naam, CASE WHEN bov.ageom IS NULL THEN b.geom ELSE ST_Difference(b.geom,bov.ageom) END geom
          FROM ln_buf b LEFT JOIN bov USING(id))
SELECT * FROM inter
UNION ALL SELECT * FROM adiff WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom)
UNION ALL SELECT * FROM bdiff WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom)""", "uni_ptln")
step_drop("17.union_linebuf_polygon", """
CREATE OR REPLACE TABLE uni_lnpy AS
WITH
inter AS (SELECT gme_naam, hoofdgroep, g geom FROM (
            SELECT a.gme_naam, b.hoofdgroep, ST_Intersection(a.geom,b.geom) g
            FROM ln_buf a JOIN py b ON ST_Intersects(a.geom,b.geom)) WHERE NOT ST_IsEmpty(g)),
aov AS (SELECT a.id, ST_Union_Agg(ST_Intersection(a.geom,b.geom)) bgeom FROM ln_buf a JOIN py b ON ST_Intersects(a.geom,b.geom) GROUP BY a.id),
adiff AS (SELECT a.gme_naam, NULL::VARCHAR hoofdgroep, CASE WHEN aov.bgeom IS NULL THEN a.geom ELSE ST_Difference(a.geom,aov.bgeom) END geom
          FROM ln_buf a LEFT JOIN aov USING(id)),
bov AS (SELECT b.id, ST_Union_Agg(ST_Intersection(b.geom,a.geom)) ageom FROM py b JOIN ln_buf a ON ST_Intersects(a.geom,b.geom) GROUP BY b.id),
bdiff AS (SELECT NULL::VARCHAR gme_naam, b.hoofdgroep, CASE WHEN bov.ageom IS NULL THEN b.geom ELSE ST_Difference(b.geom,bov.ageom) END geom
          FROM py b LEFT JOIN bov USING(id))
SELECT * FROM inter
UNION ALL SELECT * FROM adiff WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom)
UNION ALL SELECT * FROM bdiff WHERE geom IS NOT NULL AND NOT ST_IsEmpty(geom)""", "uni_lnpy")

# ---------- SUMMARY ----------
task_rows = [r for r in results if not r[0].startswith("load:")]
ok   = sum(1 for r in task_rows if r[1]=="OK")
fail = sum(1 for r in task_rows if r[1]=="FAIL")
skip = sum(1 for r in task_rows if r[1]=="SKIPPED")
task_time = sum(r[3] for r in task_rows)
load_time = sum(r[3] for r in results if r[0].startswith("load:"))
print("\n==================== SUMMARY (Netherlands) ====================", flush=True)
print(f"Tasks OK={ok}  FAIL={fail}  SKIPPED={skip}  of {len(task_rows)}", flush=True)
print(f"Total TASK time: {task_time:.2f}s   (load separate: {load_time:.2f}s)", flush=True)
print(f"C: free at end: {free_c_gb():.1f}GB", flush=True)
if ABORTED["flag"]:
    print("NOTE: run aborted early by the C: free-space guardrail.", flush=True)
con.close()
