"""Optional offline attribution from a pinned, single-file GraphSense TagPack.

Schema and confidence vocabulary:
https://github.com/graphsense/graphsense-lib/tree/master/src/graphsenselib/tagpack
Only the explicit actor ID can group addresses. A label is a source's claim.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import re

from .entry_sol import _base58
from .observation_cutoff import instant


NETWORKS = {"eth": "ethereum", "ethereum": "ethereum", "eip155:1": "ethereum",
            "sol": "solana", "solana": "solana", "hype": "hyperevm",
            "hyperevm": "hyperevm", "eip155:999": "hyperevm"}
# Selected source types from GraphSense confidence.csv. No confidence weighting.
CONFIDENCE = frozenset({"ownership", "ledger_immanent", "manual_transaction", "service_api",
                        "service_data", "trusted_provider", "authority_data", "forensic_investigation"})


def _parse(raw):
    import yaml  # Installed with uvicorn[standard]. No parser required without a TagPack.

    class Loader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise ValueError("TagPack aliases are unsupported")
            return super().compose_node(parent, index)

        def construct_mapping(self, node, deep=False):
            result = super().construct_mapping(node, deep)
            if len(result) != len(node.value):
                raise ValueError("Duplicate TagPack key")
            return result

        def construct_yaml_int(self, node):
            # GraphSense preserves unquoted hexadecimal EVM addresses, including leading zeros.
            if node.value.lower().startswith("0x"):
                return node.value
            return super().construct_yaml_int(node)

    Loader.add_constructor("tag:yaml.org,2002:int", Loader.construct_yaml_int)
    # Keep the full timestamp until the study precision check (PyYAML truncates nanoseconds).
    Loader.add_constructor("tag:yaml.org,2002:timestamp", Loader.construct_scalar)
    try:
        return yaml.load(raw, Loader=Loader)
    except (yaml.YAMLError, OverflowError, RecursionError) as error:
        raise ValueError("Invalid single-file TagPack") from error


def _text(value):
    return isinstance(value, str) and value.isprintable() and value.strip() == value and bool(value)


def _key(network, address):
    network = NETWORKS.get(network.lower()) if _text(network) else None
    if network == "solana":
        value = _base58(address)
        if len(value) == 32 and any(value):
            return network, address
    elif network and _text(address) and re.fullmatch("0x[0-9a-fA-F]{40}", address) and int(address, 16):
        return network, address.lower()


def _modified(value):
    if _text(value) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        # A date alone cannot establish availability earlier in that UTC day.
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc) + timedelta(days=1)
    if not _text(value):
        raise ValueError("Expected TagPack lastmod date or timestamp")
    return instant(value, "TagPack lastmod")


def _blank(status):
    return dict(status=status, entity_id=None, label=None, category=None, sources=[], confidence=[])


class TagIndex:
    def __init__(self, pack, pinned, acquired, sources):
        self._acquired = acquired
        self._tags = defaultdict(set)
        self._excluded = defaultdict(set)
        counts = Counter()
        defaults = {k: v for k, v in pack.items() if k != "tags"}
        for row in pack["tags"]:
            if not isinstance(row, dict):
                raise ValueError("Each TagPack row must be a mapping")
            tag = {**defaults, **row}
            key = _key(tag.get("network", tag.get("currency")), tag.get("address"))
            if not key or "tx_hash" in tag or tag.get("tag_type", "actor") != "actor" or "address_validation" in tag:
                counts["out_of_scope"] += 1
                continue
            status = self._add(key, tag, sources)
            counts[status] += 1
            if status != "accepted":
                self._excluded[key].add(status)
        self.metadata = dict(format="graphsense_tagpack_v1", title=pack["title"], creator=pack["creator"],
                             sha256=pinned, available_at=acquired.isoformat(), trusted_sources=sorted(sources),
                             accepted_confidence=sorted(CONFIDENCE), counts=dict(counts))

    def _add(self, key, tag, sources):
        source, confidence = tag.get("source"), tag.get("confidence")
        if not _text(source) or source not in sources or not _text(confidence) or confidence not in CONFIDENCE:
            return "untrusted"
        label, actor, category = tag.get("label"), tag.get("actor"), tag.get("category")
        if (not _text(label) or not _text(tag.get("currency"))
                or actor is not None and (not _text(actor) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", actor)
                                         or actor.lower() in {"none", "unknown", "null", "unlabelled", "unlabeled"})
                or category is not None and not _text(category)):
            return "invalid"
        if "lastmod" in tag:
            try:
                if _modified(tag["lastmod"]) > self._acquired:
                    return "late"
            except (ValueError, OverflowError):
                return "invalid"
        self._tags[key].add((actor, label, category, source, confidence))
        return "accepted"

    def lookup(self, network, address, cutoff):
        """Only agreed, explicitly named actors get an entity ID. No inference from labels."""
        if self._acquired > instant(cutoff, "observation cutoff"):
            return _blank("late")
        key = _key(network, address)
        if not key:
            return _blank("invalid")
        tags = self._tags.get(key)
        excluded = self._excluded.get(key, ())
        if "invalid" in excluded:
            return _blank("invalid")
        if not tags:
            return _blank("late" if "late" in excluded else "untrusted" if excluded else "unknown")
        actors, labels, categories, sources, confidences = map(set, zip(*tags))
        if len(actors) != 1 or len(categories) != 1 or (None in actors and len(labels) != 1):
            return _blank("conflict")
        actor, = actors
        return dict(status="matched", entity_id=actor, label=next(iter(labels)) if len(labels) == 1 else actor,
                    category=next(iter(categories)), sources=sorted(sources), confidence=sorted(confidences))


def load_tagpack(path, *, expected_sha256, available_at, trusted_sources):
    """Use a coordinator-pinned digest and a separately recorded acquisition time."""
    if (not isinstance(trusted_sources, (set, frozenset, list, tuple)) or not trusted_sources
            or not all(_text(source) for source in trusted_sources)):
        raise ValueError("Provide trusted TagPack source strings")
    acquired = instant(available_at, "TagPack capture time")
    raw = Path(path).read_bytes()
    pinned = sha256(raw).hexdigest()
    if not _text(expected_sha256) or pinned != expected_sha256.lower():
        raise ValueError("TagPack SHA-256 mismatch")
    pack = _parse(raw)
    if (not isinstance(pack, dict) or not all(_text(pack.get(k)) for k in ("title", "creator"))
            or not isinstance(pack.get("tags"), list) or not pack["tags"]):
        raise ValueError("Expected one named GraphSense TagPack with a creator and tags")
    return TagIndex(pack, pinned, acquired, frozenset(trusted_sources))
