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
    <header className="hero">
      <div className="page hero__grid">
        <div className="hero__lede">
          <p className="eyebrow rise" style={{ "--d": "0ms" }}>
            Lab result normalization
          </p>

          <h1 className="hero__title rise" style={{ "--d": "60ms" }}>
            Every lab spells it differently.
            <span className="hero__title-em"> Your chart shouldn&rsquo;t care.</span>
          </h1>

          <p className="hero__sub rise" style={{ "--d": "140ms" }}>
            LabLedger reads the PDFs you already have, resolves each test to its
            standard code, converts the units, and puts years of results on one
            line. Anything it isn&rsquo;t certain about, it asks you about.
          </p>

          <div className="hero__actions rise" style={{ "--d": "220ms" }}>
            <a className="btn btn--primary" href="/signin">Add your first report</a>
            <a className="btn btn--quiet" href="#cascade">
              See how it resolves
              <span className="btn__arrow" aria-hidden="true">↓</span>
            </a>
            <a className="btn btn--quiet" href="/demo">Look around a demo record</a>
            <a className="btn btn--quiet" href="/privacy">What happens to your data</a>
          </div>
        </div>

        <div className="rise" style={{ "--d": "200ms" }}>
          <OneLine />
        </div>
      </div>
    </header>
  );
}
