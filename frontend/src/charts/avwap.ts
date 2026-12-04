// Anchored VWAP drawing (docs/charting-tools.md "Anchored VWAP and Supertrend").
// Display only: no detector reads it. The line is computed from the chart's own completed
// candles, so it follows the timeframe the drawing is shown on.

export interface Bar {
  t: number;
  h: number;
  l: number;
  c: number;
  v: number | null;
}

export interface CurvePoint {
  t: number;
  p: number;
}

/** Anchored VWAP with TradingView's default source hlc3:
 *  sum(hlc3 x volume) / sum(volume) from the bar containing the anchor time to the last bar.
 *  - A bar without volume (missing, 0) adds nothing: the line keeps its value there; there is
 *    no line before the first bar with volume.
 *  - Empty when the anchor lies before the first loaded bar (that history is not on the chart,
 *    so the sums would be wrong) or after the last bar. */
export function anchoredVwap(bars: Bar[], anchorT: number): CurvePoint[] {
  const n = bars.length;
  if (!n || !Number.isFinite(anchorT) || anchorT < bars[0].t) return [];
  let lo = 0;
  let hi = n - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (bars[mid].t <= anchorT) lo = mid;
    else hi = mid - 1;
  }
  if (lo === n - 1 && n > 1 && anchorT - bars[n - 1].t > bars[n - 1].t - bars[n - 2].t) return []; // after the last bar
  let pv = 0;
  let vol = 0;
  const out: CurvePoint[] = [];
  for (let i = lo; i < n; i++) {
    const b = bars[i];
    const v = b.v;
    const tp = (b.h + b.l + b.c) / 3;
    if (v !== null && Number.isFinite(v) && v > 0 && Number.isFinite(tp)) {
      pv += tp * v;
      vol += v;
    }
    if (vol > 0) out.push({ t: b.t, p: pv / vol });
  }
  return out;
}
