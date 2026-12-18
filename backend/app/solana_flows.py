"""Reconcile one finalized Kamino wrapped-SOL vault transaction.

Separate sent and received amounts as in Dune Spellbook's tokens_solana_net_transfers_daily_asset.
All amounts here use raw lamports. Instruction context and token-account owner evidence are separate.
"""
import re
from collections import Counter
from datetime import datetime, timezone

from . import entry_sol as sol
from .stage_c_evidence import canonical, digest


TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
VAULT = sol.LIQUIDITY_VAULT
CONTEXTS = ("target_subtree", "same_outer_unresolved", "outside_target")
OWNERS = ("matches_lending_account", "different_owner", "ownership_changed", "unknown")


def _amount(value):
    if not isinstance(value, str) or not re.fullmatch(r"0|[1-9][0-9]{0,19}", value) or int(value) >= 2**64:
        raise ValueError("Invalid unsigned lamport amount")
    return int(value)


def _quantity(data):
    if type(data.get("decimals")) is not int or data["decimals"] != 9:
        raise ValueError("Invalid wrapped SOL decimals")
    return _amount(data["amount"])


def _balances(rows, keys):
    result = {}
    for row in rows or []:
        index = row["accountIndex"]
        if type(index) is not int or not 0 <= index < len(keys) or keys[index] in result:
            raise ValueError("Invalid or duplicate token balance index")
        result[keys[index]] = row
    return result


def _balance(rows, key):
    if key not in rows:
        return None, None
    row = rows[key]
    if row.get("mint") != sol.ASSET_CONTRACT or row.get("programId", TOKEN_PROGRAM) != TOKEN_PROGRAM:
        raise ValueError("Inconsistent wrapped SOL mint or token program")
    return _quantity(row["uiTokenAmount"]), row.get("owner")


def _peer_status(peer, pre, post, account):
    # A transfer authority can be a delegate. Only compare owners recorded on both sides.
    before, after = _balance(pre, peer)[1], _balance(post, peer)[1]
    if not all(isinstance(v, str) and v.strip() for v in (before, after)):
        return "unknown"
    if before != after:
        return "ownership_changed"
    if not account:
        return "unknown"
    return "matches_lending_account" if account == before else "different_owner"


def _targets(events, outer, inner):
    targets = {}
    previous = (-1, -1)
    for event in events:
        i, j = event["outer_instruction_index"], event.get("inner_instruction_index")
        if (type(i) is not int or not 0 <= i < len(outer)
                or j is not None and (type(j) is not int or not 0 <= j < len(inner.get(i, [])))):
            raise ValueError("Invalid target instruction index")
        position = (i, -1 if j is None else j)
        instruction = outer[i] if j is None else inner[i][j]
        if (position <= previous or event.get("reserve", sol.RESERVE) != sol.RESERVE
                or instruction.get("programId", sol.PROGRAM) != sol.PROGRAM):
            raise ValueError("Invalid Kamino instruction order or reserve")
        previous = position
        targets.setdefault(i, set()).add(j)
    if not targets:
        raise ValueError("No Kamino instruction for this account")
    return targets


def _ordered(parent, children, targets):
    # Router siblings share an outer index. Follow the invocation stack only when
    # heights are recorded, otherwise keep the ambiguous context explicit.
    yield None, parent, "outside_target"
    active = set()
    unresolved = False
    previous_height = 1
    for index, ix in enumerate(children):
        height = ix.get("stackHeight")
        if height is None:
            unresolved = unresolved or bool(active) or index in targets
            active.clear()
        else:
            if (type(height) is not int or height < 2 or
                    (previous_height is not None and height > previous_height + 1)):
                raise ValueError("Invalid inner invocation height")
            active = {depth for depth in active if depth < height}
            if height == 2:
                unresolved = False
            if index in targets:
                active.add(height)
        previous_height = height
        context = ("target_subtree" if None in targets or active else
                   "same_outer_unresolved" if unresolved else "outside_target")
        yield index, ix, context


def vault_flows(tx, events, account):
    meta, message = tx["meta"], tx["transaction"]["message"]
    outer = message["instructions"]
    inner = {}
    for group in meta["innerInstructions"]:
        i = group["index"]
        if (type(i) is not int or not 0 <= i < len(outer) or i in inner
                or not isinstance(group["instructions"], list)):
            raise ValueError("Invalid or duplicate inner instruction group")
        inner[i] = group["instructions"]
    targets = _targets(events, outer, inner)
    keys = [k.get("pubkey") if isinstance(k, dict) else k for k in message.get("accountKeys", [])]
    if keys.count(VAULT) > 1:
        raise ValueError("Ambiguous reserve vault index")
    pre = _balances(meta.get("preTokenBalances"), keys)
    post = _balances(meta.get("postTokenBalances"), keys)
    before, old_owner = _balance(pre, VAULT)
    after, new_owner = _balance(post, VAULT)
    if old_owner and new_owner and old_owner != new_owner:
        raise ValueError("Reserve vault ownership changed")

    movements = []
    for i, parent in enumerate(outer):
        for j, ix, context in _ordered(parent, inner.get(i, []), targets.get(i, set())):
            if ix.get("programId") != TOKEN_PROGRAM:
                continue
            parsed = ix.get("parsed") or {}
            if parsed.get("type") not in ("transfer", "transferChecked"):
                if VAULT in ix.get("accounts", []) or VAULT in (parsed.get("info") or {}).values():
                    raise ValueError("Unaccounted token instruction touching the reserve vault")
                continue
            info = parsed["info"]
            source, destination = info["source"], info["destination"]
            if VAULT not in (source, destination) or source == destination:
                continue
            if info.get("mint", sol.ASSET_CONTRACT) != sol.ASSET_CONTRACT:
                raise ValueError("Wrong vault transfer mint")
            if parsed["type"] == "transferChecked":
                if "mint" not in info:
                    raise ValueError("Missing vault transfer mint")
                amount = _quantity(info["tokenAmount"])
            else:
                amount = _amount(info["amount"])
            if not amount:
                continue
            inbound = destination == VAULT
            peer = source if inbound else destination
            if not isinstance(peer, str) or not peer.strip():
                raise ValueError("Invalid token account for vault transfer")
            movements.append(dict(outer=i, inner=j, lamports=str(amount if inbound else -amount),
                                  context=context, peer_owner_status=_peer_status(peer, pre, post, account)))

    # Bind full RPC captures to the original case without publishing address or signature.
    identity = None
    if tx.get("blockTime") is not None:
        when = datetime.fromtimestamp(tx["blockTime"], timezone.utc).isoformat()
        identity = _identity(account, tx["transaction"]["signatures"][0], tx["slot"], when, events)
    return _summarize(before, after, movements, identity)


def _identity(account, signature, slot, when, events):
    if (not all(isinstance(v, str) and v.strip() for v in (account, signature))
            or type(slot) is not int or slot < 0):
        raise ValueError("Invalid Solana flow identity")
    return digest([account, signature, slot, when, events])


def _summarize(before, after, movements, identity):
    received = sent = 0
    previous = (-1, -1)
    for movement in movements:
        outer, inner = movement["outer"], movement["inner"]
        if (set(movement) != {"outer", "inner", "lamports", "context", "peer_owner_status"}
                or type(outer) is not int or outer < 0
                or inner is not None and (type(inner) is not int or inner < 0)
                or movement["peer_owner_status"] not in OWNERS or movement["context"] not in CONTEXTS):
            raise ValueError("Invalid vault movement")
        position = (outer, -1 if inner is None else inner)
        if position <= previous:
            raise ValueError("Duplicate or unordered vault movement")
        previous = position
        signed = movement["lamports"]
        amount = _amount(signed.removeprefix("-"))
        if amount == 0:
            raise ValueError("Zero movement in vault ledger")
        if signed.startswith("-"):
            sent += amount
        else:
            received += amount
        if before is not None and not 0 <= before + received - sent < 2**64:
            raise ValueError("Impossible intermediate vault balance")
    contexts = Counter(m["context"] for m in movements)
    owners = Counter(m["peer_owner_status"] for m in movements)
    delta = after - before if None not in (before, after) else None
    net = received - sent if movements else None
    matched = net == delta if None not in (net, delta) else None
    flow = dict(version="solana_vault_v1", unit="lamports", source_hash=identity, transfer_count=len(movements),
                before=str(before) if before is not None else None, after=str(after) if after is not None else None,
                gross_in=str(received) if movements else None, gross_out=str(sent) if movements else None,
                net=str(net) if net is not None else None, movements=movements,
                context_counts={k: contexts[k] for k in CONTEXTS}, owner_counts={k: owners[k] for k in OWNERS})
    flow["flow_hash"] = digest(flow)
    return dict(vault_flow=flow, vault_net_lamports=str(delta) if delta is not None else None,
                vault_transfers=[{k: m[k] for k in ("outer", "inner", "lamports")} for m in movements],
                vault_transfers_match=matched, post_tx_receipt_delta_match=matched is True)


def verify_vault_flow(audit):
    """Check saved ledger consistency. An honestly recorded mismatch remains reportable."""
    try:
        flow = audit["vault_flow"]
        if (not isinstance(flow["movements"], list) or audit["finality_or_receipt_verified"] is not True
                or not audit["block_hash"] or type(audit["tx_index"]) is not int or audit["tx_index"] < 0):
            raise ValueError("Invalid finalized Solana flow metadata")
        identity = None
        if flow["source_hash"] is not None or "event_time" in audit:
            from .observation_cutoff import instant
            if (audit["network"], audit["protocol"], audit["contract_or_mint"]) != (
                    sol.NETWORK, sol.PROTOCOL, sol.ASSET_CONTRACT):
                raise ValueError("Solana flow belongs to another reserve")
            when = instant(audit["event_time"], "event_time").isoformat()
            identity = _identity(audit["account"], audit["tx_hash_or_signature"],
                                 audit["block_height_or_slot"], when, audit["ordered_instructions"])
        before = _amount(flow["before"]) if flow["before"] is not None else None
        after = _amount(flow["after"]) if flow["after"] is not None else None
        expected = _summarize(before, after, flow["movements"], identity)
        # Canonical JSON also distinguishes False, 0 and null for incomplete vault evidence.
        if canonical(expected) != canonical({k: audit[k] for k in expected}):
            raise ValueError("Saved vault transfers, balances or case identity disagree")
        return flow
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("Malformed Solana vault evidence") from exc
