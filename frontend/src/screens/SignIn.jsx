import { useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { api, messageFor } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import Brand from "../components/Brand";
import IntervalRail from "../components/IntervalRail";
import lines from "../demo/data/lines.json";
import "./SignIn.css";

/**
 * Sign in, or create an account.
 *
 * Split rather than centred: the form takes the left column, and the right
 * carries a single resolved reading — the same components the app uses, with
 * real values. It states what you are signing into instead of asserting it,
 * and it costs nothing, because every piece is already built.
 *
 * Errors never say which half of the credentials was wrong. The API refuses to
 * distinguish an unknown email from a wrong password, and the interface must
 * not undo that.
 */

// The last glucose each lab printed in the demo's reports, as printed: one
// test from three labs, in two units, each against its own printed range.
const PROOF = [...new Map(lines.find((l) => l.code === "2345-7").readings.map((r) => [r.lab, r])).values()]
  .map((r) => {
    const [low, high] = (r.printed_range ?? "").split("-").map(Number);
    return { lab: r.lab, printed: r.printed_name, value: Number(r.printed_value),
             unit: r.printed_unit, low, high, flag: r.flag };
  });

// The API's word for "the password was right, now prove the second factor".
// Matched rather than inferred from the status: a plain 401 here means the
// credentials were wrong, and the two must not look the same to the user.
const MFA_REQUIRED = "Verification code required";

// Where the Google callback sends a sign-in it would not complete.
const GOOGLE_ERRORS = {
  oauth: "Google sign-in did not finish. Try again.",
  google_link:
    "An account already uses that address. Sign in with your password, then connect Google under Security.",
};

export default function SignIn() {
  const [params] = useSearchParams();
  // Google has signed this person in and the account has a second factor on:
  // the callback holds the sign-in open for the code and nothing else.
  const googleCode = params.get("step") === "code";
  const [mode, setMode] = useState(params.has("create") ? "up" : "in"); // in | up
  const [form, setForm] = useState({ email: "", name: "", password: "", code: "" });
  const [error, setError] = useState(GOOGLE_ERRORS[params.get("error")] ?? null);
  const [busy, setBusy] = useState(false);
  const [needsCode, setNeedsCode] = useState(googleCode);
  const [forgot, setForgot] = useState(null);  // null | "asking" | "sent"
  const [sent, setSent] = useState(null);  // the answer to "create an account"

  const { signIn, register, establish, status } = useAuth();
  // Submitting before the server is up would only time out.
  const waking = status === "waking" || status === "loading" || status === "idle";
  const navigate = useNavigate();
  // Where the user was going before they were sent here. An invitation link
  // lands on /signin, and dropping them at /app afterwards would strand them
  // one step short of the thing they clicked.
  const from = useLocation().state?.from ?? "/app";

  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  const creating = mode === "up";

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (creating) {
        setSent(await register(form.email, form.name));
        return;
      }
      if (googleCode) {
        const { data } = await api.post("/auth/google/code", { code: form.code });
        await establish(data.access_token);
      } else {
        await signIn(form.email, form.password, form.code || undefined);
      }
      navigate(from, { replace: true });
    } catch (err) {
      const message = messageFor(err);
      if (message === MFA_REQUIRED) {
        // Not an error the first time: the password was accepted, and the form
        // is simply asking for the rest of it.
        setNeedsCode(true);
        setError(null);
      } else {
        setError(message);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="signin">
      <div className="signin__grid">
        <div className="signin__panel">
          <Brand className="signin__mark" />

          <h1 className="signin__title">
            {creating ? "Create your account" : "Sign in"}
          </h1>
          <p className="signin__sub">
            {creating
              ? "We email you a link to confirm the address, and you choose a password there. Your reports are encrypted before they are stored."
              : googleCode
                ? "Google has signed you in. This account also asks for its second factor."
                : "Your reports are encrypted at rest and private to the records you can reach."}
          </p>

          {sent ? (
            <div className="stack signin__form" role="status">
              <p className="signin__sub">{sent.detail}</p>
              {/* Only from a server with no mail configured, outside production. */}
              {sent.link && (
                <p className="field__hint">
                  Mail is not set up on this server, so here is the link it would
                  have sent: <a href={sent.link}>continue creating the account</a>.
                </p>
              )}
            </div>
          ) : (
            <form onSubmit={submit} noValidate className="stack signin__form">
              {creating && (
                <label className="field">
                  <span className="field__label">Name</span>
                  <input
                    className="field__input"
                    value={form.name}
                    onChange={set("name")}
                    autoComplete="name"
                    required
                  />
                </label>
              )}

              {!googleCode && (
                <label className="field">
                  <span className="field__label">Email</span>
                  <input
                    className="field__input"
                    type="email"
                    value={form.email}
                    onChange={set("email")}
                    autoComplete="email"
                    required
                  />
                </label>
              )}

              {!creating && !googleCode && (
                <label className="field">
                  <span className="field__label">Password</span>
                  <input
                    className="field__input"
                    type="password"
                    value={form.password}
                    onChange={set("password")}
                    autoComplete="current-password"
                    required
                  />
                </label>
              )}

              {needsCode && (
                <label className="field">
                  <span className="field__label">Verification code</span>
                  <input
                    className="field__input num"
                    value={form.code}
                    onChange={set("code")}
                    autoComplete="one-time-code"
                    // Nine, not six: a recovery code (XXXX-XXXX) goes in here too.
                    maxLength={9}
                    // Appears mid-flow, in response to a submit the user just
                    // made — the cursor belongs in it.
                    autoFocus
                    required
                  />
                  <span className="field__hint">
                    The six digits from your authenticator app, or a recovery code.
                  </span>
                </label>
              )}

              {error && <p className="field__error" role="alert">{error}</p>}

              {status === "waking" && (
                <p className="field__hint" role="status">
                  Waking the server: it sleeps when idle and takes up to a
                  minute and a half to start. You can fill this in meanwhile.
                </p>
              )}
              {status === "down" && (
                <p className="field__error" role="alert">
                  The server did not wake up. Reload the page to try again.
                </p>
              )}

              <button className="btn btn--primary signin__submit" disabled={busy || waking}>
                {busy ? "Working…" : waking ? "Waking the server…" : creating ? "Email me a link" : "Sign in"}
              </button>
            </form>
          )}

          <div className="signin__or"><span>or</span></div>

          {/* A full navigation, not fetch: the OAuth handshake ends in a
              redirect that sets the refresh cookie. */}
          <a className="btn btn--quiet signin__google" href="/api/auth/google">
            Continue with Google
          </a>

          {/* Always the same answer, sent or not: telling somebody their
              address is unknown would turn this into a way to find out who
              holds a record here. */}
          {!creating && (
            <p className="signin__switch">
              {forgot === "sent" ? (
                <span className="field__hint">
                  If that address has an account, a reset link is on its way.
                  It expires in 30 minutes. This works for accounts created
                  through Google too — it adds a password rather than
                  replacing the Google sign-in.
                </span>
              ) : (
                <button
                  type="button"
                  className="signin__toggle"
                  disabled={forgot === "asking"}
                  onClick={async () => {
                    if (!form.email) { setError("Enter your email first."); return; }
                    setForgot("asking");
                    setError(null);
                    try {
                      await api.post("/auth/password/reset", { email: form.email });
                    } catch { /* the answer is the same either way */ }
                    setForgot("sent");
                  }}
                >
                  {forgot === "asking" ? "Sending…" : "Forgot your password?"}
                </button>
              )}
            </p>
          )}

          <p className="signin__switch">
            {creating ? "Already have an account?" : "No account yet?"}{" "}
            <button
              type="button"
              className="signin__toggle"
              onClick={() => { setMode(creating ? "in" : "up"); setError(null); setSent(null); }}
            >
              {creating ? "Sign in" : "Create one"}
            </button>
          </p>
          <p className="signin__switch">
            <Link to="/demo" className="signin__toggle">Look around a demo record</Link>
            {" · "}
            <Link to="/privacy" className="signin__toggle">What happens to your reports</Link>
          </p>
        </div>

        {/* The right column is the product, not an illustration of it: three
            labs' spellings of two tests, resolved, with their intervals. */}
        <aside className="signin__proof" aria-hidden="true">
          <p className="eyebrow">What you are signing into</p>
          <ul className="proof">
            {PROOF.map((p) => (
              <li key={p.lab} className="proof__row">
                <div className="proof__head">
                  <span className="proof__printed num">{p.printed}</span>
                  <span className="proof__lab">{p.lab}</span>
                </div>
                <div className="proof__reading">
                  <span className="proof__value num">{p.value}</span>
                  <span className="proof__unit num">{p.unit}</span>
                  <IntervalRail
                    value={p.value}
                    low={p.low}
                    high={p.high}
                    flag={p.flag}
                    size="panel"
                  />
                </div>
              </li>
            ))}
          </ul>
          <p className="proof__note">
            One test from three labs, in two units, as their reports printed it:
            in LabLedger, one line. Every number traces to the page it came from.
          </p>
        </aside>
      </div>
    </div>
  );
}
