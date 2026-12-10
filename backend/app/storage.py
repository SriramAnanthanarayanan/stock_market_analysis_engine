"""Where the app keeps its data, how much space it takes, and the candle-cache
format conversion (CSV <-> Parquet, ``app/data/cachefile.py``).

Shown on the Data status page (``coverage()["storage"]``). Read-only apart from the
conversion job, which rewrites candle files only after an exact read-back check.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import bindparam, update

from . import database as db
from .data import cachefile

if TYPE_CHECKING:  # pragma: no cover
    from .services import Services

log = logging.getLogger(__name__)

NAMESPACE_LABELS = {
    "ohlcv": "Candles: Yahoo Finance stocks + NSE indices",
    "ohlcv_openalgo": "Candles: your broker via OpenAlgo",
}
CACHE_LABELS = {
    "bhavcopy": "NSE bhavcopy files (F&O, equity, index; raw files are deleted after 45 days)",
    "yfinance": "Yahoo client cache (time zones)",
}
SUMMARY_MAX_AGE_S = 30.0
SUMMARY_MAX_AGE_BUSY_S = 3.0
DB_FLUSH_EVERY = 200


def _size(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return 0


def _pyarrow_version() -> str | None:
    if not cachefile.parquet_available():
        return None
    import pyarrow

    return str(pyarrow.__version__)


class CacheStorage:
    def __init__(self, services: "Services"):
        self.s = services
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.job: dict[str, Any] = {"state": "idle"}
        self._summary: tuple[float, dict[str, Any]] | None = None

    # ------------------------------------------------------------ conversion
    def start_conversion(self, background: bool = True) -> dict[str, Any]:
        """Convert every candle file to the configured format (no-op when nothing to do)."""
        with self._lock:
            if self.job.get("state") == "running":
                return self.job
            self.job = {"state": "running", "target": self.s.store.file_format, "started_at": db.now_ist_iso()}
            job = self.job
        if background:
            threading.Thread(target=self._run, args=(job,), name="cache-convert", daemon=True).start()
        else:
            self._run(job)
        return job

    def stop(self) -> None:
        self._stop.set()

    def _run(self, job: dict[str, Any]) -> None:
        target = job["target"]
        moved: list[dict[str, str]] = []

        def flush() -> None:
            if not moved:
                return
            t = db.market_data
            with self.s.engine.begin() as conn:
                conn.execute(update(t).where(t.c.file_path == bindparam("old_path")).values(file_path=bindparam("new_path")), moved)
            moved.clear()

        def on_converted(old: Path, new: Path) -> None:
            moved.append({"old_path": str(old), "new_path": str(new)})
            if len(moved) >= DB_FLUSH_EVERY:
                flush()

        try:
            res = cachefile.convert_cache(
                self.s.settings.cache_dir,
                target,
                on_converted=on_converted,
                progress=lambda r: job.update(r),
                should_stop=self._stop.is_set,
            )
            flush()
            state = "skipped" if res.get("skipped") else ("stopped" if res.get("stopped") else "done")
            job.update(res, state=state, finished_at=db.now_ist_iso())
            if res.get("skipped"):
                log.warning("candle cache conversion skipped: %s", res["skipped"])
            elif res["total"] or res["stale_removed"]:
                log.info(
                    "candle cache: %s of %s files converted to %s (%.1f MB -> %.1f MB), %s already %s, %s failed",
                    res["converted"],
                    res["total"],
                    target,
                    res["bytes_before"] / 1048576,
                    res["bytes_after"] / 1048576,
                    res["already"],
                    target,
                    res["failed"],
                )
        except Exception as exc:
            log.exception("candle cache conversion failed")
            try:
                flush()
            except Exception:  # pragma: no cover - metadata paths are informational
                log.exception("could not update cache file paths")
            job.update(state="error", error=f"{type(exc).__name__}: {exc}", finished_at=db.now_ist_iso())
        finally:
            self._summary = None

    # ------------------------------------------------------------ summary
    def summary(self, max_age_s: float | None = None) -> dict[str, Any]:
        """Folders, file counts and sizes (cached briefly: it walks the cache folders)."""
        busy = self.job.get("state") == "running"
        age = max_age_s if max_age_s is not None else (SUMMARY_MAX_AGE_BUSY_S if busy else SUMMARY_MAX_AGE_S)
        cached = self._summary
        if cached is None or time.monotonic() - cached[0] > age:
            cached = (time.monotonic(), self._compute())
            self._summary = cached
        out = dict(cached[1])
        out["conversion"] = {k: v for k, v in self.job.items()}
        return out

    def _compute(self) -> dict[str, Any]:
        from .datastatus import log_dir

        st = self.s.settings
        fmt = self.s.store.file_format
        requested = cachefile.normalise_format(st.cache_format)
        candles: list[dict[str, Any]] = []
        other: list[dict[str, Any]] = []
        cache = st.cache_dir
        if cache.is_dir():
            for entry in sorted(cache.iterdir()):
                if entry.is_dir() and entry.name.startswith("ohlcv"):
                    candles.append(self._namespace(entry))
                elif entry.is_dir():
                    use = cachefile.folder_usage(entry)
                    other.append({"key": f"cache/{entry.name}", "label": CACHE_LABELS.get(entry.name, f"Cache folder {entry.name}"), "path": str(entry), **use})
        locations: list[dict[str, Any]] = []
        dbp = st.db_path
        db_files = [p for p in (dbp, dbp.with_name(dbp.name + "-wal"), dbp.with_name(dbp.name + "-shm")) if p.is_file()]
        locations.append(
            {
                "key": "db",
                "label": "Database: scans, detections, drawings, watchlist, labels, settings, F&O, delivery, corporate actions, cache metadata",
                "path": str(dbp),
                "files": len(db_files),
                "bytes": sum(_size(p) for p in db_files),
            }
        )
        for ns in candles:
            locations.append({"key": f"cache/{ns['namespace']}", "label": ns["label"], "path": ns["path"], "files": ns["files"], "bytes": ns["bytes"]})
        locations.extend(other)
        data_files = [p for p in st.data_dir.glob("*") if p.is_file() and not p.name.startswith(dbp.name)] if st.data_dir.is_dir() else []
        locations.append(
            {
                "key": "data",
                "label": "Lists and job results (NIFTY 500 / F&O lists, holidays, industry groups, health checks)",
                "path": str(st.data_dir),
                "files": len(data_files),
                "bytes": sum(_size(p) for p in data_files),
            }
        )
        logs = log_dir(self.s)
        locations.append({"key": "logs", "label": "Logs (start.bat / start.ps1)", "path": str(logs), **cachefile.folder_usage(logs, "*.log")})
        csv_left = sum(iv["csv"]["files"] for ns in candles for iv in ns["intervals"])
        parquet_left = sum(iv["parquet"]["files"] for ns in candles for iv in ns["intervals"])
        warning = None
        if not cachefile.parquet_available():
            warning = "pyarrow is not installed, so candles are stored as CSV (about 7x larger)."
            if parquet_left:
                warning += f" {parquet_left} Parquet files cannot be read and are downloaded again."
            warning += " Run: backend\\.venv\\Scripts\\python.exe -m pip install -r backend\\requirements.txt, then restart."
        return {
            "cache_format": fmt,
            "requested_format": requested,
            "parquet_available": cachefile.parquet_available(),
            "pyarrow_version": _pyarrow_version(),
            "warning": warning,
            "candles": candles,
            "candle_files_other_format": csv_left if fmt == "parquet" else parquet_left,
            "locations": locations,
            "total_bytes": sum(x["bytes"] for x in locations),
            "computed_at": db.now_ist_iso(),
        }

    def _namespace(self, root: Path) -> dict[str, Any]:
        intervals: list[dict[str, Any]] = []
        for iv in sorted(p for p in root.iterdir() if p.is_dir()):
            counts = {f: {"files": 0, "bytes": 0} for f in cachefile.FORMATS}
            for f in iv.iterdir():
                fmt = cachefile.format_of(f)
                if fmt is None:
                    continue
                try:
                    size = f.stat().st_size
                except OSError:
                    continue
                counts[fmt]["files"] += 1
                counts[fmt]["bytes"] += size
            intervals.append({"interval": iv.name, **counts})
        return {
            "namespace": root.name,
            "label": NAMESPACE_LABELS.get(root.name, f"Candles: {root.name}"),
            "path": str(root),
            "intervals": intervals,
            "files": sum(i[f]["files"] for i in intervals for f in cachefile.FORMATS),
            "bytes": sum(i[f]["bytes"] for i in intervals for f in cachefile.FORMATS),
        }
