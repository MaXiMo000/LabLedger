import resolved from "../../demo/data/cascade.json";
import { stageOf } from "./stages";

/**
 * Real printed lab strings, and what the cascade decides for each.
 *
 * The outcomes are the pipeline's own (backend/scripts/export_demo.py, which
 * CI runs against the code), so the section cannot claim a path the running
 * cascade does not take. Only the notes are written here.
 */
const NOTES = {
  "FERRITIN, SERUM": "Not on the curated list, but it matches a primary LOINC name outright.",
  HGB: "One of the everyday names on the hand-checked list, so it is settled before anything fuzzy runs. In LOINC itself “HGB” is only an associated name.",
  TSH: "Not on the curated list, and only an associated name of the right code. The specimen and the unit both agree, so it is proposed, and you confirm it.",
  TBILI: "Nothing before the model settles it: the one candidate left is a ratio of two bilirubins, not the total. Whatever the model makes of that list, it goes to you with a search box — the intended failure, not a bug.",
};

export const SAMPLES = resolved.map((s) => ({
  ...s,
  stops: stageOf(s.stage)?.id ?? null,
  note: NOTES[s.printed],
}));
