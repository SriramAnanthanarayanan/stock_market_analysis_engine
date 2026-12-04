import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import type { Candle, IndicatorPayload, RSLinePayload, StageDetail, TechnicalPayload } from "../api/types";
import type { OverlayShape } from "./OverlayPrimitive";
import { ipoApi, multiYearApi, vcpApi, type IpoRow, type MultiYearEvent, type VcpSymbol } from "../api/advanced";
import { ipoMarkers, ipoShapes, ipoVolume, multiYearMarkers, multiYearShapes, vcpMarkers, vcpShapes, vcpVolume } from "./vcpOverlay";
import { loadLayout, loadPrefs, newId, saveLayout, savePrefs, type ChartPrefs } from "../lib/prefs";
import { effectivePrefs, forcedLayers, hideAll, prefsToSave, showAll } from "../lib/chartLayers";
import { drawingsApi } from "../api/advanced";
import { deliveryApi, type DeliverySeries } from "../api/delivery";
import { corpActionsApi, type CorpActionsPayload } from "../api/corpactions";
import { corpActionMarkers, corpClasses } from "./corpMarkers";
import { supertrendLines } from "./supertrend";
import { useDrawingStore } from "../lib/drawingStore";
import { defaultFibSettings } from "./fib";
import { isFib, type Anchor, type Drawing, type DrawingType } from "./drawings";
import { isScanTimeframe, type ChartTimeframe } from "../lib/timeframes";
import type { ChartHandle, ChartMarker, ExtraPane, OverlayLine, VolumeHighlight } from "./PatternChart";
import type { DrawStyle, DrawTool } from "./useDrawingTools";

interface Source {
  symbol: string;
  timeframe: ChartTimeframe;
  asof: string | null;
  scanId: string | null;
  candles: Candle[];
  instrument?: "stock" | "index";
}

/** State shared by every chart page (stock and index explorers): personal
 *  preferences, drawings, backend indicator series and technical overlays. */
/** A payload together with the chart data key (see dataKey) it was fetched for. */
type Keyed<T> = { key: string; value: T };

export function useChartTerminal(chartId: string, src: Source | null, showParam?: string | null) {
  // Saved preferences (this browser) and the layers drawn. "?show=rsi,marubozu,..."
  // from a scanner row switches those layers on for this chart only: the override
  // is never written to the saved preferences, and a layer the user hid stays
  // hidden (lib/chartLayers.ts).
  const [saved, setSavedState] = useState<ChartPrefs>(() => loadPrefs());
  const setSaved = useCallback((p: ChartPrefs) => {
    setSavedState(p);
    savePrefs(p);
  }, []);
  const forced = useMemo(() => forcedLayers(showParam), [showParam]);
  const prefs = useMemo(() => effectivePrefs(saved, forced), [saved, forced]);
  const setPrefs = useCallback((p: ChartPrefs) => setSaved(prefsToSave(p, prefs, saved, forced)), [setSaved, prefs, saved, forced]);
  const clean = !!saved.cleanSnapshot;
  const toggleClean = useCallback(() => setSaved(saved.cleanSnapshot ? showAll(saved) : hideAll(saved)), [setSaved, saved]);

  const [tool, setTool] = useState<DrawTool>("none");
  const [drawStyle, setDrawStyle] = useState<DrawStyle>({ color: "#19C3DA", width: 2, line_style: "solid" });
  const [selectedDrawing, setSelectedDrawing] = useState<string | null>(null);
  // Persistent drawings (database): per symbol, filtered by timeframe visibility.
  const instr = src?.instrument ?? "stock";
  const store = useDrawingStore(instr, src?.symbol ?? null, src?.timeframe ?? "1d");
  const drawings = useMemo(() => store.onTimeframe.filter((d) => d.visible), [store.onTimeframe]);
  useEffect(() => setSelectedDrawing(null), [src?.symbol, instr]);
  const setDrawings = useCallback((d: Drawing[]) => store.commit(drawings, d), [store, drawings]);
  const makeDrawing = useCallback(
    (type: DrawingType, anchors: Anchor[], style: DrawStyle): Drawing => ({
      drawing_id: newId(),
      instrument: instr,
      symbol: src?.symbol ?? "",
      drawing_type: type,
      anchors,
      color: isFib(type) ? "#8B9BA5" : style.color,
      line_style: style.line_style,
      line_width: style.width,
      style: {},
      settings: isFib(type) ? defaultFibSettings(type as "fib_retracement" | "fib_extension") : null,
      visible: true,
      timeframes: null,
      created_timeframe: src?.timeframe ?? null,
    }),
    [instr, src?.symbol, src?.timeframe],
  );
  void chartId;

  const startT = src?.candles[0]?.t;
  // Series payloads remember the chart data they were computed for. After a symbol / timeframe /
  // as-of switch the previous payload is never handed out while the new one loads: its bar times
  // would join the new chart's time scale (daily times on a weekly chart squeeze the candles).
  const dataKey = src && startT !== undefined ? [src.instrument ?? "stock", src.symbol, src.timeframe, src.asof ?? "", src.scanId ?? "", startT].join("|") : "";
  const [indState, setIndState] = useState<Keyed<IndicatorPayload> | null>(null);
  const [techState, setTechState] = useState<Keyed<TechnicalPayload> | null>(null);
  const [techError, setTechError] = useState<string | null>(null);
  const indicators = indState?.key === dataKey ? indState.value : null;
  const tech = techState?.key === dataKey ? techState.value : null;
  const periods = useMemo(() => [...new Set(prefs.emas.map((e) => e.period))].sort((a, b) => a - b).join(","), [prefs.emas]);
  // Supertrend (display only): asked from the backend only while the overlay is on
  const stPeriod = prefs.showSupertrend ? Math.max(2, Math.min(100, Math.round(prefs.stPeriod ?? 10) || 10)) : null;
  const stFactor = Math.max(0.1, Math.min(20, prefs.stFactor ?? 3));
  useEffect(() => {
    if (!src || startT === undefined) return;
    let cancelled = false;
    const key = dataKey;
    const q = { symbol: src.symbol, timeframe: src.timeframe, asof: src.asof, scan_id: src.scanId, start_t: startT, instrument: src.instrument ?? "stock" };
    const withPartial = !!prefs.indicatorsIncludePartial && !["1h", "4h", "1d"].includes(src.timeframe);
    api
      .indicators({ ...q, ema: periods, rsi_period: prefs.rsiPeriod, atr_period: prefs.atrPeriod, include_partial: withPartial || null, st_period: stPeriod, st_factor: stPeriod ? stFactor : null })
      .then((r) => !cancelled && (setIndState({ key, value: r }), setTechError(null)))
      .catch((e) => !cancelled && (setIndState(null), setTechError(e instanceof Error ? e.message : String(e))));
    return () => {
      cancelled = true;
    };
  }, [dataKey, periods, prefs.rsiPeriod, prefs.atrPeriod, prefs.indicatorsIncludePartial, stPeriod, stFactor]);
  useEffect(() => {
    if (!src || startT === undefined) return;
    let cancelled = false;
    const key = dataKey;
    api
      .technical({ symbol: src.symbol, timeframe: src.timeframe, asof: src.asof, scan_id: src.scanId, start_t: startT, confirm: prefs.breakoutConfirm, instrument: src.instrument ?? "stock" })
      .then((r) => !cancelled && setTechState({ key, value: r }))
      .catch(() => !cancelled && setTechState(null));
    return () => {
      cancelled = true;
    };
  }, [dataKey, prefs.breakoutConfirm]);

  // ---- E3: RS Line pane (rs_line.txt) and Stage Analysis (weekly)
  const [rsState, setRsState] = useState<Keyed<RSLinePayload> | null>(null);
  const rsLine = rsState?.key === dataKey ? rsState.value : null;
  const [stage, setStage] = useState<StageDetail | null>(null);
  const instrument = src?.instrument ?? "stock";
  useEffect(() => {
    if (!src || startT === undefined || !prefs.showRsLine || !isScanTimeframe(src.timeframe)) {
      setRsState(null);
      return;
    }
    const tf = src.timeframe;
    let cancelled = false;
    const key = dataKey;
    api
      .rsline({ symbol: src.symbol, instrument, timeframe: tf, asof: src.asof, scan_id: instrument === "stock" ? src.scanId : null, start_t: startT })
      .then((r) => !cancelled && setRsState({ key, value: r }))
      .catch(() => !cancelled && setRsState(null));
    return () => {
      cancelled = true;
    };
  }, [dataKey, prefs.showRsLine]);
  useEffect(() => {
    if (!src) return;
    let cancelled = false;
    api
      .stageSymbol({ symbol: src.symbol, instrument, asof: src.asof, start_t: src.timeframe === "1w" ? startT : undefined })
      .then((r) => !cancelled && setStage(r))
      .catch(() => !cancelled && setStage(null));
    return () => {
      cancelled = true;
    };
  }, [src?.symbol, src?.asof, src?.timeframe, instrument, startT]);
  // ---- NSE delivery % pane (1D / 1W stock charts; backend/app/delivery.py)
  const [delivery, setDelivery] = useState<DeliverySeries | null>(null);
  const deliveryTf = src?.timeframe === "1d" || src?.timeframe === "1w" ? src.timeframe : null;
  const wantDelivery = !!prefs.showDelivery && instrument === "stock" && deliveryTf !== null;
  useEffect(() => {
    if (!src || !wantDelivery || !deliveryTf) {
      setDelivery(null);
      return;
    }
    let cancelled = false;
    deliveryApi
      .series(src.symbol, deliveryTf)
      .then((r) => !cancelled && setDelivery(r))
      .catch(() => !cancelled && setDelivery(null));
    return () => {
      cancelled = true;
    };
  }, [src?.symbol, deliveryTf, wantDelivery, src?.asof]);
  const candleTimes = useMemo(() => new Set((src?.candles ?? []).map((c) => c.t)), [src?.candles]);
  const deliveryPane = useMemo<ExtraPane | null>(() => {
    if (!delivery || !wantDelivery || delivery.timeframe !== deliveryTf) return null;
    // only bars the chart has (a session NSE lists but the price source lacks would open a gap)
    const pts = delivery.points.filter((p) => candleTimes.has(p.t));
    if (!pts.length) return null;
    return {
      id: "delivery",
      title: "Delivery %",
      kind: "histogram",
      color: "rgba(25,195,218,0.45)",
      range: [0, 100],
      precision: 1,
      times: pts.map((p) => p.t),
      values: pts.map((p) => p.deliv_per),
      colors: pts.map((p) => {
        if (p.t2t || p.complete === false) return "rgba(139,155,165,0.55)"; // trade-for-trade / running week
        if (p.avg_prev !== undefined && p.avg_prev !== null && p.deliv_per !== null && p.deliv_per > p.avg_prev) return "#19C3DA";
        return "rgba(25,195,218,0.4)";
      }),
    };
  }, [delivery, wantDelivery, deliveryTf, candleTimes]);
  const rsPanes = useMemo<ExtraPane[]>(() => {
    if (!rsLine || !prefs.showRsLine) return [];
    return [
      {
        id: "rs",
        title: `RS-${rsLine.length} vs ${rsLine.benchmark}`,
        color: "#3FBF9A",
        times: rsLine.times,
        values: rsLine.rs,
        colors: rsLine.positive.map((p) => (p === null ? null : p ? "#3FBF9A" : "#E8684A")), // rs_line.txt L30
        zeroLine: true,
        markers: rsLine.bubbles.map((b) => ({ t: b.t, color: b.kind === "bullish" ? "rgba(63,191,154,0.55)" : "rgba(232,104,74,0.55)" })), // L54 confirmation bubbles
      },
    ];
  }, [rsLine, prefs.showRsLine]);
  const extraPanes = useMemo<ExtraPane[]>(() => [...rsPanes, ...(deliveryPane ? [deliveryPane] : [])], [rsPanes, deliveryPane]);
  const stageOverlay = useMemo<{ lines: OverlayLine[]; shapes: OverlayShape[] }>(() => {
    if (!stage?.overlay || !prefs.showStage || src?.timeframe !== "1w") return { lines: [], shapes: [] };
    const ov = stage.overlay;
    const shapes: OverlayShape[] = [];
    if (ov.base && ov.base.high !== null && ov.base.low !== null) {
      shapes.push({ kind: "segment", t0: ov.base.t_start, t1: ov.base.t_end, p0: ov.base.high, p1: ov.base.high, color: "#F5C542", dashed: true, width: 1, label: `Base resistance ${ov.base.high.toFixed(2)}` });
      shapes.push({ kind: "segment", t0: ov.base.t_start, t1: ov.base.t_end, p0: ov.base.low, p1: ov.base.low, color: "#F5C542", dashed: true, width: 1, label: `Base support ${ov.base.low.toFixed(2)}` });
    }
    return { lines: [{ id: "30W EMA", color: "#E3A33B", times: ov.times, values: ov.ema30, width: 2 }], shapes };
  }, [stage, prefs.showStage, src?.timeframe]);
  const overlayLines = useMemo<OverlayLine[]>(
    () => [...stageOverlay.lines, ...(prefs.showSupertrend && indicators?.supertrend ? supertrendLines(indicators.times, indicators.supertrend) : [])],
    [stageOverlay, prefs.showSupertrend, indicators],
  );

  // ---- VCP geometry of the latest daily scan (daily charts only; never re-detected here)
  const [vcp, setVcp] = useState<VcpSymbol | null>(null);
  useEffect(() => {
    if (!src || instrument !== "stock" || !prefs.showVcp || src.timeframe !== "1d") {
      setVcp(null);
      return;
    }
    let cancelled = false;
    vcpApi
      .symbol(src.symbol, src.asof)
      .then((r) => !cancelled && setVcp(r))
      .catch(() => !cancelled && setVcp(null));
    return () => {
      cancelled = true;
    };
  }, [src?.symbol, src?.timeframe, src?.asof, instrument, prefs.showVcp]);
  const vcpOverlay = useMemo(() => {
    const g = vcp?.vcp?.geometry;
    if (!g || !prefs.showVcp || !/^vcp-[23]\./.test(g.schema_version ?? "")) return { shapes: [] as OverlayShape[], markers: [] as ChartMarker[], volume: [] as VolumeHighlight[] };
    return { shapes: vcpShapes(g, vcp?.vcp?.last_close), markers: vcpMarkers(g), volume: vcpVolume(g) };
  }, [vcp, prefs.showVcp]);

  // ---- IPO base geometry of the latest daily scan (daily charts only)
  const [ipo, setIpo] = useState<IpoRow | null>(null);
  useEffect(() => {
    if (!src || instrument !== "stock" || !prefs.showIpo || src.timeframe !== "1d") {
      setIpo(null);
      return;
    }
    let cancelled = false;
    ipoApi
      .symbol(src.symbol, src.asof)
      .then((r) => !cancelled && setIpo(r.ipo))
      .catch(() => !cancelled && setIpo(null));
    return () => {
      cancelled = true;
    };
  }, [src?.symbol, src?.timeframe, src?.asof, instrument, prefs.showIpo]);
  const ipoOverlay = useMemo(() => {
    const g = ipo?.geometry;
    if (!g || !prefs.showIpo) return { shapes: [] as OverlayShape[], markers: [] as ChartMarker[], volume: [] as VolumeHighlight[] };
    return { shapes: ipoShapes(g), markers: ipoMarkers(g), volume: ipoVolume(g) };
  }, [ipo, prefs.showIpo]);

  // ---- multi-year breakouts of the stock's history (daily detector; drawn on 1D and longer timeframes)
  const [multiYear, setMultiYear] = useState<MultiYearEvent[] | null>(null);
  const myTimeframeOk = !!src && src.timeframe !== "1h" && src.timeframe !== "4h";
  useEffect(() => {
    if (!src || instrument !== "stock" || !prefs.showMultiYear || !myTimeframeOk) {
      setMultiYear(null);
      return;
    }
    let cancelled = false;
    multiYearApi
      .symbol(src.symbol, src.asof)
      .then((r) => !cancelled && setMultiYear(r.events))
      .catch(() => !cancelled && setMultiYear(null));
    return () => {
      cancelled = true;
    };
  }, [src?.symbol, src?.asof, instrument, prefs.showMultiYear, myTimeframeOk]);
  const multiYearOverlay = useMemo(() => {
    if (!multiYear || !prefs.showMultiYear) return { shapes: [] as OverlayShape[], markers: [] as ChartMarker[] };
    return { shapes: multiYearShapes(multiYear), markers: multiYearMarkers(multiYear) };
  }, [multiYear, prefs.showMultiYear]);

  // ---- corporate actions of the stock (NSE list; backend/app/corpactions.py): markers on the
  // ex-date bar. Fetched for every stock chart (the preview also lists the next announced action).
  const [corp, setCorp] = useState<CorpActionsPayload | null>(null);
  useEffect(() => {
    if (!src || instrument !== "stock") {
      setCorp(null);
      return;
    }
    let cancelled = false;
    corpActionsApi
      .symbol(src.symbol)
      .then((r) => !cancelled && setCorp(r))
      .catch(() => !cancelled && setCorp(null));
    return () => {
      cancelled = true;
    };
  }, [src?.symbol, instrument]);
  const barTimes = useMemo(() => (src?.candles ?? []).map((c) => c.t), [src?.candles]);
  const corpOverlay = useMemo(() => {
    const showOthers = prefs.showCorpActions !== false;
    const showDivs = !!prefs.showDividends;
    if (!corp || !src || corp.symbol !== src.symbol.toUpperCase() || (!showOthers && !showDivs)) return { markers: [] as ChartMarker[] };
    return { markers: corpActionMarkers(corp.actions, { timeframe: src.timeframe, times: barTimes, others: showOthers, dividends: showDivs }) };
  }, [corp, src?.symbol, src?.timeframe, barTimes, prefs.showCorpActions, prefs.showDividends]);
  const corpHas = useMemo(() => corpClasses(corp), [corp]);

  const handle = useRef<ChartHandle | null>(null);
  const onReady = useCallback((h: ChartHandle | null) => {
    handle.current = h;
  }, []);
  const [fitKey, setFitKey] = useState(0);
  const [message, setMessage] = useState<string | null>(null);
  const flash = (m: string) => {
    setMessage(m);
    window.setTimeout(() => setMessage(null), 3500);
  };

  const download = (name: string, href: string) => {
    const a = document.createElement("a");
    a.href = href;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
  };

  const actions = {
    onFit: () => setFitKey((x) => x + 1),
    onSaveLayout: () => flash(saveLayout(saved, handle.current?.paneStretch() ?? []) ? "Layout saved in this browser." : "Could not save: browser storage unavailable."),
    onRestoreLayout: () => {
      const l = loadLayout();
      if (!l) return flash("No saved layout yet.");
      setSaved(l.prefs);
      window.setTimeout(() => handle.current?.setPaneStretch(l.paneStretch), 150);
      flash(`Layout restored (saved ${new Date(l.savedAt).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })}).`);
    },
    onScreenshot: () => {
      const c = handle.current?.screenshot();
      if (!c || !src) return flash("Chart image export is not supported here.");
      download(`${src.symbol}_${src.timeframe}.png`, c.toDataURL("image/png"));
    },
    onExportDrawings: () => {
      // Every drawing of every symbol (database backup), downloaded by the browser.
      void store.saveNow().finally(() => download("chart-drawings.json", drawingsApi.exportUrl()));
    },
    onImportDrawings: (file: File) => {
      file
        .text()
        .then((txt) => drawingsApi.import(JSON.parse(txt)))
        .then((r) => {
          void store.reload();
          flash(`Restore: ${r.inserted} added, ${r.updated} updated, ${r.skipped} unchanged${r.invalid ? `, ${r.invalid} invalid` : ""}.`);
        })
        .catch(() => flash("Restore failed: not a drawings backup file."));
    },
  };

  return {
    prefs,
    setPrefs,
    clean,
    toggleClean,
    forced,
    tool,
    setTool,
    drawStyle,
    setDrawStyle,
    drawings,
    setDrawings,
    makeDrawing,
    drawingStore: store,
    selectedDrawing,
    setSelectedDrawing,
    indicators,
    tech,
    techError,
    rsLine,
    stage,
    vcp,
    vcpOverlay,
    ipo,
    ipoOverlay,
    multiYear,
    multiYearOverlay,
    corp,
    corpOverlay,
    corpHas,
    extraPanes,
    delivery,
    deliveryAvailable: !!deliveryPane,
    stageOverlay,
    overlayLines,
    onReady,
    fitKey,
    actions,
    message,
  };
}
