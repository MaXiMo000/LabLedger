import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import lines from "./data/lines.json";
import "./Guide.css";

// The reading the guide follows: the third lab's glucose, printed in another
// unit and converted onto the same line.
const glucose = lines.find((l) => l.code === "2345-7");
const converted = glucose.readings.find((r) => r.factor && r.factor !== 1);

// Closed stays closed until the page is reloaded.
let closed = false;

/**
 * The demo's first minute, on the results screen: four things to look at,
 * each one click away. Every number comes from the demo's own answers.
 */
export default function Guide({ patientId, tests, waiting, onOpenTest, onInspect }) {
  const [hidden, setHidden] = useState(closed);
  const { data: docs = [] } = useQuery({
    queryKey: ["documents", patientId],
    queryFn: async () => (await api.get(`/documents/${patientId}`)).data,
    enabled: Boolean(patientId),
  });
  if (hidden) return null;

  const rows = docs.reduce((n, d) => n + d.row_count, 0);
  const labs = new Set(docs.map((d) => d.lab_name)).size;
  const close = () => {
    closed = true;
    setHidden(true);
  };

  return (
    <section className="guide" aria-labelledby="guide-title">
      <div className="guide__head">
        <h2 className="eyebrow" id="guide-title">The first minute</h2>
        <button className="guide__close" onClick={close}>Hide</button>
      </div>
      <ol className="guide__steps">
        <li>
          <p>
            <b className="num">{docs.length}</b> reports from <b className="num">{labs}</b> labs:{" "}
            <b className="num">{rows}</b> printed rows became <b className="num">{tests}</b> tests.
          </p>
          <Link className="guide__go" to="/app/reports">Open the reports</Link>
        </li>
        <li>
          <p>
            One lab printed glucose as{" "}
            <span className="num">{converted.printed_value} {converted.printed_unit}</span>.
            Converted to <span className="num">{converted.value} {glucose.unit}</span>, it
            joins the other labs&rsquo; line.
          </p>
          <button className="guide__go" onClick={() => onOpenTest(glucose.code)}>
            Show the glucose line
          </button>
        </li>
        <li>
          <p>
            <b className="num">{waiting ?? "—"}</b> rows wait for a person, because the app
            would not guess what they are.
          </p>
          <Link className="guide__go" to="/app/review">See what it asks</Link>
        </li>
        <li>
          <p>
            Every value shows its working: the name as printed, the code, the
            conversion, the range, and the stage that decided.
          </p>
          <button className="guide__go" onClick={() => onInspect(converted.observation_id)}>
            Follow {converted.printed_value} {converted.printed_unit}
          </button>
        </li>
      </ol>
    </section>
  );
}
