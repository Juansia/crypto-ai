import { usd } from "./format.js";

function Zone({ zone, side, price, detail }) {
  if (!zone) return <p>{side} · No confirmed zone</p>;
  const gap = price < zone.low ? zone.low - price : price > zone.high ? zone.high - price : 0;
  const former = side === "Support" ? "resistance" : "support";
  return <div className="py-2">
    <div className="flex flex-wrap items-baseline justify-between gap-x-3">
      <strong className={side === "Support" ? "text-emerald-800" : "text-amber-900"}>{side}</strong>
      <span className="font-semibold tabular-nums">{usd(zone.low)}–{usd(zone.high)}</span>
    </div>
    <p className="text-xs text-ink-2">{gap ? (100 * gap / price).toFixed(2) + "% away" : "Inside zone"}
      {zone.former && " · Includes former " + former}
      {" · "}{zone.pivots.length} swing observations</p>
    {detail && <ul className="mt-1 text-xs text-ink-2">
      {zone.pivots.map(p => <li key={p.frame + p.t + p.kind}>{p.frame} {p.kind} · {usd(p.price)} · {new Date(p.t).toISOString().slice(0,16).replace("T"," ")} UTC</li>)}
    </ul>}
  </div>;
}

export default function PriceZones({ data }) {
  if (!data || data.error) return <p className="text-sm text-ink-2">{data?.error || "Price zones unavailable."}</p>;
  return <section aria-label="Support and resistance" className="my-3 rounded-lg border border-rule bg-surface p-4 text-sm">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h3 className="font-bold">{data.state}</h3>
      <span className="rounded bg-paper px-2 py-1 font-semibold">{data.points} / 8 pts</span>
    </div>
    <Zone side="Resistance" zone={data.resistance[0]} price={data.price} />
    <div className="flex flex-wrap justify-between gap-1 border-y border-rule py-2">
      <span>Hyperliquid perpetual</span><strong>{usd(data.price)}</strong>
    </div>
    <Zone side="Support" zone={data.support[0]} price={data.price} />
    <p className="text-xs text-ink-2">30-day range · {usd(data.range_low)}–{usd(data.range_high)}</p>
    <p className="mt-1 text-xs text-ink-2">Near a zone within {usd(data.near)} · {data.observed_at === "unknown" ? "Time unavailable" : new Date(data.observed_at).toLocaleString()}</p>
    <details className="mt-2">
      <summary className="cursor-pointer font-semibold">More levels and swing evidence</summary>
      <p className="mt-2 text-xs text-ink-2">Hourly, four-hour and daily swings can describe the same move. Only completed hourly candles confirm a break or bounce.</p>
      {["resistance","support"].map(side => data[side].map(z =>
        <Zone key={side + z.low} side={side === "support" ? "Support" : "Resistance"} zone={z} price={data.price} detail />))}
    </details>
  </section>;
}
