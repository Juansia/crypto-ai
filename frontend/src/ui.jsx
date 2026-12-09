import { pct } from "./format.js";

// Status colours never carry meaning alone: each comes with a glyph and a label.
const STANCE = {
  bullish: { glyph: "▲", color: "text-good", label: "Bullish" },
  bearish: { glyph: "▼", color: "text-critical", label: "Bearish" },
  neutral: { glyph: "■", color: "text-ink-3", label: "Neutral" },
};

const TREND = { up: ["bullish", "Uptrend"], down: ["bearish", "Downtrend"], mixed: ["neutral", "Mixed"] };

export function Trend({ value }) {
  return value ? <Stance value={TREND[value][0]} label={TREND[value][1]} /> : "n/a";
}

export function Stance({ value, label }) {
  const stance = STANCE[value] ?? STANCE.neutral;
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap font-sans text-sm font-semibold">
      <span aria-hidden="true" className={`text-xs ${stance.color}`}>{stance.glyph}</span>
      {label ?? stance.label}
    </span>
  );
}

export function Change({ value, digits = 2 }) {
  if (value == null) return <span>n/a</span>;
  const up = value >= 0;
  return (
    <span className="inline-flex items-center gap-1 whitespace-nowrap tabular-nums">
      <span aria-hidden="true" className={`text-[0.7em] ${up ? "text-good" : "text-critical"}`}>{up ? "▲" : "▼"}</span>
      <span className="sr-only">{up ? "up" : "down"}</span>
      {pct(value, digits)}
    </span>
  );
}

export function Stat({ label, children, note }) {
  return (
    <div>
      <dt className="text-sm text-ink-2">{label}</dt>
      <dd className="mt-0.5 text-lg font-semibold tabular-nums">{children}</dd>
      {note && <dd className="text-sm text-ink-2">{note}</dd>}
    </div>
  );
}

export function Section({ title, aside, children }) {
  return (
    <section className="border-t border-rule px-5 py-5 sm:px-7">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-base font-bold">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

export function Toggle({ options, value, onChange, label }) {
  return (
    <div role="group" aria-label={label} className="inline-flex rounded-md border border-rule p-0.5 text-sm">
      {options.map(([key, text]) => (
        <button
          key={key}
          type="button"
          aria-pressed={value === key}
          onClick={() => onChange(key)}
          className={`rounded px-3 py-1 font-medium ${value === key ? "bg-ink text-surface" : "text-ink-2 hover:text-ink"}`}
        >
          {text}
        </button>
      ))}
    </div>
  );
}
