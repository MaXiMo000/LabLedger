import { useEffect, useRef, useState } from "react";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { messageFor } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import Waiting from "../components/Waiting";

/**
 * One click from the landing page into the demo record.
 *
 * Waits for the server to wake if it was asleep, then opens a read-only
 * visitor session on six synthetic reports and goes straight to the results.
 * Somebody already signed in keeps their own session: starting a visit would
 * replace their refresh cookie with the visitor's.
 */
export default function Demo() {
  const { status, startDemo } = useAuth();
  const navigate = useNavigate();
  const [error, setError] = useState(null);
  // Started once, even when React runs the effect twice in development.
  const started = useRef(false);

  useEffect(() => {
    if (status !== "out" || started.current) return;
    started.current = true;
    startDemo().then(
      () => navigate("/app", { replace: true }),
      (e) => setError(messageFor(e)),
    );
  }, [status, startDemo, navigate]);

  if (status === "in") return <Navigate to="/app" replace />;
  if (status === "waking" || status === "down") return <Waiting />;
  if (error) {
    return (
      <div className="boot" role="alert">
        {error} <Link to="/signin" className="signin__toggle">Sign in instead</Link>
      </div>
    );
  }
  return <div className="boot" role="status" aria-live="polite">Opening the demo record…</div>;
}
