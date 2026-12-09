import { CartesianGrid, Legend, Line, LineChart, ReferenceArea, ReferenceLine, Tooltip, XAxis, YAxis } from "recharts";
import { day, usd } from "./format.js";

// Fixed order: colour follows the series, never its rank.
const SERIES = [
  { key: "close", name: "Daily close", color: "var(--color-series-1)" },
  { key: "sma_20", name: "SMA20", color: "var(--color-series-2)" },
  { key: "sma_50", name: "SMA50", color: "var(--color-series-3)" },
];

function axisPrice(value) {
  return `$${value.toLocaleString("en-US", { maximumFractionDigits: value >= 100 ? 0 : 2 })}`;
}

function ChartTooltip({ active, payload, label }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-md border border-rule bg-surface px-3 py-2 text-sm shadow-sm">
      <div className="mb-1 font-semibold">{day(label)}</div>
      {payload.map((entry) => (
        <div key={entry.dataKey} className="flex items-center justify-between gap-6 tabular-nums">
          <span className="flex items-center gap-2 text-ink-2">
            <span className="h-0.5 w-3" style={{ background: entry.color }} />
            {entry.name}
          </span>
          {usd(entry.value)}
        </div>
      ))}
    </div>
  );
}

// A level's label sits just above its line, with a surface-coloured halo so it stays legible over the series.
function LevelLabel({ viewBox, text }) {
  return (
    <text x={viewBox.x + 6} y={viewBox.y - 6} fontSize={12} fill="var(--color-ink-2)" stroke="var(--color-surface)"
      strokeWidth={4} style={{ paintOrder: "stroke" }}>
      {text}
    </text>
  );
}

export default function PriceChart({ data, stop, target, zones }) {
  const level = (value, name) => value != null && (
    <ReferenceLine y={value} stroke="var(--color-ink-3)" strokeDasharray="4 4" ifOverflow="extendDomain"
      label={(props) => <LevelLabel {...props} text={`${name} ${usd(value)}`} />} />
  );

  return (
    <div className="h-80 w-full">
      <LineChart responsive data={data} style={{ width: "100%", height: "100%" }} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid vertical={false} stroke="var(--color-rule)" />
          <XAxis dataKey="t" tickFormatter={day} minTickGap={56} tickLine={false} axisLine={{ stroke: "var(--color-rule)" }}
            tick={{ fill: "var(--color-ink-2)", fontSize: 12 }} />
          <YAxis domain={["auto", "auto"]} tickFormatter={axisPrice} width={64} tickLine={false} axisLine={false}
            tick={{ fill: "var(--color-ink-2)", fontSize: 12 }} />
          <Tooltip content={<ChartTooltip />} cursor={{ stroke: "var(--color-ink-3)", strokeWidth: 1 }} />
          <Legend verticalAlign="top" align="left" height={32} iconType="plainline"
            formatter={(name) => <span className="text-sm text-ink-2">{name}</span>} />
          {["support", "resistance"].map(side => {
            const zone = zones?.[side]?.[0];
            if (!zone) return null;
            const color = side === "support" ? "#047857" : "#b45309";
            return <ReferenceArea key={side} y1={zone.low} y2={zone.high} fill={color} fillOpacity={0.17}
              stroke={color} strokeOpacity={0.6} ifOverflow="extendDomain" />;
          })}
          {SERIES.map((s) => (
            <Line key={s.key} dataKey={s.key} name={s.name} stroke={s.color} strokeWidth={2} dot={false}
              activeDot={{ r: 4, stroke: "var(--color-surface)", strokeWidth: 2 }} isAnimationActive={false} />
          ))}
          {level(stop, "Stop-loss")}
          {level(target, "Take-profit")}
      </LineChart>
    </div>
  );
}
