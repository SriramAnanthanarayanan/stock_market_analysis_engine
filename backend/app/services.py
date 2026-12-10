"""Application service container (built once per process / test)."""

from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta
from typing import Any

from . import database as db
from .config import (
    DEFAULT_CONFIG,
    DEFAULT_CONFLUENCE_CONFIG,
    DEFAULT_INDEX_CONFIG,
    DEFAULT_IPO_CONFIG,
    DEFAULT_SIGNAL_CONFIG,
    DEFAULT_STAGE_CONFIG,
    DEFAULT_TECH_CONFIG,
    DEFAULT_VCP_CONFIG,
    ConfluenceConfig,
    DetectionConfig,
    IndexConfig,
    IPOConfig,
    Settings,
    SignalConfig,
    StageConfig,
    TechnicalConfig,
    VCPConfig,
    config_hash,
)
from .data.calendar import NSECalendar
from .data.store import MarketDataService, OhlcvStore
from .data.universe import UniverseService
from .providers.base import MarketDataProvider
from .scanner import ScanManager, register_config
from .timeutil import now_ist, parse_iso

log = logging.getLogger(__name__)


class Services:
    def __init__(
        self,
        settings: Settings,
        provider: MarketDataProvider | None = None,
        cfg: DetectionConfig = DEFAULT_CONFIG,
        tech_cfg: TechnicalConfig = DEFAULT_TECH_CONFIG,
        index_cfg: IndexConfig = DEFAULT_INDEX_CONFIG,
        index_history=None,
        stage_cfg: StageConfig = DEFAULT_STAGE_CONFIG,
        signal_cfg: SignalConfig = DEFAULT_SIGNAL_CONFIG,
        vcp_cfg: VCPConfig = DEFAULT_VCP_CONFIG,
        confluence_cfg: ConfluenceConfig = DEFAULT_CONFLUENCE_CONFIG,
        ipo_cfg: IPOConfig = DEFAULT_IPO_CONFIG,
    ):
        self.settings = settings
        self.cfg = cfg
        self.tech_cfg = tech_cfg
        self.index_cfg = index_cfg
        self.stage_cfg = stage_cfg
        self.signal_cfg = signal_cfg
        self.vcp_cfg = vcp_cfg
        self.confluence_cfg = confluence_cfg
        self.ipo_cfg = ipo_cfg
        self.started_at = time.time()
        for d in (settings.data_dir, settings.cache_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.engine = db.make_engine(settings.db_path)
        self._calendar = NSECalendar.load(settings.data_dir / "nse_holidays.json")
        self._calendar_lock = threading.Lock()
        if provider is None:
            from .providers.yahoo import YahooProvider

            provider = YahooProvider(
                batch_size=settings.yahoo_batch_size,
                max_attempts=settings.download_max_attempts,
                backoff_base_s=settings.download_backoff_base_s,
                cache_dir=settings.cache_dir / "yfinance",
            )
        # Yahoo (or the provider a test injected): the default stock data source, and
        # always the source of verified index intraday tickers and IPO split factors.
        self.yahoo_provider = provider
        self.provider = provider  # the active stock data source (datasource.py switches it)
        self.universe = UniverseService(self.engine, settings)
        self.store = OhlcvStore(settings.cache_dir, self.engine, provider.name, provider.price_basis, getattr(provider, "cache_namespace", "ohlcv"), file_format=settings.cache_format)
        self.market_data = MarketDataService(provider, self.store, lambda: self.calendar, settings)
        self.yahoo_market = MarketDataService(
            provider, OhlcvStore(settings.cache_dir, self.engine, provider.name, provider.price_basis, file_format=settings.cache_format), lambda: self.calendar, settings
        )
        self.scans = ScanManager(self)
        from .datasource import DataSourceManager

        self.datasource = DataSourceManager(self)
        # E2: NSE index registry, official index history, index analysis / RRG.
        from .indices.analysis import IndexAnalysis
        from .indices.data import IndexDataService

        self.indices = IndexDataService(self.engine, settings, lambda: self.calendar, yahoo_market=self.yahoo_market, history=index_history)
        self.index_analysis = IndexAnalysis(self.indices, index_cfg, tech_cfg)
        self.index_job: dict[str, Any] = {"state": "idle"}
        # E3: Stage Analysis / RS Line
        from .stage.service import StageService

        self.stage = StageService(self)
        self.index_analysis.stage_lookup = self.stage.index_stage_lookup
        # F&O OI activity: NSE bhavcopy data + the user's futures buildup rules (app/fno).
        from .fno.service import FnoService

        self.fno = FnoService(self)
        self._index_lock = threading.Lock()
        # Data status / health checks / debug export (app/datastatus.py)
        from .datastatus import HealthChecker

        self.health = HealthChecker(self)
        self.extra_dataset_status: list[Any] = []  # callables adding rows to the Data status page
        # Watchlist: categories, items, notes journal (app/watchlist.py)
        from .watchlist import WatchlistService

        self.watchlist = WatchlistService(self)
        # Industry group ranking + NSE industry classification (app/groups.py)
        from .groups import GroupService

        self.groups = GroupService(self)
        self.extra_dataset_status.append(self.groups.dataset_row)
        # Delivery % of every NSE stock (full equity bhavcopy; app/delivery.py)
        from .delivery import DeliveryService

        self.delivery = DeliveryService(self)
        self.extra_dataset_status.append(self.delivery.dataset_row)
        # Corporate actions: NSE list (Yahoo fallback) for chart markers (app/corpactions.py)
        from .corpactions import CorporateActionsService

        self.corp_actions = CorporateActionsService(self)
        self.extra_dataset_status.append(self.corp_actions.dataset_row)
        self.split_actions = self.corp_actions.split_actions  # symbol -> split / bonus actions, for the health check
        self.scheduler = None  # set by startup when enabled
        self.bootstrap_state: dict[str, Any] = {"state": "pending"}
        # Where the data lives + the candle cache format conversion (app/storage.py)
        from .storage import CacheStorage

        self.storage = CacheStorage(self)

    @property
    def calendar(self) -> NSECalendar:
        return self._calendar

    def apply_provider(self, provider: MarketDataProvider, reset_failures: bool = True) -> None:
        """Make ``provider`` the active stock data source (in place: its own cache folder
        and price basis; tracks of the old basis close on their next scan)."""
        self.market_data.set_provider(provider, reset_failures=reset_failures)
        self.provider = provider
        self.scans.tracker.price_basis = provider.price_basis

    def reload_calendar(self) -> None:
        with self._calendar_lock:
            self._calendar = NSECalendar.load(self.settings.data_dir / "nse_holidays.json")

    @property
    def config_hash(self) -> str:
        return config_hash(self.cfg)

    @property
    def tech_config_hash(self) -> str:
        return config_hash(self.tech_cfg)

    @property
    def stage_config_hash(self) -> str:
        return config_hash(self.stage_cfg)

    @property
    def signal_config_hash(self) -> str:
        return config_hash(self.signal_cfg)

    @property
    def vcp_config_hash(self) -> str:
        return config_hash(self.vcp_cfg)

    @property
    def confluence_config_hash(self) -> str:
        return config_hash(self.confluence_cfg)

    @property
    def ipo_config_hash(self) -> str:
        return config_hash(self.ipo_cfg)

    # ------------------------------------------------------------ lifecycle
    def startup(self, background: bool = True) -> None:
        version = db.migrate(self.engine)
        register_config(self.engine, self.cfg)
        register_config(self.engine, self.tech_cfg)
        register_config(self.engine, self.index_cfg)
        register_config(self.engine, self.stage_cfg)
        register_config(self.engine, self.signal_cfg)
        register_config(self.engine, self.vcp_cfg)
        register_config(self.engine, self.confluence_cfg)
        register_config(self.engine, self.ipo_cfg)
        self.fno.register()
        self.datasource.restore_on_startup()  # the saved data source (Yahoo / broker via OpenAlgo)
        interrupted = self.scans.recover()
        log.info("database schema v%s ready (%s); %s interrupted scans marked", version, self.settings.db_path, interrupted)
        if background:
            threading.Thread(target=self._bootstrap, name="bootstrap", daemon=True).start()

    def _bootstrap(self) -> None:
        self.bootstrap_state = {"state": "running", "started_at": db.now_ist_iso()}
        try:
            # candle files still in the other format (CSV after the switch to Parquet, or
            # back with PAS_CACHE_FORMAT=csv): converted in the background, verified file by file
            self.storage.start_conversion(background=True)
            uni = self.universe.ensure_loaded()
            if self.settings.network_enabled:
                # split / bonus factors of recent IPOs never checked yet (issue price vs chart basis)
                threading.Thread(target=self.refresh_ipo_splits, kwargs={"only_unchecked": True}, name="ipo-splits", daemon=True).start()
            hol = self._maybe_refresh_holidays()
            self.bootstrap_state.update({"universe": uni, "holidays": hol})
            if self.settings.network_enabled and self.settings.startup_scans:
                self.refresh_indices(background=True)
            if self.settings.scheduler_enabled:
                from .scheduler import ScanScheduler

                self.scheduler = ScanScheduler(self)
                self.scheduler.start(run_startup_scans=self.settings.startup_scans)
            if self.settings.network_enabled and self.settings.startup_scans:
                # NSE bhavcopy catch-up / first backfill (only missing sessions are downloaded)
                self.fno.start_update(background=True, trigger="startup")
                # delivery % of every stock: same equity files (waits for the F&O update, then
                # reads its files from the cache; downloads only what is still missing)
                self.delivery.start_update(background=True, trigger="startup")
                # corporate actions (chart markers): the NSE list, year by year (first run ~30 s)
                self.corp_actions.start_update(background=True, trigger="startup")
            self.bootstrap_state["state"] = "done"
        except Exception as exc:
            log.exception("bootstrap failed")
            self.bootstrap_state.update({"state": "error", "error": str(exc)})

    def refresh_ipo_splits(self, only_unchecked: bool = False) -> dict[str, Any]:
        try:
            return self.universe.refresh_ipo_splits(self.yahoo_provider, only_unchecked=only_unchecked)
        except Exception as exc:  # never breaks the caller (bootstrap / scheduler)
            log.exception("IPO split refresh failed")
            return {"status": "error", "error": str(exc)}

    # ------------------------------------------------------------ E2 indices
    def refresh_indices(self, background: bool = True, force: bool = False, intraday: bool = True) -> dict[str, Any]:
        """Catalogue refresh -> official index history -> intraday mapping checks."""
        with self._index_lock:
            if self.index_job.get("state") == "running":
                return self.index_job
            self.index_job = {"state": "running", "started_at": db.now_ist_iso(), "phase": "catalogue"}

        def run() -> None:
            job = self.index_job
            try:
                job["catalogue"] = self.indices.refresh_catalogue()
                job["phase"] = "data"
                st = self.indices.refresh_all(force=force, progress=lambda m: job.update(progress=m))
                job["data"] = {"total": st.total, "failed": len(st.failed), "failures": dict(list(st.failed.items())[:20])}
                if intraday:
                    job["phase"] = "intraday mapping"
                    res = self.indices.verify_intraday(self.yahoo_provider)
                    job["intraday"] = {"checked": len(res), "verified": sum(1 for r in res.values() if r["status"] == "verified")}
                job.update(state="done", phase="done", finished_at=db.now_ist_iso())
            except Exception as exc:
                log.exception("index refresh failed")
                job.update(state="error", error=f"{type(exc).__name__}: {exc}", finished_at=db.now_ist_iso())

        if background:
            threading.Thread(target=run, name="index-refresh", daemon=True).start()
        else:
            run()
        return self.index_job

    def _maybe_refresh_holidays(self) -> Any:
        year = now_ist().year
        status = self.universe.status().get("holidays", {})
        last = parse_iso(status.get("last_success"))
        if self.calendar.year_covered(year) and last is not None and now_ist() - last < timedelta(days=7):
            return "fresh"
        res = self.universe.refresh_holidays()
        if res.get("status") == "ok":
            self.reload_calendar()
        return res

    def shutdown(self) -> None:
        self.storage.stop()
        if self.scheduler is not None:
            self.scheduler.shutdown()
        self.scans.shutdown()
        self.engine.dispose()
