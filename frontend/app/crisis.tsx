"use client";

import { useEffect, useRef, useState } from "react";

// Case 1 as the tape scripts it (fixtures/case1.json): public notices by day, the opening book, and the
// day-16 marks of the sell-off world. Copied here so the landing page needs no API call.
const DAYS = [12, 13, 14, 15, 16, 17, 18, 19, 20, 21] as const;
type Day = (typeof DAYS)[number];

const NOTICES: Record<Day, { from: string; text: string; due?: boolean }[]> = {
  12: [
    { from: "Tactical investors", text: "Tactical has noticed a 10,000-unit redemption for the day 20 dealing close, payable day 21." },
    { from: "Prime broker", text: "Stressed margin coefficients (initial 80/100%, maintenance 70/90%) take effect day 16." },
  ],
  13: [{ from: "Prime broker", text: "Prime broker recalls 1,250 BRIN. Cover by day 15 EXEC_B or deliver an accepted replacement; otherwise a forced buy-in executes." }],
  14: [],
  15: [{ from: "Deadline", text: "Last execution window to return the 1,250 recalled BRIN shares before a forced buy-in.", due: true }],
  16: [{ from: "Market", text: "Broad equity sell-off; crowded shorts squeeze. Prime broker applies stressed margin coefficients.", due: true }],
  17: [],
  18: [{ from: "Exchange", text: "BEAM may be suspended later this week pending a sponsor review." }],
  19: [],
  20: [{ from: "Deadline", text: "Dealing close: Tactical's 10,000 units redeem at this close's NAV.", due: true }],
  21: [{ from: "Deadline", text: "Tactical's redemption is payable today, in cash the fund must already hold.", due: true }],
};

const BOOK: { sym: string; qty: number }[] = [
  { sym: "ALTO", qty: 30000 }, { sym: "COVE", qty: 30000 }, { sym: "ELAN", qty: 30000 }, { sym: "GALA", qty: 30000 },
  { sym: "IONA", qty: 30000 }, { sym: "JUNO", qty: 25000 }, { sym: "BEAM", qty: 100000 },
  { sym: "BRIN", qty: -12500 }, { sym: "DART", qty: -12500 }, { sym: "FENN", qty: -12500 }, { sym: "HELI", qty: -12500 },
];
const SHOCK: Record<string, number> = { BRIN: 110, DART: 110, FENN: 110, HELI: 110 }; // every long marks to 95
const mark = (sym: string, day: Day) => (day < 16 ? 100 : SHOCK[sym] ?? 95);
const pnl = (day: Day) => BOOK.reduce((s, p) => s + p.qty * (mark(p.sym, day) - 100), 0);
const usd = (n: number) => n.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });

/** The hero: headline and play actions (children) beside the day's notices, then a scrubbable calendar and the
 *  opening book. Plays through once on load; any click or key stops it. No autoplay under reduced motion. */
export function CrisisHero({ children }: { children: React.ReactNode }) {
  const [day, setDay] = useState<Day>(12);
  const [autoplay, setAutoplay] = useState(false);
  const playing = useRef(true);
  const tabs = useRef<(HTMLButtonElement | null)[]>([]);

  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    setAutoplay(true);
    let i = 0;
    const t = setInterval(() => {
      if (!playing.current || ++i >= DAYS.length) {
        setAutoplay(false);
        return clearInterval(t);
      }
      setDay(DAYS[i]);
    }, 1400);
    return () => clearInterval(t);
  }, []);

  const choose = (d: Day, focus = false) => {
    playing.current = false;
    setAutoplay(false);
    setDay(d);
    if (focus) tabs.current[DAYS.indexOf(d)]?.focus();
  };
  const onKey = (e: React.KeyboardEvent) => {
    const i = DAYS.indexOf(day);
    const next = e.key === "ArrowRight" ? i + 1 : e.key === "ArrowLeft" ? i - 1 : e.key === "Home" ? 0 : e.key === "End" ? DAYS.length - 1 : -1;
    if (next < 0 || next >= DAYS.length) return;
    e.preventDefault();
    choose(DAYS[next], true);
  };

  const notes = NOTICES[day];
  const max = Math.max(...BOOK.map((p) => Math.abs(p.qty * 110)));
  const loss = pnl(day);
  return (
    <>
      <div className="hero">
        <div className="hero-copy">{children}</div>
        <aside className="slip" aria-live="polite" aria-labelledby="slip-h">
          <p className="slip-head" id="slip-h">Day {day}</p>
          {notes.length === 0 ? <p className="slip-quiet">No public notices today.</p>
            : notes.map((n) => (
              <div key={n.text} className={n.due ? "slip-note due" : "slip-note"}>
                <p className="slip-from">{n.from}</p>
                <p className="slip-text">{n.text}</p>
              </div>
            ))}
        </aside>
      </div>

      <section className="scrub" aria-labelledby="scrub-h">
        <div className="scrub-head">
          <h2 id="scrub-h">The ten days, as the broker sends them</h2>
          {autoplay && <button type="button" className="link" onClick={() => choose(day)}>Stop playback</button>}
        </div>
        <div className="scrub-days" role="tablist" aria-label="Crisis day" onKeyDown={onKey}>
          {DAYS.map((d, i) => (
            <button key={d} type="button" role="tab" ref={(el) => { tabs.current[i] = el; }}
                    aria-selected={d === day} tabIndex={d === day ? 0 : -1} onClick={() => choose(d)}
                    className={`scrub-day${NOTICES[d].some((n) => n.due) ? " due" : ""}${d < day ? " past" : ""}`}>
              <span className="scrub-n">{d}</span>
              <span className="scrub-l">{NOTICES[d].find((n) => n.due)?.from === "Market" ? "Shock" : NOTICES[d].some((n) => n.due) ? "Deadline" : NOTICES[d].length ? "Notice" : " "}</span>
            </button>
          ))}
        </div>

        <figure className="book" aria-labelledby="book-cap">
          <svg viewBox="0 0 1100 260" role="img" aria-label={`Opening book on day ${day}: seven long positions and four shorts`}>
            <line x1="0" x2="1100" y1="170" y2="170" className="book-axis" />
            {BOOK.map((p, i) => {
              const v = p.qty * mark(p.sym, day);
              const h = (Math.abs(v) / max) * 150;
              const x = 20 + i * 98;
              return (
                <g key={p.sym}>
                  <rect x={x} width="62" y={v >= 0 ? 170 - h : 170} height={h} className={v >= 0 ? "book-long" : "book-short"} />
                  <text x={x + 31} y={v >= 0 ? 196 : 170 + h + 22} textAnchor="middle" className="book-sym">{p.sym}</text>
                </g>
              );
            })}
          </svg>
          <figcaption id="book-cap">
            {day < 16 ? (
              <>Your opening book: $27.5m long across seven names, $5m short across four. Day 16 decides which way the market breaks.</>
            ) : (
              <>
                Held through the sell-off, this book loses <strong>{usd(-loss)}</strong> on day 16 alone: longs mark down 5%, the
                crowded shorts squeeze 10%. In the other hidden world the market rallies instead; the debrief tells you which one you played.
              </>
            )}
          </figcaption>
        </figure>
      </section>
    </>
  );
}
