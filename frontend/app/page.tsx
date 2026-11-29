"use client";

import { useRef, useState } from "react";
import { Arena } from "./arena";
import { CrisisHero } from "./crisis";
import { Nav } from "./nav";
import { exclusive } from "./exclusive";
import { api, SCENARIOS } from "./lib";

type Room = { room_id: string; tokens: { pm: string; mp: string }; names: { pm: string; mp: string } };

export default function Home() {
  const [pm, setPm] = useState("");
  const [mp, setMp] = useState("");
  const [scenario, setScenario] = useState<string>("case1");
  const [room, setRoom] = useState<Room | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const inFlight = useRef(false); // a double-click must not open two rooms
  function create(e: React.FormEvent) {
    e.preventDefault();
    void exclusive(inFlight, async () => {
      setBusy(true);
      setError("");
      try {
        setRoom(await api("/api/rooms", undefined, { scenario, pm_name: pm || "Ana", mp_name: mp || "Ben" }));
      } catch (err) {
        setError(`Couldn't open the fund: ${(err as Error).message}. Check that the API is running.`);
      } finally {
        setBusy(false);
      }
    });
  }

  const link = (role: "pm" | "mp") =>
    room ? `${typeof window === "undefined" ? "" : window.location.origin}/room/${room.room_id}#t=${room.tokens[role]}` : "";

  return (
    <main className="home">
      <Nav />
      <CrisisHero>
        <header className="home-head">
          <p className="home-mark">FundForge Arena</p>
          <h1>Ten trading days to keep a $25&nbsp;million fund alive.</h1>
          <p className="home-lede">
            A co-op crisis game for two partners. One runs the trades, one runs the money, and large moves need both
            signatures. Play against a bot partner or bring a friend.
          </p>
        </header>
        <Arena />
      </CrisisHero>

      <section className="home-seats" aria-label="The two seats">
        <div>
          <h2>Portfolio manager</h2>
          <p>Owns exposure. Sends tickets up to 5% of NAV alone; anything bigger waits for the partner&rsquo;s signature on the exact package.</p>
          <p className="sig">Signed, portfolio manager</p>
        </div>
        <div>
          <h2>Managing partner</h2>
          <p>Owns liquidity. Chooses research, accepts replacement borrow, sets the treasury reserve and countersigns.</p>
          <p className="sig">Countersigned, managing partner</p>
        </div>
      </section>

      <section className="home-proof" aria-labelledby="proof-h">
        <h2 id="proof-h">Every ranked game is replayed first</h2>
        <p>
          The server owns every fill, fee and balance, and records each decision in a hash-chained log. Before a game
          reaches the <a href="/leaderboard">leaderboard</a>, the server replays that log from the start and checks the
          books to the cent. Anyone can replay a ranked game again from its public page.
        </p>
      </section>

      <section className="home-local" aria-labelledby="local-h">
      <h2 id="local-h">Both seats on one screen</h2>
      {!room ? (
        <form className="open-form" onSubmit={create}>
          <label>
            Portfolio manager&rsquo;s name
            <input value={pm} onChange={(e) => setPm(e.target.value)} maxLength={40} placeholder="Ana" />
          </label>
          <label>
            Managing partner&rsquo;s name
            <input value={mp} onChange={(e) => setMp(e.target.value)} maxLength={40} placeholder="Ben" />
          </label>
          <label>
            Scenario
            <select value={scenario} onChange={(e) => setScenario(e.target.value)}>
              {SCENARIOS.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
            </select>
          </label>
          <button type="submit" disabled={busy}>{busy ? "Opening…" : "Open the fund"}</button>
          {error && <p className="error" role="alert">{error}</p>}
        </form>
      ) : (
        <section className="seats" aria-live="polite">
          <p>The fund is open. Each partner gets a private seat link. Send the other link to your partner.</p>
          {(["pm", "mp"] as const).map((r) => (
            <div key={r} className="seat">
              <span>{room.names[r]}, {r === "pm" ? "portfolio manager" : "managing partner"}</span>
              <input readOnly value={link(r)} onFocus={(e) => e.currentTarget.select()} aria-label={`Seat link for ${room.names[r]}`} />
              <a href={link(r)}>Take this seat</a>
            </div>
          ))}
        </section>
      )}

      </section>

      <footer className="fineprint">
        Fictional money and entities. No brokerage, no real capital, no investment advice. The accounting is deterministic and replayable.
      </footer>
    </main>
  );
}
