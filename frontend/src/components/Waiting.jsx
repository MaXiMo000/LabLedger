import { useAuth } from "../auth/AuthContext";

/**
 * What to show while the API is waking, or after it failed to.
 *
 * The free instance behind the API sleeps when idle and takes up to a minute
 * and a half to start. Saying so beats a spinner that looks broken, and the
 * page carries on by itself once the server answers.
 */
export default function Waiting() {
  const { status } = useAuth();
  if (status === "down") {
    return (
      <div className="boot" role="alert">
        <div>
          <p>The server did not wake up</p>
          <p className="boot__note">
            <button className="btn btn--quiet" onClick={() => window.location.reload()}>
              Try again
            </button>
          </p>
        </div>
      </div>
    );
  }
  return (
    <div className="boot" role="status" aria-live="polite">
      <div>
        <p>Waking the server</p>
        <p className="boot__note">
          It sleeps when nobody has used it for a while and takes up to a minute
          and a half to start. This page carries on by itself.
        </p>
      </div>
    </div>
  );
}
