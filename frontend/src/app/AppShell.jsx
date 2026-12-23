import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import Mark from "../components/Mark";
import { inDemo } from "../demo/mode";
import PatientSwitcher from "../patients/PatientSwitcher";
import "./AppShell.css";

const NAV = [
  { to: "/app", label: "Results", end: true },
  { to: "/app/reports", label: "Reports" },
  { to: "/app/review", label: "Review", end: true },
  { to: "/app/review/learned", label: "Learned" },
  { to: "/app/record", label: "Record" },
  { to: "/app/security", label: "Security" },
];

export default function AppShell() {
  const { user, signOut } = useAuth();
  const navigate = useNavigate();
  const demo = inDemo();
  // Out of the demo, to the page it was opened from or to make an account.
  const leave = (to) => {
    navigate(to);
    signOut();
  };

  return (
    <div className="shell">
      <header className="shell__bar">
        <div className="page shell__bar-inner">
          <NavLink to="/app" className="shell__mark">
            <Mark size={18} />
            LabLedger
          </NavLink>

          <PatientSwitcher />

          <nav className="shell__nav" aria-label="Sections">
            {NAV.map((n) => (
              <NavLink
                key={n.to}
                to={n.to}
                end={n.end}
                className={({ isActive }) => `shell__link ${isActive ? "shell__link--on" : ""}`}
              >
                {n.label}
              </NavLink>
            ))}
          </nav>

          <div className="shell__account">
            <span className="shell__who">{user?.name ?? user?.email}</span>
            <button className="shell__signout" onClick={demo ? () => leave("/") : signOut}>
              {demo ? "Leave the demo" : "Sign out"}
            </button>
          </div>
        </div>
      </header>

      {/* Every screen, so nobody mistakes the sample for somebody's results
          or wonders why nothing can be changed. */}
      {demo && (
        <p className="shell__demo" role="note">
          <span className="page shell__demo-inner">
            <span>
              The demo: six reports from three labs, generated for a person who
              does not exist. It runs in your browser, and nothing in it can be
              changed.
            </span>
            <button className="shell__demo-cta" onClick={() => leave("/signin?create")}>
              Create an account
            </button>
          </span>
        </p>
      )}

      <main className="page shell__main">
        <Outlet />
      </main>
    </div>
  );
}
