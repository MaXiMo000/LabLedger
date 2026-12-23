/**
 * One analyte over time.
 *
 * Hand-drawn SVG rather than a chart library, for one reason: the reference
 * band is the subject of this chart, not an annotation on it. Every library
 * treats a shaded region as decoration layered over a plot; here the band is
 * the first thing drawn and the line is read against it.
 *
 * Censored values ("<0.5") are drawn as an open marker with a bar, because a
 * value at an assay's floor is a bound and must not read as a measurement.
 */

import { formatDay } from "../dates";
import { niceBounds, tickDecimals, ticksOf } from "../scale";

const W = 720;
const H = 220;
const PAD = { t: 16, r: 16, b: 28, l: 48 };

export default function TrendChart({ points, refLow, refHigh, unit }) {
  if (!points.length) return null;

  const values = points.map((p) => p.value);
  const { min, max, step } = niceBounds(values, refLow, refHigh);

  const times = points.map((p) => (p.collected_at ? new Date(p.collected_at).getTime() : 0));
  const t0 = Math.min(...times);
  const t1 = Math.max(...times);

  const x = (t) =>
    PAD.l + (t1 === t0 ? (W - PAD.l - PAD.r) / 2 : ((t - t0) / (t1 - t0)) * (W - PAD.l - PAD.r));
  const y = (v) => PAD.t + (1 - (v - min) / (max - min)) * (H - PAD.t - PAD.b);

  // Clamped to the plot area. The domain no longer necessarily contains the
  // reference bounds — a one-sided 0 is deliberately left off the axis — so an
  // unclamped band would draw past the bottom of the chart.
  const clamp = (v) => Math.min(Math.max(v, PAD.t), H - PAD.b);
  const bandTop = clamp(refHigh != null ? y(refHigh) : PAD.t);
  const bandBottom = clamp(refLow != null ? y(refLow) : H - PAD.b);

  const path = points
    .map((p, i) => `${i === 0 ? "M" : "L"}${x(times[i]).toFixed(1)} ${y(p.value).toFixed(1)}`)
    .join(" ");

  // Every round step across the axis, thinned if that would crowd the labels.
  const all = ticksOf({ min, max, step });
  const every = Math.ceil(all.length / 5);
  const ticks = all.filter((_, i) => i % every === 0 || i === all.length - 1);
  const decimals = tickDecimals(step);

  return (
    <svg
      className="chart"
      viewBox={`0 0 ${W} ${H}`}
      role="img"
      aria-label={`${points.length} results between ${Math.min(...values)} and ${Math.max(
        ...values
      )} ${unit}, reference ${refLow ?? "any"} to ${refHigh ?? "any"}`}
    >
      {/* The reference interval, first and underneath. */}
      {(refLow != null || refHigh != null) && (
        <rect
          className="chart__band"
          x={PAD.l}
          y={bandTop}
          width={W - PAD.l - PAD.r}
          height={Math.max(1, bandBottom - bandTop)}
        />
      )}

      {ticks.map((v) => (
        <g key={v}>
          <line className="chart__grid" x1={PAD.l} x2={W - PAD.r} y1={y(v)} y2={y(v)} />
          <text className="chart__tick num" x={PAD.l - 8} y={y(v) + 3} textAnchor="end">
            {v.toFixed(decimals)}
          </text>
        </g>
      ))}

      <path className="chart__line" d={path} />

      {points.map((p, i) => (
        <g key={p.observation_id}>
          {p.operator && (
            <line
              className="chart__censor"
              x1={x(times[i]) - 5}
              x2={x(times[i]) + 5}
              y1={y(p.value)}
              y2={y(p.value)}
            />
          )}
          <circle
            className={`chart__pt chart__pt--${p.flag}${p.operator ? " chart__pt--censored" : ""}`}
            cx={x(times[i])}
            cy={y(p.value)}
            r="4"
          >
            <title>
              {p.operator ?? ""}
              {p.value} {unit}
              {p.collected_at ? ` · ${formatDay(p.collected_at)}` : ""}
              {` · ${p.flag} · resolved at stage ${p.stage}`}
            </title>
          </circle>
        </g>
      ))}

      {[t0, t1].map((t, i) => (
        <text
          key={t}
          className="chart__tick num"
          x={x(t)}
          y={H - 8}
          textAnchor={i === 0 ? "start" : "end"}
        >
          {formatDay(t, { month: "short", year: "numeric" })}
        </text>
      ))}
    </svg>
  );
}
