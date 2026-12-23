import { useEffect, useRef, useState } from "react";
import { formatDay } from "../dates";
import lines from "../demo/data/lines.json";
import { niceBounds, tickDecimals, ticksOf } from "../scale";
import { stageOf } from "./cascade/stages";
import "./OneLine.css";

/**
 * Three labs, one line: the landing page's demonstration, and a playable one.
 *
 * Every reading is the pipeline's own answer for the demo's generated reports
 * (backend/scripts/export_demo.py, checked by CI). "As printed" charts the
 * numbers the labs printed, which puts mmol/L beside mg/dL on one axis and is
 * wrong; "Resolved" charts what LabLedger made of them. A reading the cascade
 * would not settle stays off the line, waiting for a person. Any point opens
 * how it got there.
 */

const SHAPES = ["circle", "square", "triangle"];
const DAY = { day: "numeric", month: "short", year: "numeric" };
const shortName = (display) => display.split(" [")[0];

// Inside the plot, as percentages: room for the axis labels and markers, and
// below the values, a strip for readings that are on no line yet.
const X = [11, 96];
const WAIT = 93;
const along = ([a, b], f) => a + (b - a) * f;

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** The reading worth explaining first: a converted one, else one that waits. */
function firstPick(line) {
  const r = line.readings;
  return (r.find((x) => x.factor && x.factor !== 1) ?? r.find((x) => x.value == null) ?? r.at(-1))
    .observation_id;
}

export default function OneLine() {
  const [code, setCode] = useState(lines[0].code);
  // Played once when first in view; already played for anyone who asked for less motion.
  const [resolved, setResolved] = useState(reducedMotion);
  const [picked, setPicked] = useState(() => firstPick(lines[0]));
  const touched = useRef(false);
  const figure = useRef(null);

  useEffect(() => {
    if (resolved) return undefined;
    let timer;
    const seen = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      seen.disconnect();
      // Not over a visitor who has started playing with it.
      timer = setTimeout(() => touched.current || setResolved(true), 1100);
    }, { threshold: 0.6 });
    seen.observe(figure.current);
    return () => {
      seen.disconnect();
      clearTimeout(timer);
    };
  }, [resolved]);

  const line = lines.find((l) => l.code === code);
  const { readings } = line;
  const times = readings.map((r) => Date.parse(r.collected_at));
  const [t0, t1] = [Math.min(...times), Math.max(...times)];
  const xOf = (i) => along(X, (times[i] - t0) / (t1 - t0 || 1));

  const waiting = readings.filter((r) => r.value == null).length;
  const Y = resolved && waiting ? [6, 76] : [6, 90];
  const printed = readings.map((r) => parseFloat(r.printed_value));
  const asPrinted = niceBounds(printed);
  const asResolved = niceBounds(readings.map((r) => r.value), line.low, line.high);
  const yOf = (v, { min, max }) => along(Y, 1 - (v - min) / (max - min));

  const labList = labs(readings);
  const points = readings.map((r, i) => ({
    r,
    x: xOf(i),
    // Off the line, on the strip below it: nothing says what it is yet.
    y: resolved ? (r.value == null ? WAIT : yOf(r.value, asResolved)) : yOf(printed[i], asPrinted),
    shape: SHAPES[labList.indexOf(r.lab)],
  }));
  const path = (pts) => pts.map((p, i) => `${i ? "L" : "M"}${p.x} ${p.y}`).join(" ");
  const onLine = points.filter((p) => !resolved || p.r.value != null);
  const bounds = resolved ? asResolved : asPrinted;
  const ticks = ticksOf(bounds);
  // The reference range, cut to the axis: a bound past it is off the chart.
  const top = Math.max(Y[0], yOf(line.high ?? bounds.max, bounds));
  const bottom = Math.min(Y[1], yOf(line.low ?? bounds.min, bounds));
  const band = resolved && (line.low != null || line.high != null) && bottom > top
    ? { y: top, height: bottom - top } : null;
  const decimals = tickDecimals(bounds.step);
  const pick = readings.find((r) => r.observation_id === picked) ?? readings[0];

  const choose = (next) => {
    touched.current = true;
    setCode(next);
    setPicked(firstPick(lines.find((l) => l.code === next)));
  };
  const show = (next) => {
    touched.current = true;
    setResolved(next);
  };

  return (
    <figure className="oneline" ref={figure} aria-labelledby="oneline-cap">
      <figcaption className="oneline__cap" id="oneline-cap">
        <span className="eyebrow">Three labs, one line</span>
        <span className="oneline__src">The pipeline&rsquo;s own answers for the demo&rsquo;s generated reports</span>
      </figcaption>

      <div className="oneline__controls">
        <div className="oneline__tests" role="group" aria-label="Test">
          {lines.map((l) => (
            <button
              key={l.code}
              className={`chip ${l.code === code ? "chip--on" : ""}`}
              aria-pressed={l.code === code}
              onClick={() => choose(l.code)}
            >
              {shortName(l.display)}
            </button>
          ))}
        </div>
        <div className="oneline__view" role="group" aria-label="Chart the numbers">
          <button aria-pressed={!resolved} onClick={() => show(false)}>As printed</button>
          <button aria-pressed={resolved} onClick={() => show(true)}>Resolved</button>
        </div>
      </div>

      <p className="oneline__now" aria-live="polite">
        {resolved
          ? <>One line in <span className="num">{line.unit}</span>: LOINC <span className="num">{line.code}</span>{waiting > 0 && `, and ${waiting} readings left for a person`}</>
          : <>As printed: {spellings(readings)}, on one axis</>}
      </p>

      <div className={`oneline__plot ${resolved ? "is-resolved" : ""}`}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          {band && <rect className="oneline__band" x={X[0]} width={X[1] - X[0]} {...band} />}
          {ticks.map((v) => (
            <line key={v} className="oneline__grid" x1={X[0]} x2={X[1]} y1={yOf(v, bounds)} y2={yOf(v, bounds)} />
          ))}
          {/* `d` twice: as a property it can glide between views where the
              browser animates it, and the attribute draws it everywhere else. */}
          <path className="oneline__path" d={path(onLine)} style={{ d: `path("${path(onLine)}")` }} />
          {resolved && waiting > 0 && <line className="oneline__wait" x1={0} x2={100} y1={84} y2={84} />}
        </svg>

        {ticks.map((v) => (
          <span key={v} className="oneline__tick num" style={{ top: `${yOf(v, bounds)}%` }}>
            {v.toFixed(decimals)}
          </span>
        ))}

        {points.map(({ r, x, y, shape }) => (
          <button
            key={r.observation_id}
            className={`pt pt--${shape} ${r.value == null && resolved ? "pt--waiting" : ""}`}
            style={{ left: `${x}%`, top: `${y}%` }}
            aria-pressed={r.observation_id === pick.observation_id}
            aria-label={`${r.lab}, ${formatDay(r.collected_at, DAY)}: printed ${r.printed_name} ${r.printed_value} ${r.printed_unit}${r.value == null ? ", waiting for a person" : `, resolved to ${r.value} ${line.unit}`}`}
            onClick={() => setPicked(r.observation_id)}
            onFocus={() => setPicked(r.observation_id)}
          >
            <span className="pt__mark" />
          </button>
        ))}
      </div>

      <div className="oneline__axis num" aria-hidden="true">
        <span>{formatDay(readings[0].collected_at, { month: "short", year: "numeric" })}</span>
        <span>{formatDay(readings.at(-1).collected_at, { month: "short", year: "numeric" })}</span>
      </div>

      <ul className="oneline__labs">
        {labList.map((lab, i) => (
          <li key={lab}><span className={`pt__mark pt__mark--${SHAPES[i]}`} aria-hidden="true" />{lab}</li>
        ))}
        {resolved && waiting > 0 && (
          <li><span className="pt__ask" aria-hidden="true">?</span>below the line: waiting for a person</li>
        )}
      </ul>

      <Why reading={pick} line={line} />
    </figure>
  );
}

/** How one reading got where it is. */
function Why({ reading: r, line }) {
  const stage = stageOf(r.stage);
  return (
    <div className="why" aria-live="polite">
      <p className="why__head eyebrow">
        {r.lab} · {formatDay(r.collected_at, DAY)}
      </p>
      <dl className="why__rows">
        <div>
          <dt>Printed</dt>
          <dd>
            <span className="num why__strong">{r.printed_name}</span>{" "}
            <span className="num">{r.printed_value} {r.printed_unit}</span>
            {r.printed_range && <span className="why__muted"> · ref {r.printed_range}</span>}
          </dd>
        </div>
        {r.value == null ? (
          <div>
            <dt>Waiting</dt>
            <dd>
              No confident match, so it does not guess.{" "}
              {r.candidates?.length > 0 && (
                <>It offers {r.candidates.map((c) => c.code).join(" and ")} and asks a person to pick.</>
              )}
            </dd>
          </div>
        ) : (
          <>
            <div>
              <dt>Resolved</dt>
              <dd>
                <span className="num why__strong">{line.code}</span> {shortName(line.display)}
                {stage && <span className="why__muted"> · stage {stage.n}, {stage.name.toLowerCase()}</span>}
              </dd>
            </div>
            <div>
              <dt>{r.factor === 1 ? "Unit" : "Converted"}</dt>
              <dd className="num">
                {r.factor === 1
                  ? `${r.value} ${line.unit}, as printed`
                  : `${r.printed_value} ${r.printed_unit} × ${r.factor} = ${r.value} ${line.unit}`}
              </dd>
            </div>
          </>
        )}
      </dl>
    </div>
  );
}

/** The labs in the order they first appear. */
function labs(readings) {
  return [...new Set(readings.map((r) => r.lab))];
}

/** “GLUCOSE” in mg/dL and mmol/L: every spelling, and every unit. */
function spellings(readings) {
  const names = [...new Set(readings.map((r) => `“${r.printed_name}”`))];
  const units = [...new Set(readings.map((r) => r.printed_unit))];
  return `${names.join(" and ")} in ${units.join(" and ")}`;
}
