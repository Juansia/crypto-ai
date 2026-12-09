import { CATEGORIES, EDGES, NODES, QUESTION_PIPELINES } from "./research.js";
import TokenUsage from "./TokenUsage.jsx";

const WIDTH = 250, HEIGHT = 36, ROW = 46, COLUMN = 310, TOP = 34;

const BY_ID = Object.fromEntries(NODES.map((node) => [node.id, node]));
const PLACE = {};
CATEGORIES.forEach((category, column) => {
  NODES.filter((node) => node.category === category.id).forEach((node, row) => {
    PLACE[node.id] = { x: column * COLUMN, y: TOP + row * ROW, column };
  });
});
const ROWS = Math.max(...CATEGORIES.map((category) => NODES.filter((node) => node.category === category.id).length));
const VIEW = [CATEGORIES.length * COLUMN - (COLUMN - WIDTH), TOP + ROWS * ROW];

function path(from, to) {
  const a = PLACE[from], b = PLACE[to];
  const ay = a.y + HEIGHT / 2, by = b.y + HEIGHT / 2;
  if (a.column === b.column) return `M${a.x},${ay} C${a.x - 34},${ay} ${b.x - 34},${by} ${b.x},${by}`;
  const [ax, bx] = a.column < b.column ? [a.x + WIDTH, b.x] : [a.x, b.x + WIDTH];
  const mid = (ax + bx) / 2;
  return `M${ax},${ay} C${mid},${ay} ${mid},${by} ${bx},${by}`;
}

function QuestionPipeline({ question, run }) {
  const { steps, evaluations, pilotFinding } = QUESTION_PIPELINES[question.id];
  const { symbol, route, market, selection, cases, cohort, result } = run;
  return <section aria-label={question.label + " pipeline"} className="mt-4 rounded-lg border border-rule bg-surface p-4 sm:p-6">
    <h3 className="text-xl font-bold">{question.label}</h3>
    <p className="mt-1 max-w-3xl">{question.text}</p>
    <ol aria-label="Pipeline steps" className={`mt-5 grid gap-4 sm:grid-cols-2 ${steps.length === 3 ? "lg:grid-cols-3" : "xl:grid-cols-4"}`}>
      {steps.map(({ title, text, target }, index) => <li key={title} className="border-t-2 border-accent pt-3">
        <a className="font-bold underline decoration-rule underline-offset-4" href={"#" + target}>{index + 1}. {title}</a>
        <p className="mt-2 text-sm leading-relaxed text-ink-2">{text}</p>
      </li>)}
    </ol>
    <div className="mt-5 grid gap-4 border-t border-rule pt-4 lg:grid-cols-[2fr_1fr]">
      <div>
        <h4 className="font-bold">Five-coin pilot · 25 November 2026</h4>
        <p className="mb-4 mt-2 text-sm">{pilotFinding}</p>
        <h4 className="font-bold">Proposed thesis evaluation</h4>
        {evaluations.map(id => <p className="mt-2 text-sm" key={id}><strong>{BY_ID[id].label}. </strong>{BY_ID[id].text}</p>)}
      </div>
      <div className="rounded-md bg-paper p-4 text-sm">
        <h4 className="font-bold">{symbol} · Evidence in this session</h4>
        <p className="mt-1 text-ink-2">{route}</p>
        {question.id === "rq1" && <>
          <p className="mt-2">Market snapshot · {market?.as_of ?? "Awaiting a timestamped snapshot"}</p>
          <TokenUsage usage={market?.token_usage} />
          <p>Linked accounts · {selection ? cases.length + " / 5" : "Awaiting case discovery"}</p>
        </>}
        {question.id === "rq2" && <>
          <p className="mt-2">Frozen cohort · {cohort ? cohort.slice(0, 8) : "None selected"}</p>
          <p>Cases with exact positions and final reviews · {result ? result.reviewed_cases + " / 5" : "Awaiting a completed run"}</p>
          {result && (result.missing.length
            ? <ul className="mt-2 list-disc pl-5">{result.missing.map(reason => <li key={reason}>{reason}</li>)}</ul>
            : <p className="mt-2">All required scoring inputs are available.</p>)}
        </>}
        {question.id === "rq3" && (result ? <>
          <p className="mt-2">{result.decision} · {result.score == null ? "Score withheld" : result.score + "% readiness"}</p>
          <p>A {result.market_points ?? "unavailable"}/50 · B {result.wallet_points ?? "unavailable"}/30 · C {result.coverage_points}/20</p>
          <p className="mt-1 break-words">Decision time · {result.decision_at}</p>
        </> : <p className="mt-2">Run A → B → C to obtain a decision and its replay file.</p>)}
      </div>
    </div>
  </section>;
}

export default function ResearchMap({ selected, setSelected, run }) {
  const node = BY_ID[selected];
  const links = EDGES.filter(([from, , to]) => from === selected || to === selected);
  const near = new Set(links.flatMap(([from, , to]) => [from, to]));
  const color = (id) => CATEGORIES.find((category) => category.id === BY_ID[id].category).color;

  return (
    <section id="thesis-research-map" className="mt-12">
      <h2 className="mb-1 text-base font-bold">Thesis research map</h2>
      <p className="max-w-3xl text-sm text-ink-2">
        Information Resource Management · Data Analytics
      </p>
      <div className="mt-4 max-w-3xl border-l-4 border-accent pl-4">
        <h3 className="text-lg font-bold">Thesis contribution · The Stage A AI research assistant</h3>
        <p className="mt-1">This thesis contributes the design and implementation of a research assistant that turns market feeds into a research note an analyst can audit. It uses an existing language model. The project defines the evidence each role receives, how the bull and bear challenge a claim, and how numerical checks flag unsupported figures before the risk manager issues a verdict.</p>
      </div>
      <p className="mt-3 max-w-3xl text-lg font-semibold">
        {BY_ID.rq.text}
      </p>
      <p className="mt-2 max-w-3xl text-sm text-ink-2">
        Choose a research question to follow its steps. Each linked step opens the corresponding part of the dashboard.
      </p>
      <nav aria-label="Research question pipelines" className="mt-4 flex flex-wrap gap-2">
        {Object.keys(QUESTION_PIPELINES).map(id => <button key={id} type="button" aria-pressed={selected === id}
          onClick={() => setSelected(id)}
          className={`rounded-md border border-rule px-3 py-2 text-sm font-semibold ${selected === id ? "bg-ink text-surface" : "bg-surface"}`}>
          {BY_ID[id].label}
        </button>)}
      </nav>
      {QUESTION_PIPELINES[selected] && <QuestionPipeline question={node} run={run} />}

      <div className="mt-4 overflow-x-auto rounded-lg bg-surface p-4">
        <svg viewBox={`-40 0 ${VIEW[0] + 44} ${VIEW[1]}`} className="min-w-[60rem] font-sans" role="group" aria-label="Research map">
          {CATEGORIES.map((category, column) => (
            <text key={category.id} x={column * COLUMN} y={16} className="fill-ink text-[13px] font-bold">{category.label}</text>
          ))}
          {EDGES.map(([from, , to]) => {
            const active = from === selected || to === selected;
            return <path key={from + to} d={path(from, to)} fill="none" className={active ? "stroke-ink" : "stroke-rule"} strokeWidth={active ? 2 : 1} />;
          })}
          {NODES.map(({ id, label }) => {
            const { x, y } = PLACE[id];
            return (
              <g
                key={id}
                role="button"
                tabIndex={0}
                aria-pressed={id === selected}
                onClick={() => setSelected(id)}
                onKeyDown={(event) => (event.key === "Enter" || event.key === " ") && (event.preventDefault(), setSelected(id))}
                opacity={near.has(id) || id === selected ? 1 : 0.4}
                className="cursor-pointer"
              >
                <rect x={x} y={y} width={WIDTH} height={HEIGHT} rx={5} className={id === selected ? "fill-paper stroke-ink" : "fill-surface stroke-rule"} strokeWidth={id === selected ? 2 : 1} />
                <rect x={x} y={y} width={5} height={HEIGHT} rx={2} fill={color(id)} />
                <text x={x + 14} y={y + HEIGHT / 2 + 4.5} className="fill-ink text-[13px] font-medium">{label}</text>
              </g>
            );
          })}
        </svg>
      </div>

      <div className="mt-4 grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,24rem)]" aria-live="polite">
        {!QUESTION_PIPELINES[selected] && <div>
          <p className="text-sm text-ink-2">{CATEGORIES.find((category) => category.id === node.category).label}</p>
          <h3 className="text-lg font-bold">{node.label}</h3>
          <p className="mt-1 max-w-3xl">{selected === "rq"
            ? "Evaluate the assistant’s notes at the level of individual claims. Then follow its market verdict into the five-coin workflow, where wallet risk and reviewed transactions contribute separate evidence to the paper-entry score."
            : node.text}</p>
        </div>}
        <div>
          <h3 className="mb-2 text-sm font-bold">Connections</h3>
          <ul className="space-y-1.5 text-sm">
            {links.map(([from, relation, to]) => {
              const other = from === selected ? to : from;
              const button = (
                <button type="button" onClick={() => setSelected(other)} className="underline decoration-rule underline-offset-2 hover:decoration-ink">
                  {BY_ID[other].label}
                </button>
              );
              return <li key={from + to}>{from === selected ? <>{node.label} {relation} {button}</> : <>{button} {relation} {node.label}</>}</li>;
            })}
          </ul>
        </div>
      </div>
    </section>
  );
}
