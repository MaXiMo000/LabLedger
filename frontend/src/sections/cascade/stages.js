/**
 * The cascade, as it actually runs in app/pipeline/mapping.py.
 *
 * The samples followed through it are in samples.js.
 */

export const STAGES = [
  {
    id: "alias",
    n: "00",
    name: "Alias",
    kicker: "Confirmed before",
    what: "A lookup in the names you have already confirmed.",
    why: "Every confirmation you make in the review queue lands here, so a name you have seen once never needs matching again.",
    cost: "~0 ms",
  },
  {
    id: "curated",
    n: "01",
    name: "Curated list",
    kicker: "Checked by hand",
    what: "A short list of the names real reports print most, each mapped by hand and checked against the LOINC table.",
    why: "Most of a report is a few dozen everyday tests. Settling those exactly, before anything fuzzy runs, is what kept creatinine off the urine code and a percentage off a count; where one name means two tests, the unit decides.",
    cost: "~0 ms",
  },
  {
    id: "exact",
    n: "02",
    name: "Exact name",
    kicker: "Identical string",
    what: "Exact match against a LOINC code's own names.",
    why: "Only the code's primary names count. Related names are excluded here — they are associative, not identifying.",
    cost: "~1 ms",
  },
  {
    id: "related",
    n: "03",
    name: "Related name",
    kicker: "Needs corroboration",
    what: "A match on an associated name, accepted only if the specimen and the unit independently agree.",
    why: "“HCT” is listed under Reticulocyte production index, because that index is calculated from the hematocrit. Treating that as identity produced confident, wrong answers — so this stage proposes, and never decides.",
    cost: "~2 ms",
  },
  {
    id: "fuzzy",
    n: "04",
    name: "Narrowed fuzzy",
    kicker: "Specimen-scoped",
    what: "The specimen narrows 58,252 codes to a few dozen; similarity ranks what is left.",
    why: "Narrowing runs before scoring, and always widens rather than returning nothing. A filter that removes the right code turns a solvable row into a wrong one.",
    cost: "~8 ms",
  },
  {
    id: "llm",
    n: "05",
    name: "Model",
    kicker: "Multiple choice only",
    what: "The remainder go to Gemini as a numbered list. It returns one index, or none.",
    why: "It never generates a code. A reply outside the offered list is discarded, so the worst case is a wrong choice among plausible options — not an invented code.",
    cost: "~400 ms",
  },
];

/** The pipeline's name for each stage, where it differs from the id above. */
const PIPELINE_NAMES = { related_corroborated: "related", narrowed_fuzzy: "fuzzy" };

/** The stage the pipeline reports (`exact`, `related_corroborated`…), or null. */
export function stageOf(pipelineStage) {
  const id = PIPELINE_NAMES[pipelineStage] ?? pipelineStage;
  return STAGES.find((s) => s.id === id) ?? null;
}

export const REVIEW = {
  id: "review",
  name: "Review queue",
  what: "Anything unresolved, anything a model chose, and every critical analyte.",
};

/** Each stage's part in a sample's path: passed, caught it, or never reached. */
export function pathFor(sample) {
  const end = sample.stops ? STAGES.findIndex((s) => s.id === sample.stops) : STAGES.length;
  return STAGES.map((s, i) => ({
    ...s,
    state: i < end ? "passed" : i === end ? "caught" : "unreached",
  }));
}
