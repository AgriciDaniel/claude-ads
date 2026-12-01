"""Deterministic paid-media diagnostics and Tier-1 health control evaluator.

Implements:
- Google Search Terms 1-gram, 2-gram, and 3-gram waste aggregation
- Positive/negative keyword self-blocking detector with #75 polarity & scope guards
- Budget/IS and post-Aug-17-2026 Smart Bidding loose-target triage
- Automated Tier-1 finding generator for 10 Google + 7 Meta controls with explicit
  #50 (mutable=false), #53 (cold start), and #75 (missing polarity) abstain guards
"""

from __future__ import annotations

import heapq
import re
import unicodedata
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Mapping, Sequence

from .contracts import ContractError, validate_contract
from .control_registry import ControlRegistry
from .math_engine import compute_meta_attribution_inflation, compute_snapshot_math

TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)  # kept for backward compatibility; see _tokens
_INACTIVE_CAMPAIGN_STATUSES = frozenset({"paused", "removed", "deleted"})
_VALID_NEGATIVE_SCOPES = frozenset({"account", "shared_list", "campaign", "ad_group"})
IS_CONSTRAINT_THRESHOLD = Decimal("0.20")
LOOSE_TARGET_BUDGET_IS_MIN = Decimal("0.10")
LOOSE_TCPA_MULTIPLIER = Decimal("1.25")
LOOSE_TROAS_MULTIPLIER = Decimal("0.80")
TIGHT_TCPA_MULTIPLIER = Decimal("0.50")
TIGHT_TROAS_MULTIPLIER = Decimal("1.75")
MIN_CONVERSIONS_TARGET_EVAL = Decimal("15")
ZERO_CONV_WASTE_FAIL_PCT = Decimal("30")
ZERO_IMPR_KW_FAIL_PCT = Decimal("30")
META_EMQ_MIN_PASS = Decimal("6.0")
META_LEARNING_LIMITED_FAIL_SHARE = Decimal("0.40")


class DiagnosticsError(ValueError):
    """Raised when diagnostic inputs are structurally invalid."""


def _dec(value: Any, default: Decimal | None = None) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return default
    return num if num.is_finite() else default


def _q(value: Decimal | None, places: str = "0.01") -> float | None:
    if value is None:
        return None
    return float(value.quantize(Decimal(places), rounding=ROUND_HALF_UP))


def _ratio_dec(value: Any) -> Decimal | None:
    num = _dec(value)
    if num is None:
        return None
    return num / Decimal("100") if num > Decimal("1") else num


def normalize_text(text: Any) -> str:
    """The one text normalizer for tokens, aggregation keys, and the #75 safety check.

    NFKC folds compatibility forms (full-width letters, ligatures), U+0130 (Turkish
    dotted capital I) becomes "i" before casefolding so "\u0130stanbul" equals
    "istanbul", and casefold handles the rest. Combining marks are kept.
    """

    return unicodedata.normalize("NFKC", str(text)).replace("\u0130", "i").casefold()


def _is_token_char(ch: str) -> bool:
    # Letters and digits, plus combining marks (Devanagari matras and viramas,
    # Thai vowels, Arabic harakat), which belong to the word they modify.
    return (ch.isalnum() and ch != "_") or unicodedata.category(ch).startswith("M")


def _tokens(text: str) -> tuple[str, ...]:
    cleaned = normalize_text(text).strip().strip("[]\"'+")
    tokens: list[str] = []
    current: list[str] = []
    for ch in cleaned:
        if _is_token_char(ch):
            current.append(ch)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return tuple(tokens)


def term_key(text: str) -> str:
    """Aggregation key for a search term: normalized tokens joined by one space."""

    toks = _tokens(text)
    return " ".join(toks) if toks else normalize_text(text).strip()


def search_term_report_positives(search_terms: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Positive keywords implied by the search terms report itself.

    The Keyword column names the active positive that triggered the term, and a
    term marked Added is itself a keyword. Both are protected exactly like an
    explicit keyword inventory, scoped to the row's campaign and ad group.
    """

    implied: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()
    for row in search_terms:
        scope = {
            key: row.get(key)
            for key in ("campaign_id", "campaign_name", "ad_group_id", "ad_group_name")
            if row.get(key) is not None
        }
        texts = []
        if row.get("keyword"):
            texts.append((str(row["keyword"]), str(row.get("keyword_match_type") or "broad")))
        if row.get("added_excluded") == "added" and row.get("search_term"):
            texts.append((str(row["search_term"]), "exact"))
        for text, match_type in texts:
            key = (term_key(text), *(str(scope.get(k) or "") for k in sorted(scope)))
            if key in seen:
                continue
            seen.add(key)
            implied.append({"keyword": text, "is_negative": False, "match_type": match_type, "status": "enabled", **scope})
    return implied


def excluded_search_term_keys(search_terms: Sequence[Mapping[str, Any]]) -> list[str]:
    """Aggregation keys of terms the report marks Excluded (already negated)."""

    return sorted(
        {
            term_key(str(row.get("search_term") or ""))
            for row in search_terms
            if row.get("added_excluded") == "excluded"
        }
    )


def _norm_id(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    cleaned = str(value).strip()
    return cleaned if cleaned else None


def _norm_name(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    cleaned = normalize_text(value).strip()
    return cleaned if cleaned else None


_NUMERIC_ID_RE = re.compile(r"\d+(?:-\d+)*")


def _id_kind(value: str) -> str:
    """Classify an identifier so only like-for-like identifiers are ever compared.

    Platform entity IDs are numeric (optionally dash-grouped). Anything else in an
    *_id field is opaque text (for example a legacy snapshot that stored a name there).
    """

    return "numeric" if _NUMERIC_ID_RE.fullmatch(value) else "text"


def _ids_comparable(left: str | None, right: str | None) -> bool:
    return left is not None and right is not None and _id_kind(left) == _id_kind(right)


def _match_entity(
    neg_id: str | None,
    pos_id: str | None,
    neg_name: str | None,
    pos_name: str | None,
) -> bool | None:
    """Return True (same entity), False (proven different), or None (unknown).

    "Different" is only ever proven with like-for-like identifiers: two IDs of the
    same kind, or two names when neither side carries an ID. Anything else is
    unknown, and every #75 caller treats unknown as "could block" (fail closed).
    """

    if _ids_comparable(neg_id, pos_id):
        return neg_id == pos_id
    if neg_name is not None and pos_name is not None:
        if neg_name == pos_name:
            return True
        if neg_id is None and pos_id is None:
            return False
    return None


def _ctr_side(
    raw: Any,
    unit: Any,
    impressions: Decimal | None,
    clicks: Decimal | None,
) -> tuple[Decimal | None, bool]:
    """Return ``(ctr, scale_known)``; a known scale is always a 0..1 fraction."""

    value = _dec(raw)
    unit_text = str(unit).strip().lower() if isinstance(unit, str) else None
    if value is not None:
        if unit_text == "percent":
            return value / Decimal("100"), True
        if unit_text == "fraction":
            return value, True
        return value, False
    if impressions is not None and impressions > 0 and clicks is not None:
        return clicks / impressions, True
    return None, False


def _normalize_ctr_pair(
    raw_7d: Any,
    raw_28d: Any,
    impr_7d: Decimal | None,
    clicks_7d: Decimal | None,
    *,
    unit_7d: Any = None,
    unit_28d: Any = None,
    impr_28d: Decimal | None = None,
    clicks_28d: Decimal | None = None,
) -> tuple[Decimal | None, Decimal | None]:
    """Put both CTR windows on one 0..1 scale, or drop the side whose scale is unknowable.

    Scale is known when the row declares ``ctr_<window>_unit`` (percent or fraction)
    or when the CTR is derived from clicks / impressions. Two undeclared raw values
    are assumed to share a source scale (the decay ratio is scale invariant). A
    known fraction is never compared with an undeclared value of 1 or less, because
    that value could be a percent (Meta exports CTR as a percent without "%").
    """

    ctr_7d, known_7d = _ctr_side(raw_7d, unit_7d, impr_7d, clicks_7d)
    ctr_28d, known_28d = _ctr_side(raw_28d, unit_28d, impr_28d, clicks_28d)
    hundred = Decimal("100")

    if ctr_7d is not None and ctr_28d is not None:
        if known_7d and known_28d:
            return ctr_7d, ctr_28d
        if not known_7d and not known_28d:
            if ctr_7d > Decimal("1") or ctr_28d > Decimal("1"):
                return ctr_7d / hundred, ctr_28d / hundred
            return ctr_7d, ctr_28d
        # Exactly one side has a known fraction scale.
        if not known_7d:
            ctr_7d = ctr_7d / hundred if ctr_7d > Decimal("1") else None
        else:
            ctr_28d = ctr_28d / hundred if ctr_28d > Decimal("1") else None
        return ctr_7d, ctr_28d
    if ctr_7d is not None and not known_7d and ctr_7d > Decimal("1"):
        ctr_7d = ctr_7d / hundred
    if ctr_28d is not None and not known_28d and ctr_28d > Decimal("1"):
        ctr_28d = ctr_28d / hundred
    return ctr_7d, ctr_28d


def _row_conversions_unknown(row: Mapping[str, Any]) -> bool:
    """True when a row with delivery (spend or clicks) carries no conversions value.

    A row with no delivery and a "--" placeholder contributes nothing either way.
    """

    if _dec(row.get("conversions")) is not None:
        return False
    spend = _dec(row.get("spend"), Decimal("0")) or Decimal("0")
    clicks = _dec(row.get("clicks"), Decimal("0")) or Decimal("0")
    return spend > 0 or clicks > 0


_MICROS = Decimal(1_000_000)


def _micros(value: Decimal) -> Any:
    """Exact value * 10**6 as an int when integral (compact), else as a Decimal."""

    scaled = value * _MICROS
    return int(scaled) if scaled == scaled.to_integral_value() else scaled


def _from_micros(value: Any) -> Decimal:
    return (value if isinstance(value, Decimal) else Decimal(value)) / _MICROS


def _entity_key(entity_id: Any, entity_name: Any) -> str:
    """Aggregation key for one scope level: the ID when present, else the name.

    IDs and names live in separate fields, so a name-only export must still keep
    two differently named campaigns apart instead of merging them under "".
    """

    norm = _norm_id(entity_id)
    if norm is not None:
        return f"id:{norm}"
    name = _norm_name(entity_name)
    return f"name:{name}" if name is not None else ""


def _finding(
    control_id: str,
    status: str,
    *,
    evidence: list[dict[str, Any]],
    confidence: str,
    observation: str,
    diagnosis: str,
    recommendation: str,
    source_classification: str = "evidence_based",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": "1.0.0",
        "control_id": control_id,
        "status": status,
        "evidence": evidence if status in {"pass", "fail"} else [],
        "confidence": confidence if status in {"pass", "fail"} else "none",
        "source_classification": source_classification,
        "observation": observation,
        "diagnosis": diagnosis,
        "recommendation": recommendation,
    }
    validate_contract("finding", payload)
    return payload


def analyze_search_term_ngrams(
    search_terms: Sequence[Mapping[str, Any]],
    *,
    top_n: int = 15,
) -> dict[str, Any]:
    """Aggregate 1-gram, 2-gram, and 3-gram search-term performance and zero-conv waste."""

    total_spend = Decimal("0")
    total_clicks = Decimal("0")
    total_impressions = Decimal("0")
    total_conversions = Decimal("0")
    total_conv_value = Decimal("0")
    zero_conv_spend = Decimal("0")

    # Aggregate multi-day/duplicate rows by (term.lower(), campaign_id, ad_group_id)
    # BEFORE checking zero-conversion waste so a query converting on Day 5 is never
    # falsely flagged as waste on Days 1-4.
    aggregated_terms: dict[tuple[str, str, str], dict[str, Any]] = {}
    # A row without a conversions value means the export had no recognized
    # conversions column: conversions are unknown, never zero.
    conversions_known = True
    for row in search_terms:
        term = str(row.get("search_term") or "").strip()
        if not term:
            continue
        if _row_conversions_unknown(row):
            conversions_known = False
        spend = _dec(row.get("spend"), Decimal("0")) or Decimal("0")
        clicks = _dec(row.get("clicks"), Decimal("0")) or Decimal("0")
        impr = _dec(row.get("impressions"), Decimal("0")) or Decimal("0")
        convs = _dec(row.get("conversions"), Decimal("0")) or Decimal("0")
        conv_val = _dec(row.get("conversion_value"), Decimal("0")) or Decimal("0")
        camp_id = row.get("campaign_id")
        ag_id = row.get("ad_group_id")
        agg_key = (
            term_key(term),
            _entity_key(camp_id, row.get("campaign_name")),
            _entity_key(ag_id, row.get("ad_group_name")),
        )
        entry = aggregated_terms.get(agg_key)
        if entry is None:
            entry = {
                "search_term": term,
                "campaign_id": camp_id,
                "campaign_name": row.get("campaign_name"),
                "ad_group_id": ag_id,
                "ad_group_name": row.get("ad_group_name"),
                "spend": Decimal("0"),
                "clicks": Decimal("0"),
                "impressions": Decimal("0"),
                "conversions": Decimal("0"),
                "conversion_value": Decimal("0"),
            }
            aggregated_terms[agg_key] = entry
        else:
            if not entry.get("campaign_name") and row.get("campaign_name"):
                entry["campaign_name"] = row.get("campaign_name")
            if not entry.get("ad_group_name") and row.get("ad_group_name"):
                entry["ad_group_name"] = row.get("ad_group_name")
        entry["spend"] += spend
        entry["clicks"] += clicks
        entry["impressions"] += impr
        entry["conversions"] += convs
        entry["conversion_value"] += conv_val

    # Memory: one bucket per unique n-gram is the dominant cost on large exports, so a
    # bucket is a compact list of exact integer micros (value * 10**6, kept as Decimal
    # only if not integral) instead of a dict of Decimals. A new bucket reuses the
    # term's own values, and only the top_n buckets are ever sorted or serialized.
    grams_by_n: tuple[dict[str, list[Any]], ...] = ({}, {}, {})
    wasted_terms: list[dict[str, Any]] = []

    for entry in aggregated_terms.values():
        term = entry["search_term"]
        spend = entry["spend"]
        clicks = entry["clicks"]
        impr = entry["impressions"]
        convs = entry["conversions"]
        conv_val = entry["conversion_value"]

        total_spend += spend
        total_clicks += clicks
        total_impressions += impr
        total_conversions += convs
        total_conv_value += conv_val
        is_zero_conv = conversions_known and convs == 0
        if is_zero_conv and spend > 0:
            zero_conv_spend += spend
            wasted_item: dict[str, Any] = {
                "search_term": term,
                "campaign_id": entry["campaign_id"],
                "spend": _q(spend),
                "clicks": _q(clicks),
                "impressions": _q(impr),
                "conversions": 0.0,
            }
            if entry.get("campaign_name"):
                wasted_item["campaign_name"] = entry["campaign_name"]
            if entry.get("ad_group_id") is not None:
                wasted_item["ad_group_id"] = entry["ad_group_id"]
            if entry.get("ad_group_name"):
                wasted_item["ad_group_name"] = entry["ad_group_name"]
            wasted_terms.append(wasted_item)

        values = (
            _micros(spend), _micros(clicks), _micros(impr), _micros(convs), _micros(conv_val),
        )
        zero_m = values[0] if is_zero_conv else 0
        toks = _tokens(term)
        for n in (1, 2, 3):
            if len(toks) < n:
                continue
            grams = grams_by_n[n - 1]
            seen_in_term: set[str] = set()
            for idx in range(len(toks) - n + 1):
                gram = " ".join(toks[idx : idx + n])
                if gram in seen_in_term:
                    continue
                seen_in_term.add(gram)
                bucket = grams.get(gram)
                if bucket is None:
                    grams[gram] = [1, *values, zero_m]
                    continue
                bucket[0] += 1
                for pos in range(5):
                    bucket[pos + 1] += values[pos]
                bucket[6] += zero_m

    def _rank(n: int, gram: str, bucket: list[Any]) -> tuple[Any, ...]:
        return (-bucket[6], -bucket[1], n, gram)

    def _serialize_bucket(item: tuple[int, str, list[Any]]) -> dict[str, Any]:
        n, gram, bucket = item
        spend = _from_micros(bucket[1])
        convs = _from_micros(bucket[4])
        conv_value = _from_micros(bucket[5])
        cpa = None if convs == 0 else spend / convs
        roas = None if spend == 0 else conv_value / spend
        return {
            "n": n,
            "ngram": gram,
            "term_count": bucket[0],
            "spend": _q(spend),
            "clicks": _q(_from_micros(bucket[2])),
            "impressions": _q(_from_micros(bucket[3])),
            "conversions": _q(convs),
            "conversion_value": _q(conv_value),
            "zero_conv_spend": _q(_from_micros(bucket[6])),
            "cpa": _q(cpa),
            "roas": _q(roas),
        }

    by_n: dict[str, list[dict[str, Any]]] = {}
    for n in (1, 2, 3):
        top = heapq.nsmallest(
            top_n, ((n, g, b) for g, b in grams_by_n[n - 1].items()), key=lambda item: _rank(*item)
        )
        by_n[f"{n}gram"] = [_serialize_bucket(item) for item in top]
    top_wasted_ngrams = heapq.nsmallest(
        top_n,
        (
            (n, g, b)
            for n in (1, 2, 3)
            for g, b in grams_by_n[n - 1].items()
            if b[6] > 0
        ),
        key=lambda item: _rank(*item),
    )

    wasted_terms.sort(
        key=lambda item: (
            -(item["spend"] or 0.0),
            item["search_term"],
            str(item.get("campaign_id") or ""),
            str(item.get("ad_group_id") or ""),
        )
    )
    zero_share = None if total_spend == 0 else (zero_conv_spend / total_spend) * Decimal("100")

    return {
        "term_count": len(aggregated_terms),
        "conversions_known": conversions_known,
        "total_spend": _q(total_spend),
        "total_clicks": _q(total_clicks),
        "total_impressions": _q(total_impressions),
        "total_conversions": _q(total_conversions) if conversions_known else None,
        "total_conversion_value": _q(total_conv_value),
        "zero_conversion_spend": _q(zero_conv_spend) if conversions_known else None,
        "zero_conversion_spend_share_pct": _q(zero_share) if conversions_known else None,
        "top_wasted_terms": wasted_terms[:top_n],
        "ngrams": by_n,
        "top_wasted_ngrams": [_serialize_bucket(item) for item in top_wasted_ngrams],
    }


def _negative_blocks_positive(
    neg_tokens: tuple[str, ...],
    neg_match_type: str,
    pos_tokens: tuple[str, ...],
) -> bool:
    if not neg_tokens or not pos_tokens:
        return False
    mtype = neg_match_type.lower()
    if mtype == "exact":
        return neg_tokens == pos_tokens
    if mtype == "phrase":
        n_len = len(neg_tokens)
        if n_len > len(pos_tokens):
            return False
        return any(pos_tokens[i : i + n_len] == neg_tokens for i in range(len(pos_tokens) - n_len + 1))
    if mtype == "broad":
        return set(neg_tokens) <= set(pos_tokens)
    return False


def _negative_in_scope(neg: Mapping[str, Any], pos: Mapping[str, Any]) -> bool | None:
    scope = str(neg.get("scope") or "").strip().lower()
    if not scope:
        return None
    if scope == "account":
        return True
    neg_camp = _norm_id(neg.get("campaign_id"))
    pos_camp = _norm_id(pos.get("campaign_id"))
    neg_camp_name = _norm_name(neg.get("campaign_name"))
    pos_camp_name = _norm_name(pos.get("campaign_name"))

    if scope == "shared_list":
        attached_raw = neg.get("campaign_ids")
        if isinstance(attached_raw, (list, tuple, set, frozenset)):
            attached = {nid for item in attached_raw if (nid := _norm_id(item)) is not None}
            if not attached or pos_camp is None:
                return None
            if pos_camp in attached:
                return True
            # Only prove "not attached" when every attached ID is like-for-like.
            if all(_ids_comparable(pos_camp, nid) for nid in attached):
                return False
            return None
        if neg_camp is not None:
            return _match_entity(neg_camp, pos_camp, None, None)
        return None
    if scope == "campaign":
        return _match_entity(neg_camp, pos_camp, neg_camp_name, pos_camp_name)
    if scope == "ad_group":
        camp_match = _match_entity(neg_camp, pos_camp, neg_camp_name, pos_camp_name)
        if camp_match is False:
            return False
        neg_ag = _norm_id(neg.get("ad_group_id"))
        pos_ag = _norm_id(pos.get("ad_group_id"))
        neg_ag_name = _norm_name(neg.get("ad_group_name"))
        pos_ag_name = _norm_name(pos.get("ad_group_name"))
        ag_match = _match_entity(neg_ag, pos_ag, neg_ag_name, pos_ag_name)
        if ag_match is None:
            return None
        if not ag_match:
            return False
        if _ids_comparable(neg_ag, pos_ag):
            # Ad group IDs are account-unique, so an ID match settles scope.
            return True
        # Ad group names are only unique inside a campaign: require a proven campaign match.
        return True if camp_match is True else None
    return None


def _has_verified_negative_scope(neg: Mapping[str, Any], scope: str) -> bool:
    if scope not in _VALID_NEGATIVE_SCOPES:
        return False
    if scope == "account":
        return True
    if scope == "shared_list":
        attached_raw = neg.get("campaign_ids")
        if isinstance(attached_raw, (list, tuple, set, frozenset)):
            if any(_norm_id(item) is not None for item in attached_raw):
                return True
        return _norm_id(neg.get("campaign_id")) is not None
    # Scope is verified by an ID or a name kept in its own field; _negative_in_scope
    # then compares like-for-like identifiers only.
    if scope == "campaign":
        return _norm_id(neg.get("campaign_id")) is not None or _norm_name(neg.get("campaign_name")) is not None
    if scope == "ad_group":
        return _norm_id(neg.get("ad_group_id")) is not None or _norm_name(neg.get("ad_group_name")) is not None
    return False


def detect_keyword_self_blocking(keywords: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Detect positive keywords blocked by in-scope negative keywords (#75 safe).

    Abstains whenever keyword polarity (`is_negative: bool`) is missing on any
    record so negatives can never be miscounted as self-blocked positives.
    """

    if not keywords:
        return {
            "abstained": True,
            "abstain_reason": "no keyword inventory supplied",
            "positive_count": 0,
            "negative_count": 0,
            "unscoped_negative_count": 0,
            "conflicts": [],
        }

    # #75 safety guard: every keyword in the inventory must carry explicit boolean is_negative
    missing_polarity = [
        idx for idx, kw in enumerate(keywords) if not isinstance(kw.get("is_negative"), bool)
    ]
    if missing_polarity:
        return {
            "abstained": True,
            "abstain_reason": "missing explicit is_negative boolean polarity (#75 safety guard)",
            "positive_count": 0,
            "negative_count": 0,
            "unscoped_negative_count": 0,
            "conflicts": [],
        }

    inactive_statuses = {"removed", "paused", "deleted"}
    positives: list[tuple[int, Mapping[str, Any]]] = []
    negatives: list[tuple[int, Mapping[str, Any]]] = []
    for idx, kw in enumerate(keywords):
        status = str(kw.get("status") or "enabled").strip().lower()
        if status in inactive_statuses:
            continue
        if kw["is_negative"] is True:
            negatives.append((idx, kw))
        else:
            positives.append((idx, kw))

    # Precompute positive keyword tokens and build inverted token indices once
    # to prevent inner-loop regex O(N*M) CPU exhaustion on large inventories.
    prepared_positives: list[tuple[int, Mapping[str, Any], str, tuple[str, ...]]] = []
    pos_by_exact: dict[tuple[str, ...], list[int]] = defaultdict(list)
    pos_by_token: dict[str, list[int]] = defaultdict(list)
    for pos_idx, pos in positives:
        pos_text = str(pos.get("keyword") or pos.get("text") or "").strip()
        pos_toks = _tokens(pos_text)
        if not pos_toks:
            continue
        slot = len(prepared_positives)
        prepared_positives.append((pos_idx, pos, pos_text, pos_toks))
        pos_by_exact[pos_toks].append(slot)
        for tok in set(pos_toks):
            pos_by_token[tok].append(slot)

    conflicts: list[dict[str, Any]] = []
    unscoped_negatives: list[dict[str, Any]] = []
    unscoped_indices: set[int] = set()
    for neg_idx, neg in negatives:
        neg_text = str(neg.get("keyword") or neg.get("text") or "").strip()
        neg_toks = _tokens(neg_text)
        neg_match = str(neg.get("match_type") or "").strip().lower()
        scope = str(neg.get("scope") or "").strip().lower()
        if not _has_verified_negative_scope(neg, scope) or neg_match not in {"exact", "phrase", "broad"}:
            unscoped_negatives.append({"index": neg_idx, "keyword": neg_text, "scope": scope or None, "match_type": neg_match or None})
            unscoped_indices.add(neg_idx)
            continue
        if not neg_toks:
            continue
        if neg_match == "exact":
            candidate_slots = pos_by_exact.get(neg_toks, ())
        else:
            # Every matching positive must contain every unique token of neg_toks;
            # iterate only the smallest posting list.
            unique_neg_toks = set(neg_toks)
            if any(tok not in pos_by_token for tok in unique_neg_toks):
                continue
            rarest_tok = min(unique_neg_toks, key=lambda tok: len(pos_by_token[tok]))
            candidate_slots = pos_by_token[rarest_tok]
        for slot in candidate_slots:
            pos_idx, pos, pos_text, pos_toks = prepared_positives[slot]
            # Plausibility guard: never pair a criterion with itself
            if neg_idx == pos_idx:
                continue
            if neg.get("criterion_id") and pos.get("criterion_id") and neg["criterion_id"] == pos["criterion_id"]:
                continue
            in_scope = _negative_in_scope(neg, pos)
            if in_scope is None:
                if _negative_blocks_positive(neg_toks, neg_match, pos_toks) and neg_idx not in unscoped_indices:
                    unscoped_negatives.append(
                        {"index": neg_idx, "keyword": neg_text, "scope": scope or None, "match_type": neg_match or None}
                    )
                    unscoped_indices.add(neg_idx)
                continue
            if not in_scope:
                continue
            if _negative_blocks_positive(neg_toks, neg_match, pos_toks):
                conflicts.append(
                    {
                        "positive_keyword": pos_text,
                        "negative_keyword": neg_text,
                        "negative_match_type": neg_match,
                        "scope": scope,
                        "campaign_id": pos.get("campaign_id"),
                        "campaign_name": pos.get("campaign_name"),
                        "ad_group_id": pos.get("ad_group_id"),
                        "ad_group_name": pos.get("ad_group_name"),
                        "reason": f"{scope} {neg_match} negative '{neg_text}' blocks positive '{pos_text}'",
                    }
                )

    conflicts.sort(
        key=lambda c: (
            str(c.get("campaign_id") or ""),
            str(c.get("ad_group_id") or ""),
            c["positive_keyword"],
            c["negative_keyword"],
        )
    )
    if unscoped_negatives and not conflicts:
        return {
            "abstained": True,
            "abstain_reason": (
                f"{len(unscoped_negatives)} negative keyword(s) lack verified scope, scope IDs, or match_type (#75 safety guard)"
            ),
            "positive_count": len(positives),
            "negative_count": len(negatives),
            "unscoped_negative_count": len(unscoped_negatives),
            "conflicts": [],
        }
    return {
        "abstained": False,
        "abstain_reason": None,
        "positive_count": len(positives),
        "negative_count": len(negatives),
        "unscoped_negative_count": len(unscoped_negatives),
        "conflicts": conflicts,
    }


def analyze_budget_is_triage(campaigns: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Classify Budget vs Rank IS constraints and post-Aug-17-2026 Smart Bidding loose-target risk."""

    results: list[dict[str, Any]] = []
    budget_limited_ids: list[str] = []
    rank_limited_ids: list[str] = []
    loose_target_alerts: list[dict[str, Any]] = []
    tight_target_alerts: list[dict[str, Any]] = []

    for camp in campaigns:
        status = str(camp.get("status") or "enabled").strip().lower()
        if status in _INACTIVE_CAMPAIGN_STATUSES:
            continue
        camp_id = str(camp.get("campaign_id") or camp.get("name") or "unknown")
        name = str(camp.get("name") or camp_id)
        spend = _dec(camp.get("spend"), Decimal("0")) or Decimal("0")
        convs = _dec(camp.get("conversions"))
        conv_val = _dec(camp.get("conversion_value"))
        search_is = _ratio_dec(camp.get("search_is"))
        lost_budget = _ratio_dec(camp.get("is_lost_budget"))
        lost_rank = _ratio_dec(camp.get("is_lost_rank"))
        strategy = str(camp.get("bidding_strategy") or "").strip().lower() or None
        target_cpa = _dec(camp.get("target_cpa"))
        target_roas = _dec(camp.get("target_roas"))

        if lost_budget is None and lost_rank is None:
            constraint = "unknown"
        else:
            lb = lost_budget or Decimal("0")
            lr = lost_rank or Decimal("0")
            if lb >= IS_CONSTRAINT_THRESHOLD and lr >= IS_CONSTRAINT_THRESHOLD:
                constraint = "dual_limited"
                budget_limited_ids.append(camp_id)
                rank_limited_ids.append(camp_id)
            elif lb >= IS_CONSTRAINT_THRESHOLD:
                constraint = "budget_limited"
                budget_limited_ids.append(camp_id)
            elif lr >= IS_CONSTRAINT_THRESHOLD:
                constraint = "rank_limited"
                rank_limited_ids.append(camp_id)
            else:
                constraint = "healthy"

        actual_cpa = None if convs is None or convs <= 0 or spend <= 0 else spend / convs
        actual_roas = None if spend <= 0 or conv_val is None or conv_val <= 0 else conv_val / spend

        has_target = target_cpa is not None or target_roas is not None
        is_budget_constrained_for_bidding = lost_budget is not None and lost_budget >= LOOSE_TARGET_BUDGET_IS_MIN
        cold_start_abstained = bool(
            has_target and (convs is None or convs < MIN_CONVERSIONS_TARGET_EVAL or spend <= 0)
        )

        loose_target_risk = False
        tight_target_risk = False
        risk_reasons: list[str] = []

        if has_target and not cold_start_abstained:
            if target_cpa is not None and actual_cpa is not None:
                if is_budget_constrained_for_bidding and target_cpa > LOOSE_TCPA_MULTIPLIER * actual_cpa:
                    loose_target_risk = True
                    risk_reasons.append(
                        f"budget-limited tCPA ({_q(target_cpa)}) is >1.25x actual CPA ({_q(actual_cpa)}) "
                        "(post-Aug-17-2026 Smart Bidding loose-target inflation risk)"
                    )
                elif target_cpa < TIGHT_TCPA_MULTIPLIER * actual_cpa:
                    tight_target_risk = True
                    risk_reasons.append(
                        f"tCPA ({_q(target_cpa)}) is <0.50x actual CPA ({_q(actual_cpa)}), risking delivery starvation"
                    )
            if target_roas is not None and actual_roas is not None:
                if is_budget_constrained_for_bidding and target_roas < LOOSE_TROAS_MULTIPLIER * actual_roas:
                    loose_target_risk = True
                    risk_reasons.append(
                        f"budget-limited tROAS ({_q(target_roas)}) is <0.80x actual ROAS ({_q(actual_roas)}) "
                        "(post-Aug-17-2026 Smart Bidding loose-target inflation risk)"
                    )
                elif target_roas > TIGHT_TROAS_MULTIPLIER * actual_roas:
                    tight_target_risk = True
                    risk_reasons.append(
                        f"tROAS ({_q(target_roas)}) is >1.75x actual ROAS ({_q(actual_roas)}), risking delivery starvation"
                    )

        item = {
            "campaign_id": camp_id,
            "name": name,
            "status": status,
            "constraint": constraint,
            "bidding_strategy": strategy,
            "search_is": _q(search_is, "0.0001"),
            "is_lost_budget": _q(lost_budget, "0.0001"),
            "is_lost_rank": _q(lost_rank, "0.0001"),
            "target_cpa": _q(target_cpa),
            "actual_cpa": _q(actual_cpa),
            "target_roas": _q(target_roas),
            "actual_roas": _q(actual_roas),
            "cold_start_abstained": cold_start_abstained,
            "loose_target_risk": loose_target_risk,
            "tight_target_risk": tight_target_risk,
            "risk_reasons": risk_reasons,
        }
        results.append(item)
        if loose_target_risk:
            loose_target_alerts.append(item)
        if tight_target_risk:
            tight_target_alerts.append(item)

    return {
        "campaigns": results,
        "budget_limited_campaign_ids": sorted(set(budget_limited_ids)),
        "rank_limited_campaign_ids": sorted(set(rank_limited_ids)),
        "loose_target_alerts": loose_target_alerts,
        "tight_target_alerts": tight_target_alerts,
    }


_DISAPPROVED_STATUSES = frozenset({"disapproved", "rejected", "suspended", "limited", "error", "not approved"})
_PMAX_CHANNEL_ALIASES = {
    "google search": "SEARCH",
    "search": "SEARCH",
    "shopping": "SHOPPING",
    "google shopping": "SHOPPING",
    "youtube": "YOUTUBE",
    "display": "DISPLAY",
    "google display": "DISPLAY",
    "discover": "DISCOVER",
    "gmail": "GMAIL",
    "maps": "MAPS",
    "google maps": "MAPS",
    "search partners": "SEARCH_PARTNERS",
    "search_partners": "SEARCH_PARTNERS",
}
_PMAX_CANONICAL_ORDER = ("SEARCH", "SHOPPING", "YOUTUBE", "DISPLAY", "DISCOVER", "GMAIL", "MAPS", "SEARCH_PARTNERS")
_PMAX_BLEED_CHANNELS = frozenset({"DISPLAY", "YOUTUBE", "SEARCH_PARTNERS"})
_PMAX_CORE_CHANNELS = frozenset({"SEARCH", "SHOPPING"})


def analyze_shopping_products(
    products: Sequence[Mapping[str, Any]],
    *,
    bleeder_min_spend: Decimal = Decimal("20"),
    bleeder_min_clicks: Decimal = Decimal("10"),
    top_n: int = 15,
) -> dict[str, Any]:
    """Bucket Shopping/Merchant Center SKUs into disapproved, zombie, bleeder, and top performers."""

    total_spend = Decimal("0")
    total_impr = Decimal("0")
    total_clicks = Decimal("0")
    total_convs = Decimal("0")
    total_conv_val = Decimal("0")
    bleeder_spend = Decimal("0")
    zero_conv_spend = Decimal("0")

    disapproved_skus: list[dict[str, Any]] = []
    zombie_skus: list[dict[str, Any]] = []
    bleeder_skus: list[dict[str, Any]] = []
    performers: list[dict[str, Any]] = []

    # Missing conversions are unknown: no bleeder or zero-conversion call is made.
    conversions_known = not any(_row_conversions_unknown(row) for row in products)
    # Aggregate rows with the same product_id before evaluating bleeder / zombie thresholds.
    aggregated: dict[str, dict[str, Any]] = {}
    for row in products:
        pid = str(row.get("product_id") or row.get("title") or "unknown").strip()
        title = str(row.get("title") or pid).strip()
        spend = _dec(row.get("spend"), Decimal("0")) or Decimal("0")
        impr = _dec(row.get("impressions"), Decimal("0")) or Decimal("0")
        clicks = _dec(row.get("clicks"), Decimal("0")) or Decimal("0")
        convs = _dec(row.get("conversions"), Decimal("0")) or Decimal("0")
        conv_val = _dec(row.get("conversion_value"), Decimal("0")) or Decimal("0")
        approval = str(row.get("approval_status") or "").strip().lower() or None
        price_comp = row.get("price_competitiveness")

        row_disapproved = bool(
            approval
            and (
                approval in _DISAPPROVED_STATUSES
                or approval.startswith("disapproved")
                or approval.startswith("not approved")
            )
        )
        entry = aggregated.get(pid)
        if entry is None:
            entry = {
                "product_id": pid,
                "title": title,
                "approval_status": approval,
                "is_disapproved": row_disapproved,
                "price_competitiveness": price_comp,
                "spend": Decimal("0"),
                "impressions": Decimal("0"),
                "clicks": Decimal("0"),
                "conversions": Decimal("0"),
                "conversion_value": Decimal("0"),
            }
            aggregated[pid] = entry
        else:
            if row_disapproved:
                entry["is_disapproved"] = True
                entry["approval_status"] = approval
            elif not entry["approval_status"] and approval:
                entry["approval_status"] = approval
            if entry["price_competitiveness"] is None and price_comp is not None:
                entry["price_competitiveness"] = price_comp
        entry["spend"] += spend
        entry["impressions"] += impr
        entry["clicks"] += clicks
        entry["conversions"] += convs
        entry["conversion_value"] += conv_val

    for entry in aggregated.values():
        pid = entry["product_id"]
        title = entry["title"]
        spend = entry["spend"]
        impr = entry["impressions"]
        clicks = entry["clicks"]
        convs = entry["conversions"]
        conv_val = entry["conversion_value"]
        approval = entry["approval_status"]
        price_comp = entry["price_competitiveness"]
        is_disapproved = entry["is_disapproved"]

        total_spend += spend
        total_impr += impr
        total_clicks += clicks
        total_convs += convs
        total_conv_val += conv_val

        roas = None if spend <= 0 else conv_val / spend
        cpa = None if convs <= 0 else spend / convs
        ctr_pct = None if impr <= 0 else (clicks / impr) * Decimal("100")

        summary = {
            "product_id": pid,
            "title": title,
            "approval_status": approval,
            "price_competitiveness": price_comp,
            "impressions": _q(impr),
            "clicks": _q(clicks),
            "spend": _q(spend),
            "conversions": _q(convs),
            "conversion_value": _q(conv_val),
            "roas": _q(roas),
            "cpa": _q(cpa),
            "ctr_pct": _q(ctr_pct),
        }

        if conversions_known and convs == 0 and spend > 0:
            zero_conv_spend += spend

        if is_disapproved:
            disapproved_skus.append(summary)
        elif impr == 0 and clicks == 0:
            zombie_skus.append(summary)
        elif (
            conversions_known
            and convs == 0
            and spend > 0
            and (spend >= bleeder_min_spend or clicks >= bleeder_min_clicks)
        ):
            bleeder_spend += spend
            bleeder_skus.append(summary)
        elif convs > 0:
            performers.append(summary)

    disapproved_skus.sort(key=lambda item: (-(item["spend"] or 0.0), item["product_id"]))
    zombie_skus.sort(key=lambda item: item["product_id"])
    bleeder_skus.sort(key=lambda item: (-(item["spend"] or 0.0), -(item["clicks"] or 0.0), item["product_id"]))
    performers.sort(
        key=lambda item: (
            -(item["conversion_value"] or 0.0),
            -(item["conversions"] or 0.0),
            -(item["roas"] or 0.0),
            item["product_id"],
        )
    )

    bleeder_share = None if total_spend == 0 else (bleeder_spend / total_spend) * Decimal("100")
    zero_conv_share = None if total_spend == 0 else (zero_conv_spend / total_spend) * Decimal("100")

    return {
        "product_count": len(aggregated),
        "total_spend": _q(total_spend),
        "total_impressions": _q(total_impr),
        "total_clicks": _q(total_clicks),
        "total_conversions": _q(total_convs),
        "total_conversion_value": _q(total_conv_val),
        "disapproved_count": len(disapproved_skus),
        "zombie_count": len(zombie_skus),
        "bleeder_count": len(bleeder_skus),
        "bleeder_spend": _q(bleeder_spend),
        "bleeder_spend_share_pct": _q(bleeder_share),
        "waste_spend_share_pct": _q(bleeder_share),
        "conversions_known": conversions_known,
        "zero_conversion_spend": _q(zero_conv_spend) if conversions_known else None,
        "zero_conversion_spend_share_pct": _q(zero_conv_share) if conversions_known else None,
        "disapproved_skus": disapproved_skus,
        "zombie_skus": zombie_skus,
        "bleeder_skus": bleeder_skus,
        "top_performers": performers[:top_n],
    }


def _normalize_pmax_channel(raw: Any) -> str:
    cleaned = re.sub(r"\s+", " ", str(raw or "UNKNOWN").strip().lower())
    if cleaned in _PMAX_CHANNEL_ALIASES:
        return _PMAX_CHANNEL_ALIASES[cleaned]
    return cleaned.upper().replace(" ", "_")


def analyze_pmax_channels(
    pmax_channels: Sequence[Mapping[str, Any]],
    *,
    bleed_share_threshold_pct: Decimal = Decimal("25"),
) -> dict[str, Any]:
    """Compute PMax channel spend/ROAS/CPA mix, feed-only vs full-asset mode, and bleed alerts."""

    total_spend = Decimal("0")
    total_convs = Decimal("0")
    total_val = Decimal("0")
    by_channel: dict[str, dict[str, Decimal]] = {}
    by_campaign: dict[str, dict[str, Any]] = {}

    for row in pmax_channels:
        ch = _normalize_pmax_channel(row.get("channel"))
        camp_id = str(row.get("campaign_id") or row.get("campaign_name") or "pmax-campaign")
        camp_name = str(row.get("campaign_name") or camp_id)
        spend = _dec(row.get("spend"), Decimal("0")) or Decimal("0")
        impr = _dec(row.get("impressions"), Decimal("0")) or Decimal("0")
        clicks = _dec(row.get("clicks"), Decimal("0")) or Decimal("0")
        convs = _dec(row.get("conversions"), Decimal("0")) or Decimal("0")
        conv_val = _dec(row.get("conversion_value"), Decimal("0")) or Decimal("0")

        total_spend += spend
        total_convs += convs
        total_val += conv_val

        bucket = by_channel.setdefault(
            ch,
            {
                "spend": Decimal("0"),
                "impressions": Decimal("0"),
                "clicks": Decimal("0"),
                "conversions": Decimal("0"),
                "conversion_value": Decimal("0"),
            },
        )
        bucket["spend"] += spend
        bucket["impressions"] += impr
        bucket["clicks"] += clicks
        bucket["conversions"] += convs
        bucket["conversion_value"] += conv_val

        camp = by_campaign.setdefault(
            camp_id,
            {
                "campaign_id": camp_id,
                "campaign_name": camp_name,
                "total_spend": Decimal("0"),
                "shopping_spend": Decimal("0"),
                "non_shopping_spend": Decimal("0"),
                "using_product_data": None,
                "using_video": None,
                "channels_seen": set(),
            },
        )
        camp["total_spend"] += spend
        camp["channels_seen"].add(ch)
        if ch == "SHOPPING":
            camp["shopping_spend"] += spend
        elif ch not in {"SEARCH"}:
            camp["non_shopping_spend"] += spend
        if isinstance(row.get("using_product_data"), bool):
            camp["using_product_data"] = bool(camp["using_product_data"] or row["using_product_data"])
        if isinstance(row.get("using_video"), bool):
            camp["using_video"] = bool(camp["using_video"] or row["using_video"])

    order_map = {name: idx for idx, name in enumerate(_PMAX_CANONICAL_ORDER)}
    channel_rows: list[dict[str, Any]] = []
    for ch, metrics in sorted(by_channel.items(), key=lambda kv: (order_map.get(kv[0], 99), -kv[1]["spend"], kv[0])):
        sp = metrics["spend"]
        cv = metrics["conversions"]
        val = metrics["conversion_value"]
        impr = metrics["impressions"]
        cl = metrics["clicks"]
        share = None if total_spend == 0 else (sp / total_spend) * Decimal("100")
        roas = None if sp <= 0 else val / sp
        cpa = None if cv <= 0 else sp / cv
        ctr_pct = None if impr <= 0 else (cl / impr) * Decimal("100")
        channel_rows.append(
            {
                "channel": ch,
                "spend": _q(sp),
                "spend_share_pct": _q(share),
                "impressions": _q(impr),
                "clicks": _q(cl),
                "conversions": _q(cv),
                "conversion_value": _q(val),
                "roas": _q(roas),
                "cpa": _q(cpa),
                "ctr_pct": _q(ctr_pct),
            }
        )

    campaign_summaries: list[dict[str, Any]] = []
    for _, camp in sorted(by_campaign.items()):
        non_shop_share = (
            Decimal("0") if camp["total_spend"] == 0 else (camp["non_shopping_spend"] / camp["total_spend"]) * Decimal("100")
        )
        if camp["using_product_data"] is True and camp["using_video"] is False and non_shop_share < Decimal("5"):
            mode = "feed_only"
        elif camp["using_video"] is True or non_shop_share >= Decimal("5"):
            mode = "full_asset"
        elif camp["using_product_data"] is True and camp["channels_seen"] <= {"SHOPPING", "SEARCH"}:
            mode = "feed_only"
        else:
            mode = "unknown"
        campaign_summaries.append(
            {
                "campaign_id": camp["campaign_id"],
                "campaign_name": camp["campaign_name"],
                "asset_mode": mode,
                "using_product_data": camp["using_product_data"],
                "using_video": camp["using_video"],
                "total_spend": _q(camp["total_spend"]),
                "channels": sorted(camp["channels_seen"]),
            }
        )

    bleed_spend = sum((m["spend"] for ch, m in by_channel.items() if ch in _PMAX_BLEED_CHANNELS), Decimal("0"))
    bleed_convs = sum((m["conversions"] for ch, m in by_channel.items() if ch in _PMAX_BLEED_CHANNELS), Decimal("0"))
    bleed_val = sum((m["conversion_value"] for ch, m in by_channel.items() if ch in _PMAX_BLEED_CHANNELS), Decimal("0"))
    core_spend = sum((m["spend"] for ch, m in by_channel.items() if ch in _PMAX_CORE_CHANNELS), Decimal("0"))
    core_convs = sum((m["conversions"] for ch, m in by_channel.items() if ch in _PMAX_CORE_CHANNELS), Decimal("0"))
    core_val = sum((m["conversion_value"] for ch, m in by_channel.items() if ch in _PMAX_CORE_CHANNELS), Decimal("0"))

    bleed_share = None if total_spend == 0 else (bleed_spend / total_spend) * Decimal("100")
    bleed_roas = None if bleed_spend <= 0 else bleed_val / bleed_spend
    bleed_cpa = None if bleed_convs <= 0 else bleed_spend / bleed_convs
    core_roas = None if core_spend <= 0 else core_val / core_spend
    core_cpa = None if core_convs <= 0 else core_spend / core_convs

    bleed_flagged = False
    bleed_reason: str | None = None
    if bleed_share is not None and bleed_share >= bleed_share_threshold_pct:
        if bleed_convs == 0 and bleed_spend > 0:
            bleed_flagged = True
            bleed_reason = f"DISPLAY/YOUTUBE/SEARCH_PARTNERS absorb {_q(bleed_share)}% of PMax spend with 0 conversions"
        elif core_roas is not None and core_roas > 0 and bleed_roas is not None and bleed_roas < core_roas * Decimal("0.5"):
            bleed_flagged = True
            bleed_reason = (
                f"DISPLAY/YOUTUBE/SEARCH_PARTNERS absorb {_q(bleed_share)}% of PMax spend at {_q(bleed_roas)}x ROAS "
                f"vs {_q(core_roas)}x on Search/Shopping"
            )
        elif core_cpa is not None and bleed_cpa is not None and bleed_cpa > core_cpa * Decimal("1.5"):
            bleed_flagged = True
            bleed_reason = (
                f"DISPLAY/YOUTUBE/SEARCH_PARTNERS absorb {_q(bleed_share)}% of PMax spend at {_q(bleed_cpa)} CPA "
                f"vs {_q(core_cpa)} on Search/Shopping"
            )
        elif (core_roas is None or core_roas == 0) and core_cpa is None and bleed_roas is not None and bleed_roas < Decimal("1.0"):
            bleed_flagged = True
            bleed_reason = f"DISPLAY/YOUTUBE/SEARCH_PARTNERS absorb {_q(bleed_share)}% of PMax spend at sub-1.0x ROAS ({_q(bleed_roas)}x)"

    return {
        "total_spend": _q(total_spend),
        "total_conversions": _q(total_convs),
        "total_conversion_value": _q(total_val),
        "channels": channel_rows,
        "channels_by_name": {item["channel"]: item for item in channel_rows},
        "campaigns": campaign_summaries,
        "non_search_shopping_bleed": {
            "channels": sorted(_PMAX_BLEED_CHANNELS),
            "spend": _q(bleed_spend),
            "spend_share_pct": _q(bleed_share),
            "conversions": _q(bleed_convs),
            "conversion_value": _q(bleed_val),
            "roas": _q(bleed_roas),
            "cpa": _q(bleed_cpa),
            "core_roas": _q(core_roas),
            "core_cpa": _q(core_cpa),
            "flagged": bleed_flagged,
            "reason": bleed_reason,
        },
    }


def analyze_meta_creative_fatigue(
    creative_windows: Sequence[Mapping[str, Any]],
    *,
    min_spend_7d: Decimal = Decimal("50"),
    min_impressions_7d: Decimal = Decimal("1000"),
    ctr_decay_threshold_pct: Decimal = Decimal("20"),
    cpa_spike_threshold_pct: Decimal = Decimal("25"),
    concentration_threshold_pct: Decimal = Decimal("70"),
) -> dict[str, Any]:
    """Detect rolling 7d vs 28d creative fatigue and Andromeda entity-ID concentration."""

    creatives_out: list[dict[str, Any]] = []
    fatigued: list[dict[str, Any]] = []
    evaluated_count = 0
    entity_spend: dict[str, Decimal] = defaultdict(Decimal)
    entity_creatives: dict[str, list[str]] = defaultdict(list)
    total_entity_spend = Decimal("0")

    for row in creative_windows:
        cid = str(row.get("creative_id") or row.get("creative_name") or "unknown").strip()
        cname = str(row.get("creative_name") or cid).strip()
        entity = str(row.get("entity_id") or cid).strip()

        spend_7d = _dec(row.get("spend_7d"), Decimal("0")) or Decimal("0")
        impr_7d = _dec(row.get("impressions_7d"))
        clicks_7d = _dec(row.get("clicks_7d"))
        convs_7d = _dec(row.get("conversions_7d"))
        freq_7d = _dec(row.get("frequency_7d"))
        ctr_7d, ctr_28d = _normalize_ctr_pair(
            row.get("ctr_7d"),
            row.get("ctr_28d"),
            impr_7d,
            clicks_7d,
            unit_7d=row.get("ctr_7d_unit"),
            unit_28d=row.get("ctr_28d_unit"),
            impr_28d=_dec(row.get("impressions_28d")),
            clicks_28d=_dec(row.get("clicks_28d")),
        )
        cpa_7d = _dec(row.get("cpa_7d"))
        if cpa_7d is None and convs_7d is not None and convs_7d > 0 and spend_7d > 0:
            cpa_7d = spend_7d / convs_7d

        spend_28d = _dec(row.get("spend_28d"))
        freq_28d = _dec(row.get("frequency_28d"))
        cpa_28d = _dec(row.get("cpa_28d"))

        basis_spend = spend_28d if spend_28d is not None else spend_7d
        entity_spend[entity] += basis_spend
        entity_creatives[entity].append(cid)
        total_entity_spend += basis_spend

        sufficient_volume = spend_7d >= min_spend_7d and (impr_7d is None or impr_7d >= min_impressions_7d)
        if sufficient_volume:
            evaluated_count += 1

        freq_rising = bool(freq_7d is not None and freq_28d is not None and freq_7d > freq_28d)
        freq_change_pct = (
            None if (freq_7d is None or freq_28d is None or freq_28d == 0) else ((freq_7d - freq_28d) / freq_28d) * Decimal("100")
        )
        ctr_drop_pct = (
            None if (ctr_7d is None or ctr_28d is None or ctr_28d == 0) else ((ctr_28d - ctr_7d) / ctr_28d) * Decimal("100")
        )
        cpa_increase_pct = (
            None if (cpa_7d is None or cpa_28d is None or cpa_28d == 0) else ((cpa_7d - cpa_28d) / cpa_28d) * Decimal("100")
        )

        ctr_decayed = bool(ctr_drop_pct is not None and ctr_drop_pct >= ctr_decay_threshold_pct)
        cpa_spiked = bool(cpa_increase_pct is not None and cpa_increase_pct >= cpa_spike_threshold_pct)
        is_fatigued = bool(sufficient_volume and freq_rising and (ctr_decayed or cpa_spiked))

        reasons: list[str] = []
        if is_fatigued:
            reasons.append(f"frequency rose from {_q(freq_28d)} (28d) to {_q(freq_7d)} (7d)")
            if ctr_decayed:
                ctr_thr = f"{ctr_decay_threshold_pct.normalize():f}"
                reasons.append(f"CTR decayed by {_q(ctr_drop_pct)}% (>={ctr_thr}%)")
            if cpa_spiked:
                cpa_thr = f"{cpa_spike_threshold_pct.normalize():f}"
                reasons.append(f"CPA spiked by {_q(cpa_increase_pct)}% (>={cpa_thr}%)")

        item = {
            "creative_id": cid,
            "creative_name": cname,
            "entity_id": entity,
            "spend_7d": _q(spend_7d),
            "spend_28d": _q(spend_28d),
            "frequency_7d": _q(freq_7d),
            "frequency_28d": _q(freq_28d),
            "frequency_change_pct": _q(freq_change_pct),
            "ctr_7d": _q(ctr_7d, "0.0001"),
            "ctr_28d": _q(ctr_28d, "0.0001"),
            "ctr_drop_pct": _q(ctr_drop_pct),
            "cpa_7d": _q(cpa_7d),
            "cpa_28d": _q(cpa_28d),
            "cpa_increase_pct": _q(cpa_increase_pct),
            "sufficient_volume": sufficient_volume,
            "fatigued": is_fatigued,
            "reasons": reasons,
        }
        creatives_out.append(item)
        if is_fatigued:
            fatigued.append(item)

    ranked_entities = sorted(entity_spend.items(), key=lambda kv: (-kv[1], kv[0]))
    top_2_spend = sum((sp for _, sp in ranked_entities[:2]), Decimal("0"))
    top_2_share = None if total_entity_spend == 0 else (top_2_spend / total_entity_spend) * Decimal("100")
    concentration_warning = bool(top_2_share is not None and top_2_share > concentration_threshold_pct)

    entity_clusters = [
        {
            "entity_id": ent,
            "creative_count": len(entity_creatives[ent]),
            "spend": _q(sp),
            "spend_share_pct": _q(None if total_entity_spend == 0 else (sp / total_entity_spend) * Decimal("100")),
        }
        for ent, sp in ranked_entities
    ]

    fatigued.sort(key=lambda item: (-(item["spend_7d"] or 0.0), item["creative_id"]))

    return {
        "creative_count": len(creative_windows),
        "evaluated_count": evaluated_count,
        "fatigued_count": len(fatigued),
        "fatigued_creatives": fatigued,
        "creatives": creatives_out,
        "entity_diversity": {
            "unique_entity_count": len(entity_spend),
            "total_spend": _q(total_entity_spend),
            "top_2_entity_spend_share_pct": _q(top_2_share),
            "concentration_warning": concentration_warning,
            "entity_clusters": entity_clusters,
        },
    }


def _signal(snapshot: Mapping[str, Any], key: str) -> Any:
    signals = snapshot.get("account_signals")
    if isinstance(signals, Mapping):
        return signals.get(key)
    return None


def _is_cold_start(snapshot: Mapping[str, Any], kind: str) -> bool:
    signals = snapshot.get("account_signals")
    if isinstance(signals, Mapping):
        if signals.get("cold_start") is True or signals.get(kind) is True:
            return True
    if kind == "account_cold_start":
        spend = _dec(snapshot.get("spend"))
        if spend is not None and spend == 0 and not (snapshot.get("campaigns") or []):
            return True
    return False


def _evaluate_google_tier1(snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    conv_actions = snapshot.get("conversion_actions") or []
    keywords = snapshot.get("keywords") or []
    search_terms = snapshot.get("search_terms") or []
    campaigns = snapshot.get("campaigns") or []

    # 1. G42: Conversion actions defined
    if not conv_actions:
        findings.append(
            _finding(
                "G42",
                "unknown",
                evidence=[],
                confidence="none",
                observation="No conversion_actions inventory was supplied in the snapshot.",
                diagnosis="Cannot verify primary bidding conversion actions without conversion_actions export.",
                recommendation="Export Google Ads conversion actions (including primary_for_goal and mutable status).",
            )
        )
    else:
        active_actions = [
            a
            for a in conv_actions
            if str(a.get("status") or "enabled").lower() not in {"removed", "disabled", "hidden"}
        ]
        has_primary_flag = any(isinstance(a.get("primary_for_goal"), bool) for a in active_actions)
        active_primary = [
            a
            for a in active_actions
            if a.get("primary_for_goal") is True
        ]
        immutable_only = all(a.get("mutable") is False for a in conv_actions)
        if active_actions and not has_primary_flag:
            findings.append(
                _finding(
                    "G42",
                    "unknown",
                    evidence=[],
                    confidence="none",
                    observation="No active conversion action declares a boolean primary_for_goal field.",
                    diagnosis="Cannot verify primary bidding conversion goals without explicit primary_for_goal boolean status.",
                    recommendation="Export Google Ads conversion actions with Action optimization / primary_for_goal included.",
                )
            )
        elif active_primary:
            findings.append(
                _finding(
                    "G42",
                    "pass",
                    evidence=[{"active_primary_actions": [a.get("name") for a in active_primary]}],
                    confidence="high",
                    observation=f"{len(active_primary)} active primary conversion action(s) configured.",
                    diagnosis="Primary conversion goals are defined for bidding.",
                    recommendation="Keep primary conversion goals aligned with business revenue outcomes.",
                )
            )
        elif immutable_only:
            findings.append(
                _finding(
                    "G42",
                    "unknown",
                    evidence=[],
                    confidence="none",
                    observation="Conversion actions are marked mutable=false (system-managed or immutable).",
                    diagnosis="Abstaining under #50 immutability guard; cannot recommend mutating immutable conversion actions.",
                    recommendation="Verify goal configuration directly in Google Ads UI or add a separate mutable primary action.",
                )
            )
        else:
            findings.append(
                _finding(
                    "G42",
                    "fail",
                    evidence=[{"conversion_actions_count": len(conv_actions), "active_primary_count": 0}],
                    confidence="high",
                    observation=f"Found {len(conv_actions)} conversion action(s) but 0 active primary actions.",
                    diagnosis="Smart Bidding has no active primary conversion goal to optimize against.",
                    recommendation="Configure at least one verified active conversion action as primary_for_goal.",
                )
            )

    # 2. G43: Enhanced conversions
    ec_sig = _signal(snapshot, "enhanced_conversions")
    if ec_sig is None and conv_actions:
        ec_flags = [a.get("enhanced_conversions_enabled") for a in conv_actions if "enhanced_conversions_enabled" in a]
        if ec_flags:
            ec_sig = any(flag is True for flag in ec_flags)
    if ec_sig is None:
        findings.append(
            _finding(
                "G43",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Enhanced conversions status was not supplied in the snapshot.",
                diagnosis="Cannot determine whether Enhanced Conversions are enabled or eligible.",
                recommendation="Supply account_signals.enhanced_conversions or conversion action diagnostics.",
            )
        )
    elif ec_sig == "not_applicable" or (isinstance(ec_sig, Mapping) and ec_sig.get("applicable") is False):
        findings.append(
            _finding(
                "G43",
                "not_applicable",
                evidence=[],
                confidence="none",
                observation="Enhanced conversions marked not applicable for this account or vertical.",
                diagnosis="Control excluded from health denominator due to non-applicability.",
                recommendation="No action required.",
            )
        )
    else:
        enabled = (
            ec_sig is True
            or str(ec_sig).lower() in {"enabled", "active", "true"}
            or (isinstance(ec_sig, Mapping) and ec_sig.get("enabled") is True)
        )
        findings.append(
            _finding(
                "G43",
                "pass" if enabled else "fail",
                evidence=[{"enhanced_conversions": ec_sig}],
                confidence="high",
                observation=f"Enhanced conversions status observed as {ec_sig!r}.",
                diagnosis="Enhanced conversions active." if enabled else "Enhanced conversions disabled on eligible account.",
                recommendation="Maintain hashed first-party match quality." if enabled else "Enable Enhanced Conversions subject to consent policy.",
            )
        )

    # 3. G45: Consent signals and regional requirements
    consent_sig = _signal(snapshot, "consent_mode")
    if consent_sig is None:
        findings.append(
            _finding(
                "G45",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Consent Mode status was not supplied in the snapshot.",
                diagnosis="Cannot verify regional consent signal compliance without consent_mode diagnostics.",
                recommendation="Provide Consent Mode v2 diagnostics via account_signals.consent_mode.",
            )
        )
    elif consent_sig == "not_applicable" or (isinstance(consent_sig, Mapping) and consent_sig.get("applicable") is False):
        findings.append(
            _finding(
                "G45",
                "not_applicable",
                evidence=[],
                confidence="none",
                observation="Regional consent mode requirements marked not applicable.",
                diagnosis="Control excluded from health denominator.",
                recommendation="No action required.",
            )
        )
    else:
        ok = (
            consent_sig is True
            or str(consent_sig).lower() in {"v2", "advanced", "basic", "configured", "enabled", "active"}
            or (isinstance(consent_sig, Mapping) and consent_sig.get("configured") is True)
        )
        findings.append(
            _finding(
                "G45",
                "pass" if ok else "fail",
                evidence=[{"consent_mode": consent_sig}],
                confidence="high",
                observation=f"Consent Mode signal observed as {consent_sig!r}.",
                diagnosis="Consent signals are configured." if ok else "Required regional consent signals are missing or disabled.",
                recommendation="Audit consent tag firing periodically." if ok else "Implement Google Consent Mode v2 for applicable regions.",
            )
        )

    # 4. G-CT1: No duplicate counting (#50 mutable=false guard!)
    if not conv_actions:
        findings.append(
            _finding(
                "G-CT1",
                "unknown",
                evidence=[],
                confidence="none",
                observation="No conversion_actions inventory was supplied.",
                diagnosis="Cannot check for duplicate primary conversion counting without conversion_actions.",
                recommendation="Export conversion_actions with primary_for_goal, origin, counting_type, and mutable.",
            )
        )
    else:
        active_actions_ct = [
            a
            for a in conv_actions
            if str(a.get("status") or "enabled").lower() not in {"removed", "disabled", "hidden"}
        ]
        has_primary_flag_ct = any(isinstance(a.get("primary_for_goal"), bool) for a in active_actions_ct)
        primary_actions = [
            a
            for a in active_actions_ct
            if a.get("primary_for_goal") is True
        ]
        if not has_primary_flag_ct:
            findings.append(
                _finding(
                    "G-CT1",
                    "unknown",
                    evidence=[],
                    confidence="none",
                    observation="No active conversion action declares a boolean primary_for_goal field.",
                    diagnosis="Cannot check for duplicate primary conversion counting without explicit primary_for_goal boolean status.",
                    recommendation="Export conversion_actions with primary_for_goal, origin, counting_type, and mutable.",
                )
            )
        elif not primary_actions:
            findings.append(
                _finding(
                    "G-CT1",
                    "unknown",
                    evidence=[],
                    confidence="none",
                    observation="No active primary conversion actions are configured.",
                    diagnosis="Cannot assess duplicate primary conversion overlap when zero active primary actions exist.",
                    recommendation="Configure at least one active primary conversion action, then re-check counting overlap.",
                )
            )
        else:
            by_category: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
            for act in primary_actions:
                cat = str(act.get("category") or "default").lower()
                by_category[cat].append(act)

            duplicate_groups: list[dict[str, Any]] = []
            immutable_conflict = False
            for cat, items in sorted(by_category.items()):
                origins = {str(a.get("origin") or "unknown").lower() for a in items}
                if len(items) > 1 and len(origins) > 1:
                    if any(a.get("mutable") is False for a in items):
                        immutable_conflict = True
                    else:
                        duplicate_groups.append(
                            {"category": cat, "actions": [a.get("name") for a in items], "origins": sorted(origins)}
                        )
            lead_many_mutable: list[str] = []
            for act in primary_actions:
                cat = str(act.get("category") or "").lower()
                ctype = str(act.get("counting_type") or "").lower()
                if "lead" in cat and ctype in {"many_per_click", "every"}:
                    if act.get("mutable") is False:
                        immutable_conflict = True
                    else:
                        lead_many_mutable.append(str(act.get("name") or "lead"))

            if duplicate_groups or lead_many_mutable:
                findings.append(
                    _finding(
                        "G-CT1",
                        "fail",
                        evidence=[{"duplicate_groups": duplicate_groups, "lead_many_per_click": lead_many_mutable}],
                        confidence="high",
                        observation="Detected duplicate primary conversion origins or lead many-per-click counting.",
                        diagnosis="Overlapping primary conversion actions inflate conversion counts and distort Smart Bidding.",
                        recommendation="Set duplicate or imported secondary origins to secondary_for_goal and count leads as one_per_click.",
                    )
                )
            elif immutable_conflict:
                findings.append(
                    _finding(
                        "G-CT1",
                        "unknown",
                        evidence=[],
                        confidence="none",
                        observation="Potential overlapping primary conversion action involves a mutable=false (immutable) action.",
                        diagnosis="Abstaining under #50 guard: immutable conversion actions cannot be removed or modified directly.",
                        recommendation="Inspect campaign-level custom goals or account-default settings instead of mutating the immutable action.",
                    )
                )
            else:
                findings.append(
                    _finding(
                        "G-CT1",
                        "pass",
                        evidence=[{"primary_actions_checked": len(primary_actions)}],
                        confidence="high",
                        observation=f"Checked {len(primary_actions)} primary conversion action(s) with no duplicate origin overlap.",
                        diagnosis="Conversion counting configuration shows no duplicate primary overlap.",
                        recommendation="Re-verify after adding GA4 imports or server-side tags.",
                    )
                )

    # 5. G14: Negative-keyword governance (#75 safety guard!)
    sb = detect_keyword_self_blocking(keywords)
    if not sb["abstained"] and (sb["positive_count"] == 0 or sb["negative_count"] == 0):
        # An inventory with no active negatives (or no active positives) cannot prove
        # "no self-blocking": the other list was most likely not exported.
        missing_side = "negative" if sb["negative_count"] == 0 else "positive"
        sb = dict(sb)
        sb["abstained"] = True
        sb["abstain_reason"] = (
            f"no active {missing_side} keywords were supplied, so self-blocking cannot be evaluated"
        )
    if sb["abstained"]:
        findings.append(
            _finding(
                "G14",
                "unknown",
                evidence=[],
                confidence="none",
                observation=f"Abstained on negative-keyword self-blocking: {sb['abstain_reason']}.",
                diagnosis=(
                    "Keyword inventory is incomplete: it lacks explicit boolean is_negative polarity, "
                    "verified scope, or one of the positive and negative lists (#75 guard)."
                ),
                recommendation="Provide both positive and negative keyword exports with explicit is_negative, scope, and match_type.",
            )
        )
    elif sb["conflicts"]:
        findings.append(
            _finding(
                "G14",
                "fail",
                evidence=[{"conflict_count": len(sb["conflicts"]), "conflicts": sb["conflicts"][:10]}],
                confidence="high",
                observation=f"Detected {len(sb['conflicts'])} in-scope negative-to-positive self-blocking conflict(s).",
                diagnosis="Active negative keywords match active positive keywords within the same scope.",
                recommendation="Review and remove or narrow the blocking negative keywords.",
            )
        )
    else:
        findings.append(
            _finding(
                "G14",
                "pass",
                evidence=[{"positive_count": sb["positive_count"], "negative_count": sb["negative_count"], "conflicts": 0}],
                confidence="high",
                observation=f"Evaluated {sb['positive_count']} positive and {sb['negative_count']} negative keywords with 0 conflicts.",
                diagnosis="No in-scope self-blocking conflicts found.",
                recommendation="Continue auditing negative keyword lists on regular cadence.",
            )
        )

    # 6. G16: Material irrelevant search-term spend (#53 cold-start guard!)
    if not search_terms:
        findings.append(
            _finding(
                "G16",
                "unknown",
                evidence=[],
                confidence="none",
                observation="No search_terms report data was supplied.",
                diagnosis="Cannot evaluate irrelevant search-term waste without search_terms.",
                recommendation="Export the Google Ads Search Terms report for the audit window.",
            )
        )
    elif any(_row_conversions_unknown(row) for row in search_terms if str(row.get("search_term") or "").strip()):
        findings.append(
            _finding(
                "G16",
                "unknown",
                evidence=[],
                confidence="none",
                observation="The search terms export has no recognized conversions column.",
                diagnosis="Conversions are unknown, so zero-conversion waste cannot be measured.",
                recommendation="Re-export the Search Terms report with a Conversions column.",
            )
        )
    else:
        ng = analyze_search_term_ngrams(search_terms)
        st_spend = _dec(ng["total_spend"], Decimal("0")) or Decimal("0")
        st_clicks = _dec(ng["total_clicks"], Decimal("0")) or Decimal("0")
        st_convs = _dec(ng["total_conversions"], Decimal("0")) or Decimal("0")
        if _is_cold_start(snapshot, "account_cold_start") or _is_cold_start(snapshot, "conversion_cold_start") or st_spend == 0 or (st_convs == 0 and st_clicks < 30):
            findings.append(
                _finding(
                    "G16",
                    "unknown",
                    evidence=[],
                    confidence="none",
                    observation="Search terms sample is in cold start or below minimum volume.",
                    diagnosis="Abstaining under #53 cold-start guard to avoid false waste claims on immature delivery.",
                    recommendation="Re-evaluate search term waste after accruing >=30 clicks or lag-mature conversions.",
                )
            )
        else:
            waste_pct = _dec(ng["zero_conversion_spend_share_pct"], Decimal("0")) or Decimal("0")
            if waste_pct >= ZERO_CONV_WASTE_FAIL_PCT:
                findings.append(
                    _finding(
                        "G16",
                        "fail",
                        evidence=[
                            {
                                "zero_conversion_spend": ng["zero_conversion_spend"],
                                "total_spend": ng["total_spend"],
                                "zero_conversion_spend_share_pct": ng["zero_conversion_spend_share_pct"],
                                "top_wasted_terms": ng["top_wasted_terms"][:5],
                            }
                        ],
                        confidence="high",
                        observation=f"Zero-conversion search terms account for {ng['zero_conversion_spend_share_pct']}% of search-term spend.",
                        diagnosis="Material budget is bleeding into non-converting search queries.",
                        recommendation="Review top wasted terms and n-grams for business relevance and add scoped negatives.",
                    )
                )
            else:
                findings.append(
                    _finding(
                        "G16",
                        "pass",
                        evidence=[
                            {
                                "zero_conversion_spend_share_pct": ng["zero_conversion_spend_share_pct"],
                                "total_spend": ng["total_spend"],
                            }
                        ],
                        confidence="high",
                        observation=f"Zero-conversion search-term spend share is {ng['zero_conversion_spend_share_pct']}%.",
                        diagnosis="Search-term waste is within acceptable bounds.",
                        recommendation="Keep reviewing n-gram waste trends weekly.",
                    )
                )

    # 7. G-KW1: Zero-impression positive keywords (#75 polarity + #53 cold-start guards!)
    if not keywords:
        findings.append(
            _finding(
                "G-KW1",
                "unknown",
                evidence=[],
                confidence="none",
                observation="No keyword inventory was supplied.",
                diagnosis="Cannot evaluate zero-impression positive keywords without keywords[].",
                recommendation="Export positive keywords with explicit is_negative=false and impressions.",
            )
        )
    elif any(not isinstance(kw.get("is_negative"), bool) for kw in keywords):
        findings.append(
            _finding(
                "G-KW1",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Keyword inventory lacks explicit boolean is_negative polarity.",
                diagnosis="Abstaining under #75 guard: negatives must never enter zero-impression keyword counts.",
                recommendation="Include explicit ad_group_criterion.negative boolean polarity before evaluating G-KW1.",
            )
        )
    elif _is_cold_start(snapshot, "account_cold_start"):
        findings.append(
            _finding(
                "G-KW1",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Account is in cold start.",
                diagnosis="Abstaining under #53 cold-start guard.",
                recommendation="Re-evaluate after initial delivery window completes.",
            )
        )
    else:
        pos_with_impr = [
            kw
            for kw in keywords
            if kw["is_negative"] is False
            and str(kw.get("status") or "enabled").lower() not in {"removed", "paused", "deleted"}
            and kw.get("impressions") is not None
        ]
        if not pos_with_impr:
            findings.append(
                _finding(
                    "G-KW1",
                    "unknown",
                    evidence=[],
                    confidence="none",
                    observation="No active positive keywords with impression metrics found.",
                    diagnosis="Cannot compute zero-impression keyword ratio without impression data on positive keywords.",
                    recommendation="Join impression metrics for the active window to the positive keyword inventory.",
                )
            )
        else:
            zero_impr = [kw for kw in pos_with_impr if (_dec(kw.get("impressions"), Decimal("0")) or Decimal("0")) == 0]
            share = (Decimal(len(zero_impr)) / Decimal(len(pos_with_impr))) * Decimal("100")
            if share > ZERO_IMPR_KW_FAIL_PCT:
                findings.append(
                    _finding(
                        "G-KW1",
                        "fail",
                        evidence=[
                            {
                                "positive_keywords": len(pos_with_impr),
                                "zero_impression_positives": len(zero_impr),
                                "zero_impression_share_pct": _q(share),
                            }
                        ],
                        confidence="high",
                        observation=f"{len(zero_impr)}/{len(pos_with_impr)} ({_q(share)}%) active positive keywords have 0 impressions.",
                        diagnosis="High share of active positive keywords are inert and cluttering ad groups.",
                        recommendation="Audit bids, match types, and low-search-volume status on confirmed positive keywords.",
                    )
                )
            else:
                findings.append(
                    _finding(
                        "G-KW1",
                        "pass",
                        evidence=[
                            {
                                "positive_keywords": len(pos_with_impr),
                                "zero_impression_positives": len(zero_impr),
                                "zero_impression_share_pct": _q(share),
                            }
                        ],
                        confidence="high",
                        observation=f"Zero-impression positive keyword share is {_q(share)}%.",
                        diagnosis="Positive keyword inventory has healthy serving density.",
                        recommendation="Prune confirmed inert positive keywords periodically.",
                    )
                )

    # 8 & 9. G37 (Target CPA/ROAS reasonableness) & G39 (Budget constrained campaigns)
    triage = analyze_budget_is_triage(campaigns)
    target_camps = [c for c in triage["campaigns"] if c["target_cpa"] is not None or c["target_roas"] is not None]
    if not target_camps:
        has_strategies = any(c["bidding_strategy"] is not None for c in triage["campaigns"])
        findings.append(
            _finding(
                "G37",
                "not_applicable" if has_strategies else "unknown",
                evidence=[],
                confidence="none",
                observation="No Target CPA or Target ROAS campaigns observed.",
                diagnosis="Target reasonableness applies only to target-based Smart Bidding campaigns." if has_strategies else "Bidding strategy and target fields were not supplied.",
                recommendation="No action required." if has_strategies else "Export campaign bidding_strategy, target_cpa, and target_roas.",
            )
        )
    elif _is_cold_start(snapshot, "account_cold_start") or _is_cold_start(snapshot, "conversion_cold_start") or all(c["cold_start_abstained"] for c in target_camps):
        findings.append(
            _finding(
                "G37",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Target Smart Bidding campaigns are below minimum conversion volume (<15 conversions) or in cold start.",
                diagnosis="Abstaining under #53 cold-start guard.",
                recommendation="Wait for >=15 lag-mature conversions before tightening or loosening Smart Bidding targets.",
            )
        )
    else:
        alerts = triage["loose_target_alerts"] + triage["tight_target_alerts"]
        if alerts:
            findings.append(
                _finding(
                    "G37",
                    "fail",
                    evidence=[
                        {
                            "loose_target_alerts": [
                                {"campaign_id": a["campaign_id"], "reasons": a["risk_reasons"]}
                                for a in triage["loose_target_alerts"]
                            ],
                            "tight_target_alerts": [
                                {"campaign_id": a["campaign_id"], "reasons": a["risk_reasons"]}
                                for a in triage["tight_target_alerts"]
                            ],
                        }
                    ],
                    confidence="high",
                    observation=f"{len(alerts)} Smart Bidding campaign(s) show material target-to-actual divergence.",
                    diagnosis="Budget-limited loose targets risk post-Aug-17-2026 bid inflation; overly tight targets starve volume.",
                    recommendation="Tighten loose targets toward trailing actual CPA/ROAS on budget-limited campaigns, or relax starved targets.",
                )
            )
        else:
            findings.append(
                _finding(
                    "G37",
                    "pass",
                    evidence=[{"evaluated_target_campaigns": len(target_camps)}],
                    confidence="high",
                    observation=f"Evaluated {len(target_camps)} target-bidding campaign(s) with targets aligned to trailing actuals.",
                    diagnosis="No loose-target inflation or extreme target-starvation risk detected.",
                    recommendation="Monitor target-to-actual spread after budget changes.",
                )
            )

    # G39: Budget constrained campaigns
    is_camps = [c for c in triage["campaigns"] if c["is_lost_budget"] is not None]
    if not is_camps or _is_cold_start(snapshot, "account_cold_start"):
        findings.append(
            _finding(
                "G39",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Search lost impression share (budget) data is missing or account is in cold start.",
                diagnosis="Cannot classify budget constraint without is_lost_budget metrics.",
                recommendation="Export Search lost IS (budget) and Search lost IS (rank) columns.",
            )
        )
    elif triage["budget_limited_campaign_ids"]:
        findings.append(
            _finding(
                "G39",
                "fail",
                evidence=[
                    {
                        "budget_limited_campaign_ids": triage["budget_limited_campaign_ids"],
                        "rank_limited_campaign_ids": triage["rank_limited_campaign_ids"],
                    }
                ],
                confidence="high",
                observation=f"{len(triage['budget_limited_campaign_ids'])} campaign(s) lose >=20% impression share to budget.",
                diagnosis="Campaigns are budget-constrained and missing eligible search auctions.",
                recommendation="Reallocate budget from low-ROAS campaigns or tighten targets before raising budgets.",
            )
        )
    else:
        findings.append(
            _finding(
                "G39",
                "pass",
                evidence=[{"evaluated_campaigns": len(is_camps), "budget_limited": 0}],
                confidence="high",
                observation=f"All {len(is_camps)} evaluated campaign(s) have <20% impression share lost to budget.",
                diagnosis="No material budget-constraint bottleneck detected.",
                recommendation="Continue tracking budget vs rank impression share.",
            )
        )

    # 10. G54: Call extensions / call assets
    call_sig = _signal(snapshot, "call_assets")
    if call_sig is None:
        camp_flags = [c.get("call_assets_enabled") for c in campaigns if c.get("call_assets_enabled") is not None]
        if camp_flags:
            call_sig = any(flag is True for flag in camp_flags)
    if call_sig is None:
        findings.append(
            _finding(
                "G54",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Call assets configuration was not supplied.",
                diagnosis="Cannot evaluate call asset coverage without account_signals.call_assets.",
                recommendation="Provide call_assets status or mark not_applicable when phone leads are unsupported.",
            )
        )
    elif call_sig == "not_applicable" or (isinstance(call_sig, Mapping) and call_sig.get("applicable") is False):
        findings.append(
            _finding(
                "G54",
                "not_applicable",
                evidence=[],
                confidence="none",
                observation="Call assets marked not applicable for this business model.",
                diagnosis="Control excluded from health denominator.",
                recommendation="No action required.",
            )
        )
    else:
        enabled = (
            call_sig is True
            or str(call_sig).lower() in {"enabled", "active", "true"}
            or (isinstance(call_sig, Mapping) and call_sig.get("enabled") is True)
        )
        findings.append(
            _finding(
                "G54",
                "pass" if enabled else "fail",
                evidence=[{"call_assets": call_sig}],
                confidence="high",
                observation=f"Call assets status observed as {call_sig!r}.",
                diagnosis="Call assets are configured." if enabled else "Call assets are missing on a phone-eligible account.",
                recommendation="Verify call scheduling hours." if enabled else "Attach RSA call assets with call reporting enabled.",
            )
        )

    return findings


def _evaluate_meta_tier1(snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    campaigns = snapshot.get("campaigns") or []
    pixel_cold = _is_cold_start(snapshot, "pixel_cold_start")
    account_cold = _is_cold_start(snapshot, "account_cold_start")
    conv_cold = _is_cold_start(snapshot, "conversion_cold_start")

    # 1. M01: Meta Pixel installed
    pixel_sig = _signal(snapshot, "meta_pixel")
    if pixel_sig is None or pixel_cold:
        findings.append(
            _finding(
                "M01",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Pixel is in cold start or meta_pixel signal was not supplied." if pixel_cold else "Meta Pixel status was not supplied.",
                diagnosis="Abstaining under #53 cold-start guard or missing Events Manager diagnostics.",
                recommendation="Verify Pixel receipt in Meta Events Manager and supply account_signals.meta_pixel.",
            )
        )
    else:
        ok = (
            pixel_sig is True
            or str(pixel_sig).lower() in {"active", "installed", "enabled", "true"}
            or (isinstance(pixel_sig, Mapping) and pixel_sig.get("installed") is True)
        )
        findings.append(
            _finding(
                "M01",
                "pass" if ok else "fail",
                evidence=[{"meta_pixel": pixel_sig}],
                confidence="high",
                observation=f"Meta Pixel status observed as {pixel_sig!r}.",
                diagnosis="Meta Pixel is installed and active." if ok else "Meta Pixel is missing or inactive.",
                recommendation="Monitor Events Manager health." if ok else "Install and verify the Meta Pixel on primary web funnel pages.",
            )
        )

    # 2. M02: Conversions API
    capi_sig = _signal(snapshot, "meta_capi")
    if capi_sig is None or pixel_cold:
        findings.append(
            _finding(
                "M02",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Conversions API status missing or Pixel in cold start.",
                diagnosis="Abstaining under #53 cold-start guard or missing CAPI diagnostics.",
                recommendation="Supply account_signals.meta_capi from Events Manager.",
            )
        )
    elif capi_sig == "not_applicable" or (isinstance(capi_sig, Mapping) and capi_sig.get("applicable") is False):
        findings.append(
            _finding(
                "M02",
                "not_applicable",
                evidence=[],
                confidence="none",
                observation="Conversions API marked not applicable.",
                diagnosis="Control excluded from health denominator.",
                recommendation="No action required.",
            )
        )
    else:
        ok = (
            capi_sig is True
            or str(capi_sig).lower() in {"active", "enabled", "true"}
            or (isinstance(capi_sig, Mapping) and capi_sig.get("enabled") is True)
        )
        findings.append(
            _finding(
                "M02",
                "pass" if ok else "fail",
                evidence=[{"meta_capi": capi_sig}],
                confidence="high",
                observation=f"Meta Conversions API status observed as {capi_sig!r}.",
                diagnosis="Server-side Conversions API is active." if ok else "Conversions API is not active alongside Pixel.",
                recommendation="Monitor server event receipt." if ok else "Implement Meta Conversions API with shared event_id.",
            )
        )

    # 3. M03: Event deduplication
    dedup_sig = _signal(snapshot, "event_deduplication")
    if dedup_sig is None:
        findings.append(
            _finding(
                "M03",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Event deduplication status was not supplied.",
                diagnosis="Cannot confirm Pixel/CAPI deduplication without Events Manager diagnostics.",
                recommendation="Supply account_signals.event_deduplication (or not_applicable if single-channel).",
            )
        )
    elif dedup_sig == "not_applicable" or (isinstance(dedup_sig, Mapping) and dedup_sig.get("applicable") is False):
        findings.append(
            _finding(
                "M03",
                "not_applicable",
                evidence=[],
                confidence="none",
                observation="Single-channel tracking only; dual-channel deduplication not applicable.",
                diagnosis="Control excluded from health denominator.",
                recommendation="No action required.",
            )
        )
    else:
        ok = (
            dedup_sig is True
            or str(dedup_sig).lower() in {"verified", "configured", "active", "pass", "true"}
            or (isinstance(dedup_sig, Mapping) and dedup_sig.get("verified") is True)
        )
        findings.append(
            _finding(
                "M03",
                "pass" if ok else "fail",
                evidence=[{"event_deduplication": dedup_sig}],
                confidence="high",
                observation=f"Event deduplication status observed as {dedup_sig!r}.",
                diagnosis="Browser and server events are deduplicated." if ok else "Pixel and CAPI events are not properly deduplicated.",
                recommendation="Keep event_name and event_id aligned." if ok else "Pass matching event_id and event_name on both Pixel and CAPI.",
            )
        )

    # 4. M04: Event Match Quality diagnostics
    emq_sig = _signal(snapshot, "event_match_quality")
    if emq_sig is None or pixel_cold or conv_cold:
        findings.append(
            _finding(
                "M04",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Event Match Quality score missing or event source is in cold start.",
                diagnosis="Abstaining under #53 cold-start guard or missing EMQ diagnostic.",
                recommendation="Provide primary-event EMQ score once sufficient conversion events accrue.",
            )
        )
    else:
        score_val = _dec(emq_sig.get("score") if isinstance(emq_sig, Mapping) else emq_sig)
        if score_val is not None:
            ok = score_val >= META_EMQ_MIN_PASS
        else:
            ok = str(emq_sig).lower() in {"good", "great", "ok", "high", "pass"}
        findings.append(
            _finding(
                "M04",
                "pass" if ok else "fail",
                evidence=[{"event_match_quality": emq_sig}],
                confidence="high",
                observation=f"Event Match Quality observed as {emq_sig!r}.",
                diagnosis="Primary event match quality is healthy." if ok else "Event Match Quality is below recommended >=6.0 threshold.",
                recommendation="Maintain hashed customer parameters." if ok else "Send hashed email, phone, fbp, fbc, and external_id via CAPI.",
            )
        )

    # 5. M05: Domain verification
    dom_sig = _signal(snapshot, "domain_verified")
    if dom_sig is None:
        findings.append(
            _finding(
                "M05",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Domain verification status was not supplied.",
                diagnosis="Cannot verify Business Manager domain status without account_signals.domain_verified.",
                recommendation="Supply Business Manager domain verification status.",
            )
        )
    elif dom_sig == "not_applicable":
        findings.append(
            _finding(
                "M05",
                "not_applicable",
                evidence=[],
                confidence="none",
                observation="Domain verification marked not applicable.",
                diagnosis="Control excluded from health denominator.",
                recommendation="No action required.",
            )
        )
    else:
        ok = dom_sig is True or str(dom_sig).lower() in {"verified", "true"}
        findings.append(
            _finding(
                "M05",
                "pass" if ok else "fail",
                evidence=[{"domain_verified": dom_sig}],
                confidence="high",
                observation=f"Domain verification status observed as {dom_sig!r}.",
                diagnosis="Primary domain is verified." if ok else "Primary domain is not verified in Business Manager.",
                recommendation="Keep DNS TXT verification intact." if ok else "Verify the primary conversion domain in Meta Business Manager.",
            )
        )

    # 6. M13: Learning phase status (#53 cold-start guard!)
    if account_cold or conv_cold or (_dec(snapshot.get("spend"), Decimal("0")) or Decimal("0")) == 0:
        findings.append(
            _finding(
                "M13",
                "unknown",
                evidence=[],
                confidence="none",
                observation="Account or conversions in cold start (zero spend or immature delivery).",
                diagnosis="Abstaining under #53 cold-start guard: new campaigns start in learning phase by design.",
                recommendation="Allow initial conversion cycle to mature before judging learning-limited status.",
            )
        )
    else:
        with_learning = [c for c in campaigns if c.get("learning_status") is not None]
        if not with_learning:
            findings.append(
                _finding(
                    "M13",
                    "unknown",
                    evidence=[],
                    confidence="none",
                    observation="No campaign learning_status values were supplied.",
                    diagnosis="Cannot assess learning-limited spend concentration without delivery status.",
                    recommendation="Include Campaign delivery / learning_status in Meta export.",
                )
            )
        else:
            total_sp = sum((_dec(c.get("spend"), Decimal("0")) or Decimal("0") for c in with_learning), Decimal("0"))
            if total_sp <= 0:
                findings.append(
                    _finding(
                        "M13",
                        "unknown",
                        evidence=[],
                        confidence="none",
                        observation="Campaigns with learning_status have zero evaluated spend.",
                        diagnosis="Cannot compute learning-limited spend share when evaluated campaign spend is zero.",
                        recommendation="Supply campaign-level spend alongside delivery/learning status.",
                    )
                )
            else:
                limited_sp = sum(
                    (
                        _dec(c.get("spend"), Decimal("0")) or Decimal("0")
                        for c in with_learning
                        if str(c.get("learning_status")).lower() == "learning_limited"
                    ),
                    Decimal("0"),
                )
                share = limited_sp / total_sp
                if share >= META_LEARNING_LIMITED_FAIL_SHARE:
                    findings.append(
                        _finding(
                            "M13",
                            "fail",
                            evidence=[
                                {
                                    "learning_limited_spend": _q(limited_sp),
                                    "evaluated_spend": _q(total_sp),
                                    "learning_limited_share_pct": _q(share * Decimal("100")),
                                }
                            ],
                            confidence="high",
                            observation=f"{_q(share * Decimal('100'))}% of evaluated Meta spend is stuck in Learning Limited.",
                            diagnosis="Fragmented ad sets or low weekly conversion volume prevent exit from learning.",
                            recommendation="Consolidate overlapping ad sets or optimize up-funnel only after verifying volume.",
                        )
                    )
                else:
                    findings.append(
                        _finding(
                            "M13",
                            "pass",
                            evidence=[{"learning_limited_share_pct": _q(share * Decimal("100"))}],
                            confidence="high",
                            observation=f"Learning-limited spend share is {_q(share * Decimal('100'))}%.",
                            diagnosis="Delivery learning phase health is within acceptable bounds.",
                            recommendation="Avoid disruptive >20% budget edits mid-learning.",
                        )
                    )

    # 7. M35: Attribution setting & 1d-view inflation (#53 cold-start guard!)
    v1d = _dec(snapshot.get("conv_1d_view"))
    c7d = _dec(snapshot.get("conv_7d_click"))
    if v1d is None and any(c.get("conv_1d_view") is not None for c in campaigns):
        v1d = sum((_dec(c.get("conv_1d_view"), Decimal("0")) or Decimal("0") for c in campaigns), Decimal("0"))
    if c7d is None and any(c.get("conv_7d_click") is not None for c in campaigns):
        c7d = sum((_dec(c.get("conv_7d_click"), Decimal("0")) or Decimal("0") for c in campaigns), Decimal("0"))

    if v1d is None or c7d is None:
        findings.append(
            _finding(
                "M35",
                "unknown",
                evidence=[],
                confidence="none",
                observation="1-day view and 7-day click conversion breakdown was not supplied.",
                diagnosis="Cannot assess view-through attribution inflation without conv_1d_view and conv_7d_click.",
                recommendation="Compare 7-day click vs 1-day view attribution columns in Meta Ads Manager.",
            )
        )
    else:
        infl = compute_meta_attribution_inflation(conv_1d_view=v1d, conv_7d_click=c7d)
        if conv_cold or infl["abstained"]:
            findings.append(
                _finding(
                    "M35",
                    "unknown",
                    evidence=[],
                    confidence="none",
                    observation=f"Conversion volume ({infl['total_conversions']}) is below 30-conversion threshold or in cold start.",
                    diagnosis="Abstaining under #53 cold-start guard; small samples produce noisy view-through ratios.",
                    recommendation="Re-evaluate attribution inflation once >=30 conversions are recorded.",
                )
            )
        elif infl["flagged"]:
            findings.append(
                _finding(
                    "M35",
                    "fail",
                    evidence=[infl],
                    confidence="high",
                    observation=f"1-day view conversions represent {infl['view_through_share_pct']}% of {infl['total_conversions']} conversions.",
                    diagnosis="View-through attribution exceeds 30% threshold, indicating potential platform overclaim.",
                    recommendation="Audit click-only ROAS and reconcile against blended MER before scaling spend.",
                )
            )
        else:
            findings.append(
                _finding(
                    "M35",
                    "pass",
                    evidence=[infl],
                    confidence="high",
                    observation=f"1-day view share is {infl['view_through_share_pct']}% across {infl['total_conversions']} conversions.",
                    diagnosis="Click-through attribution dominates reported conversions.",
                    recommendation="Continue monitoring view-through share alongside blended MER.",
                )
            )

    return findings


def evaluate_tier1_controls(snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Deterministically evaluate Tier-1 health controls from an AccountSnapshot."""

    try:
        validate_contract("account-snapshot", snapshot)
    except ContractError as exc:
        raise DiagnosticsError(f"invalid account snapshot: {exc}") from exc
    platform = str(snapshot["account"]["platform"]).lower()
    if platform == "google":
        return _evaluate_google_tier1(snapshot)
    if platform == "meta":
        return _evaluate_meta_tier1(snapshot)
    return []


def run_diagnostics(
    snapshot: Mapping[str, Any],
    *,
    registry: ControlRegistry | None = None,
    business_revenue: Any = None,
    gross_margin: Any = None,
    customer_ltv: Any = None,
    new_customers: Any = None,
) -> dict[str, Any]:
    """Run full deterministic paid-media diagnostics and optional Tier-1 scoring."""

    try:
        validate_contract("account-snapshot", snapshot)
    except ContractError as exc:
        raise DiagnosticsError(f"invalid account snapshot: {exc}") from exc

    platform = str(snapshot["account"]["platform"]).lower()
    math_summary = compute_snapshot_math(
        snapshot,
        business_revenue=business_revenue,
        gross_margin=gross_margin,
        customer_ltv=customer_ltv,
        new_customers=new_customers,
    )
    findings = evaluate_tier1_controls(snapshot)
    result: dict[str, Any] = {
        "schema_version": "1.0.0",
        "platform": platform,
        "account_id": snapshot["account"]["account_id"],
        "window": snapshot["window"],
        "currency": snapshot["currency"],
        "math": math_summary,
        "findings": findings,
    }
    if snapshot.get("search_terms"):
        result["search_term_ngrams"] = analyze_search_term_ngrams(snapshot["search_terms"])
    if snapshot.get("search_terms") or snapshot.get("keywords"):
        # Carried so a negatives export from this diagnostics JSON keeps the same
        # #75 protection as one built from the snapshot itself.
        result["negative_keyword_protection"] = {
            "keywords": [dict(kw) for kw in snapshot.get("keywords") or []],
            "report_positives": search_term_report_positives(snapshot.get("search_terms") or []),
            "excluded_terms": excluded_search_term_keys(snapshot.get("search_terms") or []),
        }
    if snapshot.get("keywords"):
        result["keyword_self_blocking"] = detect_keyword_self_blocking(snapshot["keywords"])
    if snapshot.get("campaigns"):
        result["budget_is_triage"] = analyze_budget_is_triage(snapshot["campaigns"])
    if snapshot.get("products"):
        result["shopping_products"] = analyze_shopping_products(snapshot["products"])
    if snapshot.get("pmax_channels"):
        result["pmax_channels"] = analyze_pmax_channels(snapshot["pmax_channels"])
    if snapshot.get("creative_windows"):
        result["meta_creative_fatigue"] = analyze_meta_creative_fatigue(snapshot["creative_windows"])
    quality_warnings = snapshot.get("data_quality_warnings")
    if isinstance(quality_warnings, list) and quality_warnings:
        result["data_quality_warnings"] = [str(item) for item in quality_warnings]
    if registry is not None:
        result["scoring"] = registry.score_platform(platform, findings).to_dict()
    return result
