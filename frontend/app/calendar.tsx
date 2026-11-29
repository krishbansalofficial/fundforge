/** The Case 1 crisis as the players live it: ten trading days and the four dated deadlines from the scenario
 *  tape (the same marks the desk's ribbon draws). The marker sweeps the strip once on load. */
const DAYS = [12, 13, 14, 15, 16, 17, 18, 19, 20, 21];
const DEADLINES: Record<number, string> = {
  15: "Borrow recall deadline",
  16: "Stressed margin",
  20: "Tactical investors deal",
  21: "Redemption is paid",
};

export function CrisisCalendar() {
  return (
    <figure className="crisis" aria-labelledby="crisis-caption">
      <ol className="crisis-days">
        {DAYS.map((d) => (
          <li key={d} className={DEADLINES[d] ? "crisis-day due" : "crisis-day"}>
            <span className="crisis-n">Day {d}</span>
            {DEADLINES[d] && <span className="crisis-due">{DEADLINES[d]}</span>}
          </li>
        ))}
      </ol>
      <span className="crisis-marker" aria-hidden />
      <figcaption id="crisis-caption">
        The broker wants 1,250 borrowed shares back, margin tightens before a market shock, and investors expect their
        money on day 21. Payroll for the management company can never come from investor cash.
      </figcaption>
    </figure>
  );
}
