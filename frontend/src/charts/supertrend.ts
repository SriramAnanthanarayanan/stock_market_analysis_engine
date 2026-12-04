// Supertrend overlay (backend app/indicators/core.py supertrend: TradingView ta.supertrend).
// The backend computes it; this only colours the line: green in an up trend, red in a down
// trend, and no segment across a flip (TradingView draws it with plot.style_linebr).
// Lightweight Charts bridges whitespace and paints the segment from a point to the next one
// with that point's colour, so the point before each flip gets a transparent colour.
import type { SupertrendSeries } from "../api/types";
import type { OverlayLine } from "./PatternChart";

export const SUPERTREND_COLORS = { up: "#3FBF9A", down: "#E8684A", hidden: "rgba(0,0,0,0)" };

export function supertrendLines(times: number[], st: SupertrendSeries | null | undefined): OverlayLine[] {
  if (!st || st.values.length !== times.length) return [];
  const colors: (string | null)[] = [];
  for (let i = 0; i < times.length; i++) {
    const d = st.trend[i];
    const next = st.trend[i + 1];
    if (st.values[i] === null || d === null) colors.push(null);
    else if (next !== undefined && next !== null && next !== d) colors.push(SUPERTREND_COLORS.hidden); // the jump to the other band
    else colors.push(d === 1 ? SUPERTREND_COLORS.up : SUPERTREND_COLORS.down);
  }
  const lastTrend = st.latest.trend ?? st.trend[st.trend.length - 1];
  const version = `${st.period}:${st.factor}:${st.values.length}:${st.values[st.values.length - 1] ?? ""}`;
  return [{ id: `Supertrend ${st.period} ${st.factor}`, color: lastTrend === -1 ? SUPERTREND_COLORS.down : SUPERTREND_COLORS.up, times, values: st.values, colors, width: 2, version }];
}
