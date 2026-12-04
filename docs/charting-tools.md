# Charting terminal (E1)

The Pattern Explorer chart (`frontend/src/charts/PatternChart.tsx`) is the common chart for every page. It uses Lightweight Charts v5 only (`createChart`, `addSeries(CandlestickSeries | LineSeries | HistogramSeries, options, paneIndex)`, `createSeriesMarkers`, series primitives); no v4 APIs.

## Layout

| Pane | Content |
|---|---|
| Price (0) | candles or a close line, EMA overlays, Supertrend line, pattern geometry, S/R zones, daily 10-day levels, Marubozu / breakout / divergence markers, divergence segments, user drawings (incl. anchored VWAP lines) |
| Volume | histogram (toggle) |
| RSI | RSI line, 70/30 (OB/OS) and 40/50/60 reference lines, divergence segments |
| ATR | ATR line |
| Extra | page-supplied panes (the Stage Analysis RS Line, E3) |

Sub-panes are rebuilt in a fixed order whenever their visibility changes; pane heights are resizable (drag the separator) and saved with the layout. Clean defaults: candles + volume only.

## Controls

* Indicators menu: per-EMA visibility, period (1-400), colour, width, restore EMA defaults; RSI pane + period + OB/OS levels; ATR pane + period; Supertrend on/off + ATR period + multiplier; breakout markers and confirmation mode; restore all chart defaults. Quick chips for EMA 10-200, RSI, ATR, Supertrend, RSI divergence, Marubozu, 10D levels, Breakouts.
* Timeframe 1H / 4H / 1D / 1W; symbol switch via the header search (NSE stocks; indices from E2).
* Fit (zoom out to the whole cached history, e.g. daily since 1996), Log (logarithmic price scale, saved with the chart preferences; equal % moves look equal across decades), Reset zoom (focus the selected formation), Latest candle, mouse-wheel zoom, drag to pan, crosshair. Charts carry the full history; they open on the latest bars or the selected formation.
* **Candles / Line** switch (also in the chart preview): see "Line chart" below. Saved with the chart preferences.
* **Ind. incl. incomplete**: on 1W and the multi-month timeframes, also compute EMA / RSI / ATR on the running (incomplete) candle; off by default (`docs/multi-month-timeframes.md`).
* Overlay chips **VCP (1D)** and **IPO base** (daily charts) draw the stored VCP structure and IPO base of the latest daily scan; **Multi-year** draws every multi-year breakout of the stock's history (resistance line from the base start, breakout marker) on 1D, 1W and the multi-month charts. Overlays and markers that carry daily times are placed on the bar containing them on weekly / multi-month charts (a start before the first loaded candle begins at the left edge).
* Save layout / Restore layout (indicator settings + pane heights), PNG export (`chart.takeScreenshot()`).

Changing an EMA period, the RSI period, the ATR period or the Supertrend settings re-requests the series from the backend - no indicator is computed in the browser. The one browser-side line is the **Anchored VWAP** drawing (see below): it is a drawing tool, like the Fibonacci levels, not an indicator or a detection.

## Line chart

The **Candles / Line** switch draws a line of closing prices instead of candlesticks (Lightweight Charts `LineSeries`; no other chart library). Only the price series' look changes:

* the line uses exactly the candles' timestamps and closes (`frontend/src/charts/lineData.ts`), so the crosshair, zoom, pan, fit, log scale, fullscreen and PNG export behave as with candles;
* volume, EMA / RSI / ATR panes, S/R zones, pattern / VCP / IPO / Stage overlays, markers and user drawings stay on the chart - they stay attached to the (transparent) candle series, so their time / price anchors map to the same pixels in both modes (UI check "drawings stay aligned: candle -> line" compares every drawing's anchor pixels);
* a running (incomplete) 1W / multi-month candle is the last point of the line, drawn grey;
* nothing is recomputed: switching only restyles the series.

## Drawing tools

| Tool | Creation |
|---|---|
| H-line | one click (price) |
| V-line | one click (time) |
| Trend | click start, click end |
| Ray | click start, click a second point; extends to the right edge |
| Zone (rectangle / price zone) | click two corners |
| Channel | parallel channel: click the two points of the first line, then a point on the parallel line |
| Fib | Fibonacci retracement: click start (P1), click end (P2); 14 default levels, editable (`docs/fibonacci-tools.md`) |
| Fib ext | trend-based Fibonacci extension: click P1, P2, P3 |
| Text | annotation: click where the note goes, edit its text (up to 300 characters) in Settings |
| AVWAP | anchored VWAP: one click on the anchor candle (see "Anchored VWAP and Supertrend") |
| Inspect | crosshair readout: price under the cursor, bar time, % from the last close |

* **Select** a drawing by clicking it in Pan mode (handles appear); **move** by dragging its body; **resize** by dragging a handle; **style**: colour, width (1-4), solid / dashed / dotted apply to the selected drawing (or to new drawings when none is selected); **Settings** (labels, opacity, extend, fill, anchors, timeframe visibility, Fibonacci levels and templates); **Duplicate**; **Hide** one drawing (Show hidden brings it back); **delete**: button or Delete/Backspace; **Esc** cancels a half-drawn shape and deselects; **hide/show** all; **clear all** asks for confirmation.
* Anchors are (bar start time, price) - never pixels - so drawings stay in place across zoom, pan, resize, pane changes and reloads. Times between bars interpolate; beyond the last candle they extrapolate with the median bar spacing.
* A press that hits a drawing is captured before Lightweight Charts sees it, so dragging a drawing never pans the chart; creation tools disable drag-panning while active (wheel zoom stays).
* Drawings are a separate primitive and separate storage: they never touch backend geometry, detector calculations or S/R zones.

### Persistence and backup

Drawings are stored in the application database per user and symbol (all timeframes by default, optional timeframe visibility; the timeframe a drawing was created on is recorded), saved automatically and versioned; several tabs never overwrite each other's newer edits. *Export drawings* downloads every drawing and template (`pas-drawings-v2`); *Import* restores a backup without overwriting newer data. Drawings that the previous version kept in the browser (`pas.drawings.v1:*` localStorage keys) are imported once and the keys are kept. Details: `docs/chart-drawing-persistence.md`. Preferences (`pas.chartPrefs.v1`) and the saved layout (`pas.chartLayout.v1`) stay in the browser.

## Anchored VWAP and Supertrend

Added 2026-12 (user request "Anchored VWAP and Supertrend"). Both are chart aids only: no scanner, no `signal_evidence` row, no confluence weight, no config change (TechnicalConfig stays 1.0.0).

### Supertrend

* Backend: `supertrend()` in `backend/app/indicators/core.py`, a literal translation of TradingView's `ta.supertrend(factor, atrPeriod)`:
  * source `hl2`, ATR = Wilder's ATR (`atr_wilder`, the ATR pane's ATR); bands `hl2 +/- factor x ATR`;
  * the lower band only rises and the upper band only falls, unless the previous close crossed it (Pine's `lowerBand > prevLowerBand or close[1] < prevLowerBand ? lowerBand : prevLowerBand`; the previous band of the first ATR bar is 0, Pine's `nz()`);
  * direction: the first ATR bar is a down trend; after a bar on the upper band the trend turns up when the close is above the upper band; after a bar on the lower band it turns down when the close is below the lower band;
  * the line is the lower band in an up trend and the upper band in a down trend. Pine's direction is -1 for up; the API's `trend` is +1 up / -1 down.
* API: `GET /api/indicators?...&st_period=10&st_factor=3` adds `supertrend: {period, factor, values, trend, latest, status}` on the indicator times; without `st_period` nothing is computed. `st_period` 2-100, `st_factor` > 0 and <= 20 (422 otherwise). Display parameters only: they are request parameters, not config.
* Defaults ATR period 10, multiplier 3 (TradingView's defaults). Indicators menu: on/off, ATR period, multiplier; quick chip **Supertrend**; layer "Supertrend" in the Layers menu (`show=supertrend`). Off by default.
* Completed candles only, like EMA / RSI / ATR; **Ind. incl. incomplete** adds the running 1W / multi-month candle (provisional value). Each value uses only that bar and earlier bars (test: a prefix of the history gives the same values).
* Drawing: one Lightweight Charts line, green (`#3FBF9A`) in an up trend, red (`#E8684A`) in a down trend, with no segment across a flip (TradingView draws it with `plot.style_linebr`). Lightweight Charts bridges whitespace and paints the segment from a point to the next with that point's colour, so the point before each flip gets a transparent colour (`frontend/src/charts/supertrend.ts`).

### Anchored VWAP

* Drawing type `avwap` (tool **AVWAP**, one click): one anchor, the anchor candle's time; its price is ignored (the Settings panel hides it).
* Line: from the candle that contains the anchor time to the last completed candle, `sum(hlc3 x volume) / sum(volume)`, `hlc3 = (high + low + close) / 3` (TradingView's VWAP source). Candles without volume add nothing (the line keeps its value); nothing is drawn before the first candle with volume. The running (incomplete) candle is not used.
* Computed in the browser from the candles the chart has (`frontend/src/charts/avwap.ts`), on the timeframe shown: the same drawing is a daily AVWAP on 1D and a weekly one on 1W (the anchor falls in the weekly bar that contains it).
* An anchor before the first loaded candle or after the last one draws no line, only the note "AVWAP: anchor outside the loaded candles": a VWAP needs every bar from its anchor, so it is never started from a later bar. Hourly charts only have Yahoo's ~730 days.
* Stored, versioned, exported and imported like every drawing (`docs/chart-drawing-persistence.md`). No migration: `chart_drawings.drawing_type` has no CHECK constraint; the API accepts `avwap` with exactly 1 anchor (`backend/app/drawings.py`).
* Select by clicking the line; drag the anchor handle to move it; colour, width and line style as for other drawings; the Settings label is shown before the value (`<label> AVWAP 123.45`).

Tests: `backend/tests/test_supertrend_avwap.py` (a hand-computed Supertrend, warm-up / band ratchet / no look-ahead, the API, the `avwap` anchor count), `frontend/tests/avwap.test.mjs` (VWAP maths, anchor bar, out-of-range anchor, Supertrend colours), `frontend/scripts/verify-data-tools.mjs` section `avwap` (live app: Supertrend from the backend series and its redraw on a new multiplier, the AVWAP tool, chart value = hlc3 x volume over `/api/chart` candles, weekly recompute; removes its test drawing).

## Verification

`frontend/scripts/verify-e1.mjs` (38 checks against the running app) covers navigation and scanners, symbol search, multiple EMA overlays and backend = chart values, RSI/ATR panes, EMA period change and reset, divergence lines/markers, Marubozu markers and metrics, breakout markers and daily levels (1D and daily-derived on 1H), creating all six drawing types, selecting, moving, resizing, restyling, deleting, persistence per symbol/timeframe, export/import, hide, clear with confirmation, crosshair readout, layout save/restore, PNG export, resize and disposal, no console or server errors. `verify-ui.mjs` and `verify-p3.mjs` cover the pre-E1 chart behaviour. `scripts/verify-improvements.mjs` covers the line chart (same timestamps / closes, drawings aligned across candle <-> line, zoom, refresh and timeframe switch), the running candle and the Text tool.

## Limitations

* Drawings live in the app's database on this computer; use Export/Import to move or back them up.
* Extrapolated future times for intraday drawings use the median bar spacing, so a drawing beyond the last candle may shift by a bar when new candles arrive.
* PNG export captures the chart canvas (panes and series), not the HTML legend.
