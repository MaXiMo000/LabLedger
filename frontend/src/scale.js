/**
 * Value axes shared by every chart: the results trend, the panel and river
 * views, and the landing page's three-labs chart.
 */

/** A round step near `range / count`, from the 1 / 2 / 5 series. */
function niceStep(range, count) {
  const raw = range / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  return (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10) * mag;
}

/**
 * The value axis.
 *
 * Three rules, each of which this got wrong before.
 *
 * **The data sets the scale, not the reference interval.** A one-sided
 * interval is printed as `0–99`, and folding that 0 into the pool dragged the
 * floor to zero: LDL results of 92, 97 and 118 were charted on an axis running
 * to −21, with the readings crushed into the top third. A reference bound
 * joins the domain only when it is near enough to the data to be worth seeing.
 *
 * **Concentrations do not go negative.** Padding below zero draws an axis that
 * implies a lab could report −21 mg/dL.
 *
 * **Ticks land on round numbers**, because an axis labelled 88.1 and 121.9 is
 * arithmetic showing through rather than a reading aid.
 */
export function niceBounds(values, low, high) {
  const data = values.filter((v) => v != null);
  let min = Math.min(...data);
  let max = Math.max(...data);

  const span = max - min || Math.abs(max) || 1;
  for (const bound of [low, high]) {
    if (bound == null) continue;
    // Within one-and-a-half spans of the data: close enough that seeing the
    // threshold is worth the room it costs.
    if (bound >= min - span * 1.5 && bound <= max + span * 1.5) {
      min = Math.min(min, bound);
      max = Math.max(max, bound);
    }
  }

  if (min === max) {
    const nudge = Math.abs(min) * 0.05 || 1;
    min -= nudge;
    max += nudge;
  }

  const pad = (max - min) * 0.15;
  min -= pad;
  max += pad;
  if (Math.min(...data) >= 0 && min < 0) min = 0;

  const step = niceStep(max - min, 4);
  return {
    min: Math.floor(min / step) * step,
    max: Math.ceil(max / step) * step,
    step,
  };
}

/** Every round step across an axis from `niceBounds`. */
export function ticksOf({ min, max, step }) {
  const all = [];
  for (let v = min; v <= max + step / 2; v += step) all.push(Number(v.toFixed(6)));
  return all;
}

/**
 * Decimals for an axis's labels, from the *step*, not the range: a 0.05 step
 * over a 0.2 range rounded to one place prints 0.9, 1.0, 1.0, two of them the
 * same label.
 */
export const tickDecimals = (step) => (step >= 1 ? 0 : Math.min(4, Math.ceil(-Math.log10(step))));
