/**
 * The day a report printed, wherever it is read.
 *
 * Collection dates are calendar days, sent as midnight UTC. Formatted in the
 * reader's own time zone they moved a day earlier anywhere west of Greenwich,
 * so a sample drawn on the 14th showed as drawn on the 13th. Formatting them in
 * UTC shows the day the lab printed.
 */
export function formatDay(value, options) {
  return new Date(value).toLocaleDateString(undefined, { timeZone: "UTC", ...options });
}
