import { AxiosError } from "axios";

/**
 * The API, answered in the browser from the demo's saved answers.
 *
 * Those answers are what the real pipeline and API produced for six synthetic
 * reports (backend/scripts/export_demo.py, checked by CI against the code), so
 * the demo opens at once, never waits for a sleeping server, and cannot be
 * missing. Every screen can read; anything that would change the record is
 * refused, since every visitor sees the same one.
 */

export const DEMO_TOKEN = "demo";

const READ_ONLY =
  "This is the demo, with generated data for nobody, so nothing in it can be changed. " +
  "Create an account to do this with your own reports.";
const MISSING = "That is not part of the demo.";

let saved;
/** The saved answers, fetched once. Called early to start the download. */
export const loadAnswers = () => (saved ??= import("./data/api.json").then((m) => m.default));

export default async function demoAdapter(config) {
  const { answers: byRequest, files } = await loadAnswers();
  const method = (config.method ?? "get").toUpperCase();
  const { url } = config;

  if (method === "POST" && url === "/auth/refresh") {
    return reply(config, 200, { access_token: DEMO_TOKEN, token_type: "bearer" });
  }
  // Marked as a refusal of the action, not of the session, so the client
  // does not sign the visitor out of the demo (see api/client.js).
  if (method !== "GET") return reply(config, 403, { detail: READ_ONLY }, { "x-credential-valid": "1" });

  if (url === "/health") return reply(config, 200, { status: "ok" });
  if (url === "/review/loinc/search") return reply(config, 200, search(byRequest, config.params?.q));
  if (files[url]) {
    const file = await fetch(`/demo-files/${files[url]}`);
    if (!file.ok) return reply(config, 404, { detail: MISSING });
    return reply(config, 200, await file.blob());
  }

  const answer = byRequest[requestKey(url, config.params)];
  if (answer === undefined) return reply(config, 404, { detail: MISSING });
  // A copy each time: a screen that sorted an answer in place would
  // otherwise change it for every later screen.
  const data = structuredClone(answer);
  return reply(config, 200, config.responseType === "blob"
    ? new Blob([JSON.stringify(data)], { type: "application/json" })
    : data);
}

/** The key an answer was saved under: the path, then the parameters sorted. */
export function requestKey(url, params = {}) {
  const pairs = Object.entries(params)
    .filter(([, v]) => v !== undefined && v !== null)
    .sort(([a], [b]) => (a < b ? -1 : 1));
  return pairs.length ? `${url}?${new URLSearchParams(pairs)}` : url;
}

/**
 * The review screen's code search, over the real searches saved with the
 * demo: every hit whose code or name holds each word typed.
 */
export function search(byRequest, q = "") {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  const hits = new Map();
  for (const [key, found] of Object.entries(byRequest)) {
    if (!key.startsWith("/review/loinc/search?")) continue;
    for (const hit of found) {
      const text = `${hit.loinc_code} ${hit.display}`.toLowerCase();
      if (words.every((w) => text.includes(w))) hits.set(hit.loinc_code, hit);
    }
  }
  return [...hits.values()];
}

function reply(config, status, data, headers = {}) {
  const response = { data, status, statusText: String(status), headers, config, request: null };
  if (status < 400) return response;
  throw new AxiosError(data?.detail, AxiosError.ERR_BAD_REQUEST, config, null, response);
}
