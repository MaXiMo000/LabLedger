import { loadAnswers } from "./adapter";

/** The results screen, where the demo opens. The router's lazy route uses
 * this same loader, so both fetch the one chunk. */
export const loadResults = () => import("../screens/Trends.jsx");

/** Start fetching what the demo opens on, before it is asked for. */
export function preloadDemo() {
  loadAnswers();
  loadResults();
}

/**
 * Start fetching the demo when a visitor reaches for a link to it: a pointer
 * over it, focus on it, or a touch. Most visitors open it from the landing
 * page, and the tap then finds it here.
 */
export function preloadOnIntent() {
  const events = ["pointerover", "focusin", "touchstart"];
  const reach = (e) => {
    if (!e.target.closest?.('a[href="/demo"]')) return;
    preloadDemo();
    for (const name of events) document.removeEventListener(name, reach, true);
  };
  for (const name of events) document.addEventListener(name, reach, { capture: true, passive: true });
}
