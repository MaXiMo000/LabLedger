import { api } from "../api/client";
import demoAdapter from "./adapter";

/**
 * Whether this tab is in the demo, where the API client answers from the
 * demo's saved answers instead of the server.
 *
 * Kept per tab (sessionStorage), so a reload stays in the demo and a new tab
 * starts outside it. If storage is unavailable the demo still works, and a
 * reload simply leaves it.
 */

const KEY = "labledger:demo";
const server = api.defaults.adapter;

let active = (() => {
  try {
    return sessionStorage.getItem(KEY) === "1";
  } catch {
    return false;
  }
})();
if (active) api.defaults.adapter = demoAdapter;

export const inDemo = () => active;

export function enterDemo() {
  active = true;
  api.defaults.adapter = demoAdapter;
  try {
    sessionStorage.setItem(KEY, "1");
  } catch {
    // Not remembered: a reload leaves the demo.
  }
}

export function leaveDemo() {
  active = false;
  api.defaults.adapter = server;
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    // Nothing was stored.
  }
}
