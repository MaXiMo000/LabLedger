import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";

/**
 * One click from the landing page into the demo record.
 *
 * The demo is answered in the browser from what the real pipeline produced
 * for six synthetic reports, so it opens at once, with no account and without
 * waking the server. Leaving it brings back any session this browser had.
 */
export default function Demo() {
  const { startDemo } = useAuth();
  const navigate = useNavigate();
  const [failed, setFailed] = useState(false);
  // Started once, even when React runs the effect twice in development.
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    startDemo().then(
      () => navigate("/app", { replace: true }),
      () => setFailed(true),
    );
  }, [startDemo, navigate]);

  if (failed) {
    return (
      <div className="boot" role="alert">
        <div>
          <p>The demo did not load</p>
          <p className="boot__note">
            <button className="btn btn--quiet" onClick={() => window.location.reload()}>
              Try again
            </button>
          </p>
        </div>
      </div>
    );
  }
  return <div className="boot" role="status" aria-live="polite">Opening the demo…</div>;
}
