// Display formatting only. Every value shown comes from the backend facts payload.

export function usd(value) {
  if (value == null) return "n/a";
  const abs = Math.abs(value);
  if (abs >= 1e12) return `$${(value / 1e12).toFixed(2)}T`;
  if (abs >= 1e9) return `$${(value / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `$${(value / 1e6).toFixed(2)}M`;
  if (abs >= 1 || abs === 0) return `$${value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  return `$${value.toPrecision(4)}`;
}

export function num(value, digits = 2) {
  return value == null ? "n/a" : value.toLocaleString("en-US", { maximumFractionDigits: digits });
}

export function pct(value, digits = 2) {
  return value == null ? "n/a" : `${Math.abs(value).toFixed(digits)}%`;
}

export function day(ms) {
  return new Date(ms).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
}
