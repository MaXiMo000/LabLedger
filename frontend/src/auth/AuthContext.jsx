import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { api, onSessionEnd, setAccessToken, wakeApi } from "../api/client";
import { DEMO_TOKEN } from "../demo/adapter";
import { enterDemo, inDemo, leaveDemo } from "../demo/mode";
import { useIdleSignOut } from "../hooks/useIdleSignOut";

const AuthContext = createContext(null);

// Pages that never call the server. A visitor who only reads these makes no
// request at all: nothing waits on a sleeping API, and nothing fails.
const STATIC_PAGES = new Set(["/", "/privacy", "/demo"]);

// Set while this browser has a session to restore. Not a credential (that is
// the httpOnly refresh cookie): it spares a visitor who has never signed in a
// refresh request that could only answer 401. Unreadable storage counts as
// set, which asks the server, as before.
const SIGNED_IN = "labledger:signed-in";

function remembered() {
  try {
    return localStorage.getItem(SIGNED_IN) === "1";
  } catch {
    return true;
  }
}

function remember(on) {
  try {
    if (on) localStorage.setItem(SIGNED_IN, "1");
    else localStorage.removeItem(SIGNED_IN);
  } catch {
    // Not remembered: the next visit asks the server.
  }
}

/**
 * Session state.
 *
 * On mount the app has no access token — it was never persisted. It asks the
 * server to mint one from the refresh cookie. That request either succeeds
 * (signed in) or 401s (signed out), and until it settles the app is in a third
 * state, `loading`, which the router must respect. Treating "no token yet" as
 * "signed out" would bounce a returning user to the login screen on every
 * reload.
 *
 * Before that it waits for the API to be awake: `waking` while a sleeping
 * instance starts (shown only if that is slow), and `down` if it never
 * answers. Every request after that finds the API running. None of this
 * happens until a page needs the server (`idle` until then), and the refresh
 * is only asked for when this browser has a session to restore.
 */
export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const { pathname } = useLocation();
  const needsServer = !STATIC_PAGES.has(pathname);
  // idle | waking | loading | in | out | down
  const [status, setStatus] = useState(needsServer ? "loading" : "idle");
  // The one restore in flight or done. A ref rather than an effect flag, so
  // React running the effect twice in development still restores once.
  const restoring = useRef(null);

  const signOutLocal = useCallback(() => {
    setAccessToken(null);
    setUser(null);
    setStatus("out");
    remember(false);
  }, []);

  useEffect(() => {
    onSessionEnd(signOutLocal);
  }, [signOutLocal]);

  const restore = useCallback(async () => {
    const awake = await wakeApi({ onSlow: () => setStatus("waking") });
    if (!awake) {
      setStatus("down");
      return;
    }
    // A sign-in through Google arrives with only the cookie.
    if (!inDemo() && !remembered() && window.location.pathname !== "/auth/callback") {
      setStatus("out");
      return;
    }
    setStatus("loading");
    try {
      const { data } = await api.post("/auth/refresh", null, { _skipRetry: true });
      setAccessToken(data.access_token);
      const me = await api.get("/auth/me");
      setUser(me.data);
      setStatus("in");
      remember(!inDemo());
    } catch {
      signOutLocal();
    }
  }, [signOutLocal]);

  // Restore the session once, when the first page that needs it opens, and
  // again after leaving the demo (which clears `restoring`).
  useEffect(() => {
    if (needsServer && !restoring.current) restoring.current = restore();
  }, [needsServer, restore, status]);

  // Re-read the account after something changes it server-side (enrolling in
  // MFA changes three fields at once, and setUser with a partial would drift).
  const refreshUser = useCallback(async () => {
    const me = await api.get("/auth/me");
    setUser(me.data);
    return me.data;
  }, []);

  const establish = useCallback(async (token) => {
    setAccessToken(token);
    const me = await api.get("/auth/me");
    setUser(me.data);
    setStatus("in");
    if (!inDemo()) remember(true);
    return me.data;
  }, []);

  const signIn = useCallback(
    async (email, password, code) => {
      const { data } = await api.post("/auth/login", { email, password, code });
      return establish(data.access_token);
    },
    [establish]
  );

  // Starts an account and nothing more: the password is chosen on the page
  // the emailed link opens, which is what proves the address is theirs.
  const register = useCallback(
    async (email, name) => (await api.post("/auth/register", { email, name })).data,
    []
  );

  // The demo record, answered in this browser: no account, and no server.
  const startDemo = useCallback(async () => {
    enterDemo();
    restoring.current = Promise.resolve();
    return establish(DEMO_TOKEN);
  }, [establish]);

  const signOut = useCallback(async () => {
    if (inDemo()) {
      // Leaving the demo ends nothing on the server. A real session this
      // browser had stays, and the next page that needs it restores it.
      leaveDemo();
      setAccessToken(null);
      setUser(null);
      setStatus("out");
      restoring.current = null;
      return;
    }
    try {
      await api.post("/auth/logout");
    } finally {
      signOutLocal();
    }
  }, [signOutLocal]);

  // Clears results off an unattended screen a minute before the server ends
  // the session. Zero while signed out, so the timer never runs on the landing
  // page or the sign-in form.
  useIdleSignOut(status === "in" ? user?.idle_timeout_min : 0, signOut);

  const value = useMemo(
    () => ({ user, status, signIn, register, signOut, establish, setUser, refreshUser, startDemo }),
    [user, status, signIn, register, signOut, establish, refreshUser, startDemo]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
