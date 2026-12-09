// The interactive map links each research question to an observable part of the terminal.
export const CATEGORIES = [
  { id: "question", label: "Research questions", color: "var(--color-series-1)" },
  { id: "pipeline", label: "Five-coin workflow", color: "var(--color-series-2)" },
  { id: "control", label: "Evidence management", color: "var(--color-series-3)" },
  { id: "evaluation", label: "Proposed evaluation", color: "var(--color-ink-2)" },
];

export const NODES = [
  { id: "rq", category: "question", label: "Main research question",
    text: "How well can an AI research assistant explain a coin’s market conditions from traceable evidence, and how can an analyst follow its verdict through to a paper-entry decision?" },
  { id: "rq1", category: "question", label: "RQ1 · Tracing research evidence",
    text: "For each coin, how reliably can an analyst trace market claims and lending records to their sources, and how does a shorter Stage A debate affect claim support and token use?" },
  { id: "rq2", category: "question", label: "RQ2 · Evidence quality",
    text: "Which information gaps most often prevent a score, and how consistently do independent reviewers interpret the same historical evidence?" },
  { id: "rq3", category: "question", label: "RQ3 · Decision reproducibility",
    text: "Can a second analyst reproduce the percentage, Enter or Wait decision, and reason for withholding a score from the same timestamped inputs?" },

  { id: "coin", category: "pipeline", label: "Choose coin and record time",
    text: "The unit of analysis is one decision run for ETH, SOL, HYPE, AAVE or UNI. Record the coin, decision time and lending market. Each historical case identifies an affected account and a transaction." },
  { id: "a", category: "pipeline", label: "A · AI market research assistant",
    text: "The assistant structures a timestamped snapshot for four specialist roles. Bull and bear roles challenge each other over two rounds. Code checks numerical claims before later roles receive them. The risk manager weighs the arguments against the snapshot and the computed price levels. Approve earns 50 points, Reduce 35 and Reject 0." },
  { id: "b", category: "pipeline", label: "B · Wallet risk",
    text: "Select five distinct accounts from transactions involving the coin’s reserve. Read each account’s current risk within the selected lending market. A low risk reading or verified zero debt earns 6 points per account, up to 30." },
  { id: "c", category: "pipeline", label: "C · Historical case review",
    text: "Use the same five transaction–account pairs. Each case earns 4 points when the position immediately before the transaction is available and an independent label is finalized. These 20 possible points measure review coverage." },
  { id: "decision", category: "pipeline", label: "Paper-entry decision",
    text: "With a verdict, valid price levels, five usable wallet reads and at least one qualifying reviewed case, add A, B and C. Enter at 80 points or more and Wait below 80. Missing required information produces Wait with the score withheld." },

  { id: "keys", category: "control", label: "Record linkage and provenance",
    text: "Match ETH (WETH), AAVE and UNI to their respective Ethereum Aave V3 reserves, SOL to wrapped SOL on Kamino, and HYPE to WHYPE on HyperLend. Carry the network, reserve, transaction ID, affected account and event time through the workflow." },
  { id: "time", category: "control", label: "Time and protocol scope",
    text: "Keep the market snapshot time, current wallet observation and historical transaction date distinct. Ethereum uses 2024 cases. Solana and HyperEVM have their own collection windows and risk definitions. Report coverage by coin and protocol." },
  { id: "review", category: "control", label: "Frozen evidence and review",
    text: "Freeze the five historical cases so both reviewers receive the same evidence. Preserve their separate submissions and record how disagreements are resolved. A change to the transaction-boundary evidence requires a new review cohort." },
  { id: "rules", category: "control", label: "Score and missing-data rules",
    text: "Distinguish a measured zero from an unavailable value. A verified high-risk wallet earns zero points. An unreadable wallet prevents a score. Preserve the component points, missing-input reasons and decision threshold for the audit." },

  { id: "coverage", category: "evaluation", label: "Linkage coverage",
    text: "Schedule observations for all five coins. For each coin, report runs yielding five distinct, reserve-matched accounts divided by attempted runs. Audit a sample against source transactions and identify any account or reserve mismatches." },
  { id: "quality", category: "evaluation", label: "Completeness and agreement",
    text: "Report missing verdicts, wallet reads, exact positions and finalized reviews with their denominators. For cases independently labeled by both reviewers, report the fraction agreeing before adjudication and examine the disputed labels." },
  { id: "replay", category: "evaluation", label: "Replay of paper decisions",
    text: "Retain the timestamped A, B and C inputs for sampled runs. Have a second analyst apply the published rule and compare the component points, total, decision and missing-input reasons. Report exact matches out of attempted replays, including withheld scores." },
  { id: "ai_audit", category: "evaluation", label: "Market research note audit",
    text: "Generate paired notes with the combined and economy profiles using the same question, snapshot and model. Have reviewers who cannot see the profile check each factual claim against the snapshot, including its timeframe and units. Report supported claims out of all audited factual claims, and provider-reported input and output tokens per note. Record failed runs and missing token counts separately." },
  { id: "aave", category: "evaluation", label: "Ethereum intent sub-study",
    text: "Within the separate 2024 Ethereum study, compare target events, pre-transaction state and prior history. Compare ordered history with its shuffled control using held-out macro-F1. This evaluates intent classification within that study population." },
];

export const EDGES = [
  ["rq", "is investigated through", "rq1"], ["rq", "is investigated through", "rq2"], ["rq", "is investigated through", "rq3"],
  ["rq1", "examines", "a"], ["rq1", "is evaluated through", "ai_audit"], ["rq1", "is evaluated through", "coverage"],
  ["a", "produces the notes for", "ai_audit"],
  ["rq1", "starts with", "coin"], ["rq1", "examines", "keys"],
  ["rq2", "examines", "review"], ["rq2", "is evaluated through", "quality"],
  ["rq3", "examines", "decision"], ["rq3", "is evaluated through", "replay"],
  ["coin", "selects the asset for", "a"], ["a", "passes the selected asset to", "b"],
  ["b", "supplies the five case identifiers for", "c"], ["c", "contributes historical coverage to", "decision"],
  ["a", "supplies the market verdict for", "decision"], ["b", "supplies wallet risk for", "decision"],
  ["b", "uses", "keys"], ["a", "records its observation under", "time"], ["c", "uses", "review"],
  ["decision", "applies", "rules"], ["keys", "can be audited through", "coverage"],
  ["time", "defines the comparison groups for", "coverage"], ["review", "can be assessed through", "quality"],
  ["rules", "are checked by", "replay"], ["c", "shares its review method with", "aave"],
];

export const QUESTION_PIPELINES = {
  rq1: {
    pilotFinding: "A second automated chain read matched all 25 selected transaction–account pairs. A separate replay of 34 archived debates used 52.96% fewer input WordPieces with the economy profile. No fresh notes were generated in the pilot, so the effect on claim support remains unmeasured.",
    steps: [
      { title: "Build the coin’s snapshot", text: "Combine CoinPaprika prices, Hyperliquid candles and funding, DefiLlama metrics, Alternative.me sentiment and available CoinDesk headlines. Compute daily and four-hour indicators and record the observation time.", target: "market" },
      { title: "Trace a market claim", text: "Four specialist views feed the bull and bear openings and rebuttals. Numerical checks flag unsupported figures. The risk manager checks the arguments against the snapshot and issues the Stage A verdict.", target: "entry-A" },
      { title: "Trace a lending record", text: "For the same coin, match the network and reserve on Aave V3, Kamino or HyperLend. Retain up to five distinct accounts. Inspect the case ID, account, transaction and event time against the source record.", target: "entry-B" },
    ],
    evaluations: ["ai_audit", "coverage"],
  },
  rq2: {
    pilotFinding: "All 25 wallet reads were usable. Only five cases had an exact pre-transaction position, all on HYPE. None had a finalized review at the observation time, so initial reviewer agreement remains unmeasured.",
    steps: [
      { title: "Identify missing inputs", text: "Read the market verdict and daily levels, then inspect usable wallet reads. At Stage C check whether each linked account has both an exact pre-transaction position and a final review.", target: "entry-decision" },
      { title: "Freeze the five cases", text: "Use Inspect lending cases, then Freeze five cases for review. The cohort ID identifies the transaction–account evidence shared by both reviewers.", target: "entry-C" },
      { title: "Collect independent labels", text: "Reviewer A and Reviewer B open their own review pages from the frozen cohort. Each assigns an intent label, records the supporting evidence and submits the round.", target: "entry-C" },
      { title: "Resolve disputed labels", text: "After both submissions, the adjudication page shows the initial agreements and disputed cases. The adjudicator records a final label and reason for each disagreement.", target: "entry-C" },
    ],
    evaluations: ["quality"],
  },
  rq3: {
    pilotFinding: "Applying the rule offline returned Wait with the score withheld for all five coins. Each run lacked a completed market verdict and a qualifying reviewed case. Five blinded packets were prepared. Independent replay accuracy remains unmeasured.",
    steps: [
      { title: "Prepare a blinded replay packet", text: "Export the run and retain the complete JSON for the coordinator. Give the second analyst the inputs and scoring rules. Conceal the recorded component points, total, decision and withholding reasons until the analyst submits a response.", target: "entry-decision" },
      { title: "Check scoring eligibility", text: "A second analyst uses the saved inputs. Check for a verdict, a positive daily stop below entry and a target above entry, five linked accounts with usable risk reads, and at least one exact position with a final review.", target: "entry-decision" },
      { title: "Recalculate the points", text: "A awards 50 for Approve, 35 for Reduce or 0 for Reject. B adds 6 per low-risk or verified debt-free account. C adds 4 per case with an exact position and a final review.", target: "entry-decision" },
      { title: "Compare with the saved decision", text: "For eligible runs, sum A, B and C. Enter at 80 or above and Wait below 80. For ineligible runs, compare Wait, the withheld score and the missing-input reasons against the export.", target: "entry-decision" },
    ],
    evaluations: ["replay"],
  },
};

// Table 5.1 of the draft: what the extraction pilot recorded (3 November 2026), with the draft's own reading.
export const PILOT_EVIDENCE = [
  ["Selected transactions", "100", "Real extraction pilot; financial eligibility pending"],
  ["Distinct affected accounts", "88", "Investor identities unresolved"],
  ["Account and reserve event-flow rows", "120", "Operation-level accounting records"],
  ["Annotation rows per reviewer", "108", "No completed human labels"],
  ["Debt-token consistency checks", "64 of 64 matched", "Protocol-internal consistency"],
  ["Historical scaled-debt checks", "12 of 12 matched", "Bounded state reconciliation"],
  ["Synthetic accounting tests", "13 of 13 passed", "Implementation behaviour verified"],
  ["Outputs reproduced offline", "4 byte-identical files", "Reproducible with cached inputs"],
  ["Raw execution traces", "20", "Strategy decoding pending"],
  ["Account histories retrieved", "0 of 100 requests", "Explorer refused (HTTP 429)"],
  ["Human strategy labels", "0", "Classification cannot be evaluated"],
];
