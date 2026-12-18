import { useEffect, useState } from "react";
import AnnotationEvidence, { labelName } from "./AnnotationEvidence.jsx";
import { fetchAdjudication, reviewHome, saveAdjudication } from "./api.js";

function Agreement({ round }) {
  const report = round.agreement;
  if (!report) return <p>Reviewers agreed on {round.agreements} cases.</p>;
  const matrix = report.confusion_matrix;
  const labels = Object.keys(matrix).filter(a => Object.keys(matrix).some(b => matrix[a][b] || matrix[b][a]));
  const format = value => typeof value === "number" ? value.toFixed(3) : "Undefined";
  const rate = report.paired_label_count ? (100 * report.initial_exact_agreement_rate).toFixed(1) + "%" : "—";
  const file = JSON.stringify({ round_id: round.round_id, basis: "initial submissions", ...report }, null, 2);
  return <section className="mt-5 rounded-lg border border-rule bg-surface p-4">
    <h2 className="font-bold">Independent reviewer agreement</h2>
    <p className="mt-1 text-sm">Both submissions are locked. These figures use the original labels before adjudication.</p>
    <dl className="my-4 grid gap-4 sm:grid-cols-3 tabular-nums">
      {[["Exact agreement", rate], ["Cohen’s κ", format(report.cohens_kappa)],
        ["Krippendorff’s α (nominal)", format(report.krippendorff_alpha_nominal)]].map(([title, value]) =>
        <div key={title}><dt className="text-sm text-ink-2">{title}</dt><dd className="text-2xl font-bold">{value}</dd></div>)}
    </dl>
    <p>{report.matched} of {report.paired_label_count} cases matched · {report.disagreements} initial disagreements</p>
    {report.undefined_reason && <p className="text-sm">Chance-adjusted scores are undefined. {report.undefined_reason}.</p>}
    {report.paired_label_count === 5 && <p className="text-sm text-ink-2">Each case changes exact agreement by 20 percentage points in this five-case round.</p>}
    <details className="my-3"><summary className="cursor-pointer">Compare labels</summary>
      <div className="overflow-x-auto"><table className="w-full text-sm"><caption>Reviewer A across rows and reviewer B across columns</caption>
        <thead><tr><th scope="col">A / B</th>{labels.map(b => <th scope="col" className="p-2" key={b}>{labelName(b)}</th>)}</tr></thead>
        <tbody>{labels.map(a => <tr key={a}><th scope="row" className="p-2 text-left">{labelName(a)}</th>
          {labels.map(b => <td key={b} className={"text-center " + (a === b ? "font-bold bg-black/5" : "")}>{matrix[a][b]}</td>)}</tr>)}</tbody>
      </table></div>
    </details>
    <a className="underline text-sm" download={`agreement-${round.round_id}.json`}
       href={"data:application/json;charset=utf-8," + encodeURIComponent(file)}>Download agreement report</a>
  </section>;
}

export default function AdjudicationPage() {
  const [round, setRound] = useState(null);
  const [index, setIndex] = useState(0);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);
  const [adjudicator, setAdjudicator] = useState("");

  useEffect(() => {
    fetchAdjudication().then((loaded) => {
      setRound(loaded);
      setIndex(Math.max(0, loaded.cases.findIndex((item) => !item.decision)));
    }).catch((failure) => setError(failure.message));
  }, []);

  const cases = round?.cases;
  const current = cases?.[index];
  const remaining = cases?.filter((item) => !item.decision).length;

  async function record(event) {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    setError(null);
    const form = new FormData(event.currentTarget);
    try {
      const decision = await saveAdjudication(round.round_id, current.id, form.get("label"), form.get("reason"), adjudicator, form.get("citation"));
      const updated = cases.map((item, i) => (i === index ? { ...item, decision } : item));
      setRound({ ...round, cases: updated });
    } catch (failure) {
      setError(failure.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="mx-auto max-w-4xl px-4 pb-16 pt-8 sm:px-8">
      <p className="text-sm text-ink-2"><a href={reviewHome()} className="underline underline-offset-2">Back to Crypto AI</a></p>
      <h1 className="mt-2 text-3xl font-bold tracking-tight">Intent-label adjudication</h1>
      {!!round && (
        <Agreement round={round} />
      )}
      {error && <p role="alert" className="mt-4 border-l-2 border-critical pl-3 text-sm">{error}</p>}
      {!round && !error && <p className="mt-6 text-ink-2">Loading disagreements</p>}
      {remaining === 0 && (
        <p className="mt-4" role="status">The reference labels are complete. Evaluation also requires eligible cases with exact pre-transaction state.</p>
      )}

      {current && (
        <>
          <div className="mt-6 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm tabular-nums">
            <span className="font-semibold">{remaining} of {cases.length} disagreements to resolve</span>
            <span className="text-ink-2">Case {index + 1}</span>
            <button type="button" onClick={() => setIndex(index - 1)} disabled={saving || index === 0} className="rounded-md border border-rule bg-surface px-3 py-1 disabled:opacity-40">Previous</button>
            <button type="button" onClick={() => setIndex(index + 1)} disabled={saving || index === cases.length - 1} className="rounded-md border border-rule bg-surface px-3 py-1 disabled:opacity-40">Next</button>
            <button type="button" onClick={() => setIndex(cases.findIndex((item) => !item.decision))} disabled={saving || remaining === 0} className="rounded-md border border-rule bg-surface px-3 py-1 disabled:opacity-40">First unresolved</button>
          </div>

          <AnnotationEvidence item={current} />

          <dl className="my-5 grid gap-4 sm:grid-cols-2">
            {Object.entries(current.initial).map(([reviewer, { label, evidence }]) => (
              <div key={reviewer} className="rounded-md border border-rule px-4 py-3">
                <dt className="text-sm text-ink-2">Reviewer {reviewer}</dt>
                <dd className="font-bold">{labelName(label)}</dd>
                {evidence && <dd className="text-sm text-ink-2">{evidence}</dd>}
              </div>
            ))}
          </dl>

          {current.decision ? (
            <section className="rounded-md border border-rule bg-surface px-4 py-3" aria-label="Recorded decision">
              <h2 className="font-bold">{labelName(current.decision.label)}</h2>
              <p>{current.decision.reason}</p>
              <p className="text-sm text-ink-2">Recorded by {current.decision.adjudicator}</p>
            </section>
          ) : (
            <form key={current.id} className="grid gap-3 rounded-md border border-rule bg-surface p-4" onSubmit={record}>
              <label className="grid gap-1 text-sm font-semibold">
                Reference label
                <select name="label" required defaultValue="" disabled={saving} className="rounded-md border border-rule bg-paper px-3 py-2 font-normal">
                  <option value="" disabled>Choose a label</option>
                  {round.classes.map((label) => <option key={label} value={label}>{labelName(label)}</option>)}
                </select>
              </label>
              <details className="text-sm">
                <summary className="cursor-pointer font-semibold">Label definitions</summary>
                <dl className="mt-2 grid gap-2">
                  {round.classes.map((label) => (
                    <div key={label}>
                      <dt className="font-semibold">{labelName(label)}</dt>
                      <dd className="text-ink-2">{round.codebook[label]}</dd>
                    </div>
                  ))}
                </dl>
              </details>
              <label className="grid gap-1 text-sm font-semibold">
                {current.entry_case?.distress_citations?.length > 0 && <span>Distress evidence citation <select name="citation"><option value="">Select if applicable</option>{current.entry_case.distress_citations.map(id => <option key={id}>{id}</option>)}</select></span>}
                Reason for the decision
                <textarea name="reason" rows={3} required disabled={saving} className="rounded-md border border-rule bg-paper px-3 py-2 font-normal" />
              </label>
              <label className="grid gap-1 text-sm font-semibold">
                Assigned adjudicator ID (must differ from both reviewers)
                <input value={adjudicator} onChange={(event) => setAdjudicator(event.target.value)} required disabled={saving} className="rounded-md border border-rule bg-paper px-3 py-2 font-normal" />
              </label>
              <button type="submit" disabled={saving} className="justify-self-start rounded-md bg-ink px-4 py-2 text-sm font-semibold text-surface disabled:opacity-50">Record final decision</button>
            </form>
          )}
        </>
      )}
    </div>
  );
}
