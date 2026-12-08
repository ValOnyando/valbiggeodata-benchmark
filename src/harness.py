"""Benchmark harness: stage timing, GeoBench wrapping, and metric aggregation.

This module is the measurement backbone for the benchmark. It has three parts:

1. **Op-side stage timing** (:class:`StageRecorder`). An operation script
   (e.g. ``ops_duckdb.py``, ``ops_geopandas.py``) wraps its read / compute /
   write phases and writes a small *sidecar* JSON. The sidecar carries the
   stage times plus correctness counts (output rows, bytes) and a final
   ``status`` -- which doubles as the success signal, because GeoBench does not
   record the wrapped process's exit code in its result file.

2. **GeoBench aggregation** (:func:`aggregate_result`). GeoBench's own
   ``summary.json`` / HTML report are broken (their schema is out of sync with
   the collectors), so we parse the *raw* ``result.json`` ourselves. The system
   collectors store each diff-keyed field as a cumulative delta from the first
   sample (first sample = 0, last sample = total over the window; absolute first
   values live in ``refs``); process metrics are absolute (cumulative from
   process start). This function decodes that correctly into flat metrics:
   per-core CPU %, peak RSS, disk read/write bytes, CPU user/sys seconds, etc.

3. **Runner** (:func:`run_benchmarked`). Launches an op as a fresh subprocess
   wrapped by GeoBench's :class:`~geobench.Benchmark`, with ``system_metrics``
   added to the during-run (``main``) phase so we get a per-core CPU + disk time
   series. It then merges GeoBench metrics with the op's sidecar into one
   append-only result row and archives the raw ``result.json``.

Notes
-----
* ``clear_cache`` defaults to ``False``: dropping caches needs root, which WSL
  lacks, and GeoBench degrades silently anyway. Cold-read tests must drop the
  cache out of band (``sudo sh -c 'echo 3 > /proc/sys/vm/drop_caches'``).
* Disk I/O under WSL is cache-sensitive: process ``io_read_bytes`` can read 0
  when data is cached, while ``io_read_chars`` counts syscall bytes. Both are
  recorded; see the report's limitations.
"""

from __future__ import annotations

import csv
import datetime as _dt
import json
import os
import statistics
import subprocess
import time
import traceback
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

_REPO = Path(__file__).resolve().parents[1]
_SIDECAR_ENV = "GEOBENCH_STAGE_SIDECAR"


def _patch_geobench_process_collector() -> None:
    """Make GeoBench's process collector tolerant of a vanished process.

    GeoBench's monitor thread checks ``process.is_running()`` and then samples
    with ``process.as_dict()``. For a short-lived op the process can exit between
    those two calls, raising :class:`psutil.NoSuchProcess` inside the monitor
    thread, which then dies without marking monitoring complete -- so
    ``get_data()`` raises ``"Monitoring not completed"`` and the whole run
    crashes. The collector already guards child processes this way but not the
    main process; this patch wraps ``_collect`` to return an empty sample
    instead of raising, letting the monitor finish cleanly.
    """
    try:
        import psutil
        from geobench.collector import process_metrics as _pm

        if getattr(_pm.ProcessMetricsCollector, "_biggeo_patched", False):
            return
        _orig = _pm.ProcessMetricsCollector._collect

        def _safe_collect(self):  # noqa: ANN001, ANN202
            try:
                return _orig(self)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return {}

        _pm.ProcessMetricsCollector._collect = _safe_collect
        _pm.ProcessMetricsCollector._biggeo_patched = True
    except Exception:  # noqa: BLE001 - never block on a patch failure
        pass

# Stable column order for the append-only results CSV.
RESULT_FIELDS = [
    "run_id",
    "timestamp_utc",
    "tool",
    "region",
    "layer",
    "op",
    "fmt",
    "config",
    "rep",
    "status",
    "exit_code",
    "monitor_status",
    "sample_interval",
    "read_s",
    "compute_s",
    "write_s",
    "total_s",
    "main_duration_s",
    "output_rows",
    "output_bytes",
    "peak_rss_mb",
    "cpu_user_s",
    "cpu_sys_s",
    "proc_cpu_pct_mean",
    "proc_cpu_pct_peak",
    "num_threads_peak",
    "sys_cpu_pct_overall_mean",
    "sys_cpu_pct_peak",
    "sys_cpu_pct_percore",
    "disk_read_bytes",
    "disk_write_bytes",
    "io_read_bytes",
    "io_read_chars",
    "io_write_bytes",
    "io_write_chars",
    "sys_mem_used_peak_mb",
    "baseline_cpu_pct_mean",
    "swap_used_delta_mb",
    "duckdb_threads",
    "duckdb_memory_limit",
    "error",
    "notes",
]


# --------------------------------------------------------------------------- #
# 1. Op-side stage timing                                                      #
# --------------------------------------------------------------------------- #
class StageRecorder:
    """Record read/compute/write stage times and write a sidecar JSON.

    Used inside an operation script. The sidecar path comes from the
    ``GEOBENCH_STAGE_SIDECAR`` environment variable (set by the runner) unless
    given explicitly.

    Parameters
    ----------
    sidecar : str or Path, optional
        Output path. Defaults to ``$GEOBENCH_STAGE_SIDECAR``.
    meta : dict, optional
        Static metadata to embed (tool, region, layer, op, fmt, config, rep).

    Examples
    --------
    >>> rec = StageRecorder(meta={"op": "buffer", "tool": "geopandas"})
    >>> with rec.stage("read"):
    ...     data = read_input()           # doctest: +SKIP
    >>> with rec.stage("compute"):
    ...     result = do_work(data)        # doctest: +SKIP
    >>> with rec.stage("write"):
    ...     write_output(result)          # doctest: +SKIP
    >>> rec.finalize(output_rows=len(result), output_bytes=size)  # doctest: +SKIP
    """

    def __init__(
        self, sidecar: str | Path | None = None, meta: dict | None = None
    ) -> None:
        env_path = os.environ.get(_SIDECAR_ENV)
        if sidecar is None and env_path:
            sidecar = env_path
        self.sidecar = Path(sidecar) if sidecar else None
        self.meta = dict(meta or {})
        self.stages: dict[str, float] = {}
        self._t0 = time.perf_counter()
        self.status = "ok"
        self.error = ""
        self.output_rows: int | None = None
        self.output_bytes: int | None = None
        self.extra: dict[str, Any] = {}

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        """Time a named stage (``read``, ``compute`` or ``write``)."""
        start = time.perf_counter()
        try:
            yield
        finally:
            self.stages[f"{name}_s"] = time.perf_counter() - start

    def finalize(
        self,
        *,
        output_rows: int | None = None,
        output_bytes: int | None = None,
        status: str = "ok",
        error: str = "",
        **extra: Any,
    ) -> dict:
        """Write the sidecar JSON and return the payload."""
        self.output_rows = output_rows
        self.output_bytes = output_bytes
        self.status = status
        self.error = error
        self.extra.update(extra)
        payload = {
            **self.meta,
            **self.stages,
            "total_s": time.perf_counter() - self._t0,
            "output_rows": output_rows,
            "output_bytes": output_bytes,
            "status": status,
            "error": error,
            **self.extra,
        }
        if self.sidecar:
            self.sidecar.parent.mkdir(parents=True, exist_ok=True)
            self.sidecar.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return payload


@contextmanager
def record_run(meta: dict | None = None, sidecar: str | Path | None = None):
    """Context manager wrapping a whole op; writes an error sidecar on failure.

    Yields a :class:`StageRecorder`. If the body raises, a sidecar with
    ``status="error"`` and the traceback is written and the exception re-raised
    (so the subprocess still exits non-zero).
    """
    rec = StageRecorder(sidecar=sidecar, meta=meta)
    try:
        yield rec
    except Exception as exc:  # noqa: BLE001 - record then re-raise
        if not rec.sidecar or not rec.sidecar.exists():
            rec.finalize(status="error", error=f"{type(exc).__name__}: {exc}\n"
                         + traceback.format_exc())
        raise


# --------------------------------------------------------------------------- #
# 2. GeoBench raw-result aggregation                                           #
# --------------------------------------------------------------------------- #
def _percore_cpu_pct(user: list, system: list, idle: list) -> list[float]:
    """Return per-core busy percentage from per-core CPU-second totals."""
    out = []
    for u, s, i in zip(user, system, idle):
        total = u + s + i
        out.append(100.0 * (u + s) / total if total > 0 else 0.0)
    return out


def _phase_system_totals(phase: dict) -> dict | None:
    """Aggregate a phase's ``system_metrics`` (cumulative-diff encoded).

    Returns per-core CPU %, overall mean/peak CPU %, disk bytes, peak memory.
    """
    sm = phase.get("system_metrics")
    if not sm or not sm.get("data"):
        return None
    data = sm["data"]
    refs = sm.get("refs", {})
    last = data[-1]  # cumulative total over the window

    percore = _percore_cpu_pct(
        last.get("cpu_times_user", []),
        last.get("cpu_times_system", []),
        last.get("cpu_times_idle", []),
    )
    overall_mean = statistics.mean(percore) if percore else 0.0

    # Peak overall CPU % from per-interval diffs of the cumulative series.
    peak = overall_mean
    for a, b in zip(data[:-1], data[1:]):
        du = [y - x for x, y in zip(a.get("cpu_times_user", []),
                                    b.get("cpu_times_user", []))]
        ds = [y - x for x, y in zip(a.get("cpu_times_system", []),
                                    b.get("cpu_times_system", []))]
        di = [y - x for x, y in zip(a.get("cpu_times_idle", []),
                                    b.get("cpu_times_idle", []))]
        pc = _percore_cpu_pct(du, ds, di)
        if pc:
            peak = max(peak, statistics.mean(pc))

    # Absolute system memory used = refs + cumulative delta; take the peak.
    base_used = refs.get("memory_virtual_used", 0) or 0
    mem_used_peak = base_used + max(
        (d.get("memory_virtual_used", 0) or 0) for d in data
    )
    swap_base = refs.get("memory_swap_used", 0) or 0
    swap_delta = max((d.get("memory_swap_used", 0) or 0) for d in data)

    return {
        "percore": percore,
        "overall_mean": overall_mean,
        "peak": peak,
        "disk_read_bytes": last.get("disk_read"),
        "disk_write_bytes": last.get("disk_write"),
        "mem_used_peak_mb": mem_used_peak / 1e6,
        "swap_used_delta_mb": swap_delta / 1e6,
        "swap_base_mb": swap_base / 1e6,
    }


def _process_totals(main: dict) -> dict:
    """Aggregate ``main.process_metrics`` (absolute, cumulative-from-start)."""
    pm = main.get("process_metrics", {})
    data = pm.get("data", [])
    dur = (main.get("duration") or {}).get("actual") or 0.0

    def series(field: str) -> list:
        vals = []
        for sample in data:
            for key, val in sample.items():
                if key == "timestamp":
                    continue
                if isinstance(val, dict) and field in val:
                    vals.append((sample["timestamp"], val[field]))
        return vals

    rss = [v for _, v in series("memory_rss") if v is not None]
    cpu_u = [(t, v) for t, v in series("cpu_time_user") if v is not None]
    cpu_s = [(t, v) for t, v in series("cpu_time_system") if v is not None]
    threads = [v for _, v in series("num_threads") if v is not None]

    cpu_user_s = cpu_u[-1][1] if cpu_u else 0.0
    cpu_sys_s = cpu_s[-1][1] if cpu_s else 0.0
    proc_mean = 100.0 * (cpu_user_s + cpu_sys_s) / dur if dur > 0 else 0.0

    # Peak process CPU % from consecutive cumulative CPU-time diffs.
    proc_peak = proc_mean
    for (ta, ua), (tb, ub), (_, sa), (_, sb) in zip(
        cpu_u[:-1], cpu_u[1:], cpu_s[:-1], cpu_s[1:]
    ):
        dt = tb - ta
        if dt > 0:
            proc_peak = max(proc_peak, 100.0 * ((ub - ua) + (sb - sa)) / dt)

    def last(field: str):
        vals = series(field)
        return vals[-1][1] if vals else None

    return {
        "peak_rss_mb": (max(rss) / 1e6) if rss else None,
        "cpu_user_s": cpu_user_s,
        "cpu_sys_s": cpu_sys_s,
        "proc_cpu_pct_mean": proc_mean,
        "proc_cpu_pct_peak": proc_peak,
        "num_threads_peak": max(threads) if threads else None,
        "io_read_bytes": last("io_read_bytes"),
        "io_read_chars": last("io_read_chars"),
        "io_write_bytes": last("io_write_bytes"),
        "io_write_chars": last("io_write_chars"),
        "main_duration_s": dur,
    }


def aggregate_result(result: dict) -> dict:
    """Aggregate a GeoBench raw ``result.json`` into flat metrics.

    Parameters
    ----------
    result : dict
        Parsed GeoBench ``result.json``.

    Returns
    -------
    dict
        Flat metrics (CPU, memory, disk, per-core CPU, etc.).
    """
    out: dict[str, Any] = {}
    out.update(_process_totals(result.get("main", {})))

    # System metrics during the run: prefer the continuously-sampled 'main'
    # phase (if we added system_metrics there), else fall back to 'wrap'.
    sys_run = _phase_system_totals(result.get("main", {})) or _phase_system_totals(
        result.get("wrap", {})
    )
    if sys_run:
        out["sys_cpu_pct_overall_mean"] = sys_run["overall_mean"]
        out["sys_cpu_pct_peak"] = sys_run["peak"]
        out["sys_cpu_pct_percore"] = "|".join(f"{p:.1f}" for p in sys_run["percore"])
        out["disk_read_bytes"] = sys_run["disk_read_bytes"]
        out["disk_write_bytes"] = sys_run["disk_write_bytes"]
        out["sys_mem_used_peak_mb"] = sys_run["mem_used_peak_mb"]
        out["swap_used_delta_mb"] = sys_run["swap_used_delta_mb"]

    base = _phase_system_totals(result.get("baseline", {}))
    if base:
        out["baseline_cpu_pct_mean"] = base["overall_mean"]

    return out


# --------------------------------------------------------------------------- #
# 3. Runner                                                                    #
# --------------------------------------------------------------------------- #
def append_row(row: dict, csv_path: str | Path) -> None:
    """Append one result row to an append-only CSV (header written if new).

    If the file already exists, rows are written against *its* header (aligned
    by key), so adding fields to :data:`RESULT_FIELDS` later can never shift the
    columns of an existing CSV. Values whose key is not a column are folded into
    ``notes``.
    """
    csv_path = Path(csv_path)
    csv_path.parent.mkdir(parents=True, exist_ok=True)

    fieldnames = RESULT_FIELDS
    if csv_path.exists():
        with csv_path.open(newline="", encoding="utf-8") as fh:
            existing = next(csv.reader(fh), None)
        if existing:
            fieldnames = existing

    full = {k: row.get(k, "") for k in fieldnames}
    extra = {k: v for k, v in row.items() if k not in fieldnames}
    if extra and "notes" in fieldnames:
        full["notes"] = ((full.get("notes") or "") + " " + json.dumps(extra)).strip()
    new = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        if new:
            writer.writeheader()
        writer.writerow(full)


def run_benchmarked(
    cmd: list[str],
    *,
    meta: dict,
    outdir: str | Path,
    wait: float = 5.0,
    monitor: float = 5.0,
    sample_interval: float = 1.0,
    clear_cache: bool = False,
    with_system_during_run: bool = True,
    env: dict | None = None,
    csv_path: str | Path | None = None,
) -> dict:
    """Run ``cmd`` as a GeoBench-monitored subprocess and return a merged row.

    Parameters
    ----------
    cmd : list of str
        Command to run (the op script and its arguments).
    meta : dict
        Run metadata (tool, region, layer, op, fmt, config, rep, duckdb_*).
    outdir : str or Path
        Directory for GeoBench's ``result.json`` and the stage sidecar.
    wait, monitor, sample_interval : float
        Idle wait, baseline/endline duration, and during-run sampling interval.
    clear_cache : bool
        Whether GeoBench should attempt to drop caches (needs root; off on WSL).
    with_system_during_run : bool
        Add ``system_metrics`` to the ``main`` phase for a per-core CPU/disk
        time series during the run.
    env : dict, optional
        Extra environment variables for the subprocess.
    csv_path : str or Path, optional
        If given, append the merged row to this CSV.

    Returns
    -------
    dict
        Merged row: metadata + stage times + aggregated GeoBench metrics.
    """
    from geobench import Benchmark  # imported lazily so unit tests need no geobench

    _patch_geobench_process_collector()
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    run_id = meta.get("run_id") or uuid.uuid4().hex[:12]
    sidecar = outdir / "stages.json"
    if sidecar.exists():
        sidecar.unlink()

    telemetry = {"baseline": {"interval": sample_interval},
                 "endline": {"interval": sample_interval},
                 "main": {"interval": sample_interval}}
    if with_system_during_run:
        telemetry["main"]["collectors"] = ["process_metrics", "system_metrics"]

    sub_env = dict(os.environ)
    sub_env[_SIDECAR_ENV] = str(sidecar)
    if env:
        sub_env.update(env)

    proc: dict[str, Any] = {}

    def factory() -> int:
        proc["p"] = subprocess.Popen(cmd, env=sub_env)
        return proc["p"].pid

    bench = Benchmark(
        wait=wait,
        monitor=monitor,
        clear_cache=clear_cache,
        clear_outdir=True,
        archive="none",
        outdir=str(outdir),
        telemetry=telemetry,
    )

    t0 = time.time()
    exit_code: int | None = None
    monitor_status = "ok"
    try:
        bench.start(process_factory=factory)
        exit_code = proc["p"].wait()
        bench.stop()
    except Exception as exc:  # noqa: BLE001 - salvage, never crash the batch
        monitor_status = f"geobench_error: {type(exc).__name__}: {exc}"
        if proc.get("p") is not None:
            if proc["p"].poll() is None:
                try:
                    exit_code = proc["p"].wait(timeout=10)
                except Exception:  # noqa: BLE001
                    proc["p"].kill()
                    exit_code = proc["p"].wait()
            else:
                exit_code = proc["p"].returncode
    wall = time.time() - t0

    # Merge: metadata + sidecar stages + aggregated GeoBench metrics.
    row: dict[str, Any] = {
        "run_id": run_id,
        "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "exit_code": exit_code,
        "monitor_status": monitor_status,
        "sample_interval": sample_interval,
        **meta,
    }
    if sidecar.exists():
        row.update(json.loads(sidecar.read_text(encoding="utf-8")))
    else:
        row["status"] = "error"
        row["error"] = f"no sidecar written (exit={exit_code}); wall={wall:.1f}s"

    if bench.result is not None:
        row.update(aggregate_result(bench.result))
        # Archive the raw result under results/geobench for provenance.
        raw_dir = _REPO / "results" / "geobench"
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / f"{run_id}.json").write_text(
            json.dumps(bench.result, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # exit_code and sidecar status must agree; non-zero exit overrides.
    if exit_code != 0 and row.get("status") == "ok":
        row["status"] = "error"
        row["error"] = (row.get("error") or "") + f" (exit={exit_code})"

    if csv_path:
        append_row(row, csv_path)
    return row


# --------------------------------------------------------------------------- #
# Self-test                                                                    #
# --------------------------------------------------------------------------- #
def _selftest() -> None:
    """Run a tiny Utrecht polygon buffer through the harness and print the row."""
    import tempfile

    op = Path(tempfile.mkdtemp()) / "selftest_op.py"
    op.write_text(
        "import os, sys\n"
        f"sys.path.insert(0, {str(_REPO / 'src')!r})\n"
        "from harness import StageRecorder\n"
        "import geopandas as gpd\n"
        "rec = StageRecorder(meta={'op':'buffer','tool':'geopandas'})\n"
        "src='/home/val_onyando/MGEO/BigGeoData/utrecht/utrecht/polygon.shp'\n"
        "with rec.stage('read'):\n"
        "    gdf = gpd.read_file(src)\n"
        "with rec.stage('compute'):\n"
        "    gdf = gdf.assign(geometry=gdf.geometry.buffer(0.0001))\n"
        "with rec.stage('write'):\n"
        "    out=os.path.join(os.path.dirname(os.environ['GEOBENCH_STAGE_SIDECAR']),'o.parquet')\n"
        "    gdf.to_parquet(out)\n"
        "    nbytes=os.path.getsize(out)\n"
        "rec.finalize(output_rows=len(gdf), output_bytes=nbytes)\n",
        encoding="utf-8",
    )
    outdir = Path(tempfile.mkdtemp()) / "run"
    row = run_benchmarked(
        ["python", str(op)],
        meta={"tool": "geopandas", "region": "utrecht", "layer": "polygon",
              "op": "buffer", "fmt": "geoparquet", "config": "selftest", "rep": 1},
        outdir=outdir,
        wait=1.0,
        monitor=1.0,
        sample_interval=0.5,
    )
    print(json.dumps({k: row.get(k) for k in RESULT_FIELDS}, indent=2))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selftest", action="store_true", help="run a smoke test")
    args = parser.parse_args()
    if args.selftest:
        _selftest()
    else:
        parser.print_help()
