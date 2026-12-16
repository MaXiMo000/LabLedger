import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { api, onSessionEnd, setAccessToken, wakeApi } from "../api/client";
import { useIdleSignOut } from "../hooks/useIdleSignOut";

const AuthContext = createContext(null);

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
 * answers. Every request after that finds the API running.
 */
export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [status, setStatus] = useState("loading"); // waking | loading | in | out | down

  const signOutLocal = useCallback(() => {
    setAccessToken(null);
    setUser(null);
    setStatus("out");
  }, []);

  useEffect(() => {
    onSessionEnd(signOutLocal);
  }, [signOutLocal]);

  // Restore the session once, on mount.
  useEffect(() => {
    let alive = true;
    (async () => {
      const awake = await wakeApi({ onSlow: () => alive && setStatus("waking") });
      if (!alive) return;
      if (!awake) {
        setStatus("down");
        return;
      }
      setStatus("loading");
      try {
        const { data } = await api.post("/auth/refresh", null, { _skipRetry: true });
        setAccessToken(data.access_token);
        const me = await api.get("/auth/me");
        if (!alive) return;
        setUser(me.data);
        setStatus("in");
      } catch {
        if (alive) signOutLocal();
      }
    })();
    return () => {
      alive = false;
    };
  }, [signOutLocal]);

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

  // A fresh read-only visitor on the demo record: no account, no password.
  const startDemo = useCallback(
    async () => establish((await api.post("/auth/demo")).data.access_token),
    [establish]
  );

  const signOut = useCallback(async () => {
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
