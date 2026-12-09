import PriceZones from "./PriceZones.jsx";

const rows = [
  ["manager", "Risk manager", 20], ["macro", "Macro", 4], ["technical", "Technical", 4],
  ["onchain", "On-chain", 4], ["sentiment", "Sentiment", 4], ["trend", "Daily trend", 13],
  ["base", "Starting point", 1],
];

export default function MarketGrade({ grade, version = grade?.version }) {
  const zoned = version === "zones_v3";
  const breakdown = zoned ? rows.flatMap(row => row[0] === "trend"
    ? [["trend", "Daily trend", 5], ["zones", "Support and resistance", 8]] : [row]) : rows;
  const ready = grade?.points != null;
  const inputs = grade?.inputs;
  return <>
    <p>Experimental grade · 1–50 points</p>
    {grade && !ready && <p>Score withheld. Missing or invalid inputs · {grade.missing.join(", ")}</p>}
    {zoned && inputs?.zones && <PriceZones data={inputs.zones} />}
    {ready && <progress aria-label="Stage A points" className="w-full accent-accent" max="50" value={grade.points} />}
    <details className="mt-2 text-sm">
      <summary className="cursor-pointer font-semibold">{ready ? "Point breakdown" : "How scoring works"}</summary>
      {ready && <dl className="my-3 divide-y divide-rule">
        {breakdown.map(([key, label, max]) => {
          const value = key === "manager" ? grade.verdict : inputs.stances[key];
          return <div key={key} className="flex justify-between gap-2 py-1">
            <dt>{label}{value && " · " + value}</dt>
            <dd className="whitespace-nowrap font-semibold tabular-nums">{grade.components[key]} / {max}</dd>
          </div>;
        })}
      </dl>}
      <div className="mt-2 space-y-2 text-ink-2">
        <p>Start at 1. The manager adds 20 for approve, 10 for reduce or 0 for reject. Reject always blocks entry.</p>
        <p>Each of four specialists adds 4 for bullish, 2 for neutral or 0 for bearish.</p>
        <p>Daily trend adds 0–{zoned ? 5 : 13}. The score rises from 0 at two average true ranges below the 20-day moving average to 13 at two ranges above it. Round to the nearest point, with halves rounded up.</p>
        {zoned && <div>
          <strong>Support and resistance · 8 points maximum</strong>
          <ul className="mt-1 space-y-1">
            <li>8 · Breakout followed by a successful retest</li>
            <li>7 · Confirmed support bounce</li>
            <li>6 · Closed breakout</li>
            <li>5 · Testing support</li>
            <li>4 · No nearby test</li>
            <li>2 · Above resistance, awaiting close</li>
            <li>1 · Testing resistance</li>
            <li>0 · Breakdown or below support awaiting close</li>
          </ul>
          <p className="mt-2">Nearby resistance limits the score even after a bounce. Missing zone data withholds the grade.</p>
        </div>}
        {ready && <p>Reference {inputs.entry} · 20-day average {inputs.sma_20} · 14-day average true range {inputs.atr_14}</p>}
        <p>These experimental weights measure support for a paper long. They have no established win probability.</p>
      </div>
    </details>
  </>;
}
