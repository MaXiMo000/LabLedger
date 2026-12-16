/**
 * The cascade, as it actually runs in app/pipeline/mapping.py.
 *
 * Every sample below is a real printed lab string, and every outcome is what
 * the deployed cascade returns for it. Nothing here is illustrative: the whole
 * point of the section is that the resolution path differs per name, and that
 * the model is reached last and rarely.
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

export const REVIEW = {
  id: "review",
  name: "Review queue",
  what: "Anything unresolved, anything a model chose, and every critical analyte.",
};

/** Real strings, real outcomes. */
export const SAMPLES = [
  {
    printed: "FERRITIN, SERUM",
    specimen: "Serum",
    unit: "ng/mL",
    stops: "exact",
    code: "2276-4",
    display: "Ferritin [Mass/volume] in Serum or Plasma",
    confidence: 0.95,
    review: false,
    note: "Not on the curated list, but it matches a primary LOINC name outright.",
  },
  {
    printed: "HGB",
    specimen: "Whole blood",
    unit: "g/dL",
    stops: "curated",
    code: "718-7",
    display: "Hemoglobin [Mass/volume] in Blood",
    confidence: 0.98,
    review: false,
    note: "One of the everyday names on the hand-checked list, so it is settled before anything fuzzy runs. In LOINC itself “HGB” is only an associated name.",
  },
  {
    printed: "TSH",
    specimen: "Serum",
    unit: "uIU/mL",
    stops: "related",
    code: "3016-3",
    display: "Thyrotropin [Units/volume] in Serum or Plasma",
    confidence: 0.85,
    review: true,
    note: "Not on the curated list, and only an associated name of the right code. The specimen and the unit both agree, so it is proposed, and you confirm it.",
  },
  {
    printed: "TBILI",
    specimen: "Serum",
    unit: "mg/dL",
    stops: null,
    code: null,
    display: null,
    confidence: 0,
    review: true,
    note: "Nothing before the model settles it: the one candidate left is a ratio of two bilirubins, not the total. Whatever the model makes of that list, it goes to you with a search box — the intended failure, not a bug.",
  },
];

/** Each stage's part in a sample's path: passed, caught it, or never reached. */
export function pathFor(sample) {
  const end = sample.stops ? STAGES.findIndex((s) => s.id === sample.stops) : STAGES.length;
  return STAGES.map((s, i) => ({
    ...s,
    state: i < end ? "passed" : i === end ? "caught" : "unreached",
  }));
}
