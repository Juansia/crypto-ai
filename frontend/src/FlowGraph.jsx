import { useState } from "react";
import { usd } from "./format.js";

// A counterparty's kind comes from public labels (Blockscout). Colour never carries it alone: the kind is also written out.
const KIND = {
  exchange: { label: "Centralised exchange", color: "var(--color-series-2)",
    text: "Tagged publicly as an exchange wallet or an exchange deposit address. An organisation holds it." },
  protocol: { label: "DeFi protocol", color: "var(--color-series-1)",
    text: "A named smart contract, or one tagged with the project it belongs to. Code, not a person, moves the money." },
  labelled: { label: "Labelled address", color: "var(--color-series-3)",
    text: "A plain address that carries a public name tag." },
  contract: { label: "Unlabelled contract", color: "var(--color-ink-2)",
    text: "A smart contract nobody has named. It can be a trading bot, a vault or a smart wallet." },
  address: { label: "Unlabelled address", color: "var(--color-ink-3)",
    text: "A plain address without a public label. Public data cannot tell whether a person or an organisation holds it." },
};
const WIDTH = 240, HEIGHT = 42, ROW = 52, TOP = 30, GAP = 110;
const CENTRE = WIDTH + GAP, RIGHT = 2 * (WIDTH + GAP), VIEW = RIGHT + WIDTH;

const short = (hash) => `${hash.slice(0, 6)}…${hash.slice(-4)}`;
const name = (node) => node.label ?? short(node.hash);
const clip = (text) => (text.length > 27 ? `${text.slice(0, 26)}…` : text);

function Box({ x, y, node, amount, selected, onSelect }) {
  return (
    <g
      role="button"
      tabIndex={0}
      aria-pressed={selected}
      aria-label={`${name(node)}, ${KIND[node.kind].label}, ${usd(amount)}`}
      onClick={onSelect}
      onKeyDown={(event) => (event.key === "Enter" || event.key === " ") && (event.preventDefault(), onSelect())}
      className="cursor-pointer"
    >
      <rect x={x} y={y} width={WIDTH} height={HEIGHT} rx={5} className={selected ? "fill-paper stroke-ink" : "fill-surface stroke-rule"} strokeWidth={selected ? 2 : 1} />
      <rect x={x} y={y} width={5} height={HEIGHT} rx={2} fill={KIND[node.kind].color} />
      <text x={x + 14} y={y + 17} className="fill-ink text-[13px] font-semibold">{clip(name(node))}</text>
      <text x={x + 14} y={y + 33} className="fill-ink-2 text-[12px]">{usd(amount)} · {KIND[node.kind].label}</text>
    </g>
  );
}

export default function FlowGraph({ wallet }) {
  const graph = wallet.flow_graph;
  const own = wallet.overview.label;
  const [selected, setSelected] = useState(null);
  const sources = graph.nodes.filter((node) => node.in_usd > 0).sort((a, b) => b.in_usd - a.in_usd);
  const targets = graph.nodes.filter((node) => node.out_usd > 0).sort((a, b) => b.out_usd - a.out_usd);
  const largest = Math.max(1, ...graph.nodes.map((node) => Math.max(node.in_usd, node.out_usd)));
  const rows = Math.max(sources.length, targets.length, 1);
  const height = TOP + rows * ROW;
  const middle = TOP + (rows * ROW - (ROW - HEIGHT)) / 2;
  const thick = (amount) => 1.5 + 16 * Math.sqrt(amount / largest);
  const y = (row) => TOP + row * ROW;
  const curve = (x1, y1, x2, y2) => `M${x1},${y1} C${(x1 + x2) / 2},${y1} ${(x1 + x2) / 2},${y2} ${x2},${y2}`;
  const node = graph.nodes.find((candidate) => candidate.hash === selected);
  const kinds = Object.entries(graph.by_kind).filter(([, total]) => total.count > 0);
  const out = kinds.reduce((sum, [, total]) => sum + total.out_usd, 0);
  const into = kinds.reduce((sum, [, total]) => sum + total.in_usd, 0);
  const share = (part, whole) => (whole > 0 ? `${Math.round((100 * part) / whole)}%` : "n/a");

  return (
    <>
      <h3 className="mb-1 mt-8 text-sm font-bold">Where the money moved</h3>
      <p className="mb-3 max-w-3xl text-sm text-ink-2">
        Who this wallet received from and sent to in its latest {graph.transfers} token and ETH movements
        {graph.from && ` (since ${new Date(graph.from * 1000).toLocaleDateString("en-GB", { dateStyle: "medium" })})`}, with each
        counterparty typed by its public label. Line width grows with the value moved, at today's prices. Select a box for details.
      </p>
      <p className="mb-3 max-w-3xl border-l-2 border-rule pl-3 text-sm">
        This wallet: <span className="font-semibold">{own.entity ?? own.name ?? own.ens ?? "no public label"}</span>, {KIND[own.kind].label.toLowerCase()}.{" "}
        {own.kind === "address" && "Public labels do not say whether a person or an organisation holds it; the counterparties below are the evidence there is."}
      </p>

      {graph.nodes.length === 0 ? (
        <p className="text-sm text-ink-2">No token or ETH movement found.</p>
      ) : (
        <>
          <div className="overflow-x-auto rounded-lg bg-surface p-4">
            <svg viewBox={`0 0 ${VIEW} ${height}`} className="min-w-[52rem] font-sans" role="group" aria-label="Money flow graph">
              {[["Money in from", 0], ["This wallet", CENTRE], ["Money out to", RIGHT]].map(([heading, x]) => (
                <text key={heading} x={x} y={14} className="fill-ink text-[13px] font-bold">{heading}</text>
              ))}
              {sources.map((source, row) => (
                <path key={source.hash} d={curve(WIDTH, y(row) + HEIGHT / 2, CENTRE, middle)} fill="none" stroke={KIND[source.kind].color}
                  strokeWidth={thick(source.in_usd)} opacity={selected && selected !== source.hash ? 0.15 : 0.55} />
              ))}
              {targets.map((target, row) => (
                <path key={target.hash} d={curve(CENTRE + WIDTH, middle, RIGHT, y(row) + HEIGHT / 2)} fill="none" stroke={KIND[target.kind].color}
                  strokeWidth={thick(target.out_usd)} opacity={selected && selected !== target.hash ? 0.15 : 0.55} />
              ))}
              <rect x={CENTRE} y={middle - HEIGHT / 2} width={WIDTH} height={HEIGHT} rx={5} className="fill-ink" />
              <text x={CENTRE + 14} y={middle - 4} className="fill-surface text-[13px] font-semibold">{clip(own.entity ?? own.name ?? own.ens ?? short(wallet.address))}</text>
              <text x={CENTRE + 14} y={middle + 12} className="fill-surface text-[12px]">in {usd(into)} · out {usd(out)}</text>
              {sources.map((source, row) => (
                <Box key={source.hash} x={0} y={y(row)} node={source} amount={source.in_usd} selected={selected === source.hash} onSelect={() => setSelected(source.hash)} />
              ))}
              {targets.map((target, row) => (
                <Box key={target.hash} x={RIGHT} y={y(row)} node={target} amount={target.out_usd} selected={selected === target.hash} onSelect={() => setSelected(target.hash)} />
              ))}
            </svg>
          </div>

          <div className="mt-4 grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,26rem)]">
            <table className="w-full max-w-2xl self-start text-left text-sm tabular-nums">
              <thead className="text-ink-2">
                <tr className="border-b border-rule">
                  {["Counterparty type", "Counterparties", "Received from", "Sent to"].map((heading, index) => (
                    <th key={heading} scope="col" className={`px-3 py-2 font-medium first:pl-0 ${index ? "text-right" : ""}`}>{heading}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {kinds.map(([kind, total]) => (
                  <tr key={kind} className="border-b border-rule">
                    <th scope="row" className="py-2 pr-3 font-normal">
                      <span aria-hidden="true" className="mr-2 inline-block h-3 w-1.5 rounded-sm align-middle" style={{ background: KIND[kind].color }} />
                      {KIND[kind].label}
                    </th>
                    <td className="px-3 text-right">{total.count}</td>
                    <td className="px-3 text-right">{usd(total.in_usd)} <span className="text-ink-2">({share(total.in_usd, into)})</span></td>
                    <td className="px-3 text-right">{usd(total.out_usd)} <span className="text-ink-2">({share(total.out_usd, out)})</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div aria-live="polite" className="text-sm">
              {node ? (
                <>
                  <p className="text-ink-2">{KIND[node.kind].label}</p>
                  <h4 className="text-base font-bold">{name(node)}</h4>
                  <p className="mt-1">{KIND[node.kind].text}</p>
                  <p className="mt-2 tabular-nums">
                    Received from it {usd(node.in_usd)}, sent to it {usd(node.out_usd)}, in {node.transfers} movements across {node.transactions}{" "}
                    transactions ({node.assets.join(", ")}).{node.unvalued > 0 && ` ${node.unvalued} movements had no price and are not valued.`}
                  </p>
                  <p className="mt-2">
                    <a href={`https://etherscan.io/address/${node.hash}`} target="_blank" rel="noreferrer" className="underline decoration-rule underline-offset-2 hover:decoration-ink">
                      {short(node.hash)}
                    </a>
                    {node.addresses > 1 && ` and ${node.addresses - 1} more addresses of the same organisation`}
                  </p>
                </>
              ) : (
                <p className="text-ink-2">Select a counterparty in the graph to see why it has its type.</p>
              )}
            </div>
          </div>
          <p className="mt-3 max-w-3xl text-sm text-ink-2">
            {graph.omitted.count > 0 && `${graph.omitted.count} smaller counterparties are not drawn (in ${usd(graph.omitted.in_usd)}, out ${usd(graph.omitted.out_usd)}) but are in the table. `}
            {graph.unvalued > 0 && `${graph.unvalued} movements had no price and are not valued. `}
            Unpriced tokens are left out as likely spam. A type describes the counterparty, not this wallet's owner, and a transfer to an
            exchange or a protocol shows where money went, not why.
          </p>
        </>
      )}
    </>
  );
}
