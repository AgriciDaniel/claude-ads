"""Deterministic exact-Decimal paid-media math, MER/nCAC, and attribution ratios."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Mapping, Sequence

META_VIEW_INFLATION_MIN_CONVERSIONS = Decimal("30")
META_VIEW_INFLATION_THRESHOLD_PCT = Decimal("30")
OVERCLAIM_WARNING_THRESHOLD_PCT = Decimal("20")


class MathEngineError(ValueError):
    """Raised when numeric inputs to the paid-media math engine are invalid."""


def _dec(value: Any, field: str, *, allow_none: bool = True, allow_negative: bool = False) -> Decimal | None:
    if value is None:
        if allow_none:
            return None
        raise MathEngineError(f"{field} is required")
    if isinstance(value, bool):
        raise MathEngineError(f"{field} must be numeric")
    try:
        num = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise MathEngineError(f"{field} must be numeric") from exc
    if not num.is_finite():
        raise MathEngineError(f"{field} must be finite")
    if not allow_negative and num < 0:
        raise MathEngineError(f"{field} must be >= 0")
    return num


def parse_gross_margin(value: Any) -> Decimal | None:
    """Parse gross margin into a fraction in (0, 1] with one unambiguous rule.

    A bare number must be a fraction: 0.35 means 35% and 1 means 100%. A percent
    needs an explicit "%" suffix: "35%". A bare number above 1 is rejected because
    "1.01" could be 101% or a typo for 1.01% and "40" (the old percent shorthand)
    reads like a fraction of 40; guessing would silently change break-even ROAS.
    """

    if value is None:
        return None
    if isinstance(value, str) and value.strip().endswith("%"):
        pct = _dec(value.strip()[:-1].strip(), "gross_margin")
        assert pct is not None
        if pct <= 0 or pct > Decimal("100"):
            raise MathEngineError("gross_margin percent must be in (0%, 100%]")
        return pct / Decimal("100")
    margin = _dec(value, "gross_margin")
    assert margin is not None
    if margin > Decimal("1"):
        raise MathEngineError(
            f"gross_margin {value!r} is ambiguous: pass a fraction such as 0.35, or a percent "
            "with an explicit % suffix such as 35%"
        )
    if margin <= 0:
        raise MathEngineError("gross_margin must be in (0, 1] as a fraction, or (0%, 100%] with a % suffix")
    return margin


def _q(value: Decimal | None, places: str = "0.01") -> float | None:
    if value is None:
        return None
    return float(value.quantize(Decimal(places), rounding=ROUND_HALF_UP))


def _safe_div(num: Decimal | None, den: Decimal | None) -> Decimal | None:
    if num is None or den is None or den == 0:
        return None
    return num / den


def compute_unit_metrics(
    *,
    spend: Any,
    impressions: Any = None,
    clicks: Any = None,
    conversions: Any = None,
    conversion_value: Any = None,
    gross_margin: Any = None,
    customer_ltv: Any = None,
    new_customers: Any = None,
    cac: Any = None,
) -> dict[str, Any]:
    """Compute exact-Decimal paid-media unit economics."""

    d_spend = _dec(spend, "spend", allow_none=False)
    assert d_spend is not None
    d_impr = _dec(impressions, "impressions")
    d_clicks = _dec(clicks, "clicks")
    d_conv = _dec(conversions, "conversions")
    d_val = _dec(conversion_value, "conversion_value")
    d_margin = parse_gross_margin(gross_margin)
    d_ltv = _dec(customer_ltv, "customer_ltv")
    d_new_cust = _dec(new_customers, "new_customers")
    d_cac = _dec(cac, "cac")

    cpa = _safe_div(d_spend, d_conv)
    roas = _safe_div(d_val, d_spend)
    ctr_ratio = _safe_div(d_clicks, d_impr)
    cvr_ratio = _safe_div(d_conv, d_clicks)
    cpc = _safe_div(d_spend, d_clicks)
    cpm = None if d_impr is None or d_impr == 0 else (d_spend / d_impr) * Decimal("1000")

    break_even_roas: Decimal | None = None
    if d_margin is not None:
        break_even_roas = Decimal("1") / d_margin

    effective_cac = d_cac
    if effective_cac is None and d_new_cust is not None and d_new_cust > 0:
        effective_cac = d_spend / d_new_cust
    if effective_cac is None:
        effective_cac = cpa

    ltv_cac_ratio = _safe_div(d_ltv, effective_cac)

    return {
        "spend": _q(d_spend),
        "cpa": _q(cpa),
        "roas": _q(roas),
        "ctr": _q(ctr_ratio, "0.0001"),
        "ctr_pct": _q(None if ctr_ratio is None else ctr_ratio * Decimal("100")),
        "cvr": _q(cvr_ratio, "0.0001"),
        "cvr_pct": _q(None if cvr_ratio is None else cvr_ratio * Decimal("100")),
        "cpc": _q(cpc),
        "cpm": _q(cpm),
        "break_even_roas": _q(break_even_roas),
        "cac": _q(effective_cac),
        "ltv_cac_ratio": _q(ltv_cac_ratio),
    }


def reconcile_mer_ncac(
    *,
    platform_spend: Any,
    platform_revenue: Any = None,
    business_revenue: Any,
    new_customers: Any = None,
) -> dict[str, Any]:
    """Compare summed platform-reported revenue against net business revenue."""

    d_spend = _dec(platform_spend, "platform_spend", allow_none=False)
    d_plat_rev = _dec(platform_revenue, "platform_revenue", allow_none=True)
    d_biz_rev = _dec(business_revenue, "business_revenue", allow_none=False)
    d_new_cust = _dec(new_customers, "new_customers")
    assert d_spend is not None and d_biz_rev is not None

    blended_mer = _safe_div(d_biz_rev, d_spend)
    platform_roas = _safe_div(d_plat_rev, d_spend)
    overclaim_amount = None if d_plat_rev is None else (d_plat_rev - d_biz_rev)
    overclaim_pct = (
        None
        if (overclaim_amount is None or d_biz_rev == 0)
        else (overclaim_amount / d_biz_rev) * Decimal("100")
    )
    ncac = _safe_div(d_spend, d_new_cust)
    overclaim_flag = bool(
        overclaim_pct is not None and overclaim_pct > OVERCLAIM_WARNING_THRESHOLD_PCT
    )
    return {
        "platform_spend": _q(d_spend),
        "platform_revenue": _q(d_plat_rev),
        "business_revenue": _q(d_biz_rev),
        "blended_mer": _q(blended_mer),
        "platform_roas": _q(platform_roas),
        "attribution_overclaim_amount": _q(overclaim_amount),
        "attribution_overclaim_pct": _q(overclaim_pct),
        "overclaim_flag": overclaim_flag,
        "ncac": _q(ncac),
    }


def compute_meta_attribution_inflation(
    *,
    conv_1d_view: Any,
    conv_7d_click: Any,
    total_conversions: Any = None,
) -> dict[str, Any]:
    """Quantify Meta 1-day view-through attribution share and flag >=30% on >=30 convs."""

    d_view = _dec(conv_1d_view, "conv_1d_view", allow_none=False)
    d_click = _dec(conv_7d_click, "conv_7d_click", allow_none=False)
    d_total = _dec(total_conversions, "total_conversions")
    assert d_view is not None and d_click is not None
    if d_total is None:
        d_total = d_view + d_click
    elif d_total < d_view:
        raise MathEngineError("total_conversions must be >= conv_1d_view")

    view_share = None if d_total == 0 else (d_view / d_total) * Decimal("100")
    click_share = None if d_total == 0 else (d_click / d_total) * Decimal("100")
    view_to_click = _safe_div(d_view, d_click)
    abstained = d_total < META_VIEW_INFLATION_MIN_CONVERSIONS
    flagged = bool(
        not abstained
        and view_share is not None
        and view_share >= META_VIEW_INFLATION_THRESHOLD_PCT
    )
    return {
        "conv_1d_view": _q(d_view),
        "conv_7d_click": _q(d_click),
        "total_conversions": _q(d_total),
        "view_through_share_pct": _q(view_share),
        "click_through_share_pct": _q(click_share),
        "view_to_click_ratio": _q(view_to_click),
        "abstained": abstained,
        "flagged": flagged,
    }


def _snapshot_totals(snapshot: Mapping[str, Any]) -> dict[str, Decimal | None]:
    campaigns = snapshot.get("campaigns") or []
    spend = _dec(snapshot.get("spend"), "spend")
    if spend is None:
        spend = sum((_dec(c.get("spend"), "campaign.spend") or Decimal("0") for c in campaigns), Decimal("0"))

    def _agg(field: str) -> Decimal | None:
        top = _dec(snapshot.get(field), field)
        if top is not None:
            return top
        vals = [_dec(c.get(field), f"campaign.{field}") for c in campaigns if c.get(field) is not None]
        if vals:
            return sum((v for v in vals if v is not None), Decimal("0"))
        return None

    camp_convs = [_dec(c.get("conversions"), "campaign.conversions") for c in campaigns if c.get("conversions") is not None]
    # A campaign that spent but has no conversions value has unknown conversions
    # (for example Meta Results that are link clicks): a partial sum would
    # understate CPA, so the account total is unknown too.
    partial = camp_convs and any(
        c.get("conversions") is None and (_dec(c.get("spend"), "campaign.spend") or Decimal("0")) > 0
        for c in campaigns
    )
    if partial:
        conversions: Decimal | None = None
    elif camp_convs:
        conversions = sum((v for v in camp_convs if v is not None), Decimal("0"))
    elif snapshot.get("conversions"):
        conversions = sum(
            (_dec(item.get("count"), "conversions.count") or Decimal("0") for item in snapshot["conversions"]),
            Decimal("0"),
        )
    else:
        conversions = None

    return {
        "spend": spend,
        "impressions": _agg("impressions"),
        "clicks": _agg("clicks"),
        "conversions": conversions,
        "conversion_value": _agg("conversion_value"),
        "conv_1d_view": _agg("conv_1d_view"),
        "conv_7d_click": _agg("conv_7d_click"),
        "business_revenue": _dec(snapshot.get("business_revenue"), "business_revenue"),
    }


def reconcile_snapshots(
    snapshots: Sequence[Mapping[str, Any]],
    *,
    business_revenue: Any = None,
    new_customers: Any = None,
) -> dict[str, Any]:
    """Sum spend and platform revenue across multiple snapshots and reconcile against net revenue."""

    total_spend = Decimal("0")
    total_plat_rev = Decimal("0")
    has_plat_rev = False
    inferred_biz_rev: Decimal | None = None
    currencies: set[str] = set()
    windows: set[tuple[str, str]] = set()
    for snap in snapshots:
        curr = snap.get("currency")
        if curr is not None and str(curr).strip():
            currencies.add(str(curr).strip().upper())
        win = snap.get("window")
        if isinstance(win, Mapping):
            w_start = str(win.get("start") or "").strip()
            w_end = str(win.get("end") or "").strip()
            if w_start and w_end:
                windows.add((w_start, w_end))
        totals = _snapshot_totals(snap)
        total_spend += totals["spend"] or Decimal("0")
        if totals["conversion_value"] is not None:
            has_plat_rev = True
            total_plat_rev += totals["conversion_value"]
        if totals["business_revenue"] is not None:
            if inferred_biz_rev is not None and totals["business_revenue"] != inferred_biz_rev:
                raise MathEngineError("conflicting business_revenue values across snapshots")
            inferred_biz_rev = totals["business_revenue"]
    if len(currencies) > 1:
        raise MathEngineError(
            f"cannot reconcile snapshots with conflicting currencies: {', '.join(sorted(currencies))}"
        )
    if len(windows) > 1:
        raise MathEngineError("cannot reconcile snapshots with mismatched reporting windows")
    biz_rev = _dec(business_revenue, "business_revenue") if business_revenue is not None else inferred_biz_rev
    if biz_rev is None:
        raise MathEngineError("business_revenue is required for MER reconciliation")
    return reconcile_mer_ncac(
        platform_spend=total_spend,
        platform_revenue=total_plat_rev if has_plat_rev else None,
        business_revenue=biz_rev,
        new_customers=new_customers,
    )


def compute_snapshot_math(
    snapshot: Mapping[str, Any],
    *,
    business_revenue: Any = None,
    gross_margin: Any = None,
    customer_ltv: Any = None,
    new_customers: Any = None,
) -> dict[str, Any]:
    """Compute full unit economics, optional MER reconciliation, and Meta view-through inflation."""

    totals = _snapshot_totals(snapshot)
    unit = compute_unit_metrics(
        spend=totals["spend"] or Decimal("0"),
        impressions=totals["impressions"],
        clicks=totals["clicks"],
        conversions=totals["conversions"],
        conversion_value=totals["conversion_value"],
        gross_margin=gross_margin,
        customer_ltv=customer_ltv,
        new_customers=new_customers,
    )
    result: dict[str, Any] = {"unit_metrics": unit}
    biz_rev = _dec(business_revenue, "business_revenue") if business_revenue is not None else totals["business_revenue"]
    if biz_rev is not None:
        result["mer_reconciliation"] = reconcile_mer_ncac(
            platform_spend=totals["spend"] or Decimal("0"),
            platform_revenue=totals["conversion_value"],
            business_revenue=biz_rev,
            new_customers=new_customers,
        )
    if totals["conv_1d_view"] is not None and totals["conv_7d_click"] is not None:
        result["meta_attribution_inflation"] = compute_meta_attribution_inflation(
            conv_1d_view=totals["conv_1d_view"],
            conv_7d_click=totals["conv_7d_click"],
        )
    return result
