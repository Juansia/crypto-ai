import { useEffect, useState } from "react";
import { fetchIntentStudy } from "./api.js";
import AnnotationEvidence from "./AnnotationEvidence.jsx";
import { PILOT_EVIDENCE } from "./research.js";

// Names follow Table 5.2 of the thesis draft; each model adds one kind of evidence to the one before.
const MODELS = [
  ["M1", "Target transaction"],
  ["M2", "M1 + position state before it"],
  ["M3", "M2 + unordered history"],
  ["M4", "M3 + ordered history"],
  ["SHUFFLED", "M4 with the history order shuffled"],
];

const run_note = (run) => `${run.labelled} of ${run.confirmatory} confirmatory cases labelled. ${run.label_source}`;
const share = (part, whole) => (whole ? `${Math.round((100 * part) / whole)}%` : "");
const f1 = (value) => (value == null ? "Not estimated" : value.toFixed(3));
const signed = (value) => `${value < 0 ? "−" : "+"}${Math.abs(value).toFixed(3)}`;

function Card({ title, note, children }) {
  return (
    <div className="rounded-lg bg-surface px-5 py-5">
      <h3 className="text-base font-bold">{title}</h3>
      {note && <p className="mt-1 text-sm text-ink-2">{note}</p>}
      <div className="mt-4">{children}</div>
    </div>
  );
}

function Cohorts({ data }) {
  const { pilot, confirmatory } = data;
  const rows = [
    ["Cases (transaction and account)", pilot.cases, confirmatory.cases],
    ["Distinct accounts", pilot.accounts, confirmatory.accounts],
    ["With prior history", `${pilot.with_history} (${share(pilot.with_history, pilot.cases)})`,
      `${confirmatory.with_history} (${share(confirmatory.with_history, confirmatory.cases)})`],
    [`History at the ${data.history_cap}-transaction cap`, pilot.at_cap, confirmatory.at_cap],
    [`No history in the ${data.history_days} days before`, pilot.cases - pilot.with_history, confirmatory.cases - confirmatory.with_history],
    ["State flagged stale", pilot.stale, confirmatory.stale],
  ];
  return (
    <>
      <table className="w-full text-left text-sm tabular-nums">
        <thead className="text-ink-2">
          <tr className="border-b border-rule">
            <th scope="col" className="py-2 pr-3 font-medium" />
            <th scope="col" className="px-3 py-2 text-right font-medium">Pilot</th>
            <th scope="col" className="py-2 pl-3 text-right font-medium">Confirmatory</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, a, b]) => (
            <tr key={label} className="border-b border-rule">
              <th scope="row" className="py-2 pr-3 font-normal">{label}</th>
              <td className="px-3 text-right">{a}</td>
              <td className="pl-3 text-right">{b}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <dl className="mt-4 space-y-2 text-sm">
        <div>
          <dt className="text-ink-2">Confirmatory operations</dt>
          <dd className="tabular-nums">{Object.entries(confirmatory.strata).map(([kind, count]) => `${count} ${kind}`).join(", ")}</dd>
        </div>
        <div>
          <dt className="text-ink-2">Confirmatory split by month of 2024</dt>
          <dd className="tabular-nums">
            {confirmatory.split.train} train (Jan to Aug), {confirmatory.split.validation} validation (Sep to Oct), {confirmatory.split.test} test (Nov to Dec)
          </dd>
        </div>
      </dl>
      <p className="mt-4 border-l-2 border-series-1 pl-3 text-sm">
        {data.superseded > 0 && `An earlier cohort of ${data.superseded} cases, drawn without the draft's asset scope, is kept on file and used by nothing. `}
        Prior history went from 0 of 100 requests in the draft to {pilot.with_history} of {pilot.cases} pilot cases. The source is different:
        the collector reads Aave and Spark pool events from Ethereum RPC. The state collection status below records which observations
        have a verified transaction boundary.
      </p>
      {confirmatory.state_status && (
        <p className="mt-3 text-sm tabular-nums text-ink-2">
          State collection — {Object.entries(confirmatory.state_status)
            .map(([status, count]) => `${count} ${status.replaceAll("_", " ")}`).join(", ")}.
          The adjudicated evaluation uses cases with exact pre-transaction state.
        </p>
      )}
    </>
  );
}

function Scores({ evaluation }) {
  const done = evaluation?.status === "EVALUATED";
  // Exploratory estimates, not hypothesis tests: how much the score moved, and how uncertain that is.
  const hypotheses = done && [
    ["What prior history added", "M3 against M2", evaluation.history_gain],
    ["Ordering, including which transaction was latest", "M4 against the shuffled control", evaluation.order_gain],
    ["Ordering with at least two prior transactions", "M4 against the shuffled control", evaluation.order_gain_two_or_more],
    ["Earlier ordering with the latest transaction fixed", "At least three prior transactions", evaluation.earlier_order_gain],
    ["Pre-state gain", "M2 against M1", evaluation.state_gain],
    ["Ordered slots gain", "M4 against M3", evaluation.ordered_slots_gain],
    ["History model against rules", "M3 against RULES", evaluation.history_model_vs_rules],
  ].filter(([, , result]) => result?.difference != null);
  return (
    <>
      <table className="mt-4 w-full text-left text-sm tabular-nums">
        <thead className="text-ink-2">
          <tr className="border-b border-rule">
            <th scope="col" className="py-2 pr-3 font-medium">Model</th>
            <th scope="col" className="py-2 pl-3 text-right font-medium">Macro-F1 on the test months</th>
          </tr>
        </thead>
        <tbody>
          {MODELS.map(([key, label]) => (
            <tr key={key} className="border-b border-rule">
              <th scope="row" className="py-2 pr-3 font-normal">
                <span className="font-semibold">{key === "SHUFFLED" ? "Control" : key}</span> <span className="text-ink-2">{key === "M4" && evaluation && !evaluation.feature_version ? "M2 + ordered history" : label}</span>
              </th>
              <td className={`pl-3 text-right ${done ? "" : "text-ink-3"}`}>{f1(done ? evaluation.macro_f1[key] : null)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {done ? (
        <dl className="mt-4 space-y-2 text-sm tabular-nums">
          {hypotheses.map(([name, comparison, result]) => (
            <div key={name}>
              <dt className="font-semibold">{name} <span className="font-normal text-ink-2">({comparison})</span></dt>
              <dd>
                {signed(result.difference)} macro-F1, plausible range {signed(result.interval_95[0])} to {signed(result.interval_95[1])}
                {" "}(95% bootstrap over {result.seed_differences ? "accounts and permutation seeds" : "accounts"}).
              </dd>
            </div>
          ))}
          <p className="text-ink-2">Trained on {evaluation.train} cases, tested on {evaluation.test} cases from {evaluation.test_accounts} accounts.</p>
        </dl>
      ) : (
        <p className="mt-4 text-sm text-ink-2">
          {evaluation?.blocked_by?.join(" ") ?? "The evaluation has not been run."}
        </p>
      )}
      {evaluation?.unseen_accounts && (
        <details className="mt-5 border-t border-rule pt-4">
          <summary className="cursor-pointer text-sm font-semibold">Separate test on unseen accounts</summary>
          <p className="mt-2 text-sm text-ink-2">
            November–December accounts absent from all January–October observations, including earlier cases without labels.
            The same fitted models are scored on this subset. These comparisons are exploratory.
          </p>
          <p className="mt-2 text-sm tabular-nums">
            {evaluation.unseen_accounts.test} cases from {evaluation.unseen_accounts.test_accounts} unseen accounts.
            {" "}{evaluation.unseen_accounts.excluded_cases} test cases excluded because the account appeared earlier.
          </p>
          <Scores evaluation={{ ...evaluation.unseen_accounts, train: evaluation.train }} />
        </details>
      )}
    </>
  );
}

function Classification({ data }) {
  const evaluation = data.evaluation;
  const annotation = data.annotation ?? evaluation?.annotation;
  return (
    <>
      {annotation && annotation.status !== "NO_ROUND" ? (
        <p className="text-sm tabular-nums">
          Current review round — {annotation.status.replaceAll("_", " ").toLowerCase()}.
          {" "}Reviewer A {annotation.counts?.A ?? 0} labels, reviewer B {annotation.counts?.B ?? 0} labels.
          {annotation.pending != null && ` ${annotation.pending} disagreements awaiting adjudication.`}
          {` ${data.confirmatory.state_status?.exact ?? 0} cases have exact pre-transaction state.`}
        </p>
      ) : (
        <p className="text-sm tabular-nums text-ink-2">
          Legacy label sheets — reviewer A {data.labels.A} of {data.label_rows}, reviewer B {data.labels.B} of {data.label_rows}.
          A new annotation round records independent submissions and adjudication for the updated evaluation.
        </p>
      )}
      {evaluation?.agreement && (
        <p className="mt-2 text-sm tabular-nums">
          Initial agreement {Math.round(evaluation.agreement.raw * 100)}%, Cohen's kappa {evaluation.agreement.cohens_kappa?.toFixed(2) ?? "n/a"}.
        </p>
      )}
      <p className="mt-2 text-sm">
        {["A", "B"].map((reviewer) => (
          <a key={reviewer} href={`#label-${reviewer}`} className="mr-3 font-semibold underline decoration-rule underline-offset-2 hover:decoration-ink">
            Reviewer {reviewer}
          </a>
        ))}
        <a href="#adjudicate" className="font-semibold underline decoration-rule underline-offset-2 hover:decoration-ink">
          Adjudication
        </a>
      </p>
      <Scores evaluation={evaluation} />
    </>
  );
}

function Panel({ run }) {
  const agreement = run.agreement;
  const title = (pair) => pair.split("-").map((name) => run.annotators[name].split(" (")[0]).join(" and ");
  const classes = Object.entries(run.classes ?? {});
  return (
    <div className="grid gap-x-10 gap-y-6 lg:grid-cols-2">
      <div>
        <h4 className="text-sm font-bold">Agreement between the annotators</h4>
        <p className="mt-1 text-sm tabular-nums text-ink-2">
          Labelled: {Object.entries(run.labelled).map(([name, count]) => `${run.annotators[name]} ${count} of ${run.confirmatory}`).join("; ")}.
        </p>
        {agreement ? (
          <>
            <table className="mt-3 w-full text-left text-sm tabular-nums">
              <thead className="text-ink-2">
                <tr className="border-b border-rule">
                  <th scope="col" className="py-2 pr-3 font-medium">Pair</th>
                  <th scope="col" className="px-3 py-2 text-right font-medium">Same label</th>
                  <th scope="col" className="py-2 pl-3 text-right font-medium">Cohen's kappa</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(agreement.pairs).map(([pair, value]) => (
                  <tr key={pair} className="border-b border-rule">
                    <th scope="row" className="py-2 pr-3 font-normal">{title(pair)}</th>
                    <td className="px-3 text-right">{Math.round(value.raw * 100)}%</td>
                    <td className="pl-3 text-right">{value.cohens_kappa?.toFixed(2) ?? "n/a"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-3 text-sm tabular-nums">
              All 3 agree on {agreement.all_agree} of {agreement.cases} cases, 2 agree on {agreement.two_agree}, none agree on{" "}
              {agreement.none_agree}. Fleiss' kappa {agreement.fleiss_kappa?.toFixed(2) ?? "n/a"}.
            </p>
            <p className="mt-2 text-sm text-ink-2">
              The two AI models may share mistakes, so their agreement with each other counts for less than their agreement with the human.
            </p>
          </>
        ) : (
          <p className="mt-3 text-sm text-ink-2">{run.blocked_by?.join(" ")}</p>
        )}
        {classes.length > 0 && (
          <dl className="mt-4 space-y-1 text-sm tabular-nums">
            <dt className="text-ink-2">Reference labels by split</dt>
            {classes.map(([part, counts]) => (
              <dd key={part}>
                <span className="capitalize">{part}</span>: {Object.entries(counts).map(([label, count]) => `${count} ${label.toLowerCase().replaceAll("_", " ")}`).join(", ")}
              </dd>
            ))}
          </dl>
        )}
      </div>
      <div>
        <h4 className="text-sm font-bold">Classification</h4>
        <Scores evaluation={run} />
      </div>
      {run.disagreement && <Disagreement run={run} />}
      {run.by_group && <Reliability run={run} />}
    </div>
  );
}

const pretty = (label) => label.toLowerCase().replaceAll("_", " ");

function Disagreement({ run }) {
  const { per_class: perClass, per_operation: perOperation, clashes } = run.disagreement;
  const short = (name) => run.annotators[name].split(" (")[0];
  return (
    <div>
      <h4 className="text-sm font-bold">Where the annotators disagree</h4>
      <table className="mt-3 w-full text-left text-sm tabular-nums">
        <thead className="text-ink-2">
          <tr className="border-b border-rule">
            <th scope="col" className="py-2 pr-3 font-medium">Label</th>
            {Object.keys(run.annotators).map((name) => <th key={name} scope="col" className="px-3 py-2 text-right font-medium">{short(name)}</th>)}
            <th scope="col" className="py-2 pl-3 text-right font-medium">All 3 chose it</th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(perClass).map(([label, row]) => (
            <tr key={label} className="border-b border-rule">
              <th scope="row" className="py-2 pr-3 font-normal capitalize">{pretty(label)}</th>
              {Object.keys(run.annotators).map((name) => <td key={name} className="px-3 text-right">{row.by[name]}</td>)}
              <td className="pl-3 text-right">{row.chosen_by_all} of {row.chosen_by_any}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-3 text-sm tabular-nums">
        Full agreement by operation: {Object.entries(perOperation).map(([kind, row]) => `${kind} ${row.all_agree} of ${row.cases}`).join(", ")}.
      </p>
      <dl className="mt-3 space-y-1 text-sm tabular-nums">
        <dt className="text-ink-2">Most common clashes</dt>
        {Object.entries(clashes).filter(([, list]) => list.length > 0).map(([pair, list]) => {
          const [first, second] = pair.split("-");
          return (
            <dd key={pair}>
              {list.slice(0, 3).map((clash) => `${clash.cases} cases: ${short(first)} ${pretty(clash.first)}, ${short(second)} ${pretty(clash.second)}`).join("; ")}.
            </dd>
          );
        })}
      </dl>
    </div>
  );
}

function Reliability({ run }) {
  const shown = ["M2", "M3", "M4"];
  return (
    <div>
      <h4 className="text-sm font-bold">Where the models are right, by kind of case</h4>
      <table className="mt-3 w-full text-left text-sm tabular-nums">
        <thead className="text-ink-2">
          <tr className="border-b border-rule">
            <th scope="col" className="py-2 pr-3 font-medium">Test cases</th>
            {shown.map((model) => <th key={model} scope="col" className="px-3 py-2 text-right font-medium last:pr-0">{model} correct</th>)}
          </tr>
        </thead>
        <tbody>
          {Object.values(run.by_group).flatMap((sides) => Object.entries(sides)).map(([side, row]) => (
            <tr key={side} className="border-b border-rule">
              <th scope="row" className="py-2 pr-3 font-normal capitalize">{side} <span className="text-ink-2 normal-case">({row.cases})</span></th>
              {shown.map((model) => <td key={model} className="px-3 text-right last:pr-0">{row.correct[model]} of {row.cases}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-3 text-sm text-ink-2">
        Counts of correct predictions on the {run.test} test cases. The groups are small, so a difference of 1 or 2 cases is not a finding.
      </p>
    </div>
  );
}

function Provisional({ run }) {
  const classes = Object.entries(run.classes ?? {});
  return (
    <>
      <p className="border-l-2 border-warning pl-3 text-sm">
        These labels were written by an AI assistant, not by the two human reviewers the thesis requires. The scores show that the
        pipeline runs end to end. They are not the thesis result and must not be reported as one.
      </p>
      <Scores evaluation={run} />
      {classes.length > 0 && (
        <dl className="mt-4 space-y-1 text-sm tabular-nums">
          <dt className="text-ink-2">AI labels by split</dt>
          {classes.map(([part, counts]) => (
            <dd key={part}>
              <span className="capitalize">{part}</span>: {Object.entries(counts).map(([label, count]) => `${count} ${label.toLowerCase()}`).join(", ")}
            </dd>
          ))}
        </dl>
      )}
    </>
  );
}

function StudyCases({ cases, market, account, scope, onScope, onMarket, onWallet }) {
  const [selectedId, setSelectedId] = useState("");
  const matching = cases.filter((item) => {
    if (scope === "market") return item.markets.includes(market);
    if (scope === "wallet") return item.account.toLowerCase() === account?.toLowerCase();
    return true;
  });
  const item = matching.find((row) => row.id === selectedId) ?? matching[0];
  return (
    <Card title="Explore the 2024 cases" note="Each case pairs a target transaction with the affected account. Open its wallet or market chart for current data.">
      <label className="mr-4 text-sm">Show cases
        <select className="ml-2 border border-rule" value={scope} onChange={(e) => onScope(e.target.value)}>
          <option value="all">All confirmatory cases with target events</option>
          <option value="market">Target involves {market}</option>
          {account && <option value="wallet">Account {account.slice(0, 8)}…{account.slice(-4)}</option>}
        </select>
      </label>
      <span className="text-sm">{matching.length} matching cases</span>
      {item && <>
        <label className="mt-3 block text-sm">Historical case
          <select className="ml-2 max-w-full border border-rule" value={item.id} onChange={(e) => setSelectedId(e.target.value)}>
            {matching.map((row) => <option key={row.id} value={row.id}>{row.time_utc} UTC · {row.id.split("_")[0]}</option>)}
          </select>
        </label>
        <AnnotationEvidence item={item} />
        <div className="mt-3 flex flex-wrap gap-4 text-sm underline">
          <a href={item.transaction} target="_blank" rel="noreferrer">View historical transaction</a>
          <button onClick={() => onWallet(item.account)}>Look up this wallet today</button>
          {item.markets.map((symbol) => <button key={symbol} onClick={() => onMarket(symbol)}>Open {symbol} market chart</button>)}
        </div>
      </>}
    </Card>
  );
}

export default function ThesisExperiment(props) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetchIntentStudy().then(setData).catch((failure) => setError(failure.message));
  }, []);

  const done = data?.evaluation?.status === "EVALUATED";

  return (
    <section className="mt-12">
      <h2 className="mb-1 text-base font-bold">Thesis experiment: Aave intent study</h2>
      <p className="max-w-3xl text-sm text-ink-2">
        Does an account's earlier Aave history help classify leveraging and deleveraging? This is the experiment from chapters 4 and 5 of the
        thesis working draft of 3 November 2026, rebuilt on this terminal's on-chain reader. Every figure below is read from the saved
        experiment files. Scoped target events cover USDC borrowing and repayment and WETH or wstETH supply and withdrawal.
      </p>
      {data && !done && (
        <p className="mt-3 max-w-3xl border-l-2 border-warning pl-3 text-sm">
          {data.panel?.status === "EVALUATED"
            ? "The saved panel result is exploratory. The updated evaluation requires exact pre-transaction state and two submitted reviews with adjudication."
            : "The updated evaluation becomes available after exact state collection, independent review submissions and adjudication."}
        </p>
      )}
      {data?.panel && (
        <div className="mt-4">
          <Card title="Result with 3 annotators: one human, two AI models" note={data.panel.label_source ?? "Historical run using the majority vote of one human and two AI annotators."}>
            <Panel run={data.panel} />
          </Card>
        </div>
      )}
      {error && <p role="alert" className="mt-3 border-l-2 border-critical pl-3 text-sm">The experiment results could not be loaded. {error}</p>}
      <div id="study-cases" className="mt-4">
        {data ? <StudyCases cases={data.cases} {...props} /> : <p>{error ?? "Loading historical cases…"}</p>}
      </div>

      <div className="mt-4 grid gap-4 xl:grid-cols-3">
        <Card title="Pilot as recorded in the draft" note="Table 5.1 of the draft, 3 November 2026.">
          <table className="w-full text-left text-sm">
            <tbody>
              {PILOT_EVIDENCE.map(([item, result, reading]) => (
                <tr key={item} className="border-b border-rule align-top">
                  <th scope="row" className="py-2 pr-3 font-normal">
                    {item}
                    <span className="block text-ink-2">{reading}</span>
                  </th>
                  <td className="py-2 pl-3 text-right font-semibold tabular-nums">{result}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>

        <Card title="Collected in this project" note="The 108 pilot cases again, plus a confirmatory cohort of 2024 limited to the draft's assets and balanced by operation (pilot cases never enter the test).">
          {data ? <Cohorts data={data} /> : <p className="text-sm text-ink-3">{error ? "No data." : "Loading"}</p>}
        </Card>

        <Card title="Independent review and adjudication" note="Two initial reviews followed by recorded resolutions. Evaluation reports both the temporal test and a subset of unseen accounts.">
          {data ? <Classification data={data} /> : <p className="text-sm text-ink-3">{error ? "No data." : "Loading"}</p>}
        </Card>
      </div>
      {data?.provisional && (
        <div className="mt-4 max-w-3xl">
          <Card title="Provisional run on AI labels" note={run_note(data.provisional)}>
            <Provisional run={data.provisional} />
          </Card>
        </div>
      )}
    </section>
  );
}
