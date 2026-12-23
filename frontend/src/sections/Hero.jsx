import { Link } from "react-router-dom";
import OneLine from "./OneLine";
import "./Hero.css";

/**
 * The hero states the problem by demonstrating it.
 *
 * Three labs' readings of one test, in their own spellings and units, charted
 * as printed and then as resolved: one line. No claim the page makes is
 * stronger than watching that happen, so the page makes no other claim.
 *
 * The entrance is one orchestrated CSS sequence driven by a --i index per
 * element. It was framer-motion, which is 5.7 MB installed and was earning
 * that on a single animation that runs once and never again; keyframes with a
 * delay do the same job and reduced-motion is handled globally.
 */

export default function Hero() {
  return (
    <section className="hero" aria-labelledby="hero-title">
      <div className="page hero__grid">
        <div className="hero__lede">
          <p className="eyebrow rise" style={{ "--d": "0ms" }}>
            Lab result normalization
          </p>

          <h1 className="hero__title rise" id="hero-title" style={{ "--d": "60ms" }}>
            Every lab spells it differently.
            <span className="hero__title-em"> Your chart shouldn&rsquo;t care.</span>
          </h1>

          <p className="hero__sub rise" style={{ "--d": "140ms" }}>
            LabLedger reads the PDFs you already have, resolves each test to its
            standard code, converts the units, and puts years of results on one
            line. Anything it isn&rsquo;t certain about, it asks you about.
          </p>

          {/* One first action: the demo opens at once and asks for nothing.
              Signing up is the second; everything else is a link. */}
          <div className="hero__actions rise" style={{ "--d": "220ms" }}>
            <Link className="btn btn--primary btn--hero" to="/demo">Open the demo</Link>
            <Link className="btn btn--quiet btn--hero" to="/signin?create">Add your own reports</Link>
          </div>
          <p className="hero__note rise" style={{ "--d": "260ms" }}>
            The demo is six generated reports and opens at once, with no
            account. <Link to="/privacy">What happens to your own reports</Link>
          </p>
        </div>

        <div className="rise" style={{ "--d": "200ms" }}>
          <OneLine />
        </div>
      </div>
    </section>
  );
}
