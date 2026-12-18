// The API sends decimal strings. Never round a token amount through a JS Number.
function amount(value) {
  return typeof value === "string" && /^-?\d+$/.test(value) ? BigInt(value).toLocaleString("en-US") : "Unknown";
}

function address(value, account) {
  if (!value) return "Unknown";
  if (value === account?.toLowerCase()) return "Lending account";
  if (/^0x0{40}$/.test(value)) return "Zero address";
  return <span className="font-mono" title={value}>{value.slice(0, 6)}…{value.slice(-4)}</span>;
}

function Totals({ flow, vault }) {
  if (flow.net == null) return <p className="my-2 text-ink-2">{vault
    ? "No parsed vault transfers. Net flow is unknown."
    : "No direct transfers with a nonzero peer. Net flow is unknown."}</p>;
  const received = BigInt(flow.gross_in), sent = BigInt(flow.gross_out);
  const total = received + sent;
  const percent = total ? Number(received * 10000n / total) / 100 : 0;
  return <div className="my-2 tabular-nums">
    <div className="flex h-1.5 overflow-hidden rounded-full bg-series-2" aria-hidden="true">
      <div className="bg-series-1" style={{ width: percent + "%" }} />
    </div>
    <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
      <dt><span className="mr-1 inline-block size-2 rounded-full bg-series-1" />Received</dt>
      <dd className="break-all text-right">{amount(flow.gross_in)}</dd>
      <dt><span className="mr-1 inline-block size-2 rounded-full bg-series-2" />Sent</dt>
      <dd className="break-all text-right">{amount(flow.gross_out)}</dd>
      <dt className="font-semibold">Net</dt>
      <dd className="break-all text-right font-semibold">{amount(flow.net)}</dd>
    </dl>
  </div>;
}

function AccountDetails({ flow }) {
  return <>
    {flow.pool_events.map(e => <p key={e.log_index} className="my-1 break-words">
      <strong className="capitalize">{e.action}</strong> · {e.participant_role} {address(e.participant, flow.account)}
      {e.amount_atomic != null && <span className="break-all"> · {amount(e.amount_atomic)}</span>}
      {e.used_atokens && " · paid with aTokens"}
    </p>)}
    {(flow.zero_address_in !== "0" || flow.zero_address_out !== "0") &&
      <p className="break-all">Excluded zero-address transfers · In {amount(flow.zero_address_in)} · Out {amount(flow.zero_address_out)}</p>}
    {flow.wrap_activity && <p>Wrapping or unwrapping also occurred. Transfers alone may differ from the balance change.</p>}
    {flow.transfers.length > 0 && <details className="mt-2">
      <summary className="cursor-pointer">Ordered transfers ({flow.transfer_count}) · {flow.peer_count} nonzero peers</summary>
      <ol className="divide-y divide-rule">{flow.transfers.map(t => <li key={t.receipt_position} className="py-1">
        <span className="text-ink-2">{t.log_index == null ? "Receipt position " + t.receipt_position : "Log " + t.log_index}</span>
        <div>{address(t.from_address, flow.account)} → {address(t.to_address, flow.account)}</div>
        <div className="break-all tabular-nums">{amount(t.value)}</div>
      </li>)}</ol>
    </details>}
    <p className="mt-2 text-ink-2">Pool roles and token movements can involve different addresses. These transfers give no trading points.</p>
  </>;
}

const context = {
  target_subtree: "Within linked instruction",
  same_outer_unresolved: "Shared outer instruction, link uncertain",
  outside_target: "Outside linked instruction",
};

function VaultDetails({ flow }) {
  return <>
    <p>Vault balance · {amount(flow.before)} → {amount(flow.after)}</p>
    {flow.transfer_count > 0 && <details className="mt-2">
      <summary className="cursor-pointer">{flow.context_counts.target_subtree} of {flow.transfer_count} transfers within linked instructions</summary>
      <ol className="divide-y divide-rule">{flow.movements.map(m => <li className="py-1" key={m.outer + "-" + m.inner}>
        Instruction {m.outer}{m.inner != null && "." + m.inner} · {context[m.context]}
        <div>Vault change {amount(m.lamports)} · Peer owner {m.peer_owner_status.replaceAll("_", " ")}</div>
      </li>)}</ol>
    </details>}
    <p className="mt-2 text-ink-2">These totals cover the vault across the whole transaction. The borrower’s position requires separate historical records.</p>
  </>;
}

export default function StageCFlows({ item }) {
  const audit = item.provenance;
  const vault = audit?.network === "solana";
  const flow = vault ? audit?.vault_flow : audit?.reserve_flow;
  if (!flow) return null;
  return <section className="my-2 rounded-md border border-rule bg-surface p-3 text-xs">
    <h4 className="font-semibold text-sm">{vault ? "Reserve vault" : "Lending account"} · {vault ? "lamports" : "reserve base units"}</h4>
    <Totals flow={flow} vault={vault} />
    {vault ? <VaultDetails flow={flow} /> : <AccountDetails flow={flow} />}
  </section>;
}
