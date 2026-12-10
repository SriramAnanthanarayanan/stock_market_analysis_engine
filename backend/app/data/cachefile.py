"""Candle files of the local OHLCV cache: Parquet (default) or CSV.

One file per symbol and interval: ``cache/<namespace>/<interval>/<SYMBOL>.parquet``
(or ``.csv``). Parquet is written with zstd (level 9), BYTE_STREAM_SPLIT for the
float columns and delta-encoded timestamps: about 1/7 of the CSV size, faster to
load, and the values round-trip exactly (float64 in, float64 out; timestamps kept
to the microsecond).

* ``PAS_CACHE_FORMAT`` (``parquet`` | ``csv``) picks the format new files are
  written in. Without pyarrow installed the cache stays on CSV.
* Both formats are always readable (pyarrow permitting). When both files of a
  symbol exist (a delete failed on Windows), the newer one wins.
* ``convert_cache`` rewrites the whole cache in the configured format: every file
  is read back and compared with the original before the original is deleted.
  It runs in the background at startup and is idempotent; ``PAS_CACHE_FORMAT=csv``
  converts back (rollback for older versions of the app, which read CSV only).
* One lock per candle file (any format), shared by every store in the process,
  so a load never sees a file being converted or rewritten.

pyarrow is used through file paths only, single-threaded: with Python file
objects its threads can hang at interpreter exit (seen on Python 3.13).
"""

from __future__ import annotations

import functools
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..providers.base import ADJ_CLOSE, OHLCV_COLUMNS
from ..timeutil import IST

log = logging.getLogger(__name__)

FORMATS = ("parquet", "csv")
DEFAULT_FORMAT = "parquet"
EXT = {"parquet": ".parquet", "csv": ".csv"}
COLUMNS = OHLCV_COLUMNS + [ADJ_CLOSE]
TMP_SUFFIX = ".tmp"
# Leftover temporary files (a crash mid-write) older than this are removed by the conversion job.
STALE_TMP_S = 3600

# Timestamp resolution the CSV loader produces (pandas 2: ns, pandas 3: us). The Parquet
# loader returns the same, so both formats load into identical frames.
_TS_UNIT = pd.to_datetime(["2000-01-03T09:15:00+05:30"], utc=True, format="ISO8601").unit
_PARQUET_TS_UNIT = "us"
_TZ_NAME = "Asia/Kolkata"


@functools.lru_cache(maxsize=1)
def parquet_available() -> bool:
    try:
        import pyarrow  # noqa: F401
        import pyarrow.parquet  # noqa: F401
    except Exception:  # ImportError or a broken binary wheel
        return False
    return True


def normalise_format(requested: str | None) -> str:
    fmt = (requested or DEFAULT_FORMAT).strip().lower()
    if fmt not in FORMATS:
        log.warning("unknown cache format %r (expected parquet or csv); using %s", requested, DEFAULT_FORMAT)
        fmt = DEFAULT_FORMAT
    return fmt


def effective_format(requested: str | None) -> str:
    """The format new files are written in: Parquet needs pyarrow, otherwise CSV."""
    fmt = normalise_format(requested)
    if fmt == "parquet" and not parquet_available():
        return "csv"
    return fmt


def format_of(path: Path) -> str | None:
    for fmt, ext in EXT.items():
        if path.name.endswith(ext):
            return fmt
    return None


def file_for(stem: Path, fmt: str) -> Path:
    return stem.with_name(stem.name + EXT[fmt])


def readable_formats() -> tuple[str, ...]:
    return FORMATS if parquet_available() else ("csv",)


def resolve(stem: Path, fmt: str) -> Path:
    """The file holding the candles of ``stem``: the newest readable one, the
    configured format on a tie; the configured format's path when none exists."""
    best: tuple[int, bool, Path] | None = None
    for f in readable_formats():
        p = file_for(stem, f)
        try:
            mtime = p.stat().st_mtime_ns
        except OSError:
            continue
        cand = (mtime, f == fmt, p)
        if best is None or cand[:2] > best[:2]:
            best = cand
    return best[2] if best else file_for(stem, fmt)


# ------------------------------------------------------------------ locks
_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


def file_lock(stem: Path) -> threading.RLock:
    """One re-entrant lock per candle file (both formats), shared process-wide."""
    key = os.path.normcase(os.path.abspath(stem))
    with _locks_guard:
        lk = _locks.get(key)
        if lk is None:
            lk = _locks[key] = threading.RLock()
        return lk


# ------------------------------------------------------------------ read
def read_candles(path: Path) -> pd.DataFrame:
    """Candles as float64 columns ``OHLCV_COLUMNS + [adj_close]`` on an IST index named ``ts``."""
    if format_of(path) == "parquet":
        return _read_parquet(path)
    return _read_csv(path)


def _columns(df: pd.DataFrame) -> pd.DataFrame:
    for c in COLUMNS:
        if c not in df.columns:
            df[c] = float("nan")
    return df[COLUMNS].astype("float64")


def _read_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, index_col=0)
    idx = pd.to_datetime(df.index, utc=True, format="ISO8601").tz_convert(IST)
    df.index = pd.DatetimeIndex(idx, name="ts")
    return _columns(df)


def _read_parquet(path: Path) -> pd.DataFrame:
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    table = pq.read_table(str(path), use_threads=False)
    ts = table.column("ts")
    if not pa.types.is_timestamp(ts.type) or ts.null_count:
        raise ValueError(f"{path.name}: column ts is not a complete timestamp column")
    ticks = ts.cast(pa.int64()).to_numpy()
    idx = pd.DatetimeIndex(ticks.astype(f"datetime64[{ts.type.unit}]")).tz_localize("UTC").tz_convert(IST).as_unit(_TS_UNIT)
    data: dict[str, np.ndarray] = {}
    for c in COLUMNS:
        if c in table.column_names:
            col = table.column(c).cast(pa.float64())
            if col.null_count:
                col = pc.fill_null(col, float("nan"))
            data[c] = np.asarray(col.to_numpy(), dtype="float64")
        else:
            data[c] = np.full(len(idx), np.nan)
    return pd.DataFrame(data, index=pd.DatetimeIndex(idx, name="ts"))


# ------------------------------------------------------------------ write
def write_candles(path: Path, df: pd.DataFrame) -> Path:
    """Write atomically (temporary file + replace) in the format of ``path``'s suffix."""
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = OHLCV_COLUMNS + ([ADJ_CLOSE] if ADJ_CLOSE in df.columns else [])
    tmp = path.with_name(path.name + TMP_SUFFIX)
    try:
        if format_of(path) == "parquet":
            _write_parquet(tmp, df, cols)
        else:
            out = df[cols].copy()
            out.index = pd.Index([t.isoformat() for t in pd.DatetimeIndex(out.index).tz_convert(IST)], name="ts")
            out.to_csv(tmp, index_label="ts")
        tmp.replace(path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return path


def _write_parquet(tmp: Path, df: pd.DataFrame, cols: list[str]) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    utc = pd.DatetimeIndex(df.index).tz_convert("UTC")  # tz-naive raises, as the CSV writer does
    ts = pa.array(utc.asi8, type=pa.timestamp(utc.unit, tz=_TZ_NAME))
    # Always microseconds on disk (the same file under pandas 2 and 3); a lossy cast raises.
    ts = ts.cast(pa.timestamp(_PARQUET_TS_UNIT, tz=_TZ_NAME), safe=True)
    arrays = [ts] + [pa.array(df[c].to_numpy(dtype="float64", na_value=np.nan), type=pa.float64()) for c in cols]
    table = pa.Table.from_arrays(arrays, names=["ts"] + cols)
    pq.write_table(
        table,
        str(tmp),
        compression="zstd",
        compression_level=9,
        use_dictionary=False,
        column_encoding={**{c: "BYTE_STREAM_SPLIT" for c in cols}, "ts": "DELTA_BINARY_PACKED"},
    )


def remove_other_formats(stem: Path, keep: Path) -> None:
    """Delete the other formats' files of ``stem`` (best effort: a file locked on
    Windows stays; ``resolve`` still prefers the newer file that was kept)."""
    for f in FORMATS:
        p = file_for(stem, f)
        if p == keep:
            continue
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("could not delete the old cache file %s: %s", p, exc)


def frames_identical(a: pd.DataFrame, b: pd.DataFrame) -> bool:
    """Same index (instants, tz, unit, name), columns, dtypes and values; NaN == NaN."""
    try:
        pd.testing.assert_frame_equal(a, b, check_exact=True, check_freq=False)
    except AssertionError:
        return False
    return True


# ------------------------------------------------------------------ conversion
def candle_stems(cache_dir: Path) -> dict[Path, list[Path]]:
    """Every candle file under ``cache/ohlcv*/<interval>/``, grouped by symbol stem."""
    out: dict[Path, list[Path]] = {}
    if not cache_dir.is_dir():
        return out
    for ns in sorted(cache_dir.glob("ohlcv*")):
        if not ns.is_dir():
            continue
        for iv in sorted(p for p in ns.iterdir() if p.is_dir()):
            for f in iv.iterdir():
                fmt = format_of(f)
                if fmt is not None and f.is_file():
                    out.setdefault(f.with_name(f.name[: -len(EXT[fmt])]), []).append(f)
    return out


def _stale_tmp_files(cache_dir: Path, now: float) -> list[Path]:
    out: list[Path] = []
    for ns in cache_dir.glob("ohlcv*"):
        for f in ns.glob(f"*/*{TMP_SUFFIX}"):
            try:
                if now - f.stat().st_mtime > STALE_TMP_S:
                    out.append(f)
            except OSError:
                continue
    return out


def convert_cache(
    cache_dir: Path,
    target: str,
    *,
    on_converted: Callable[[Path, Path], None] | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Rewrite every candle file in ``target`` format (exact copies, verified).

    For each symbol: the newest file is the truth. Already in ``target`` -> delete
    older copies in the other format. Otherwise read it, write ``target``, read the
    new file back, compare (values, NaN, timestamps) and only then delete the old
    file; ``on_converted(old, new)`` lets the caller update metadata. A mismatch or
    an error keeps the original and is counted in ``failed``."""
    res: dict[str, Any] = {
        "target": target,
        "total": 0,
        "done": 0,
        "converted": 0,
        "already": 0,
        "failed": 0,
        "stale_removed": 0,
        "tmp_removed": 0,
        "bytes_before": 0,
        "bytes_after": 0,
        "errors": {},
    }
    if target not in FORMATS:
        raise ValueError(f"unknown cache format {target!r}")
    if not parquet_available():
        res["skipped"] = "pyarrow is not installed"
        return res
    for f in _stale_tmp_files(cache_dir, time.time()):
        try:
            f.unlink()
            res["tmp_removed"] += 1
        except OSError:
            pass
    stems = candle_stems(cache_dir)
    # Only symbols with a file in the other format need work.
    todo = sorted(stem for stem, files in stems.items() if any(format_of(f) != target for f in files))
    res["already"] = len(stems) - len(todo)
    res["total"] = len(todo)
    if progress:
        progress(dict(res))
    last_report = time.monotonic()
    for i, stem in enumerate(todo):
        if should_stop and should_stop():
            res["stopped"] = True
            break
        try:
            moved = _convert_one(stem, target, res)
            if moved and on_converted:
                on_converted(*moved)  # outside the file lock (it writes to the database)
        except Exception as exc:  # keep going; the original file is untouched
            res["failed"] += 1
            if len(res["errors"]) < 20:
                res["errors"][str(stem)] = f"{type(exc).__name__}: {exc}"
            log.warning("cache conversion failed for %s: %s", stem, exc)
        res["done"] = i + 1
        if progress and (time.monotonic() - last_report > 0.5 or i + 1 == len(todo)):
            last_report = time.monotonic()
            progress(dict(res))
    return res


def _convert_one(stem: Path, target: str, res: dict[str, Any]) -> tuple[Path, Path] | None:
    """Convert one symbol's file under its lock; returns (old, new) when a file was converted."""
    with file_lock(stem):
        src = resolve(stem, target)
        if not src.exists():
            return None  # removed meanwhile
        dst = file_for(stem, target)
        if src == dst:
            # Already in the target format (e.g. rewritten by a download meanwhile): drop older copies.
            stale = [p for p in (file_for(stem, f) for f in FORMATS if f != target) if p.exists()]
            remove_other_formats(stem, keep=dst)
            res["stale_removed"] += sum(1 for p in stale if not p.exists())
            res["already"] += 1
            return None
        before = src.stat().st_size
        df = read_candles(src)
        write_candles(dst, df)
        if not frames_identical(df, read_candles(dst)):
            try:
                dst.unlink()
            except OSError:
                pass
            raise ValueError("read-back differs from the original; original kept")
        after = dst.stat().st_size
        remove_other_formats(stem, keep=dst)
        res["converted"] += 1
        res["bytes_before"] += before
        res["bytes_after"] += after
        return src, dst


def folder_usage(root: Path, pattern: str = "**/*") -> dict[str, Any]:
    """Files and bytes under ``root`` (missing folder -> zeros)."""
    files = 0
    size = 0
    if root.is_dir():
        for p in root.glob(pattern):
            try:
                if p.is_file():
                    files += 1
                    size += p.stat().st_size
            except OSError:
                continue
    return {"files": files, "bytes": size}
