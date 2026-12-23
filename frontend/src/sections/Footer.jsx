import { Link } from "react-router-dom";
import "./Footer.css";

/** What LabLedger is not, and where its source is. */
export default function Footer() {
  return (
    <footer className="foot">
      <div className="page foot__inner">
        <p className="foot__claim">
          LabLedger organises lab results and shows where each one came from. It
          does not interpret them, and nothing here is medical advice.
        </p>
        <nav className="foot__nav" aria-label="More">
          <Link to="/demo">Demo</Link>
          <Link to="/privacy">Privacy</Link>
          <a href="https://github.com/MaXiMo000/LabLedger">Source on GitHub</a>
        </nav>
      </div>
    </footer>
  );
}
