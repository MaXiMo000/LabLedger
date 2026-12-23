import { Link } from "react-router-dom";
import Mark from "../components/Mark";
import "./Masthead.css";

/** The public pages' top bar: the name, the way in, and the demo. */
export default function Masthead() {
  return (
    <header className="mast">
      <div className="page mast__inner">
        <Link to="/" className="mast__name">
          <Mark />
          LabLedger
        </Link>
        <nav className="mast__nav" aria-label="Site">
          <a className="mast__link mast__link--wide" href="#cascade">How it works</a>
          <Link className="mast__link" to="/privacy">Privacy</Link>
          <Link className="mast__link mast__link--in" to="/signin">Sign in</Link>
        </nav>
      </div>
    </header>
  );
}
