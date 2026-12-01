"""Reviewed Google Ads Editor bulk-CSV generator (strictly draft-for-human-review).

Generates RFC-4180 CSV bulk-import drafts for:
- Negative keyword recommendations (strictly filtered through the #75 positive-keyword
  self-blocking guard so active positive keywords are never blocked).
- Bid-target adjustment recommendations (tightening loose tCPA/tROAS targets flagged
  by post-Aug-17-2026 budget-limited Smart Bidding triage).

Formula injection policy: identity cells (Campaign, Ad Group, Keyword) are matched
by Google Ads Editor against live account entities, so they must reach Editor
byte-for-byte. Prefixing them with an apostrophe (the usual spreadsheet defence)
would silently change the keyword ("@home delivery" becomes "'@home delivery") or
point the row at a campaign that does not exist. Rows whose identity cells start
with a formula trigger (=, +, -, @, tab, CR) or contain a line break are therefore
refused and listed under ``skipped_unsafe_rows`` for manual handling; Google Ads
keywords cannot contain most of those symbols anyway. Free-text cells (the review
note) are still neutralized with the apostrophe prefix.

Negative candidates must clear conservative evidence floors (``min_clicks``,
default 10, and ``min_spend``, default one account-average CPA when the search
terms show conversions) so a single stray click never becomes a negative.
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Mapping, Sequence

from .diagnostics import (
    _negative_blocks_positive,
    _negative_in_scope,
    _NUMERIC_ID_RE,
    _tokens,
    term_key,
    excluded_search_term_keys,
    search_term_report_positives,
    analyze_budget_is_triage,
    analyze_search_term_ngrams,
    run_diagnostics,
)

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
DEFAULT_NEGATIVE_MIN_CLICKS = 10
_INACTIVE_STATUSES = frozenset({"removed", "paused", "deleted"})
# Paused positives come back when re-enabled, so a negative must not block them:
# only removed or deleted positives are ignored by the #75 guard.
_IGNORED_POSITIVE_STATUSES = frozenset({"removed", "deleted"})
# Exact Google Ads Editor "Bid Strategy Type" values.
_EDITOR_BID_STRATEGY_LABELS = {
    "target_cpa": "Target CPA",
    "target_roas": "Target ROAS",
    "maximize_conversions": "Maximize conversions",
    "maximize_conversion_value": "Maximize conversion value",
    "maximize_clicks": "Maximize clicks",
    "target_impression_share": "Target impression share",
    "manual_cpc": "Manual CPC",
    "enhanced_cpc": "Enhanced CPC",
}
MISSING_INVENTORY_ERROR = (
    "cannot verify negative-keyword safety: no enabled or paused positive keyword was found in the "
    "keyword inventory or in the search terms report's Keyword and Added columns (#75). Supply a keyword "
    "export that lists your positive keywords (Keyword, Is negative or Criterion Type, Match type, "
    "Campaign, Ad group), or pass --allow-missing-keyword-inventory to export an unverified draft with "
    "a warning."
)
_VALID_KINDS = frozenset({"negatives", "bid-targets"})


class EditorExportError(ValueError):
    """Raised when Google Ads Editor bulk-CSV inputs or parameters are invalid."""


def _safe_csv_cell(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    stripped = text.lstrip()
    if (stripped and stripped[0] in _FORMULA_PREFIXES) or (text and text[0] in _FORMULA_PREFIXES):
        return "'" + text
    return text


def _is_formula_like(text: str) -> bool:
    """True when a cell would be interpreted as a formula or would need rewriting."""

    if not text:
        return False
    if "\n" in text or "\r" in text:
        return True
    stripped = text.lstrip()
    return text[0] in _FORMULA_PREFIXES or (bool(stripped) and stripped[0] in _FORMULA_PREFIXES)


def _dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return num if num.is_finite() else None


def _q2(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}"


def _account_cpa_floor(ngram_summary: Mapping[str, Any]) -> Decimal:
    """One account-average CPA: a term that spent less has not yet missed a conversion."""

    spend = _dec(ngram_summary.get("total_spend"))
    conversions = _dec(ngram_summary.get("total_conversions"))
    if spend is None or conversions is None or conversions <= 0:
        return Decimal("0")
    return spend / conversions


def _is_snapshot(payload: Mapping[str, Any]) -> bool:
    return (
        isinstance(payload.get("account"), Mapping)
        and isinstance(payload.get("window"), Mapping)
        and isinstance(payload.get("campaigns"), list)
    )


def _extract_active_positives(
    keywords: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Validate #75 boolean polarity and return active positive keywords."""

    if not keywords:
        return []
    for kw in keywords:
        if not isinstance(kw.get("is_negative"), bool):
            raise EditorExportError(
                "cannot verify negative-keyword safety: keyword inventory lacks explicit "
                "is_negative boolean polarity (#75 safety guard)"
            )
    return [
        kw
        for kw in keywords
        if kw["is_negative"] is False
        and str(kw.get("status") or "enabled").strip().lower() not in _IGNORED_POSITIVE_STATUSES
    ]


def _render_rfc4180_csv(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow([_safe_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([_safe_csv_cell(cell) for cell in row])
    return buffer.getvalue()


def generate_google_ads_editor_csv(
    diagnostics_or_snapshot: Mapping[str, Any],
    *,
    kind: str = "negatives",
    max_rows: int = 500,
    keywords: Sequence[Mapping[str, Any]] | None = None,
    min_clicks: int = DEFAULT_NEGATIVE_MIN_CLICKS,
    min_spend: Decimal | float | int | str | None = None,
    allow_missing_keyword_inventory: bool = False,
) -> dict[str, Any]:
    """Generate a reviewed Google Ads Editor RFC-4180 CSV draft and structured receipt.

    Args:
        diagnostics_or_snapshot: Either an AccountSnapshot dict or the output of
            ``run_diagnostics()``.
        kind: Either ``"negatives"`` or ``"bid-targets"``.
        max_rows: Maximum number of recommendation rows to emit (default 500).
        keywords: Optional explicit keyword inventory for ``#75`` positive-keyword
            self-blocking verification when passing a diagnostics dict.
        min_clicks: Minimum clicks a zero-conversion search term needs before it can
            become a negative candidate (default 10).
        min_spend: Minimum spend for a negative candidate. ``None`` (default) uses
            one account-average CPA from the search terms when they show conversions,
            otherwise 0 so only the click floor applies.
        allow_missing_keyword_inventory: Negatives fail closed (EditorExportError)
            when no positive keyword inventory is available, neither a keyword
            export nor the search terms report's Keyword column. True keeps the
            older behavior: export with a #75 warning for manual verification.
    """

    if not isinstance(diagnostics_or_snapshot, Mapping):
        raise EditorExportError("diagnostics_or_snapshot must be a mapping")
    if kind not in _VALID_KINDS:
        raise EditorExportError(f"unsupported editor export kind {kind!r}; expected one of: {', '.join(sorted(_VALID_KINDS))}")
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 1:
        raise EditorExportError("max_rows must be an integer >= 1")
    if isinstance(min_clicks, bool) or not isinstance(min_clicks, int) or min_clicks < 0:
        raise EditorExportError("min_clicks must be an integer >= 0")
    explicit_min_spend = _dec(min_spend) if min_spend is not None else None
    if min_spend is not None and (explicit_min_spend is None or explicit_min_spend < 0):
        raise EditorExportError("min_spend must be a finite number >= 0")

    snapshot: Mapping[str, Any] | None = None
    if _is_snapshot(diagnostics_or_snapshot):
        snapshot = diagnostics_or_snapshot
        diagnostics = run_diagnostics(snapshot)
    else:
        diagnostics = diagnostics_or_snapshot

    # A diagnostics JSON carries the snapshot's keyword inventory and the report's
    # Keyword / Added / Excluded protection, so both inputs are guarded alike.
    protection = diagnostics.get("negative_keyword_protection") if snapshot is None else None
    if not isinstance(protection, Mapping):
        protection = {}
    keyword_inventory: Sequence[Mapping[str, Any]] = (
        keywords
        if keywords is not None
        else (
            snapshot.get("keywords") or []
            if snapshot is not None
            else protection.get("keywords") or diagnostics.get("keywords") or []
        )
    )

    warnings: list[str] = []
    source_warnings = (snapshot or diagnostics).get("data_quality_warnings")
    if isinstance(source_warnings, list):
        warnings.extend(f"Input data quality: {item}" for item in source_warnings if isinstance(item, str))
    skipped_conflicts: list[dict[str, Any]] = []
    skipped_unsafe_rows: list[dict[str, Any]] = []
    blocked_conflicts_skipped = 0
    below_threshold_skipped = 0
    spend_floor = explicit_min_spend if explicit_min_spend is not None else Decimal("0")
    click_floor_applies = True
    skipped_unscoped_rows: list[dict[str, Any]] = []
    skipped_id_only_rows: list[dict[str, Any]] = []

    if kind == "negatives":
        headers = ["Campaign", "Ad Group", "Keyword", "Criterion Type", "Status", "Review Note"]
        positives = _extract_active_positives(keyword_inventory)
        if snapshot is not None:
            report_positives = search_term_report_positives(snapshot.get("search_terms") or [])
            excluded_terms = set(excluded_search_term_keys(snapshot.get("search_terms") or []))
        else:
            report_positives = [
                dict(item) for item in protection.get("report_positives") or [] if isinstance(item, Mapping)
            ]
            excluded_terms = {str(item) for item in protection.get("excluded_terms") or []}
        # An inventory counts only when it holds at least one enabled or paused positive:
        # a negatives-only or removed-only list protects nothing (#75).
        inventory_missing = not positives and not report_positives
        if inventory_missing:
            warnings.append(
                "No enabled or paused positive keyword was supplied; verify exported negatives against "
                "active positive keywords before import (#75)."
            )
        elif not positives:
            warnings.append(
                "Positive keywords were taken only from the search terms report's Keyword and Added columns; "
                "supply a full keyword export to also protect keywords that did not trigger these terms (#75)."
            )
        positives = list(positives) + report_positives

        # Collect wasted search-term candidates (all zero-conv wasted terms from snapshot, or top_wasted_terms from diagnostics)
        candidates: list[dict[str, Any]] = []
        if snapshot is not None and snapshot.get("search_terms"):
            ng_full = analyze_search_term_ngrams(snapshot["search_terms"], top_n=max(max_rows * 4, 1000))
            candidates = list(ng_full.get("top_wasted_terms") or [])
            if ng_full.get("conversions_known") is False:
                warnings.append(
                    "Search term conversions are unknown (no recognized conversions column), so no "
                    "zero-conversion negatives were proposed."
                )
            if explicit_min_spend is None:
                spend_floor = _account_cpa_floor(ng_full)
            if min_clicks > 0 and not any(st.get("clicks") is not None for st in snapshot["search_terms"]):
                # A click floor cannot be evaluated on an export without a Clicks column.
                click_floor_applies = False
                warnings.append(
                    "Search terms carry no clicks data, so the minimum-clicks floor was not applied; "
                    "only the spend floor gated negative candidates."
                )
            # Attach campaign_name / ad_group_name lookup from raw search_terms if available
            st_lookup: dict[tuple[str, str, str], Mapping[str, Any]] = {}
            for st in snapshot["search_terms"]:
                st_key = (
                    str(st.get("search_term") or "").strip().lower(),
                    str(st.get("campaign_id") or ""),
                    str(st.get("ad_group_id") or ""),
                )
                st_lookup.setdefault(st_key, st)
            for cand in candidates:
                raw = st_lookup.get(
                    (
                        str(cand.get("search_term") or "").strip().lower(),
                        str(cand.get("campaign_id") or ""),
                        str(cand.get("ad_group_id") or ""),
                    )
                )
                if raw:
                    if not cand.get("campaign_name") and raw.get("campaign_name"):
                        cand["campaign_name"] = raw["campaign_name"]
                    if not cand.get("ad_group_id") and raw.get("ad_group_id"):
                        cand["ad_group_id"] = raw["ad_group_id"]
                    if not cand.get("ad_group_name") and raw.get("ad_group_name"):
                        cand["ad_group_name"] = raw["ad_group_name"]
        else:
            st_ngrams = diagnostics.get("search_term_ngrams")
            if isinstance(st_ngrams, Mapping):
                candidates = [dict(item) for item in (st_ngrams.get("top_wasted_terms") or [])]
                if explicit_min_spend is None:
                    spend_floor = _account_cpa_floor(st_ngrams)

        if inventory_missing and candidates and not allow_missing_keyword_inventory:
            raise EditorExportError(MISSING_INVENTORY_ERROR)

        rows: list[list[str]] = []
        seen_keys: set[tuple[str, str, str, str]] = set()
        for cand in candidates:
            if len(rows) >= max_rows:
                break
            term = str(cand.get("search_term") or "").strip()
            if not term:
                continue
            camp_id = str(cand.get("campaign_id")).strip() if cand.get("campaign_id") is not None else ""
            camp_name_raw = str(cand.get("campaign_name")).strip() if cand.get("campaign_name") is not None else ""
            camp_label = str(camp_name_raw or camp_id or "Account")
            ad_group_id = str(cand.get("ad_group_id")).strip() if cand.get("ad_group_id") is not None else ""
            ad_group_name_raw = str(cand.get("ad_group_name")).strip() if cand.get("ad_group_name") is not None else ""
            ad_group_label = str(ad_group_name_raw or ad_group_id or "")

            if not (camp_id or camp_name_raw):
                # No campaign scope: never widen to an account-level negative.
                skipped_unscoped_rows.append(
                    {
                        "keyword": term,
                        "reason": (
                            "Refused: the search term has no campaign, so its scope is unknown; an "
                            "account-level negative would block it everywhere"
                        ),
                    }
                )
                continue
            id_only = [
                label
                for label, cid, cname in (("Campaign", camp_id, camp_name_raw), ("Ad Group", ad_group_id, ad_group_name_raw))
                if cid and not cname and _NUMERIC_ID_RE.fullmatch(cid)
            ]
            if id_only:
                # Google Ads Editor matches Campaign and Ad Group by name; an ID in
                # those cells would create or target the wrong entity.
                skipped_id_only_rows.append(
                    {
                        "keyword": term,
                        "campaign_id": camp_id or None,
                        "ad_group_id": ad_group_id or None,
                        "cells": id_only,
                        "reason": (
                            "Refused: " + " and ".join(id_only) + " has only a numeric ID and no name in the export; "
                            "Google Ads Editor matches by name, so re-export with the Campaign and Ad group name "
                            "columns"
                        ),
                    }
                )
                continue
            if ad_group_id or ad_group_label:
                scope = "ad_group"
                criterion_type = "Negative Exact"
            else:
                scope = "campaign"
                criterion_type = "Campaign Negative Exact"

            dedup_key = (camp_label.casefold(), ad_group_label.casefold(), term_key(term), criterion_type)
            if dedup_key in seen_keys or term_key(term) in excluded_terms:
                continue

            cand_clicks = _dec(cand.get("clicks")) or Decimal("0")
            cand_spend = _dec(cand.get("spend")) or Decimal("0")
            if (click_floor_applies and cand_clicks < min_clicks) or cand_spend < spend_floor:
                below_threshold_skipped += 1
                continue

            unsafe_cells = [
                label
                for label, value in (("Keyword", term), ("Campaign", camp_label), ("Ad Group", ad_group_label))
                if _is_formula_like(value)
            ]
            if unsafe_cells:
                skipped_unsafe_rows.append(
                    {
                        "keyword": term,
                        "campaign": camp_label,
                        "ad_group": ad_group_label,
                        "cells": unsafe_cells,
                        "reason": (
                            "Refused: " + ", ".join(unsafe_cells) + " starts with a spreadsheet formula "
                            "character or contains a line break; neutralizing it would change the text "
                            "Google Ads Editor matches, so add this negative manually if it is wanted"
                        ),
                    }
                )
                continue

            # #75 positive-keyword self-blocking guard: NEVER emit a negative that blocks an active positive.
            # Never substitute campaign_name/ad_group_name into campaign_id/ad_group_id; keep names separate
            # so missing IDs fail closed instead of falsely mismatching against numeric IDs.
            candidate_neg = {
                "keyword": term,
                "is_negative": True,
                "match_type": "exact",
                "scope": scope,
                "campaign_id": camp_id or None,
                "campaign_name": camp_name_raw or None,
                "ad_group_id": ad_group_id or None,
                "ad_group_name": ad_group_name_raw or None,
            }
            neg_toks = _tokens(term)
            conflict_pos: Mapping[str, Any] | None = None
            for pos in positives:
                in_scope = _negative_in_scope(candidate_neg, pos)
                if in_scope is False:
                    continue
                # Fail closed whenever scope cannot be ruled out (in_scope is True or None).
                pos_text = str(pos.get("keyword") or pos.get("text") or "").strip()
                if _negative_blocks_positive(neg_toks, "exact", _tokens(pos_text)):
                    conflict_pos = pos
                    break

            if conflict_pos is not None:
                blocked_conflicts_skipped += 1
                skipped_conflicts.append(
                    {
                        "candidate_negative": term,
                        "blocked_positive": str(conflict_pos.get("keyword") or conflict_pos.get("text") or ""),
                        "campaign": camp_label,
                        "scope": scope,
                        "reason": "Skipped under #75 guard: exact negative would block an active positive keyword",
                    }
                )
                continue

            seen_keys.add(dedup_key)
            spend_val = cand.get("spend")
            clicks_val = cand.get("clicks")
            note = (
                f"DRAFT for human review: 0 conversions on spend {spend_val} "
                f"({clicks_val} clicks); verify business relevance before import."
            )
            rows.append([camp_label, ad_group_label, term, criterion_type, "Enabled", note])

        if below_threshold_skipped:
            warnings.append(
                f"{below_threshold_skipped} zero-conversion term(s) were below the evidence floor "
                f"(min clicks {min_clicks}, min spend {_q2(spend_floor)}) and were not exported."
            )
        if skipped_unscoped_rows:
            warnings.append(
                f"{len(skipped_unscoped_rows)} candidate(s) were refused because the search terms carry no "
                "campaign; see skipped_unscoped_rows."
            )
        if skipped_id_only_rows:
            warnings.append(
                f"{len(skipped_id_only_rows)} candidate(s) were refused because the campaign or ad group has "
                "only an ID and no name; see skipped_id_only_rows."
            )
        if skipped_unsafe_rows:
            warnings.append(
                f"{len(skipped_unsafe_rows)} candidate row(s) were refused because an identity cell starts "
                "with a formula character; see skipped_unsafe_rows."
            )
        csv_text = _render_rfc4180_csv(headers, rows)
        return {
            "schema_version": "1.0.0",
            "status": "draft_for_human_review",
            "kind": kind,
            "row_count": len(rows),
            "blocked_conflicts_skipped": blocked_conflicts_skipped,
            "skipped_conflicts": skipped_conflicts,
            "below_threshold_skipped": below_threshold_skipped,
            "negative_floors": {"min_clicks": min_clicks, "min_spend": float(spend_floor)},
            "skipped_unsafe_rows": skipped_unsafe_rows,
            "skipped_unscoped_rows": skipped_unscoped_rows,
            "skipped_id_only_rows": skipped_id_only_rows,
            "warnings": warnings,
            "csv_text": csv_text,
        }

    # kind == "bid-targets"
    headers = ["Campaign", "Bid Strategy Type", "Target CPA", "Target ROAS", "Status", "Review Note"]
    triage = diagnostics.get("budget_is_triage")
    if not isinstance(triage, Mapping) and snapshot is not None and snapshot.get("campaigns"):
        triage = analyze_budget_is_triage(snapshot["campaigns"])
    loose_alerts = list(triage.get("loose_target_alerts") or []) if isinstance(triage, Mapping) else []

    status_by_id: dict[str, str] = {}
    status_by_name: dict[str, str] = {}
    if snapshot is not None:
        for camp in snapshot.get("campaigns") or []:
            c_status = str(camp.get("status") or "enabled").strip().lower()
            if camp.get("campaign_id") is not None:
                status_by_id[str(camp["campaign_id"]).strip()] = c_status
            if camp.get("name") is not None:
                status_by_name[str(camp["name"]).strip().lower()] = c_status

    rows = []
    for alert in loose_alerts:
        if len(rows) >= max_rows:
            break
        camp_id_key = str(alert.get("campaign_id")).strip() if alert.get("campaign_id") is not None else ""
        camp_name_key = str(alert.get("name")).strip().lower() if alert.get("name") is not None else ""
        alert_status = str(
            alert.get("status")
            or status_by_id.get(camp_id_key)
            or status_by_name.get(camp_name_key)
            or "enabled"
        ).strip().lower()
        if alert_status in _INACTIVE_STATUSES:
            continue
        camp_name = str(alert.get("name") or alert.get("campaign_id") or "Campaign")
        if _is_formula_like(camp_name):
            skipped_unsafe_rows.append(
                {
                    "campaign": camp_name,
                    "cells": ["Campaign"],
                    "reason": (
                        "Refused: Campaign starts with a spreadsheet formula character or contains a line "
                        "break; neutralizing it would change the name Google Ads Editor matches"
                    ),
                }
            )
            continue
        raw_strategy = str(alert.get("bidding_strategy") or "").strip().lower().replace(" ", "_")
        strategy = _EDITOR_BID_STRATEGY_LABELS.get(raw_strategy) or (
            raw_strategy.replace("_", " ").capitalize() if raw_strategy else "Smart Bidding"
        )
        cur_tcpa = _dec(alert.get("target_cpa"))
        act_cpa = _dec(alert.get("actual_cpa"))
        cur_troas = _dec(alert.get("target_roas"))
        act_roas = _dec(alert.get("actual_roas"))

        rec_tcpa_str = ""
        rec_troas_str = ""
        notes: list[str] = []

        if cur_tcpa is not None and act_cpa is not None and cur_tcpa > Decimal("1.25") * act_cpa:
            rec_tcpa = min(cur_tcpa, act_cpa * Decimal("1.10"))
            rec_tcpa_str = _q2(rec_tcpa)
            notes.append(f"Tighten tCPA from {_q2(cur_tcpa)} toward trailing actual {_q2(act_cpa)} (recommended {rec_tcpa_str})")
        if cur_troas is not None and act_roas is not None and cur_troas < Decimal("0.80") * act_roas:
            rec_troas = max(cur_troas, act_roas * Decimal("0.90"))
            rec_troas_str = f"{_q2(rec_troas * Decimal('100'))}%"
            notes.append(f"Raise tROAS from {_q2(cur_troas)}x toward trailing actual {_q2(act_roas)}x (recommended {_q2(rec_troas)}x)")

        review_note = (
            "DRAFT for human review: " + "; ".join(notes) + " (budget-limited loose target risk)."
            if notes
            else "DRAFT for human review: verify budget-limited Smart Bidding target."
        )
        rows.append([camp_name, strategy, rec_tcpa_str, rec_troas_str, "Enabled", review_note])

    csv_text = _render_rfc4180_csv(headers, rows)
    return {
        "schema_version": "1.0.0",
        "status": "draft_for_human_review",
        "kind": kind,
        "row_count": len(rows),
        "blocked_conflicts_skipped": 0,
        "skipped_conflicts": [],
        "skipped_unsafe_rows": skipped_unsafe_rows,
        "warnings": warnings,
        "csv_text": csv_text,
    }
