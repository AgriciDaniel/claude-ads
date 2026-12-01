"""Fail-closed normalization of versioned native advertising report projections."""

from __future__ import annotations

import csv
import io
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from os import PathLike
from typing import Any, Mapping

from ..models import AccountSnapshot
from .base import (
    MAX_EXPORT_BYTES,
    MAX_EXPORT_COLUMNS,
    MAX_EXPORT_ROWS,
    AdapterCapabilities,
    AdapterError,
    BaseAdapter,
    Capability,
    decimal_to_float,
    decode_export_bytes,
    finalize_account_snapshot,
    read_bounded_bytes,
)
from .mappings_v1 import (
    NativeExportProfile,
    NativeFieldMapping,
    get_native_profile,
    get_native_profiles_for_platform,
)

_ADDITIVE_CAMPAIGN_METRICS = (
    "impressions",
    "clicks",
    "conversion_value",
    "reach",
    "conv_1d_view",
    "conv_7d_click",
)
_SCALAR_CAMPAIGN_FIELDS = (
    "bidding_strategy",
    "channel_type",
    "target_cpa",
    "target_roas",
    "search_is",
    "is_lost_budget",
    "is_lost_rank",
    "frequency",
)


class NativeExportError(AdapterError):
    """Raised when a native report does not satisfy its exact versioned profile."""


def _nonempty(value: str | None, label: str, row_number: int | None = None) -> str:
    if value is None or not value.strip():
        prefix = f"row {row_number}: " if row_number is not None else ""
        raise NativeExportError(f"{prefix}{label} must not be empty")
    return value.strip()


def _decimal(value: str, label: str, row_number: int) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise NativeExportError(f"row {row_number}: {label} must be numeric") from exc
    if not number.is_finite() or number < 0:
        raise NativeExportError(f"row {row_number}: {label} must be a finite non-negative number")
    return number


def _ratio(value: str, label: str, row_number: int) -> Decimal:
    cleaned = value.strip()
    if cleaned in {"< 10%", "<10%"}:
        return Decimal("0.0999")
    if cleaned in {"> 90%", ">90%"}:
        return Decimal("0.9001")
    if cleaned.endswith("%"):
        number = _decimal(cleaned[:-1].strip(), label, row_number)
        return number / Decimal("100")
    return _decimal(cleaned, label, row_number)


def _float(value: Decimal) -> float:
    return decimal_to_float(value, NativeExportError)


def _transform(mapping: NativeFieldMapping, value: str, row_number: int) -> str | date | Decimal:
    if mapping.transform == "text":
        return value
    if mapping.transform == "lower_text":
        return value.lower()
    if mapping.transform == "linkedin_campaign_urn":
        prefix = "urn:li:sponsoredCampaign:"
        suffix = value.removeprefix(prefix)
        if not value.startswith(prefix) or not suffix.isdigit():
            raise NativeExportError(
                f"row {row_number}: {mapping.source} must be a sponsoredCampaign URN from a CAMPAIGN pivot"
            )
        return value
    if mapping.transform == "iso_date":
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise NativeExportError(f"row {row_number}: {mapping.source} must be an ISO 8601 date") from exc
    if mapping.transform == "iso_datetime_date":
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise NativeExportError(
                f"row {row_number}: {mapping.source} must be an ISO 8601 timestamp with offset"
            ) from exc
        if parsed.tzinfo is None:
            raise NativeExportError(
                f"row {row_number}: {mapping.source} must include a timezone offset"
            )
        return parsed.date()
    if mapping.transform == "decimal":
        return _decimal(value, mapping.source, row_number)
    if mapping.transform == "micros":
        return _decimal(value, mapping.source, row_number) / Decimal("1000000")
    if mapping.transform == "ratio":
        return _ratio(value, mapping.source, row_number)
    raise NativeExportError(f"unsupported transform in profile: {mapping.transform}")


class NativeCSVExportAdapter(BaseAdapter):
    """Normalize one exact official-report CSV projection.

    Profiles are intentionally strict: every required mapped header must be
    present, unknown headers outside the versioned profile are rejected,
    required request-scope context must be bound, and disabled profiles never
    attempt best-effort inference.
    """

    def __init__(
        self,
        platform: str,
        context: Mapping[str, str] | None = None,
        *,
        profile_id: str | None = None,
    ) -> None:
        try:
            if profile_id is not None:
                self._candidates: tuple[NativeExportProfile, ...] = (
                    get_native_profile(platform, profile_id=profile_id),
                )
            else:
                self._candidates = get_native_profiles_for_platform(platform)
        except ValueError as exc:
            raise NativeExportError(str(exc)) from exc
        self.profile = self._candidates[0]
        self.platform = self.profile.platform
        self.adapter_id = self.profile.profile_id
        self._supplied_context = dict(context or {})
        if len(self._candidates) == 1:
            self.context = self._bind_context(self.profile, self._supplied_context)
        else:
            all_allowed_context = {
                field for candidate in self._candidates for field in candidate.required_context
            }
            unknown_context = sorted(set(self._supplied_context) - all_allowed_context)
            if unknown_context:
                raise NativeExportError(
                    f"{self.profile.profile_id} does not accept context field(s): {', '.join(unknown_context)}"
                )
            self.context = {
                field: _nonempty(val, f"context.{field}")
                for field, val in self._supplied_context.items()
            }

    @staticmethod
    def _bind_context(
        profile: NativeExportProfile, supplied: Mapping[str, str]
    ) -> dict[str, str]:
        unknown_context = sorted(set(supplied) - set(profile.required_context))
        if unknown_context:
            raise NativeExportError(
                f"{profile.profile_id} does not accept context field(s): {', '.join(unknown_context)}"
            )
        return {
            field: _nonempty(supplied.get(field), f"context.{field}")
            for field in profile.required_context
        }

    def _select_profile_for_headers(self, headers: list[str]) -> NativeExportProfile:
        actual = set(headers)
        for candidate in self._candidates:
            if candidate.status == "disabled":
                continue
            if set(candidate.expected_headers) <= actual and actual <= set(candidate.allowed_headers):
                return candidate
        return self.profile

    def discover_capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            schema_version="1.0.0",
            adapter_id=self.adapter_id,
            platform=self.platform,
            default_mutation_mode="read-only",
            capabilities=(
                Capability(
                    "native-export-normalization",
                    "export-read",
                    self.profile.status,
                    self.profile.disabled_reason,
                ),
                Capability(
                    "account-mutation",
                    "live-write",
                    "disabled",
                    "Native report adapters have no authenticated write destination.",
                ),
            ),
        )

    def read_snapshot_text(self, text: str) -> AccountSnapshot:
        if all(candidate.status == "disabled" for candidate in self._candidates):
            raise NativeExportError(
                f"{self.profile.profile_id} is disabled: {self.profile.disabled_reason}"
            )
        rows: list[dict[str, Any]] = []
        try:
            reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
            headers = reader.fieldnames or []
            active_profile = self._select_profile_for_headers(headers)
            if active_profile.status == "disabled":
                raise NativeExportError(
                    f"{active_profile.profile_id} is disabled: {active_profile.disabled_reason}"
                )
            self._validate_headers(headers, active_profile)
            active_context = self._bind_context(active_profile, self._supplied_context)
            present_headers = set(headers)
            for row_number, row in enumerate(reader, start=2):
                if row_number - 1 > MAX_EXPORT_ROWS:
                    raise NativeExportError(f"export exceeds {MAX_EXPORT_ROWS} row limit")
                if None in row:
                    raise NativeExportError(f"row {row_number}: unexpected extra column values")
                rows.append(
                    self._normalize_row(
                        row,
                        row_number,
                        present_headers,
                        profile=active_profile,
                        context=active_context,
                    )
                )
        except csv.Error as exc:
            raise NativeExportError(f"cannot read export: {exc}") from exc
        if not rows:
            raise NativeExportError("export must contain at least one data row")
        return self._build_snapshot(rows, profile=active_profile)

    def read_snapshot(self, source: str | PathLike[str]) -> AccountSnapshot:
        if all(candidate.status == "disabled" for candidate in self._candidates):
            raise NativeExportError(
                f"{self.profile.profile_id} is disabled: {self.profile.disabled_reason}"
            )
        raw = read_bounded_bytes(source, error_cls=NativeExportError, max_bytes=MAX_EXPORT_BYTES)
        text = decode_export_bytes(raw, error_cls=NativeExportError)
        return self.read_snapshot_text(text)

    def _validate_headers(
        self, headers: list[str], profile: NativeExportProfile | None = None
    ) -> None:
        active = profile or self.profile
        if len(headers) > MAX_EXPORT_COLUMNS:
            raise NativeExportError(f"export exceeds {MAX_EXPORT_COLUMNS} column limit")
        duplicates = sorted(field for field, count in Counter(headers).items() if count > 1)
        if duplicates:
            raise NativeExportError(f"export contains duplicate column(s): {', '.join(duplicates)}")
        expected = set(active.expected_headers)
        allowed = set(active.allowed_headers)
        actual = set(headers)
        missing = sorted(expected - actual)
        extra = sorted(actual - allowed)
        if missing:
            raise NativeExportError(f"export missing profile column(s): {', '.join(missing)}")
        if extra:
            raise NativeExportError(
                "export contains unmapped column(s); select the exact versioned report projection: "
                + ", ".join(extra)
            )

    def _normalize_row(
        self,
        row: Mapping[str, str | None],
        row_number: int,
        present_headers: set[str] | None = None,
        *,
        profile: NativeExportProfile | None = None,
        context: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        active = profile or self.profile
        normalized: dict[str, Any] = dict(self.context if context is None else context)
        for mapping in active.fields:
            value = _nonempty(row.get(mapping.source), mapping.source, row_number)
            normalized[mapping.target] = _transform(mapping, value, row_number)
        for mapping in active.optional_fields:
            if present_headers is not None and mapping.source not in present_headers:
                continue
            raw_val = row.get(mapping.source)
            if raw_val is None or raw_val.strip() in {"", "--", "N/A", "n/a"}:
                continue
            normalized[mapping.target] = _transform(mapping, raw_val.strip(), row_number)
        for guard in active.guards:
            value = _nonempty(row.get(guard.source), guard.source, row_number)
            if guard.allowed_values and value not in guard.allowed_values:
                raise NativeExportError(
                    f"row {row_number}: {guard.source}={value!r} is outside profile values "
                    f"{', '.join(guard.allowed_values)}"
                )
            if guard.forbidden_values and value in guard.forbidden_values:
                raise NativeExportError(
                    f"row {row_number}: {guard.source}={value!r} routes to a different platform profile"
                )
        for check in active.date_checks:
            left = normalized[check.left_target]
            right = normalized[check.right_target]
            valid = (
                left == right
                if check.relation == "same_date"
                else right == left + timedelta(days=1)
            )
            if not valid:
                raise NativeExportError(
                    f"row {row_number}: native report date relationship {check.relation} failed"
                )
        required = ("date", "account_id", "currency", "campaign_id", "spend")
        missing = [field for field in required if field not in normalized]
        if missing:
            raise NativeExportError(
                f"{active.profile_id} cannot produce required normalized field(s): {', '.join(missing)}"
            )
        currency = str(normalized["currency"])
        if len(currency) != 3 or not currency.isalpha() or currency != currency.upper():
            raise NativeExportError(f"row {row_number}: currency must be a three-letter uppercase code")
        return normalized

    def _build_snapshot(
        self,
        rows: list[dict[str, Any]],
        *,
        profile: NativeExportProfile | None = None,
    ) -> AccountSnapshot:
        active = profile or self.profile
        account_ids = {str(row["account_id"]) for row in rows}
        currencies = {str(row["currency"]) for row in rows}
        account_names = {str(row["account_name"]) for row in rows if "account_name" in row}
        if len(account_ids) != 1:
            raise NativeExportError("export must contain exactly one normalized account_id")
        if len(currencies) != 1:
            raise NativeExportError("export must contain exactly one normalized currency")
        if len(account_names) > 1:
            raise NativeExportError("export contains conflicting normalized account_name values")

        campaigns: dict[str, dict[str, Any]] = {}
        creatives: dict[str, dict[str, Any]] = {}
        conversions = Decimal("0")
        has_conversions = False
        budgets: dict[tuple[str, date], Decimal] = {}
        grains: set[tuple[Any, ...]] = set()
        total_spend = Decimal("0")
        totals: dict[str, Decimal] = {}
        ordered_rows = sorted(
            rows,
            key=lambda item: (
                item["date"],
                str(item["campaign_id"]),
                str(item.get("creative_id", "")),
                tuple(str(item[field]) for field in active.report_grain),
            ),
        )
        for row in ordered_rows:
            grain = tuple(row[field] for field in active.report_grain)
            if grain in grains:
                raise NativeExportError(f"export contains duplicate native report grain: {grain!r}")
            grains.add(grain)
            campaign_id = str(row["campaign_id"])
            identity: dict[str, Any] = {"campaign_id": campaign_id}
            if "campaign_name" in row:
                identity["name"] = str(row["campaign_name"])
            if "campaign_status" in row:
                identity["status"] = str(row["campaign_status"])
            existing = campaigns.get(campaign_id)
            if existing:
                for id_key in ("campaign_id", "name", "status"):
                    if existing.get(id_key) != identity.get(id_key):
                        raise NativeExportError(f"campaign_id {campaign_id!r} has conflicting identity fields")
            else:
                existing = {**identity, "spend": Decimal("0")}
                campaigns[campaign_id] = existing
            existing["spend"] += row["spend"]
            total_spend += row["spend"]
            for metric in _ADDITIVE_CAMPAIGN_METRICS:
                if metric in row:
                    existing[metric] = existing.get(metric, Decimal("0")) + row[metric]
                    totals[metric] = totals.get(metric, Decimal("0")) + row[metric]
            for scalar in _SCALAR_CAMPAIGN_FIELDS:
                if scalar in row:
                    existing[scalar] = row[scalar]

            if "creative_id" in row:
                creative_id = str(row["creative_id"])
                creative = {"creative_id": creative_id, "campaign_id": campaign_id}
                if "creative_name" in row:
                    creative["name"] = str(row["creative_name"])
                if creative_id in creatives and creatives[creative_id] != creative:
                    raise NativeExportError(f"creative_id {creative_id!r} has conflicting identity fields")
                creatives[creative_id] = creative

            if "conversions" in row:
                has_conversions = True
                conversions += row["conversions"]
                existing["conversions"] = existing.get("conversions", Decimal("0")) + row["conversions"]
            if "budget" in row:
                key = (campaign_id, row["date"])
                if key in budgets and budgets[key] != row["budget"]:
                    raise NativeExportError(
                        f"campaign_id {campaign_id!r} has conflicting budget values for {row['date']}"
                    )
                budgets[key] = row["budget"]

        account: dict[str, Any] = {
            "platform": self.platform,
            "account_id": next(iter(account_ids)),
        }
        if account_names:
            account["name"] = next(iter(account_names))

        rendered_campaigns: list[dict[str, Any]] = []
        for _, campaign in sorted(campaigns.items()):
            rendered: dict[str, Any] = {}
            for key, value in campaign.items():
                if key == "conversions" and not active.include_campaign_conversions:
                    continue
                rendered[key] = _float(value) if isinstance(value, Decimal) else value
            rendered_campaigns.append(rendered)

        conversion_rows: list[dict[str, Any]] = []
        if active.conversion_action is not None:
            conversion_rows = [{"action": active.conversion_action, "count": _float(conversions)}]
        elif has_conversions:
            conversion_rows = [{"action": f"{self.platform}_conversions", "count": _float(conversions)}]

        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": account,
            "window": {
                "start": min(row["date"] for row in rows).isoformat(),
                "end": max(row["date"] for row in rows).isoformat(),
            },
            "currency": next(iter(currencies)),
            "spend": _float(total_spend),
            "campaigns": rendered_campaigns,
            "creatives": [creative for _, creative in sorted(creatives.items())],
            "conversions": conversion_rows,
            "budgets": [
                {"campaign_id": campaign_id, "date": budget_date.isoformat(), "amount": _float(amount)}
                for (campaign_id, budget_date), amount in sorted(budgets.items())
            ],
        }
        for metric, value in totals.items():
            snapshot[metric] = _float(value)  # type: ignore[literal-required]
        return finalize_account_snapshot(snapshot, error_cls=NativeExportError)
