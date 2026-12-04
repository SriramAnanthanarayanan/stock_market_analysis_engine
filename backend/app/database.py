"""SQLite persistence with SQLAlchemy Core (no ORM).

Schema changes are applied through numbered, append-only migrations recorded in
``schema_version``. Normal startup never drops or recreates user data.

Timestamps are stored as ISO-8601 strings in Asia/Kolkata (``+05:30``) so they
sort lexicographically and read naturally.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Column,
    Engine,
    Float,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    func,
    select,
)
from sqlalchemy.engine import Connection

from .timeutil import IST

log = logging.getLogger(__name__)

metadata = MetaData()

schema_version = Table(
    "schema_version",
    metadata,
    Column("version", Integer, primary_key=True),
    Column("description", Text, nullable=False),
    Column("applied_at", String, nullable=False),
)

config_versions = Table(
    "config_versions",
    metadata,
    Column("config_hash", String, primary_key=True),
    Column("version", String, nullable=False),
    Column("params_json", Text, nullable=False),
    Column("created_at", String, nullable=False),
)

stocks = Table(
    "stocks",
    metadata,
    Column("symbol", String, primary_key=True),
    Column("company", String),
    Column("industry", String),
    Column("isin", String),
    Column("series", String),
    Column("in_nifty500", Integer, nullable=False, default=0),
    Column("listing_date", String),  # first trading / listing date (migration 9)
    Column("listing_date_source", String),  # nse_equity_list | ...
    Column("first_seen", String),
    Column("last_seen", String),
    Column("updated_at", String),
)

universe_snapshots = Table(
    "universe_snapshots",
    metadata,
    Column("list_name", String, nullable=False),
    Column("snapshot_date", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("info_json", Text),
    PrimaryKeyConstraint("list_name", "snapshot_date", "symbol"),
)

universe_refresh_log = Table(
    "universe_refresh_log",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("list_name", String, nullable=False),
    Column("started_at", String, nullable=False),
    Column("finished_at", String),
    Column("status", String, nullable=False),
    Column("rows", Integer),
    Column("source", String),
    Column("error", Text),
)

market_data = Table(
    "market_data",
    metadata,
    Column("symbol", String, nullable=False),
    Column("interval", String, nullable=False),
    Column("provider", String, nullable=False),
    Column("file_path", String),
    Column("first_ts", String),
    Column("last_ts", String),
    Column("rows", Integer),
    Column("last_fetch_at", String),
    Column("last_full_fetch_at", String),
    Column("status", String),
    Column("error", Text),
    Column("notes", Text),
    Column("price_basis", String),  # E1: raw_split_adjusted | adjusted_legacy (NULL = legacy)
    # History depth the cache was last fully downloaded for (provider period such as
    # "max"/"5y"; "max" for NSE index caches after their backward backfill). A cache
    # whose depth differs from the provider's preferred period is re-downloaded.
    Column("history_period", String),
    PrimaryKeyConstraint("symbol", "interval"),
)

download_errors = Table(
    "download_errors",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("scan_id", String),
    Column("symbol", String, nullable=False),
    Column("interval", String, nullable=False),
    Column("occurred_at", String, nullable=False),
    Column("error", Text, nullable=False),
)

scans = Table(
    "scans",
    metadata,
    Column("scan_id", String, primary_key=True),
    Column("universe", String, nullable=False),
    Column("timeframe", String, nullable=False),
    Column("asof", String),
    Column("patterns_json", Text),
    Column("config_hash", String, nullable=False),
    Column("config_version", String, nullable=False),
    Column("trigger", String, nullable=False),
    Column("state", String, nullable=False),
    Column("phase", String),
    Column("created_at", String, nullable=False),
    Column("started_at", String),
    Column("finished_at", String),
    Column("total_symbols", Integer, default=0),
    Column("processed_symbols", Integer, default=0),
    Column("successful_symbols", Integer, default=0),
    Column("failed_symbols", Integer, default=0),
    Column("detection_count", Integer, default=0),
    Column("data_cutoff", String),
    Column("message", Text),
    Column("warnings_json", Text),
    Column("price_basis", String),  # E1
    Column("tech_config_version", String),  # E1: TechnicalConfig used for indicator/candle/breakout results
    Column("tech_config_hash", String),
    Column("stage_config_version", String),  # E3: StageConfig (weekly scans)
    Column("stage_config_hash", String),
    Column("signal_config_version", String),  # fresh breakouts / volume shocker / 52-week (migration 8)
    Column("signal_config_hash", String),
    Column("vcp_config_version", String),  # VCP detector (daily scans, migration 8)
    Column("vcp_config_hash", String),
    Column("ipo_config_version", String),  # IPO base detector (daily scans, migration 9)
    Column("ipo_config_hash", String),
)
Index("ix_scans_lookup", scans.c.timeframe, scans.c.universe, scans.c.asof, scans.c.state)

scan_symbols = Table(
    "scan_symbols",
    metadata,
    Column("scan_id", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("status", String, nullable=False),
    Column("error", Text),
    Column("bars", Integer),
    Column("last_candle_time", String),
    Column("fno_status", String),
    Column("in_nifty500", Integer),
    Column("data_note", Text),
    PrimaryKeyConstraint("scan_id", "symbol"),
)

detections = Table(
    "detections",
    metadata,
    Column("scan_id", String, nullable=False),
    Column("detection_id", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("company", String),
    Column("fno_status", String),
    Column("in_nifty500", Integer),
    Column("timeframe", String, nullable=False),
    Column("pattern", String, nullable=False),
    Column("category", String, nullable=False),
    Column("status", String, nullable=False),
    Column("status_reason", String),
    Column("quality", Float, nullable=False),
    Column("quality_label", String, nullable=False),
    Column("formation_start", String, nullable=False),
    Column("formation_end", String, nullable=False),
    Column("formation_length", Integer, nullable=False),
    Column("upper_touches", Integer),
    Column("lower_touches", Integer),
    Column("width_pct", Float),
    Column("move_pct", Float),
    Column("volume_ratio", Float),
    Column("last_close", Float),
    Column("last_candle_time", String),
    Column("metrics_json", Text),
    Column("quality_json", Text),
    Column("explanation_json", Text),
    Column("config_hash", String, nullable=False),
    Column("config_version", String, nullable=False),
    Column("created_at", String, nullable=False),
    Column("track_id", String),  # P3 (added by migration 3 on existing databases)
    PrimaryKeyConstraint("scan_id", "detection_id"),
)
Index("ix_detections_symbol_tf", detections.c.symbol, detections.c.timeframe)
Index("ix_detections_pattern", detections.c.pattern)
Index("ix_detections_detection_id", detections.c.detection_id)

pattern_geometry = Table(
    "pattern_geometry",
    metadata,
    Column("scan_id", String, nullable=False),
    Column("detection_id", String, nullable=False),
    Column("schema_version", String, nullable=False),
    Column("geometry_json", Text, nullable=False),
    PrimaryKeyConstraint("scan_id", "detection_id"),
)

lifecycle_events = Table(
    "lifecycle_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("scan_id", String, nullable=False),
    Column("detection_id", String, nullable=False),
    Column("event_time", String, nullable=False),
    Column("event", String, nullable=False),
    Column("status", String),
    Column("detail_json", Text),
)
Index("ix_lifecycle_detection", lifecycle_events.c.scan_id, lifecycle_events.c.detection_id)

V1_TABLES = [
    config_versions,
    stocks,
    universe_snapshots,
    universe_refresh_log,
    market_data,
    download_errors,
    scans,
    scan_symbols,
    detections,
    pattern_geometry,
    lifecycle_events,
]


sr_zones = Table(
    "sr_zones",
    metadata,
    Column("scan_id", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("timeframe", String, nullable=False),
    Column("zone_id", String, nullable=False),
    Column("p_low", Float, nullable=False),
    Column("p_high", Float, nullable=False),
    Column("role", String, nullable=False),
    Column("status", String, nullable=False),
    Column("side", String, nullable=False),
    Column("touches", Integer, nullable=False),
    Column("distance_pct", Float),
    Column("distance_atr", Float),
    Column("first_touch_time", String),
    Column("last_touch_time", String),
    Column("broken_time", String),
    Column("retest_time", String),
    Column("detail_json", Text),
    PrimaryKeyConstraint("scan_id", "symbol", "zone_id"),
)
Index("ix_sr_zones_symbol", sr_zones.c.scan_id, sr_zones.c.symbol)


# --- P3: tracking across scans, labels, evaluation -------------------------

pattern_tracks = Table(
    "pattern_tracks",
    metadata,
    Column("track_id", String, primary_key=True),
    Column("symbol", String, nullable=False),
    Column("timeframe", String, nullable=False),
    Column("pattern", String, nullable=False),
    Column("family", String, nullable=False),
    Column("state", String, nullable=False),  # active | frozen | closed
    Column("status", String, nullable=False),
    Column("status_reason", String),
    Column("closed_reason", String),  # disappeared | invalidated | archived | data_changed | config_changed
    Column("first_scan_id", String, nullable=False),
    Column("last_scan_id", String, nullable=False),
    Column("first_detected_at", String, nullable=False),
    Column("last_detected_at", String, nullable=False),
    Column("first_detection_id", String, nullable=False),
    Column("current_detection_id", String, nullable=False),
    Column("formation_start", String, nullable=False),
    Column("formation_end", String, nullable=False),
    Column("quality_first", Float),
    Column("quality_last", Float),
    Column("quality_max", Float),
    Column("frozen_at", String),
    Column("breakout_time", String),
    Column("breakout_direction", String),
    Column("breakout_close", Float),
    Column("invalidated_time", String),
    Column("archived_time", String),
    Column("closed_time", String),
    Column("config_hash", String, nullable=False),
    Column("config_version", String, nullable=False),
    Column("geometry_json", Text, nullable=False),  # latest (or frozen) geometry snapshot
    Column("detection_json", Text, nullable=False),  # latest (or frozen) detection snapshot
    Column("outcome_json", Text),
    Column("updated_at", String, nullable=False),
    Column("price_basis", String),  # E1
)
Index("ix_tracks_symbol_tf", pattern_tracks.c.symbol, pattern_tracks.c.timeframe, pattern_tracks.c.state)

track_events = Table(
    "track_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("track_id", String, nullable=False),
    Column("scan_id", String, nullable=False),
    Column("event_time", String, nullable=False),
    Column("event", String, nullable=False),
    Column("status", String),
    Column("quality", Float),
    Column("detection_id", String),
    Column("detail_json", Text),
)
Index("ix_track_events_track", track_events.c.track_id)

labels = Table(
    "labels",
    metadata,
    Column("label_id", String, primary_key=True),
    Column("symbol", String, nullable=False),
    Column("timeframe", String, nullable=False),
    Column("pattern", String, nullable=False),
    Column("verdict", String, nullable=False),  # valid | invalid | near_miss | false_detection
    Column("asof", String, nullable=False),  # chart date the label describes (IST)
    Column("formation_start", String, nullable=False),
    Column("formation_end", String, nullable=False),
    Column("upper_line_json", Text),
    Column("lower_line_json", Text),
    Column("swing_points_json", Text),
    Column("dataset", String, nullable=False),  # tuning | validation
    Column("detection_id", String),
    Column("notes", Text),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
    Column("price_basis", String),  # E1: basis of the line prices
)
Index("ix_labels_symbol_tf", labels.c.symbol, labels.c.timeframe)

evaluation_runs = Table(
    "evaluation_runs",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("created_at", String, nullable=False),
    Column("kind", String, nullable=False),  # evaluate | compare | sweep
    Column("config_hash", String, nullable=False),
    Column("config_version", String, nullable=False),
    Column("overrides_json", Text),
    Column("label_count", Integer, nullable=False),
    Column("summary_json", Text, nullable=False),
    Column("details_json", Text),
)

P3_TABLES = [pattern_tracks, track_events, labels, evaluation_runs]

# ------------------------------------------------------------------ E1: technical analysis
# Latest indicator state per symbol and scan (EMA/RSI/ATR values, alignment, flags).
tech_snapshots = Table(
    "tech_snapshots",
    metadata,
    Column("scan_id", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("timeframe", String, nullable=False),
    Column("company", String),
    Column("fno_status", String),
    Column("in_nifty500", Integer),
    Column("last_candle_time", String),
    Column("close", Float),
    Column("status", String, nullable=False),  # ok | insufficient_history
    Column("metrics_json", Text, nullable=False),
    Column("config_version", String, nullable=False),
    Column("config_hash", String, nullable=False),
    PrimaryKeyConstraint("scan_id", "symbol"),
)

# Candlestick, breakout, EMA crossover and RSI divergence events found by a scan.
tech_signals = Table(
    "tech_signals",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("scan_id", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("company", String),
    Column("fno_status", String),
    Column("in_nifty500", Integer),
    Column("timeframe", String, nullable=False),
    Column("category", String, nullable=False),  # candlestick | breakout | ema_cross | rsi_divergence
    Column("kind", String, nullable=False),  # e.g. bullish_marubozu, breakout_high_10d, ema_cross_20_50, rsi_divergence
    Column("direction", String, nullable=False),  # bullish | bearish
    Column("signal_time", String, nullable=False),  # bar start (IST) of the confirming candle
    Column("age_bars", Integer, nullable=False),  # completed bars since signal_time (0 = latest bar)
    Column("status", String, nullable=False),
    Column("confirm_closes", Integer),  # breakouts: 1 or 2
    Column("metrics_json", Text, nullable=False),
    Column("config_version", String, nullable=False),
    Column("config_hash", String, nullable=False),
)
Index("ix_tech_signals_scan", tech_signals.c.scan_id, tech_signals.c.category)
Index("ix_tech_signals_symbol", tech_signals.c.symbol, tech_signals.c.timeframe)

E1_TABLES = [tech_snapshots, tech_signals]

# ------------------------------------------------------------------ E2: indices and RRG
index_registry = Table(
    "index_registry",
    metadata,
    Column("code", String, primary_key=True),  # official NSE index symbol (allIndices.indexSymbol)
    Column("name", String, nullable=False),  # official index name
    Column("short_name", String, nullable=False),
    Column("category", String, nullable=False),  # broad | sector | thematic | strategy | fixed_income
    Column("subcategory", String),
    Column("nse_group", String, nullable=False),  # catalogue group as published by NSE
    Column("index_type", String, nullable=False),  # equity | volatility | leveraged | inverse | dividend_points | currency | fixed_income
    Column("return_basis", String, nullable=False),  # PR (price return)
    Column("active", Integer, nullable=False),
    Column("analysis_enabled", Integer, nullable=False),  # equity price indices only
    Column("source_url", String, nullable=False),
    Column("discovered_at", String, nullable=False),
    Column("last_seen_at", String, nullable=False),
    Column("reference_json", Text),  # official reference closes (previous day / 1W / 30D / 1Y ago)
    Column("data_provider", String),  # daily/weekly data source
    Column("data_status", String, nullable=False),  # pending | ok | unavailable | error
    Column("data_status_reason", Text),
    Column("data_verified", String),  # result of the check against official reference closes
    Column("last_refresh_at", String),
    Column("first_date", String),
    Column("last_date", String),
    Column("rows", Integer),
    Column("intraday_provider", String),
    Column("intraday_ticker", String),
    Column("intraday_status", String),  # verified | failed | unavailable
    Column("intraday_detail", Text),
    Column("intraday_checked_at", String),
)

rrg_runs = Table(
    "rrg_runs",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("created_at", String, nullable=False),
    Column("benchmark", String, nullable=False),
    Column("asof", String),
    Column("last_week", String),
    Column("params_json", Text, nullable=False),
    Column("config_version", String, nullable=False),
    Column("config_hash", String, nullable=False),
    Column("data_basis", String, nullable=False),
    Column("result_json", Text, nullable=False),
)
Index("ix_rrg_runs_lookup", rrg_runs.c.benchmark, rrg_runs.c.asof, rrg_runs.c.last_week)

E2_TABLES = [index_registry, rrg_runs]

# ------------------------------------------------------------------ E3: Stage Analysis
stage_results = Table(
    "stage_results",
    metadata,
    Column("scan_id", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("company", String),
    Column("fno_status", String),
    Column("in_nifty500", Integer),
    Column("week", String),  # latest completed week evaluated
    Column("stage", String, nullable=False),
    Column("stage_since", String),
    Column("previous_stage", String),
    Column("rank_json", Text),
    Column("metrics_json", Text, nullable=False),
    Column("gates_json", Text, nullable=False),
    Column("reasons_json", Text, nullable=False),
    Column("config_version", String, nullable=False),
    Column("config_hash", String, nullable=False),
    PrimaryKeyConstraint("scan_id", "symbol"),
)
Index("ix_stage_results_stage", stage_results.c.scan_id, stage_results.c.stage)

E3_TABLES = [stage_results]

# ------------------------------------------------------------------ Advanced: evidence, VCP, confluence, drawings
# Normalized signal evidence: every scanner publishes what it found through this
# one shape (docs/confluence-engine.md). Detail lives in metrics_json; typed
# columns are the ones filtered on. Rows belong to a scan and are never rewritten.
signal_evidence = Table(
    "signal_evidence",
    metadata,
    Column("scan_id", String, nullable=False),
    Column("evidence_id", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("company", String),
    Column("fno_status", String),
    Column("in_nifty500", Integer),
    Column("timeframe", String, nullable=False),
    Column("source", String, nullable=False),  # fresh_breakout | week52 | volume_shock | vcp | marubozu | pattern | ema_alignment | stage | rs_line | rrg | rsi_divergence
    Column("signal_type", String, nullable=False),
    Column("category", String, nullable=False),  # trend | setup | trigger | volume_candle | relative_strength | context
    Column("kind", String, nullable=False),  # event | state | formation
    Column("direction", String, nullable=False),  # bullish | bearish | neutral
    Column("signal_time", String),  # reference candle start (IST)
    Column("signal_t", Integer),
    Column("age_bars", Integer),
    Column("status", String, nullable=False),
    Column("lifecycle", String, nullable=False),  # active | invalidated | expired (at the scan)
    Column("valid_until", String),
    Column("expiry_rule", String),
    Column("quality", Float),
    Column("strength", Float),  # the source's primary measure (RVOL, ATR distance, quality ...)
    Column("underlying_id", String),  # event_id / detection_id / vcp_id / track_id
    Column("metrics_json", Text, nullable=False),
    Column("explanation_json", Text),
    Column("config_version", String, nullable=False),
    Column("config_hash", String, nullable=False),
    Column("created_at", String, nullable=False),
    PrimaryKeyConstraint("scan_id", "evidence_id"),
)
Index("ix_evidence_scan_source", signal_evidence.c.scan_id, signal_evidence.c.source)
Index("ix_evidence_symbol", signal_evidence.c.symbol, signal_evidence.c.timeframe)
Index("ix_evidence_underlying", signal_evidence.c.underlying_id)

vcp_formations = Table(
    "vcp_formations",
    metadata,
    Column("scan_id", String, nullable=False),
    Column("vcp_id", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("company", String),
    Column("fno_status", String),
    Column("in_nifty500", Integer),
    Column("timeframe", String, nullable=False),
    Column("status", String, nullable=False),
    Column("status_reason", String),
    Column("qualified", Integer, nullable=False),
    Column("quality", Float, nullable=False),
    Column("contractions", Integer, nullable=False),
    Column("base_start", String, nullable=False),
    Column("base_end", String, nullable=False),
    Column("base_sessions", Integer, nullable=False),
    Column("pivot", Float),
    Column("pivot_time", String),
    Column("final_depth_pct", Float),
    Column("depths_json", Text),
    Column("last_close", Float),
    Column("pivot_distance_pct", Float),
    Column("breakout_time", String),
    Column("last_candle_time", String),
    Column("metrics_json", Text, nullable=False),
    Column("quality_json", Text, nullable=False),
    Column("gates_json", Text, nullable=False),
    Column("explanation_json", Text, nullable=False),
    Column("geometry_json", Text, nullable=False),
    Column("config_version", String, nullable=False),
    Column("config_hash", String, nullable=False),
    Column("created_at", String, nullable=False),
    PrimaryKeyConstraint("scan_id", "vcp_id"),
)
Index("ix_vcp_symbol", vcp_formations.c.symbol, vcp_formations.c.timeframe)
Index("ix_vcp_id", vcp_formations.c.vcp_id)

vcp_contractions = Table(
    "vcp_contractions",
    metadata,
    Column("scan_id", String, nullable=False),
    Column("vcp_id", String, nullable=False),
    Column("seq", Integer, nullable=False),
    Column("start_time", String, nullable=False),
    Column("end_time", String, nullable=False),
    Column("start_price", Float, nullable=False),
    Column("end_price", Float, nullable=False),
    Column("depth", Float, nullable=False),
    Column("depth_pct", Float, nullable=False),
    Column("bars", Integer, nullable=False),
    Column("avg_volume", Float),
    Column("min_volume", Float),
    Column("volume_vs_avg50", Float),
    Column("provisional", Integer, nullable=False),
    Column("median_volume", Float),  # migration 9 (VCP v2 per-contraction metrics)
    Column("volume_vs_prev", Float),
    Column("atr_range", Float),
    Column("recovery_bars", Integer),
    Column("final", Integer),
    PrimaryKeyConstraint("scan_id", "vcp_id", "seq"),
)

confluence_runs = Table(
    "confluence_runs",
    metadata,
    Column("snapshot_id", String, primary_key=True),
    Column("created_at", String, nullable=False),
    Column("timeframe", String, nullable=False),
    Column("asof", String),
    Column("primary_scan_id", String, nullable=False),
    Column("context_scan_id", String),
    Column("inputs_key", String, nullable=False),
    Column("config_version", String, nullable=False),
    Column("config_hash", String, nullable=False),
    Column("counts_json", Text),
)
Index("ix_confluence_runs_inputs", confluence_runs.c.inputs_key)

confluence_snapshots = Table(
    "confluence_snapshots",
    metadata,
    Column("snapshot_id", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("direction", String, nullable=False),  # bullish | bearish (scored separately)
    Column("company", String),
    Column("fno_status", String),
    Column("in_nifty500", Integer),
    Column("timeframe", String, nullable=False),
    Column("close", Float),
    Column("score", Float, nullable=False),
    Column("base_score", Float, nullable=False),
    Column("bonus", Float, nullable=False),
    Column("band", String, nullable=False),
    Column("coverage", Float, nullable=False),
    Column("ranked", Integer, nullable=False),
    Column("active_signals", Integer, nullable=False),
    Column("latest_signal_time", String),
    Column("summary_json", Text, nullable=False),
    Column("explanation_json", Text, nullable=False),
    PrimaryKeyConstraint("snapshot_id", "symbol", "direction"),
)

# Manual chart drawings (docs/chart-drawing-persistence.md): anchored to
# (candle time, price), per symbol, optional timeframe visibility, versioned.
chart_drawings = Table(
    "chart_drawings",
    metadata,
    Column("drawing_id", String, primary_key=True),
    Column("instrument", String, nullable=False),  # stock | index
    Column("symbol", String, nullable=False),
    Column("drawing_type", String, nullable=False),
    Column("anchors_json", Text, nullable=False),  # [{"t": epoch s, "p": price}, ...]
    Column("color", String, nullable=False),
    Column("line_style", String, nullable=False),  # solid | dashed | dotted
    Column("line_width", Integer, nullable=False),
    Column("style_json", Text),  # opacity, label, extend, ...
    Column("settings_json", Text),  # Fibonacci configuration
    Column("visible", Integer, nullable=False),
    Column("timeframes_json", Text),  # null = every timeframe
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
    Column("version", Integer, nullable=False),
    Column("origin", String),  # ui | import | legacy_browser
    Column("owner", String, nullable=False, server_default="local"),  # user (migration 9)
    Column("created_timeframe", String),  # timeframe the drawing was made on (migration 9)
)
Index("ix_chart_drawings_symbol", chart_drawings.c.instrument, chart_drawings.c.symbol)
Index("ix_chart_drawings_owner", chart_drawings.c.owner, chart_drawings.c.instrument, chart_drawings.c.symbol)

chart_drawing_history = Table(
    "chart_drawing_history",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("drawing_id", String, nullable=False),
    Column("version", Integer, nullable=False),
    Column("action", String, nullable=False),  # create | update | delete | import
    Column("payload_json", Text, nullable=False),
    Column("at", String, nullable=False),
)
Index("ix_drawing_history_id", chart_drawing_history.c.drawing_id)

drawing_templates = Table(
    "drawing_templates",
    metadata,
    Column("template_id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("drawing_type", String, nullable=False),
    Column("scope", String, nullable=False),  # global | symbol
    Column("symbol", String),
    Column("settings_json", Text, nullable=False),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
)

# Official NSE "52 week high / low" report (adjusted for corporate actions by NSE).
nse_52w_reference = Table(
    "nse_52w_reference",
    metadata,
    Column("report_date", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("series", String),
    Column("adj_high", Float),
    Column("adj_high_date", String),
    Column("adj_low", Float),
    Column("adj_low_date", String),
    Column("fetched_at", String, nullable=False),
    Column("source", String, nullable=False),
    PrimaryKeyConstraint("report_date", "symbol"),
)

ADVANCED_TABLES = [
    signal_evidence,
    vcp_formations,
    vcp_contractions,
    confluence_runs,
    confluence_snapshots,
    chart_drawings,
    chart_drawing_history,
    drawing_templates,
    nse_52w_reference,
]

# ---------------------------------------------------------------- F&O OI activity
# NSE F&O / equity / index bhavcopy data (official end-of-day files, unadjusted
# prices) and the user's F&O buildup selection (app/fno, docs/fno-activity.md).
# A separate dataset: never mixed with the provider candles of the scanners.
fno_sessions = Table(
    "fno_sessions",
    metadata,
    Column("trade_date", String, primary_key=True),
    Column("fo_status", String, nullable=False),  # ok / missing / error
    Column("fo_source", String),  # udiff / legacy
    Column("fo_rows", Integer),
    Column("futures_rows", Integer),
    Column("option_symbols", Integer),
    Column("eq_status", String),
    Column("eq_rows", Integer),
    Column("idx_status", String),
    Column("idx_rows", Integer),
    Column("summary_config_hash", String),
    Column("error", Text),
    Column("updated_at", String, nullable=False),
)

fno_futures = Table(
    "fno_futures",
    metadata,
    Column("trade_date", String, nullable=False),
    Column("row_no", Integer, nullable=False),  # order of the futures rows in the file
    Column("instrument", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("expiry_label", String),  # DD-Mon-YYYY as the selection rule reads it
    Column("expiry", String),  # ISO date
    Column("open", Float),
    Column("high", Float),
    Column("low", Float),
    Column("close", Float),
    Column("settle", Float),
    Column("contracts", Float),
    Column("value_lakh", Float),
    Column("open_int", Float),
    Column("chg_oi", Float),
    Column("underlying", Float),
    Column("lot_size", Float),
    PrimaryKeyConstraint("trade_date", "row_no"),
    Index("ix_fno_futures_symbol", "symbol", "trade_date"),
)

fno_underlying = Table(
    "fno_underlying",
    metadata,
    Column("symbol", String, nullable=False),
    Column("trade_date", String, nullable=False),
    Column("kind", String, nullable=False),  # stock / index
    Column("source_name", String),
    Column("open", Float),
    Column("high", Float),
    Column("low", Float),
    Column("close", Float),
    Column("prev_close", Float),
    Column("volume", Float),
    Column("turnover_lacs", Float),
    Column("trades", Float),
    Column("deliv_qty", Float),
    Column("deliv_per", Float),
    PrimaryKeyConstraint("symbol", "trade_date"),
    Index("ix_fno_underlying_date", "trade_date"),
)

fno_option_summary = Table(
    "fno_option_summary",
    metadata,
    Column("symbol", String, nullable=False),
    Column("trade_date", String, nullable=False),
    Column("instrument", String),
    Column("expiry", String),
    Column("call_oi", Float),
    Column("put_oi", Float),
    Column("pcr", Float),
    Column("max_call_strike", Float),
    Column("max_call_oi", Float),
    Column("max_put_strike", Float),
    Column("max_put_oi", Float),
    Column("spot", Float),
    Column("iv_expiry", String),
    Column("iv_days", Integer),
    Column("atm_strike", Float),
    Column("atm_iv", Float),
    Column("config_hash", String),
    PrimaryKeyConstraint("symbol", "trade_date"),
    Index("ix_fno_option_summary_date", "trade_date"),
)

fno_runs = Table(
    "fno_runs",
    metadata,
    Column("trade_date", String, nullable=False),
    Column("config_hash", String, nullable=False),
    Column("config_version", String, nullable=False),
    Column("prev_date", String),
    Column("latest_front_expiry", String),
    Column("prev_front_expiry", String),
    Column("signals", Integer, nullable=False),
    Column("notices_json", Text),
    Column("created_at", String, nullable=False),
    PrimaryKeyConstraint("trade_date", "config_hash"),
)

fno_signals = Table(
    "fno_signals",
    metadata,
    Column("trade_date", String, nullable=False),
    Column("config_hash", String, nullable=False),
    Column("rank", Integer, nullable=False),
    Column("symbol", String, nullable=False),
    Column("instrument", String, nullable=False),
    Column("expiry_label", String),
    Column("close_today", Float),
    Column("oi_today", Float),
    Column("close_prev", Float),
    Column("oi_prev", Float),
    Column("price_change_pct", Float),
    Column("oi_change_pct", Float),
    Column("signal", String, nullable=False),
    Column("priority", Integer),
    Column("enrichment_json", Text),
    Column("flags_json", Text),
    PrimaryKeyConstraint("trade_date", "config_hash", "rank"),
)

fno_watchlist = Table(
    "fno_watchlist",
    metadata,
    Column("symbol", String, primary_key=True),
    Column("added_at", String, nullable=False),
)

FNO_TABLES = [fno_sessions, fno_futures, fno_underlying, fno_option_summary, fno_runs, fno_signals, fno_watchlist]

# Recent-IPO universe (migration 11): NSE's past public issues (mainboard + SME IPOs)
# joined with the NSE equity list. ``mainboard`` = the symbol trades on the NSE
# main board now (EQ / BE series) and its equity-list listing date is not before
# the IPO listing (excludes FPOs / re-issues of old listings).
ipo_listings = Table(
    "ipo_listings",
    metadata,
    Column("symbol", String, primary_key=True),
    Column("listing_date", String, primary_key=True),  # IPO listing date (NSE past issues)
    Column("company", String),
    Column("security_type", String, nullable=False),  # Equity (mainboard IPO) / SME
    Column("issue_price", Float),
    Column("price_range", String),
    Column("issue_start", String),
    Column("issue_end", String),
    Column("equity_series", String),  # series in the NSE equity list now (EQ / BE / BZ); NULL = not on the main board
    Column("equity_list_date", String),  # DATE OF LISTING in the NSE equity list
    Column("mainboard", Integer, nullable=False, default=0),
    Column("source", String, nullable=False),
    Column("fetched_at", String, nullable=False),
    # migration 12: product of the provider's split / bonus ratios after the IPO
    # listing (NULL = not checked / provider could not tell)
    Column("split_factor", Float),
    Column("splits_checked_at", String),
)

IPO_TABLES = [ipo_listings]

# Data source (migration 13): app-level settings (key -> JSON; the data source: Yahoo
# or the user's broker through OpenAlgo) and the cache metadata rows of the data
# source that is not active. Each source keeps its candle files in its own folder;
# switching sources saves the outgoing source's ``market_data`` rows here and
# restores the incoming source's rows whose files still exist, so switching back
# does not download everything again.
app_settings = Table(
    "app_settings",
    metadata,
    Column("key", String, primary_key=True),
    Column("value_json", Text, nullable=False),
    Column("updated_at", String, nullable=False),
)

market_data_saved = Table(
    "market_data_saved",
    metadata,
    Column("provider", String, nullable=False),
    Column("symbol", String, nullable=False),
    Column("interval", String, nullable=False),
    Column("row_json", Text, nullable=False),
    Column("saved_at", String, nullable=False),
    PrimaryKeyConstraint("provider", "symbol", "interval"),
)

DATASOURCE_TABLES = [app_settings, market_data_saved]

# Watchlist (migration 14): user-defined categories, the stocks / indices in them with a
# status, optional trade levels and a review date, and a notes journal per item. User
# data like drawings (hard rule 11): removed only by the user's delete action; per user
# (``owner`` = the X-PAS-User header, default "local"). docs/watchlist.md.
watchlist_categories = Table(
    "watchlist_categories",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("owner", String, nullable=False),
    Column("name", String, nullable=False),
    Column("color", String, nullable=False),
    Column("description", Text),
    Column("sort_order", Integer, nullable=False),
    Column("created_at", String, nullable=False),
    Column("updated_at", String, nullable=False),
)
Index("ux_watchlist_categories_name", watchlist_categories.c.owner, watchlist_categories.c.name, unique=True)

watchlist_items = Table(
    "watchlist_items",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("owner", String, nullable=False),
    Column("category_id", Integer, nullable=False),
    Column("symbol", String, nullable=False),
    Column("instrument", String, nullable=False),  # stock | index
    Column("status", String, nullable=False),  # watching | ready | in_trade | closed | dropped
    Column("reason", Text),  # the setup in one line ("VCP 3T near pivot")
    Column("timeframe", String),  # chart timeframe when added
    Column("source", String),  # page / scanner it was added from
    Column("added_at", String, nullable=False),
    Column("added_price", Float),  # last completed daily close when added (as seen then)
    Column("added_price_date", String),
    Column("added_price_basis", String),
    Column("entry_price", Float),
    Column("stop_price", Float),
    Column("target_price", Float),
    Column("review_on", String),  # date to look at the chart again
    Column("version", Integer, nullable=False),
    Column("updated_at", String, nullable=False),
)
Index("ux_watchlist_items_member", watchlist_items.c.owner, watchlist_items.c.category_id, watchlist_items.c.instrument, watchlist_items.c.symbol, unique=True)
Index("ix_watchlist_items_symbol", watchlist_items.c.owner, watchlist_items.c.symbol)

watchlist_notes = Table(
    "watchlist_notes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("item_id", Integer, nullable=False),
    Column("owner", String, nullable=False),
    Column("kind", String, nullable=False),  # note | added | status | moved | levels
    Column("text", Text, nullable=False),
    Column("price", Float),  # last daily close when written
    Column("price_date", String),
    Column("created_at", String, nullable=False),
    Column("updated_at", String),  # set when the user edits the note
)
Index("ix_watchlist_notes_item", watchlist_notes.c.item_id)

WATCHLIST_TABLES = [watchlist_categories, watchlist_items, watchlist_notes]

# NSE industry classification (migration 15): the 4-level NSE classification of each stock
# (macro-economic sector > sector > industry > basic industry) from NSE's quote API, for the
# industry group ranking. The NIFTY 500 list only carries the sector.
stock_industry = Table(
    "stock_industry",
    metadata,
    Column("symbol", String, primary_key=True),
    Column("macro", String),
    Column("sector", String),
    Column("industry", String),
    Column("basic_industry", String),
    Column("source", String, nullable=False),
    Column("fetched_at", String, nullable=False),
    Column("error", Text),
)

INDUSTRY_TABLES = [stock_industry]

# Delivery % of every NSE stock (EQ / BE / BZ series of the full equity bhavcopy,
# sec_bhavdata_full): traded and deliverable quantity per session (app/delivery.py).
stock_delivery = Table(
    "stock_delivery",
    metadata,
    Column("symbol", String, primary_key=True),
    Column("trade_date", String, primary_key=True),  # ISO date of the NSE session
    Column("series", String, nullable=False),  # EQ; BE / BZ = trade-for-trade (every trade is delivered)
    Column("close", Float),
    Column("volume", Integer),  # TTL_TRD_QNTY: traded quantity
    Column("deliv_qty", Integer),  # DELIV_QTY: deliverable quantity (missing when NSE prints "-")
    Column("deliv_per", Float),  # DELIV_PER as published by NSE
    sqlite_with_rowid=False,
)
Index("ix_stock_delivery_date", stock_delivery.c.trade_date)

delivery_sessions = Table(
    "delivery_sessions",
    metadata,
    Column("trade_date", String, primary_key=True),
    Column("status", String, nullable=False),  # ok / missing / error
    Column("rows", Integer, nullable=False, default=0),
    Column("source", String),
    Column("fetched_at", String, nullable=False),
    Column("error", Text),
)

DELIVERY_TABLES = [stock_delivery, delivery_sessions]

# Corporate actions (dividends, bonus issues, splits, consolidations, rights, demergers,
# buybacks): NSE corporate-actions list, Yahoo split / dividend history as fallback
# (app/corpactions.py). One row per parsed action; ``subject`` keeps NSE's text.
corporate_actions = Table(
    "corporate_actions",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("symbol", String, nullable=False),
    Column("ex_date", String, nullable=False),  # ISO
    Column("kind", String, nullable=False),  # dividend / bonus / split / consolidation / rights / demerger / buyback
    Column("label", String, nullable=False),
    Column("subject", Text),
    Column("amount", Float),  # dividend per share (Rs)
    Column("factor", Float),  # shares after / before (bonus 1:1 = 2, split 10 -> 2 = 5, consolidation < 1)
    Column("ratio", String),
    Column("record_date", String),
    Column("source", String, nullable=False),  # nse / yahoo
    Column("fetched_at", String, nullable=False),
    UniqueConstraint("symbol", "ex_date", "kind", "source", "label", name="uq_corporate_actions"),
)
Index("ix_corporate_actions_symbol", corporate_actions.c.symbol, corporate_actions.c.ex_date)

corporate_action_fetches = Table(
    "corporate_action_fetches",
    metadata,
    Column("key", String, primary_key=True),  # nse:<year> / yahoo:<symbol>
    Column("status", String, nullable=False),  # ok / empty / error
    Column("rows", Integer, nullable=False, default=0),
    Column("fetched_at", String, nullable=False),
    Column("error", Text),
)

CORP_ACTION_TABLES = [corporate_actions, corporate_action_fetches]


def _migration_1(conn: Connection) -> None:
    metadata.create_all(conn, tables=V1_TABLES, checkfirst=True)


def _migration_2(conn: Connection) -> None:
    metadata.create_all(conn, tables=[sr_zones], checkfirst=True)


def _migration_3(conn: Connection) -> None:
    metadata.create_all(conn, tables=P3_TABLES, checkfirst=True)
    cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(detections)")}
    if "track_id" not in cols:
        conn.exec_driver_sql("ALTER TABLE detections ADD COLUMN track_id VARCHAR")


def _add_column(conn: Connection, table: str, column: str, ddl: str = "VARCHAR") -> None:
    cols = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _migration_4(conn: Connection) -> None:
    """E1: price basis tags + technical-analysis tables.

    Existing caches, scans and tracks were built on dividend-adjusted OHLC; they
    are tagged ``adjusted_legacy`` (never rewritten). Open tracks are closed as
    ``data_changed`` because their frozen geometry is on the old basis; caches
    are re-downloaded on the raw basis by the next refresh."""
    metadata.create_all(conn, tables=E1_TABLES, checkfirst=True)
    for table in ("market_data", "scans", "pattern_tracks", "labels"):
        _add_column(conn, table, "price_basis")
    _add_column(conn, "scans", "tech_config_version")
    _add_column(conn, "scans", "tech_config_hash")
    legacy = "adjusted_legacy"
    conn.exec_driver_sql("UPDATE market_data SET price_basis = ? WHERE price_basis IS NULL", (legacy,))
    conn.exec_driver_sql("UPDATE scans SET price_basis = ? WHERE price_basis IS NULL", (legacy,))
    conn.exec_driver_sql("UPDATE labels SET price_basis = ? WHERE price_basis IS NULL", (legacy,))
    now = now_ist_iso()
    rows = conn.exec_driver_sql("SELECT track_id, status FROM pattern_tracks WHERE state IN ('active', 'frozen')").fetchall()
    for track_id, status in rows:
        conn.exec_driver_sql(
            "INSERT INTO track_events (track_id, scan_id, event_time, event, status, quality, detection_id, detail_json) VALUES (?, 'migration-4', ?, 'closed', ?, NULL, NULL, ?)",
            (track_id, now, status, dumps({"reason": "price basis changed from dividend-adjusted to raw OHLC (E1); frozen geometry is not comparable"})),
        )
    conn.exec_driver_sql(
        "UPDATE pattern_tracks SET state = 'closed', closed_reason = 'data_changed', closed_time = ?, updated_at = ? WHERE state IN ('active', 'frozen')",
        (now, now),
    )
    conn.exec_driver_sql("UPDATE pattern_tracks SET price_basis = ? WHERE price_basis IS NULL", (legacy,))


def _migration_5(conn: Connection) -> None:
    metadata.create_all(conn, tables=E2_TABLES, checkfirst=True)


def _migration_6(conn: Connection) -> None:
    metadata.create_all(conn, tables=E3_TABLES, checkfirst=True)
    _add_column(conn, "scans", "stage_config_version")
    _add_column(conn, "scans", "stage_config_hash")


def _migration_7(conn: Connection) -> None:
    """History depth tag on market_data.

    Existing caches are tagged with the depth they were downloaded for before
    this migration (Yahoo: 1h 2y, 1d 5y, 1wk max; NSE index caches: 10 years),
    so the next refresh re-downloads only the ones that are now deeper
    (stock daily -> max) and backfills index caches to the start of NSE history."""
    _add_column(conn, "market_data", "history_period")
    conn.exec_driver_sql(
        "UPDATE market_data SET history_period = CASE "
        "WHEN symbol LIKE 'IDX:%' THEN '10y' "
        "WHEN interval = '1h' THEN '2y' WHEN interval = '1wk' THEN 'max' ELSE '5y' END "
        "WHERE history_period IS NULL"
    )


def _migration_8(conn: Connection) -> None:
    """Advanced scanners: normalized signal evidence, VCP, confluence snapshots,
    database-backed chart drawings, official NSE 52-week reference. Existing rows
    are untouched; old scans simply have no evidence rows."""
    metadata.create_all(conn, tables=ADVANCED_TABLES, checkfirst=True)
    for col in ("signal_config_version", "signal_config_hash", "vcp_config_version", "vcp_config_hash"):
        _add_column(conn, "scans", col)


def _migration_9(conn: Connection) -> None:
    """Improvement task: IPO base scanner config on scans, official listing dates,
    drawings by user and creating timeframe. Existing drawings belong to the
    single local user ('local'); nothing is rewritten or dropped."""
    for col in ("ipo_config_version", "ipo_config_hash"):
        _add_column(conn, "scans", col)
    for col in ("listing_date", "listing_date_source"):
        _add_column(conn, "stocks", col)
    _add_column(conn, "chart_drawings", "owner", "VARCHAR NOT NULL DEFAULT 'local'")
    _add_column(conn, "chart_drawings", "created_timeframe")
    for col, ddl in (("median_volume", "FLOAT"), ("volume_vs_prev", "FLOAT"), ("atr_range", "FLOAT"), ("recovery_bars", "INTEGER"), ("final", "INTEGER")):
        _add_column(conn, "vcp_contractions", col, ddl)
    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_chart_drawings_owner ON chart_drawings (owner, instrument, symbol)")


def _migration_10(conn: Connection) -> None:
    """F&O OI activity: NSE bhavcopy sessions, futures, underlying (spot +
    delivery), option summaries, daily selection runs / signals, watchlist.
    New tables only; nothing existing is touched."""
    metadata.create_all(conn, tables=FNO_TABLES, checkfirst=True)


def _migration_11(conn: Connection) -> None:
    """Recent-IPO universe: NSE past public issues (issue price, IPO listing date,
    mainboard / SME). New table only; nothing existing is touched."""
    metadata.create_all(conn, tables=IPO_TABLES, checkfirst=True)


def _migration_12(conn: Connection) -> None:
    """Split / bonus factor since the IPO listing (issue price on the split-adjusted
    basis of the OHLC history). New nullable columns only."""
    _add_column(conn, "ipo_listings", "split_factor", "FLOAT")
    _add_column(conn, "ipo_listings", "splits_checked_at")


def _migration_13(conn: Connection) -> None:
    """Data source settings (Yahoo / broker via OpenAlgo) and saved cache metadata of
    the inactive source. New tables only; nothing existing is touched."""
    metadata.create_all(conn, tables=DATASOURCE_TABLES, checkfirst=True)


def _migration_14(conn: Connection) -> None:
    """Watchlist: categories, items, notes journal. New tables only."""
    metadata.create_all(conn, tables=WATCHLIST_TABLES, checkfirst=True)


def _migration_15(conn: Connection) -> None:
    """NSE industry classification per stock (industry group ranking). New table only."""
    metadata.create_all(conn, tables=INDUSTRY_TABLES, checkfirst=True)


def _migration_16(conn: Connection) -> None:
    """Delivery % of every NSE stock from the full equity bhavcopy. New tables only."""
    metadata.create_all(conn, tables=DELIVERY_TABLES, checkfirst=True)


def _migration_17(conn: Connection) -> None:
    """Corporate actions (chart markers, split check of the data health page). New tables only."""
    metadata.create_all(conn, tables=CORP_ACTION_TABLES, checkfirst=True)


# Append-only. Never edit a released migration; add a new one instead.
MIGRATIONS: list[tuple[int, str, Callable[[Connection], None]]] = [
    (1, "initial schema: universe, market data metadata, scans, detections, geometry, lifecycle", _migration_1),
    (2, "support/resistance zones (P2)", _migration_2),
    (3, "pattern tracks, track events, labels, evaluation runs; detections.track_id (P3)", _migration_3),
    (4, "price basis tags (raw vs dividend-adjusted), technical snapshots and signals (E1)", _migration_4),
    (5, "NSE index registry and RRG runs (E2)", _migration_5),
    (6, "Stage Analysis results; scans.stage_config_version/hash (E3)", _migration_6),
    (7, "market_data.history_period: history depth of each cache (full-history backfill)", _migration_7),
    (8, "signal evidence, VCP, confluence snapshots, chart drawings, NSE 52-week reference; scans signal/VCP config", _migration_8),
    (9, "IPO base config on scans, stock listing dates, drawings by user + creating timeframe, VCP v2 contraction metrics", _migration_9),
    (10, "F&O OI activity: NSE bhavcopy sessions, futures, underlying + delivery, option summaries, selection runs, watchlist", _migration_10),
    (11, "recent-IPO universe: NSE past public issues (issue price, IPO listing date, mainboard / SME)", _migration_11),
    (12, "ipo_listings.split_factor / splits_checked_at: split / bonus factor since the IPO listing", _migration_12),
    (13, "data source settings (Yahoo / broker via OpenAlgo) and saved cache metadata of the inactive source", _migration_13),
    (14, "watchlist: user-defined categories, items (status, trade levels, review date), notes journal", _migration_14),
    (15, "NSE industry classification per stock (macro, sector, industry, basic industry) for the industry group ranking", _migration_15),
    (16, "delivery % of every NSE stock (traded / deliverable quantity per session, full equity bhavcopy)", _migration_16),
    (17, "corporate actions (dividends, bonus, splits, rights, demergers) for chart markers", _migration_17),
]
SCHEMA_VERSION = MIGRATIONS[-1][0]


def now_ist_iso() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def make_engine(db_path: Path) -> Engine:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn: Any, _record: Any) -> None:  # pragma: no cover - trivial
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    return engine


def migrate(engine: Engine) -> int:
    """Apply pending migrations. Returns the resulting schema version."""
    with engine.begin() as conn:
        schema_version.create(conn, checkfirst=True)
        current = conn.execute(select(func.max(schema_version.c.version))).scalar() or 0
        for version, description, fn in MIGRATIONS:
            if version <= current:
                continue
            log.info("Applying schema migration %s: %s", version, description)
            fn(conn)
            conn.execute(
                schema_version.insert().values(version=version, description=description, applied_at=now_ist_iso())
            )
            current = version
    return current


def current_schema_version(engine: Engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.max(schema_version.c.version))).scalar() or 0


def dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), default=_json_default)


def loads(text: str | None) -> Any:
    if text is None:
        return None
    return json.loads(text)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return obj.isoformat()
    try:
        import numpy as np

        if isinstance(obj, np.generic):
            return obj.item()
        if isinstance(obj, np.ndarray):
            return obj.tolist()
    except Exception:  # pragma: no cover
        pass
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serialisable")
