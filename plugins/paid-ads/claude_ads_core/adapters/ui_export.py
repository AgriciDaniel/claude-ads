"""Forgiving single-pipeline ingestion for Google Ads / Meta UI CSV and API JSON.

Handles real-world UI exports (banner lines, currency symbols, thousands commas,
percentages, "< 10%" / "> 90%" bounds, "--" / "N/A" placeholders, trailing Total
summary rows, and benign extra columns) while still failing closed on missing
required identity/metric columns, malformed numbers, and oversized inputs.
"""

from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
from os import PathLike
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..contracts import PLATFORMS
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
from .csv_export import REQUIRED_COLUMNS, GenericCSVExportAdapter
from .mappings_v1 import get_native_profile, get_native_profiles_for_platform
from .native_export import NativeCSVExportAdapter


# UI CSV and API JSON exports feed the n-gram, triage, and editor engines in memory.
# Measured on worst-case data (every search term unique): 150k rows peak at about
# 0.56 GB RSS, 300k at 1.1 GB, 500k at 1.8 GB. The shared 500k adapter limit is
# therefore lowered here to 250k (about 0.95 GB) so a run stays near 1 GB.
MAX_EXPORT_ROWS = 250_000


class UIExportError(AdapterError):
    """Raised when a UI CSV or API JSON export cannot be safely normalized."""


_NULL_TOKENS = frozenset({"", "--", "-", "n/a", "na", "null", "none", "not applicable"})
# Currency prefixes, longest first so "R$" is never read as "$". A bare "$" or "\u00a5"
# is ambiguous (USD, CAD, AUD, MXN, ARS... / JPY, CNY): it maps to a family marker
# that only resolves through an explicit code (header, Currency code column, ISO
# code in a cell, or --currency) and never silently becomes USD or JPY.
_DOLLAR_MARKER = "$"
_YEN_MARKER = "\u00a5"
_CURRENCY_SYMBOLS = {
    "US$": "USD", "CA$": "CAD", "AU$": "AUD", "NZ$": "NZD", "HK$": "HKD", "MX$": "MXN",
    "R$": "BRL", "C$": "CAD", "A$": "AUD", "S$": "SGD",
    "$": _DOLLAR_MARKER, "\u20ac": "EUR", "\u00a3": "GBP", "\u00a5": _YEN_MARKER,
}
_CURRENCY_FAMILIES = {
    _DOLLAR_MARKER: frozenset(
        {"USD", "CAD", "AUD", "NZD", "HKD", "SGD", "MXN", "ARS", "CLP", "COP", "UYU", "TWD", "BRL", "FJD", "BSD", "BBD", "BZD", "JMD", "TTD", "LRD", "NAD", "SBD", "XCD", "KYD", "BMD", "SRD", "GYD", "DOP", "CUP"}
    ),
    _YEN_MARKER: frozenset({"JPY", "CNY"}),
}
_ISO_CURRENCY_CODES = frozenset(
    {
        "AED", "AFN", "ALL", "AMD", "ANG", "AOA", "ARS", "AUD", "AWG", "AZN",
        "BAM", "BBD", "BDT", "BGN", "BHD", "BIF", "BMD", "BND", "BOB", "BRL",
        "BSD", "BTN", "BWP", "BYN", "BZD", "CAD", "CDF", "CHF", "CLP", "CNY",
        "COP", "CRC", "CUP", "CVE", "CZK", "DJF", "DKK", "DOP", "DZD", "EGP",
        "ERN", "ETB", "EUR", "FJD", "FKP", "GBP", "GEL", "GHS", "GIP", "GMD",
        "GNF", "GTQ", "GYD", "HKD", "HNL", "HRK", "HTG", "HUF", "IDR", "ILS",
        "INR", "IQD", "IRR", "ISK", "JMD", "JOD", "JPY", "KES", "KGS", "KHR",
        "KMF", "KPW", "KRW", "KWD", "KYD", "KZT", "LAK", "LBP", "LKR", "LRD",
        "LSL", "LYD", "MAD", "MDL", "MGA", "MKD", "MMK", "MNT", "MOP", "MRU",
        "MUR", "MVR", "MWK", "MXN", "MYR", "MZN", "NAD", "NGN", "NIO", "NOK",
        "NPR", "NZD", "OMR", "PAB", "PEN", "PGK", "PHP", "PKR", "PLN", "PYG",
        "QAR", "RON", "RSD", "RUB", "RWF", "SAR", "SBD", "SCR", "SDG", "SEK",
        "SGD", "SHP", "SLE", "SOS", "SRD", "SSP", "STN", "SVC", "SYP", "SZL",
        "THB", "TJS", "TMT", "TND", "TOP", "TRY", "TTD", "TWD", "TZS", "UAH",
        "UGX", "USD", "UYU", "UZS", "VES", "VND", "VUV", "WST", "XAF", "XCD",
        "XOF", "XPF", "YER", "ZAR", "ZMW", "ZWL",
    }
)
_MONETARY_HEADER_TOKENS = (
    "cost", "spend", "spent", "cpc", "cpa", "cpm", "value", "revenue",
    "budget", "price", "amount", "bid", "roas",
)
_CURRENCY_HEADER_RE = re.compile(r"\(([A-Z]{3})\)")
_CURRENCY_SUFFIX_RE = re.compile(r"\s+\(([A-Za-z]{3})\)$")
_ISO_PREFIX_RE = re.compile(r"^([A-Za-z]{3})\s+(.+)$")
_ISO_SUFFIX_RE = re.compile(r"^(.+)\s+([A-Za-z]{3})$")
_US_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_EU_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:\.\d{3})+,\d+$")
_EU_DECIMAL_RE = re.compile(r"^[+-]?\d+,\d+$")
_PLAIN_DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?$")
_DATE_RANGE_MONTH_RE = re.compile(
    r"([A-Za-z]{3,9}\s+\d{1,2},\s*\d{4})\s*(?:-|to)\s*([A-Za-z]{3,9}\s+\d{1,2},\s*\d{4})",
    re.IGNORECASE,
)
# Conversion columns in priority order. The first one present is used for every
# row and recorded as snapshot["conversion_metric"]; when none is present the
# conversions are unknown (never zero) and a data quality warning is emitted.
_CONVERSION_ALIASES = (
    "conversions", "conv.", "conversions (by conv. time)", "conv. (by conv. time)",
    "all conv.", "all conversions", "all conv. (by conv. time)", "purchases", "website purchases",
    "conversiones", "konversionen", "conversioni", "conversies", "convers\u00f5es", "konwersje",
)
_CONVERSION_VALUE_ALIASES = (
    "conv. value", "conversion value", "conv. value (by conv. time)", "conversion value (by conv. time)",
    "all conv. value", "all conversion value", "all conv. value (by conv. time)", "revenue",
    "valor de conv.", "konv.-wert", "valeur de conv.", "valore conv.",
)
# Meta "Result indicator" values that are conversions. Anything else (link_click,
# reach, video_view, post_engagement...) is not a conversion.
_META_CONVERSION_INDICATORS = (
    "purchase", "lead", "complete_registration", "subscribe", "start_trial", "submit_application",
    "schedule", "offsite_conversion.custom", "onsite_conversion.messaging_conversation_started",
    "app_install", "add_payment_info", "contact", "donate",
)
_CONVERSION_REPORT_PARSERS = frozenset({"search_terms", "campaigns", "products", "pmax_channels"})
_UNKNOWN_WINDOW_DATE = "1970-01-01"
_UNKNOWN_CURRENCY = "XXX"
# Month names for common UI languages (casefolded, accents kept) so localized
# banners such as "1. November 2026 - 30. November 2026" resolve without guessing.
_MONTHS = {
    **{m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"), 1)},
    **{m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)},
    **{m: i for i, m in enumerate(("januar", "februar", "m\u00e4rz", "april", "mai", "juni", "juli", "august", "september", "oktober", "november", "dezember"), 1)},
    **{m: i for i, m in enumerate(("janvier", "f\u00e9vrier", "mars", "avril", "mai", "juin", "juillet", "ao\u00fbt", "septembre", "octobre", "novembre", "d\u00e9cembre"), 1)},
    **{m: i for i, m in enumerate(("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"), 1)},
    **{m: i for i, m in enumerate(("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"), 1)},
    **{m: i for i, m in enumerate(("januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus", "september", "oktober", "november", "december"), 1)},
    **{m: i for i, m in enumerate(("janeiro", "fevereiro", "mar\u00e7o", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"), 1)},
}
_LOCAL_DATE = r"(\d{1,2})\.?\s+(?:de\s+)?([^\W\d_]+)\.?\s+(?:de\s+)?(\d{4})"
_DATE_RANGE_LOCAL_RE = re.compile(_LOCAL_DATE + r"\s*(?:-|to|bis|au|al|a|tot|t/m)\s*" + _LOCAL_DATE, re.IGNORECASE)
_DATE_RANGE_ISO_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*(?:-|to)\s*(\d{4}-\d{2}-\d{2})")
_DATE_RANGE_SLASH_RE = re.compile(r"(\d{1,2}/\d{1,2}/\d{4})\s*(?:-|to)\s*(\d{1,2}/\d{1,2}/\d{4})")
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%b %d, %Y",
    "%B %d, %Y",
    "%Y/%m/%d",
)
# Slash dates (01/11/2026) are read in ONE order per file, inferred from values
# whose day is above 12 (see _infer_date_order). "legacy" (month first, then day
# first) applies only outside a file read, such as --start and --end.
_EDITOR_CRITERION_RE = re.compile(r"(?:(campaign\s+)?(negative\s+))?(exact|phrase|broad)")
_SLASH_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_SLASH_DATE_SEARCH_RE = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{4})(?![\d/])")
_DATE_ORDER: ContextVar[str] = ContextVar("claude_ads_date_order", default="legacy")
# Count columns can never hold a fraction, so a single separator followed by three
# digits there is always a thousands separator; that also reveals the file convention.
_COUNT_FIELDS = frozenset({"impressions", "clicks", "reach", "impressions_7d", "clicks_7d"})
_COUNT_HEADERS = frozenset(
    {
        "impr.", "impressions", "clicks", "link clicks", "clicks (all)", "reach",
        "impressions 7d", "impressions_7d", "impr. 7d", "clicks 7d", "clicks_7d", "link clicks 7d",
    }
)
_COST_HEADERS = frozenset(
    {
        "cost", "spend", "amount spent", "spend 7d", "spend_7d", "amount spent 7d",
        "spend 28d", "spend_28d", "amount spent 28d",
    }
)
_IMPRESSION_HEADERS = ("impr.", "impressions")
_CLICK_HEADERS = ("clicks", "link clicks", "clicks (all)")
# Header words that mark a numeric metric column; only these columns vote on the
# file's decimal convention, so text columns such as "Search term" never do.
_METRIC_HEADER_WORDS = frozenset(
    {
        "cost", "spend", "spent", "amount", "budget", "value", "revenue", "price", "cpc", "cpa",
        "cpm", "cpv", "roas", "impr", "impression", "impressions", "click", "clicks", "conv",
        "conversion", "conversions", "ctr", "rate", "share", "frequency", "reach", "purchases",
        "results", "view", "views", "target", "lost", "interactions", "engagements",
    }
)
# Words (casefolded) that label a summary row in Google Ads and Meta exports
# across common UI languages. A marker followed by ":" (or " - ") and a level, as
# in "Total: Campaigns" or "Gesamt: Konto", is always a summary row; a bare marker
# is only a summary row when its sibling cells look like totals (see _is_total_row).
_TOTAL_MARKERS = (
    "total", "totals", "grand total", "subtotal", "sum", "gesamt", "gesamtsumme",
    "gesamtergebnis", "summe", "totale", "totaal", "totalt", "suma", "razem", "toplam",
    "celkem", "celkom", "yhteens\u00e4", "\u00f6sszesen", "ukupno", "skupaj", "kokku",
    "kop\u0101", "i\u0161 viso", "jumlah", "t\u1ed5ng", "t\u1ed5ng c\u1ed9ng",
    "\u0438\u0442\u043e\u0433\u043e", "\u0432\u0441\u0435\u0433\u043e",
    "\u0440\u0430\u0437\u043e\u043c", "\u0443\u0441\u044c\u043e\u0433\u043e",
    "\u03c3\u03cd\u03bd\u03bf\u03bb\u03bf", "\u0627\u0644\u0645\u062c\u0645\u0648\u0639",
    "\u0627\u0644\u0625\u062c\u0645\u0627\u0644\u064a", "\u5408\u8a08", "\u5408\u8ba1",
    "\u603b\u8ba1", "\u7e3d\u8a08", "\u5171\u8a08", "\ucd1d\uacc4", "\ud569\uacc4",
    "\u0e23\u0e27\u0e21", "all campaigns", "all account", "all accounts",
)
_UNCONDITIONAL_TOTALS = frozenset({"grand total", "all campaigns", "all account", "all accounts"})
_TOTAL_MARKER_RE = re.compile(
    r"^(" + "|".join(re.escape(m) for m in sorted(_TOTAL_MARKERS, key=len, reverse=True)) + r")"
    r"(\s*[:\uff1a]\s*.*|\s+-\s+.*)?$"
)
_UNSAFE_TEXT_CHARS_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\U000e0000-\U000e007f]"
)
_NUMERIC_LIKE_RE = re.compile(r"^[<>]?\s*[$€£¥]?\s*[\d.,]+\s*[%xX]?(?:\s*[A-Za-z]{3})?$")
MAX_ACCOUNT_TEXT_LENGTH = 512


def _sanitize_text(value: str, *, max_length: int = MAX_ACCOUNT_TEXT_LENGTH) -> str:
    """Strip control, bidi, zero-width, and Unicode Tag Block chars and bound length."""
    cleaned = _UNSAFE_TEXT_CHARS_RE.sub("", value).strip()
    if len(cleaned) > max_length:
        return cleaned[:max_length]
    return cleaned


def _clean_header(name: str) -> str:
    collapsed = re.sub(r"\s+", " ", name.strip())
    # Strip trailing ISO-4217 currency suffix like "Cost (USD)" while preserving
    # non-currency suffixes such as "Clicks (all)", "Target (CPA)", or "Item (SKU)".
    match = _CURRENCY_SUFFIX_RE.search(collapsed)
    if match:
        code = match.group(1)
        if code.lower() != "all" and code.upper() in _ISO_CURRENCY_CODES:
            collapsed = collapsed[: match.start()]
    return collapsed.lower()


class _AmbiguousNumberError(InvalidOperation):
    """A cell such as "1,234" whose meaning depends on the file's decimal convention."""


# Decimal convention for the file currently being parsed. "legacy" keeps the
# historical per-cell reading for standalone coerce_number() calls; a UI CSV read
# sets "us" or "eu" once for the whole file, or "unknown" when no cell proves it.
_NUMBER_CONVENTION: ContextVar[str] = ContextVar("claude_ads_number_convention", default="legacy")
_CONVENTION_PATTERNS = {
    "us": re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?$"),
    "eu": re.compile(r"^[+-]?(?:\d{1,3}(?:\.\d{3})+|\d+)?(?:,\d+)?$"),
}


def _number_style(text: str) -> str | None:
    """Classify one numeric cell's separators.

    Returns "us" (dot decimal), "eu" (comma decimal), "ambiguous" (a single
    separator followed by exactly three digits, such as "1,234" or "1.234"), or
    None when the cell has no separator at all.
    """

    body = text.strip().lstrip("+-")
    has_comma, has_dot = "," in body, "." in body
    if not has_comma and not has_dot:
        return None
    if has_comma and has_dot:
        return "us" if body.rfind(".") > body.rfind(",") else "eu"
    sep = "," if has_comma else "."
    parts = body.split(sep)
    if len(parts) > 2:
        # A repeated separator can only be a thousands separator.
        return "us" if sep == "," else "eu"
    head, tail = parts
    if len(tail) == 3 and 1 <= len(head) <= 3 and not head.startswith("0"):
        return "ambiguous"
    return "eu" if sep == "," else "us"


def _parse_with_convention(text: str, convention: str) -> Decimal:
    if not _CONVENTION_PATTERNS[convention].fullmatch(text) or not any(ch.isdigit() for ch in text):
        if convention == "us" and _PLAIN_DECIMAL_RE.fullmatch(text):
            return Decimal(text)
        raise InvalidOperation(f"unsupported numeric format for {convention.upper()} convention: {text!r}")
    if convention == "us":
        return Decimal(text.replace(",", ""))
    return Decimal(text.replace(".", "").replace(",", "."))


def _parse_legacy_decimal(s: str) -> Decimal:
    if _US_THOUSANDS_RE.fullmatch(s):
        return Decimal(s.replace(",", ""))
    if _EU_THOUSANDS_RE.fullmatch(s):
        return Decimal(s.replace(".", "").replace(",", "."))
    if _EU_DECIMAL_RE.fullmatch(s):
        return Decimal(s.replace(",", "."))
    if _PLAIN_DECIMAL_RE.fullmatch(s):
        return Decimal(s)
    raise InvalidOperation(f"unsupported numeric format: {s!r}")


def _parse_locale_decimal(text: str) -> Decimal:
    """Parse a number under the active file-level decimal convention.

    Outside a file read ("legacy") the cell is read on its own, as before. Inside a
    file read the convention is fixed once for every cell, so "1.234" can never be
    1.234 in one column and 1234 in the next.
    """
    s = text.strip()
    if not s:
        raise InvalidOperation("empty numeric string")
    convention = _NUMBER_CONVENTION.get()
    if convention in _CONVENTION_PATTERNS:
        return _parse_with_convention(s, convention)
    if convention == "unknown":
        style = _number_style(s)
        if style == "ambiguous":
            raise _AmbiguousNumberError(s)
        if style in _CONVENTION_PATTERNS:
            return _parse_with_convention(s, style)
    return _parse_legacy_decimal(s)


def _slash_date(first: int, second: int, year: int, order: str) -> date | None:
    if order == "dmy":
        candidates = [(second, first)]
    elif order == "mdy":
        candidates = [(first, second)]
    elif order == "unknown":
        # Ambiguous file: only a date that reads the same either way is usable.
        candidates = [(first, second)] if first == second else []
    else:
        candidates = [(first, second), (second, first)]
    for month, day in candidates:
        try:
            return date(year, month, day)
        except ValueError:
            continue
    return None


def _infer_date_order(
    banner_lines: Sequence[str], headers: Sequence[str], data_rows: Sequence[Sequence[str]]
) -> str:
    """Infer one slash-date order for a whole file.

    A first part above 12 proves day first; a second part above 12 proves month
    first; both in one file is refused. When slash dates exist but none decides
    (and some differ by order), the order is "unknown" and those dates are not
    used. Without slash dates the order does not matter ("legacy").
    """

    pairs: list[tuple[int, int]] = []
    for line in banner_lines:
        pairs.extend((int(a), int(b)) for a, b, _ in _SLASH_DATE_SEARCH_RE.findall(line))
    probe = data_rows[:50]
    for col in range(len(headers)):
        if not any(col < len(r) and _SLASH_DATE_RE.match(r[col].strip()) for r in probe):
            continue
        for r in data_rows:
            if col < len(r):
                match = _SLASH_DATE_RE.match(r[col].strip())
                if match:
                    pairs.append((int(match.group(1)), int(match.group(2))))
    if not pairs:
        return "legacy"
    day_first = any(a > 12 for a, _ in pairs)
    month_first = any(b > 12 for _, b in pairs)
    if day_first and month_first:
        raise UIExportError(
            "export mixes date orders (both DD/MM/YYYY and MM/DD/YYYY values); re-export with one date format"
        )
    if day_first:
        return "dmy"
    if month_first:
        return "mdy"
    return "unknown" if any(a != b for a, b in pairs) else "legacy"


def _parse_date(value: str, *, order: str | None = None) -> date | None:
    text = value.strip()
    if not text or text.lower() in _NULL_TOKENS:
        return None
    slash = _SLASH_DATE_RE.match(text)
    if slash:
        return _slash_date(
            int(slash.group(1)), int(slash.group(2)), int(slash.group(3)), order or _DATE_ORDER.get()
        )
    if re.match(r"^\d{4}-\d{2}-\d{2}", text):
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _local_date(day: str, month: str, year: str) -> date | None:
    number = _MONTHS.get(month.casefold())
    if number is None:
        return None
    try:
        return date(int(year), number, int(day))
    except ValueError:
        return None


def _extract_banner_dates(banner_lines: Sequence[str]) -> tuple[date, date] | None:
    for line in banner_lines:
        local = _DATE_RANGE_LOCAL_RE.search(line)
        if local:
            start = _local_date(*local.group(1, 2, 3))
            end = _local_date(*local.group(4, 5, 6))
            if start and end and end >= start:
                return start, end
        for pattern in (_DATE_RANGE_ISO_RE, _DATE_RANGE_MONTH_RE, _DATE_RANGE_SLASH_RE):
            match = pattern.search(line)
            if match:
                start = _parse_date(match.group(1))
                end = _parse_date(match.group(2))
                if start and end and end >= start:
                    return start, end
    return None


def coerce_number(
    raw: Any,
    field: str,
    *,
    as_ratio: bool = False,
    allow_multiplier_pct: bool = False,
    row_number: int | None = None,
) -> tuple[Decimal | None, str | None]:
    """Coerce formatted numbers (currency, commas, %, < 10%, > 90%, --).

    Returns ``(value, inferred_currency)``.
    """

    prefix = f"row {row_number}: " if row_number is not None else ""
    if raw is None:
        return None, None
    if isinstance(raw, bool):
        raise UIExportError(f"{prefix}{field} must be numeric")
    if isinstance(raw, (int, float, Decimal)):
        number = Decimal(str(raw))
        if not number.is_finite() or number < 0:
            raise UIExportError(f"{prefix}{field} must be a finite non-negative number")
        return number, None

    text = str(raw).strip()
    if text.lower() in _NULL_TOKENS:
        return None, None

    inferred_currency: str | None = None
    for sym, code in _CURRENCY_SYMBOLS.items():
        if sym in text:
            inferred_currency = inferred_currency or code
            text = text.replace(sym, "")

    cleaned = text.strip()
    if cleaned.lower().startswith("<"):
        inner = cleaned[1:].strip()
        is_pct = inner.endswith("%")
        if is_pct:
            inner = inner[:-1].strip()
        try:
            bound = _parse_locale_decimal(inner)
        except InvalidOperation as exc:
            raise _invalid_number(prefix, field, raw, exc) from exc
        if not bound.is_finite() or bound < 0:
            raise UIExportError(f"{prefix}{field} must be non-negative")
        if is_pct and (as_ratio or allow_multiplier_pct):
            val = (bound / Decimal("100")) - Decimal("0.0001")
            if val < Decimal("0"):
                val = Decimal("0")
            if as_ratio and val > Decimal("1"):
                val = Decimal("1")
            return val, inferred_currency
        return bound, inferred_currency

    if cleaned.lower().startswith(">"):
        inner = cleaned[1:].strip()
        is_pct = inner.endswith("%")
        if is_pct:
            inner = inner[:-1].strip()
        try:
            bound = _parse_locale_decimal(inner)
        except InvalidOperation as exc:
            raise _invalid_number(prefix, field, raw, exc) from exc
        if not bound.is_finite() or bound < 0:
            raise UIExportError(f"{prefix}{field} must be non-negative")
        if is_pct and (as_ratio or allow_multiplier_pct):
            val = (bound / Decimal("100")) + Decimal("0.0001")
            if as_ratio:
                val = max(Decimal("0"), min(Decimal("1"), val))
            return val, inferred_currency
        return bound, inferred_currency

    is_pct = cleaned.endswith("%")
    if is_pct:
        cleaned = cleaned[:-1].strip()
    if allow_multiplier_pct and cleaned.lower().endswith("x"):
        cleaned = cleaned[:-1].strip()

    prefix_match = _ISO_PREFIX_RE.match(cleaned)
    if prefix_match and prefix_match.group(1).upper() in _ISO_CURRENCY_CODES:
        inferred_currency = prefix_match.group(1).upper()
        cleaned = prefix_match.group(2).strip()
    else:
        suffix_match = _ISO_SUFFIX_RE.match(cleaned)
        if suffix_match and suffix_match.group(2).upper() in _ISO_CURRENCY_CODES:
            inferred_currency = suffix_match.group(2).upper()
            cleaned = suffix_match.group(1).strip()

    try:
        number = _parse_locale_decimal(cleaned)
    except InvalidOperation as exc:
        raise _invalid_number(prefix, field, raw, exc) from exc
    if not number.is_finite() or number < 0:
        raise UIExportError(f"{prefix}{field} must be a finite non-negative number")
    if is_pct and (as_ratio or allow_multiplier_pct):
        number = number / Decimal("100")
    elif (
        field in _COUNT_FIELDS
        and _NUMBER_CONVENTION.get() != "legacy"
        and number != number.to_integral_value()
    ):
        raise UIExportError(
            f"{prefix}{field} must be a whole number but reads as {number} from {raw!r}; "
            "the row is impossible or the file's number format was misread"
        )
    return number, inferred_currency


def _invalid_number(prefix: str, field: str, raw: Any, exc: InvalidOperation) -> UIExportError:
    if isinstance(exc, _AmbiguousNumberError):
        return UIExportError(
            f"{prefix}{field} value {raw!r} is ambiguous: cannot infer the file's decimal separator "
            "(no cell shows whether ',' or '.' is the decimal mark); re-export with decimals shown "
            "or pass number_format=us|eu in the ingest context"
        )
    return UIExportError(f"{prefix}{field} is not a valid number: {raw!r}")


def _detect_delimiter(lines: Sequence[str]) -> str:
    # Scan sampled non-empty lines for tab-delimited rows first so date banners
    # containing commas (e.g. "January 1, 2026 - January 31, 2026") never override
    # a real TSV header row.
    for line in lines:
        if not line.strip():
            continue
        tab_count = line.count("\t")
        comma_count = line.count(",")
        if tab_count >= 2 and tab_count > comma_count:
            return "\t"
    return ","


# Context columns repeat on summary rows (Meta and Google put the account, dates,
# and currency on the total line), so they never count as the row's own identity.
_CURRENCY_HEADER_NAMES = frozenset(
    {
        "currency code", "currency", "account currency", "reporting starts", "reporting ends", "day",
        "date", "week", "month", "account", "account id", "account name", "customer id", "customer name",
    }
)


def _is_placeholder_cell(cell: str) -> bool:
    text = cell.strip()
    return not text or text.lower() in _NULL_TOKENS


def _is_total_row(values: Sequence[str], headers: Sequence[str] | None = None) -> bool:
    """Detect summary rows in any common UI language without dropping real rows.

    A row is a summary row only when a total marker ("Total", "Total: Campaigns",
    "Gesamt: Konto", "Razem", "\u5408\u8a08") sits in a dimension cell AND every
    other dimension cell of the row is empty or a placeholder such as "--". A real
    campaign named "Total - Brand" or "Sum: Promo Sale" carries its own status or
    other identity cells and is kept. Dimension cells are the non-metric columns
    (currency code columns are ignored, since summary rows repeat them); without
    headers, any non-numeric cell other than an ISO currency code counts.
    """

    stripped_cells = [value.strip() for value in values]
    if not any(stripped_cells):
        return True
    if headers is not None:
        candidates = [i for i, h in enumerate(headers) if h.strip() and not _metric_column(h)]
        dims = [i for i in candidates if _clean_header(headers[i]) not in _CURRENCY_HEADER_NAMES]
    else:
        candidates = [
            i for i, c in enumerate(stripped_cells)
            if c and not _NUMERIC_LIKE_RE.match(c.lower()) and c.upper() not in _ISO_CURRENCY_CODES
            and c.lower() not in _NULL_TOKENS
        ]
        dims = candidates
    for idx in candidates:
        if idx >= len(stripped_cells) or idx >= 5:
            continue
        cell = stripped_cells[idx]
        if not cell or _TOTAL_MARKER_RE.fullmatch(cell.casefold()) is None:
            continue
        others = [stripped_cells[i] for i in dims if i != idx and i < len(stripped_cells)]
        if all(_is_placeholder_cell(c) for c in others):
            return True
    return False


def _strip_ui_banners(
    text: str, notes: list[str] | None = None
) -> tuple[list[str], list[str], list[list[str]]]:
    """Strip leading UI report banners and trailing Total rows using streaming CSV reads.

    Footer lines such as Microsoft Advertising's copyright notice are dropped too.
    When ``notes`` is given, a warning is appended if a row labeled only with a bare
    marker such as "Total" was dropped, since a real term could carry that name.

    Returns ``(banner_lines, headers, data_rows)``.
    """

    sample_lines: list[str] = []
    pos = 0
    while len(sample_lines) < 15 and pos < len(text):
        nl = text.find("\n", pos)
        if nl == -1:
            sample_lines.append(text[pos:].rstrip("\r"))
            break
        sample_lines.append(text[pos:nl].rstrip("\r"))
        pos = nl + 1
    if not sample_lines or not any(line.strip() for line in sample_lines):
        raise UIExportError("export file is empty")
    delimiter = _detect_delimiter(sample_lines)

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, skipinitialspace=True)
    banner_lines: list[str] = []
    headers: list[str] | None = None
    try:
        for idx, row in enumerate(reader):
            if idx >= 12:
                break
            non_empty = [cell.strip() for cell in row if cell.strip()]
            if not non_empty:
                continue
            rejoined = ", ".join(non_empty) if delimiter == "," else " ".join(non_empty)
            if idx < 6 and _extract_banner_dates([rejoined]) is not None:
                banner_lines.append(_sanitize_text(rejoined))
                continue
            if len(non_empty) == 1 and idx < 6:
                banner_lines.append(_sanitize_text(non_empty[0]))
                continue
            if len(row) >= 2 and len(non_empty) >= 2:
                headers = [_sanitize_text(cell) for cell in row]
                break
            banner_lines.append(_sanitize_text(rejoined))

        if headers is None:
            raise UIExportError("export does not contain a valid header row")
        if len(headers) > MAX_EXPORT_COLUMNS:
            raise UIExportError(f"export exceeds {MAX_EXPORT_COLUMNS} column limit")

        data_rows: list[list[str]] = []
        bare_totals: list[str] = []
        raw_scanned = 0
        max_raw_scan = MAX_EXPORT_ROWS + 10_000
        for row in reader:
            raw_scanned += 1
            if raw_scanned > max_raw_scan:
                raise UIExportError(f"export exceeds {MAX_EXPORT_ROWS} row limit")
            if not any(cell.strip() for cell in row):
                continue
            if _is_footer_row(row):
                continue
            if _is_total_row(row, headers):
                labels = [cell.strip() for cell in row if cell.strip() and cell.strip().casefold() in _TOTAL_MARKERS]
                if labels:
                    bare_totals.append(labels[0])
                continue
            if len(data_rows) >= MAX_EXPORT_ROWS:
                raise UIExportError(f"export exceeds {MAX_EXPORT_ROWS} row limit")
            data_rows.append(row)
    except csv.Error as exc:
        raise UIExportError(f"cannot parse CSV: {exc}") from exc
    if notes is not None and bare_totals:
        labels = ", ".join(sorted({repr(label) for label in bare_totals}))
        notes.append(
            f"dropped {len(bare_totals)} row(s) labeled only {labels} as summary rows; if a real search term "
            "or campaign has that exact name, it was excluded."
        )
    return banner_lines, headers, data_rows


_FOOTER_RE = re.compile(r"^(\u00a9|\(c\)\s*\d{4}|copyright\b)|all rights reserved", re.IGNORECASE)


def _is_footer_row(row: Sequence[str]) -> bool:
    """A lone copyright or rights notice under the data (Microsoft Advertising footer)."""

    non_empty = [cell.strip() for cell in row if cell.strip()]
    return len(non_empty) == 1 and _FOOTER_RE.search(non_empty[0]) is not None


def _numeric_body(cell: str) -> str | None:
    """Strip currency, bound, percent, and multiplier decorations from a numeric cell.

    Returns the bare signed number text (for example "-1.234,56" or "(5.00)"), or
    None when the cell is a placeholder or not numeric at all.
    """

    text = cell.strip()
    if text.lower() in _NULL_TOKENS:
        return None
    for sym in _CURRENCY_SYMBOLS:
        text = text.replace(sym, "")
    text = text.strip().lstrip("<>").strip()
    if text.endswith("%"):
        text = text[:-1].strip()
    if text[-1:] in {"x", "X"}:
        text = text[:-1].strip()
    prefix_match = _ISO_PREFIX_RE.match(text)
    if prefix_match and prefix_match.group(1).upper() in _ISO_CURRENCY_CODES:
        text = prefix_match.group(2).strip()
    else:
        suffix_match = _ISO_SUFFIX_RE.match(text)
        if suffix_match and suffix_match.group(2).upper() in _ISO_CURRENCY_CODES:
            text = suffix_match.group(1).strip()
    text = text.replace(" ", "")
    if re.fullmatch(r"\(?[+-]?[\d.,]+\)?", text) and any(ch.isdigit() for ch in text):
        return text
    return None


def _drop_duplicate_and_refund_rows(
    headers: Sequence[str],
    data_rows: Sequence[Sequence[str]],
) -> tuple[list[Sequence[str]], list[str]]:
    """Remove exact duplicate rows and negative-cost refund rows, with warnings.

    Exact duplicates (every cell identical) are dropped rather than summed: a UI
    export never repeats a row unless a segment column is missing or the same
    export was pasted twice, and double counting would overstate waste and feed
    extra negative-keyword candidates into the only write path. The warning
    names the rows so a genuine repeat can be re-exported with a segment column.

    A row with a negative cost is a refund or billing adjustment, not delivery.
    Only that row is excluded (with a warning stating the amount); the rest of the
    file is kept, and per-entity metrics never carry negative spend.
    """

    warnings: list[str] = []
    seen: set[tuple[str, ...]] = set()
    duplicates: list[int] = []
    unique: list[tuple[int, Sequence[str]]] = []
    for number, row in enumerate(data_rows, start=1):
        key = tuple(cell.strip() for cell in row)
        while key and not key[-1]:
            key = key[:-1]
        if key in seen:
            duplicates.append(number)
            continue
        seen.add(key)
        unique.append((number, row))
    if duplicates:
        shown = ", ".join(str(n) for n in duplicates[:10]) + (" ..." if len(duplicates) > 10 else "")
        warnings.append(
            f"{len(duplicates)} exact duplicate row(s) removed (data rows {shown}); identical rows usually "
            "mean an export was pasted twice. If they are genuine separate rows, re-export with a "
            "distinguishing column such as Day or Keyword."
        )

    cost_cols = [i for i, h in enumerate(headers) if _clean_header(h) in _COST_HEADERS]
    kept: list[Sequence[str]] = []
    for number, row in unique:
        refund_cell = None
        for col in cost_cols:
            body = _numeric_body(row[col]) if col < len(row) else None
            if body and (body.startswith("-") or (body.startswith("(") and body.endswith(")"))):
                refund_cell = row[col].strip()
                break
        if refund_cell is not None:
            warnings.append(
                f"data row {number}: negative cost {refund_cell!r} treated as a refund or adjustment and "
                "excluded from all metrics; platform totals may differ by that amount."
            )
            continue
        kept.append(row)
    if unique and not kept:
        raise UIExportError(
            "export contains no delivery rows: every row has a negative (refund or adjustment) cost, "
            "and delivery costs must be non-negative"
        )
    return kept, warnings


def _metric_column(header: str) -> bool:
    words = set(re.findall(r"[a-z0-9]+", _clean_header(header)))
    return bool(words & _METRIC_HEADER_WORDS)


def _infer_number_convention(headers: Sequence[str], data_rows: Sequence[Sequence[str]]) -> str:
    """Infer one decimal convention ("us" or "eu") for the whole file.

    Only unambiguous cells in metric columns vote: a cell with both separators, a
    repeated separator, a separator not followed by exactly three digits, or a
    thousands separator in a count column (counts are never fractional). Conflicting
    votes raise; no votes returns "unknown", which makes any ambiguous cell such as
    "1,234" in a money column fail closed instead of being guessed.
    """

    votes: dict[str, tuple[int, str, str]] = {}
    columns = [
        (i, h, _clean_header(h) in _COUNT_HEADERS)
        for i, h in enumerate(headers)
        if h.strip() and _metric_column(h)
    ]
    for number, row in enumerate(data_rows, start=1):
        for col, header, is_count in columns:
            if col >= len(row):
                continue
            body = _numeric_body(row[col])
            if body is None:
                continue
            style = _number_style(body.strip("()"))
            if style == "ambiguous" and is_count:
                style = "us" if "," in body else "eu"
            if style in _CONVENTION_PATTERNS and style not in votes:
                votes[style] = (number, header, row[col].strip())
        if len(votes) > 1:
            us_row, us_col, us_val = votes["us"]
            eu_row, eu_col, eu_val = votes["eu"]
            raise UIExportError(
                "cannot infer the file's decimal separator: mixed number formats "
                f"(data row {us_row} {us_col!r} = {us_val!r} uses '.' as the decimal mark, "
                f"data row {eu_row} {eu_col!r} = {eu_val!r} uses ',')"
            )
    return next(iter(votes)) if votes else "unknown"


def _row_sanity_warnings(headers: Sequence[str], data_rows: Sequence[Sequence[str]]) -> list[str]:
    """Flag rows that are impossible for standard delivery metrics.

    Fractional counts are rejected inside coerce_number. Clicks above impressions
    is flagged rather than rejected: it is a strong sign of a misread file, but
    Google Ads can report it for a few legitimate edge cases (for example rows
    with impressions withheld). Conversions above clicks is not checked, because
    view-through and every-conversion counting make it legitimate.
    """

    lookup = {_clean_header(h): i for i, h in reversed(list(enumerate(headers)))}
    impr_col = next((lookup[h] for h in _IMPRESSION_HEADERS if h in lookup), None)
    click_col = next((lookup[h] for h in _CLICK_HEADERS if h in lookup), None)
    if impr_col is None or click_col is None:
        return []
    flagged: list[int] = []
    for number, row in enumerate(data_rows, start=1):
        if max(impr_col, click_col) >= len(row):
            continue
        impr, _ = coerce_number(row[impr_col], "impressions", row_number=number)
        clicks, _ = coerce_number(row[click_col], "clicks", row_number=number)
        if impr is not None and clicks is not None and clicks > impr:
            flagged.append(number)
    if not flagged:
        return []
    shown = ", ".join(str(n) for n in flagged[:10]) + (" ..." if len(flagged) > 10 else "")
    return [
        f"{len(flagged)} row(s) report clicks that exceed impressions (data rows {shown}); "
        "verify the export before acting on these rows."
    ]


def _row_to_dict(headers: Sequence[str], row: Sequence[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for index, header in enumerate(headers):
        key = _clean_header(header)
        if key and key not in result:
            result[key] = _sanitize_text(row[index]) if index < len(row) else ""
    return result


def _first_present(row: Mapping[str, str], aliases: Sequence[str]) -> str | None:
    for alias in aliases:
        if alias in row:
            return row[alias]
    return None


def _present(value: str | None) -> str | None:
    if value is None or value.strip().lower() in _NULL_TOKENS:
        return None
    return value.strip()


def _scope_identity(row: Mapping[str, str]) -> dict[str, str]:
    """Campaign and ad group identity with IDs and names kept in their own fields.

    A name is never stored in *_id: the #75 guard compares IDs with IDs and names
    with names, and a name posing as an ID would let a numeric-ID negative look
    "different" from a name-scoped positive and slip through (fail open).
    """

    identity: dict[str, str] = {}
    for prefix, id_aliases, name_aliases in (
        ("campaign", ("campaign id",), ("campaign", "campaign name")),
        ("ad_group", ("ad group id",), ("ad group", "ad group name")),
    ):
        entity_id = _present(_first_present(row, id_aliases))
        entity_name = _present(_first_present(row, name_aliases))
        if entity_id is not None:
            identity[f"{prefix}_id"] = entity_id
        if entity_name is not None:
            identity[f"{prefix}_name"] = entity_name
    return identity


_ADDED_PREFIXES = ("added", "hinzugef", "ajout", "a\u00f1adid", "anadid", "aggiunt", "toegevoegd", "adicionad", "dodan")
_EXCLUDED_PREFIXES = ("excluded", "ausgeschlossen", "exclu", "excluid", "esclus", "uitgesloten", "wykluczon")
_ADDED_HEADERS = (
    "added/excluded", "added / excluded", "hinzugef\u00fcgt/ausgeschlossen", "ajout\u00e9/exclu",
    "a\u00f1adido/excluido", "aggiunto/escluso", "toegevoegd/uitgesloten", "adicionado/exclu\u00eddo",
)


def _keyword_notation(text: str) -> tuple[str, str]:
    """Strip Google Ads keyword notation and return ``(text, match_type)``."""

    raw = text.strip()
    if raw.startswith("[") and raw.endswith("]"):
        return raw[1:-1].strip(), "exact"
    if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
        return raw[1:-1].strip(), "phrase"
    return raw.replace("+", " ").strip(), "broad"


def _search_term_keyword_fields(row: Mapping[str, str]) -> dict[str, str]:
    """The search terms report's own Keyword and Added/Excluded columns.

    The triggering keyword is an active positive keyword, and a term marked Added
    is itself a keyword; editor_export protects both from becoming negatives.
    """

    fields: dict[str, str] = {}
    keyword = _present(_first_present(row, ("keyword", "search keyword", "keyword text")))
    if keyword is not None:
        text, match_type = _keyword_notation(keyword)
        if text:
            fields["keyword"] = text
            fields["keyword_match_type"] = match_type
    status = _present(_first_present(row, _ADDED_HEADERS))
    if status is not None:
        folded = status.casefold()
        if any(folded.startswith(p) for p in _ADDED_PREFIXES) or "/" in folded:
            fields["added_excluded"] = "added"
        elif any(folded.startswith(p) for p in _EXCLUDED_PREFIXES):
            fields["added_excluded"] = "excluded"
        else:
            fields["added_excluded"] = "none"
    return fields


def _header_currency(headers: Sequence[str]) -> str | None:
    for header in headers:
        lowered = header.lower()
        if not any(token in lowered for token in _MONETARY_HEADER_TOKENS):
            continue
        match = _CURRENCY_HEADER_RE.search(header)
        if match and match.group(1) in _ISO_CURRENCY_CODES:
            return match.group(1)
    return None


def _parse_bool_flag(raw: str | None) -> bool | None:
    if raw is None:
        return None
    lowered = raw.strip().lower()
    if lowered in {"true", "yes", "1", "negative", "excluded"}:
        return True
    if lowered in {"false", "no", "0", "positive", "targeting"}:
        return False
    return None


def _normalize_match_type(raw: str | None) -> str | None:
    if not raw or raw.strip().lower() in _NULL_TOKENS:
        return None
    lowered = raw.strip().lower()
    for candidate in ("exact", "phrase", "broad"):
        if candidate in lowered:
            return candidate
    return lowered


def _normalize_learning_status(raw: str | None) -> str | None:
    if not raw or raw.strip().lower() in _NULL_TOKENS:
        return None
    lowered = raw.strip().lower().replace(" ", "_")
    if "learning_limited" in lowered:
        return "learning_limited"
    if "learning" in lowered:
        return "learning"
    if "active" in lowered or "enabled" in lowered:
        return "active"
    if "paused" in lowered or "off" in lowered:
        return "paused"
    return lowered


def _snake_to_camel(name: str) -> str:
    parts = name.split("_")
    return parts[0] + "".join(part.capitalize() for part in parts[1:])


def _get_any(obj: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in obj:
            return obj[name]
        camel = _snake_to_camel(name)
        if camel in obj:
            return obj[camel]
    return None


def _eligible_impressions(impressions: Decimal | None, search_is: Decimal | None) -> Decimal | None:
    """Eligible impressions for one row (impressions / search impression share), or None."""

    if impressions is None or search_is is None or search_is <= 0:
        return None
    return impressions / search_is


class ForgivingExportAdapter(BaseAdapter):
    """Unified forgiving normalizer for Google Ads / Meta UI CSV and API JSON."""

    def __init__(self, platform: str, context: Mapping[str, str] | None = None) -> None:
        normalized = platform.strip().lower()
        if normalized not in PLATFORMS:
            raise UIExportError(f"unsupported platform: {platform!r}")
        self.platform = normalized
        self.adapter_id = f"{normalized}-forgiving-export-v3"
        self.context = {str(k): str(v).strip() for k, v in (context or {}).items() if str(v).strip()}

    def discover_capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            schema_version="1.0.0",
            adapter_id=self.adapter_id,
            platform=self.platform,
            default_mutation_mode="read-only",
            capabilities=(
                Capability("forgiving-ui-csv-ingestion", "export-read", "fixture-verified"),
                Capability("api-json-ingestion", "export-read", "fixture-verified"),
                Capability(
                    "account-mutation",
                    "live-write",
                    "disabled",
                    "Export adapters are strictly read-only.",
                ),
            ),
        )

    def read_snapshot(self, source: str | PathLike[str]) -> AccountSnapshot:
        raw = read_bounded_bytes(source, error_cls=UIExportError, max_bytes=MAX_EXPORT_BYTES)
        text = decode_export_bytes(raw, error_cls=UIExportError, allow_utf16=True)
        stripped = text.lstrip()
        if stripped.startswith("{") or stripped.startswith("["):
            if self.platform == "meta":
                return self.read_meta_json_text(text)
            return self.read_gaql_json_text(text)
        return self.read_ui_csv_text(text)

    def read_ui_csv_text(self, text: str) -> AccountSnapshot:
        if self.platform not in {"google", "meta"}:
            raise UIExportError(
                f"forgiving UI CSV ingestion is only supported for 'google' and 'meta' (got {self.platform!r})"
            )
        self._take_notes()
        self.__dict__.pop("_window_unknown", None)
        strip_notes: list[str] = []
        banner_lines, headers, data_rows = _strip_ui_banners(text, strip_notes)
        if not data_rows:
            raise UIExportError("export must contain at least one data row after removing summary rows")
        data_rows, quality_warnings = _drop_duplicate_and_refund_rows(headers, data_rows)
        quality_warnings = strip_notes + quality_warnings
        forced = self.context.get("number_format", "").strip().lower()
        convention = forced if forced in _CONVENTION_PATTERNS else _infer_number_convention(headers, data_rows)
        date_order = _infer_date_order(banner_lines, headers, data_rows)
        if date_order == "unknown":
            self._note(
                "date order ambiguous: every DD/MM vs MM/DD date in the file has day and month of 12 or less, "
                "so those dates were not used; pass --start and --end or re-export with ISO dates."
            )
        token = _NUMBER_CONVENTION.set(convention)
        date_token = _DATE_ORDER.set(date_order)
        try:
            quality_warnings.extend(_row_sanity_warnings(headers, data_rows))
            snapshot = self._dispatch_ui_csv(banner_lines, headers, data_rows)
        finally:
            _DATE_ORDER.reset(date_token)
            _NUMBER_CONVENTION.reset(token)
        self._record_conversion_metric(snapshot, headers)
        return self._attach_notes(snapshot, quality_warnings)

    def _record_conversion_metric(self, snapshot: AccountSnapshot, headers: Sequence[str]) -> None:
        """Record which conversions column was used, or warn that conversions are unknown."""

        if self.platform != "google":
            return
        expects = (
            bool(snapshot.get("search_terms"))
            or bool(snapshot.get("products"))
            or bool(snapshot.get("pmax_channels"))
            or (bool(snapshot.get("campaigns")) and not snapshot.get("creative_windows"))
        )
        if not expects:
            return
        clean = {_clean_header(h) for h in headers}
        conv_header = next((a for a in _CONVERSION_ALIASES if a in clean), None)
        if conv_header is None:
            self._note(
                "no recognized conversions column (Conversions, Conv., All conv., Conversions (by conv. time)); "
                "conversions are unknown, so zero-conversion waste, negative keywords, and bleeder calls are skipped."
            )
            return
        snapshot["conversion_metric"] = conv_header  # type: ignore[typeddict-unknown-key]
        if conv_header not in ("conversions", "conv."):
            self._note(
                f"conversions taken from the {conv_header!r} column, which counts differently from Conversions; "
                "compare only with exports that use the same column."
            )

    def _dispatch_ui_csv(
        self,
        banner_lines: Sequence[str],
        headers: Sequence[str],
        data_rows: Sequence[Sequence[str]],
    ) -> AccountSnapshot:
        clean_headers = {_clean_header(h) for h in headers if h.strip()}
        banner_dates = _extract_banner_dates(banner_lines)
        header_curr = _header_currency(headers)

        if self.platform == "meta":
            if self._is_creative_windows_csv(clean_headers):
                return self._parse_meta_creative_windows_csv(headers, data_rows, banner_dates, header_curr)
            return self._parse_meta_ui_csv(headers, clean_headers, data_rows, banner_dates, header_curr)

        # Google Ads UI subtype detection
        if self._is_creative_windows_csv(clean_headers):
            return self._parse_meta_creative_windows_csv(headers, data_rows, banner_dates, header_curr)
        if any(col in clean_headers for col in ("product id", "item id", "offer id", "product_id")):
            return self._parse_google_products_csv(headers, data_rows, banner_dates, header_curr)
        if "search term" in clean_headers:
            return self._parse_google_search_terms_csv(headers, data_rows, banner_dates, header_curr)
        # Account-level or shared negative keyword exports do not require a Campaign column;
        # keyword exports take priority over campaign exports when keyword headers are present.
        has_neg_keyword_col = any(col in clean_headers for col in ("negative keyword", "negative keyword list"))
        has_keyword_col = any(col in clean_headers for col in ("keyword", "search keyword"))
        has_campaign_col = any(col in clean_headers for col in ("campaign", "campaign name", "campaign id"))
        if has_neg_keyword_col or (has_keyword_col and has_campaign_col):
            return self._parse_google_keywords_csv(banner_lines, headers, clean_headers, data_rows, banner_dates, header_curr)
        is_explicit_pmax = any(col in clean_headers for col in ("pmax channel", "performance max channel"))
        has_pmax_signal = any(
            col in clean_headers
            for col in ("using product data", "using_product_data", "using video", "using_video")
        )
        has_campaign_only_cols = any(
            col in clean_headers
            for col in (
                "campaign state",
                "campaign status",
                "bid strategy type",
                "bidding strategy",
                "search impr. share",
                "search impression share",
                "budget",
                "daily budget",
            )
        )
        if is_explicit_pmax or (
            "channel" in clean_headers
            and any(col in clean_headers for col in ("cost", "spend", "using product data", "using_product_data", "using video", "using_video"))
            and (has_pmax_signal or not has_campaign_only_cols)
        ):
            return self._parse_google_pmax_channels_csv(headers, data_rows, banner_dates, header_curr)
        if "conversion action" in clean_headers and any(
            col in clean_headers for col in ("action optimization", "primary", "count", "counting type", "source", "origin")
        ):
            return self._parse_google_conversion_actions_csv(headers, data_rows, banner_dates, header_curr)
        return self._parse_google_campaigns_csv(headers, clean_headers, data_rows, banner_dates, header_curr)

    @staticmethod
    def _is_creative_windows_csv(clean_headers: set[str]) -> bool:
        has_7d = any(
            col in clean_headers
            for col in ("frequency 7d", "frequency_7d", "ctr 7d", "ctr_7d", "cpa 7d", "cpa_7d", "spend 7d", "spend_7d")
        )
        has_28d = any(
            col in clean_headers
            for col in ("frequency 28d", "frequency_28d", "ctr 28d", "ctr_28d", "cpa 28d", "cpa_28d", "spend 28d", "spend_28d")
        )
        return has_7d and has_28d

    def _note(self, message: str) -> None:
        notes = self.__dict__.setdefault("_quality_notes", [])
        if message not in notes:
            notes.append(message)

    def _take_notes(self) -> list[str]:
        return self.__dict__.pop("_quality_notes", [])

    def _attach_notes(self, snapshot: AccountSnapshot, extra: Sequence[str] = ()) -> AccountSnapshot:
        notes = list(extra) + [n for n in self._take_notes() if n not in extra]
        if self.__dict__.pop("_window_unknown", False):
            snapshot["window_known"] = False  # type: ignore[typeddict-unknown-key]
        if notes:
            existing = list(snapshot.get("data_quality_warnings") or [])  # type: ignore[arg-type]
            snapshot["data_quality_warnings"] = existing + [n for n in notes if n not in existing]  # type: ignore[typeddict-unknown-key]
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)

    def _resolve_window(
        self,
        observed_dates: list[date],
        banner_dates: tuple[date, date] | None,
    ) -> dict[str, str]:
        if observed_dates:
            return {"start": min(observed_dates).isoformat(), "end": max(observed_dates).isoformat()}
        if banner_dates:
            return {"start": banner_dates[0].isoformat(), "end": banner_dates[1].isoformat()}
        ctx_start = self.context.get("start")
        ctx_end = self.context.get("end")
        if ctx_start and ctx_end:
            start = _parse_date(ctx_start, order="legacy")
            end = _parse_date(ctx_end, order="legacy")
            if not start or not end or end < start:
                raise UIExportError("invalid context window start/end dates")
            return {"start": start.isoformat(), "end": end.isoformat()}
        # Never fabricate a window (the old fallback was today's date). The contract
        # requires dates, so an obvious sentinel is used and flagged window_known=false.
        self.__dict__["_window_unknown"] = True
        self._note(
            "reporting window unknown: no date column or recognizable banner; pass --start and --end. "
            "The window is recorded as 1970-01-01 and must not be used for pacing or freshness."
        )
        return {"start": _UNKNOWN_WINDOW_DATE, "end": _UNKNOWN_WINDOW_DATE}

    def _resolve_currency(self, observed: set[str], header_curr: str | None) -> str:
        """Resolve one ISO currency: explicit codes win, symbols only confirm a family.

        Explicit sources are a Currency code column, an ISO code in a cell, a
        header suffix such as "Cost (MXN)", and --currency. A bare "$" or yen sign
        must agree with the explicit code's family; with no explicit code the
        currency is recorded as XXX (ISO 4217 "no currency") with a warning, so
        anything currency dependent (such as reconciling snapshots) fails closed.
        """

        markers = {c for c in observed if c in _CURRENCY_FAMILIES}
        explicit = {c for c in observed if c not in _CURRENCY_FAMILIES}
        if header_curr:
            explicit.add(header_curr)
        flag_currency = (self.context.get("currency") or "").strip().upper()
        if not explicit and flag_currency:
            explicit.add(flag_currency)
        elif flag_currency and len(explicit) == 1 and flag_currency not in explicit:
            self._note(
                f"--currency {flag_currency} was ignored: the export itself says {next(iter(explicit))}, "
                "which was used."
            )
        if len(explicit) > 1:
            raise UIExportError(f"export contains conflicting currencies: {', '.join(sorted(explicit))}")
        for marker in markers:
            family = _CURRENCY_FAMILIES[marker]
            if explicit and not explicit <= family:
                raise UIExportError(
                    f"export contains conflicting currencies: {', '.join(sorted(explicit))} and {marker!r} amounts"
                )
        if len(markers) > 1:
            raise UIExportError("export contains conflicting currencies: '$' and '\u00a5' amounts")
        if explicit:
            return next(iter(explicit))
        symbol_note = f" ('{next(iter(markers))}' is shared by several currencies)" if markers else ""
        self._note(
            f"currency unknown{symbol_note}: no Currency code column, header code, or --currency; "
            "recorded as XXX so currency-dependent steps fail closed. Pass --currency."
        )
        return _UNKNOWN_CURRENCY

    def _resolve_account_id(self, observed: set[str], default: str) -> str:
        if len(observed) > 1:
            raise UIExportError(
                f"export contains conflicting account_id values: {', '.join(sorted(observed))}"
            )
        if observed:
            return next(iter(observed))
        return _sanitize_text(self.context.get("account_id", default))

    def _parse_google_campaigns_csv(
        self,
        headers: Sequence[str],
        clean_headers: set[str],
        data_rows: Sequence[Sequence[str]],
        banner_dates: tuple[date, date] | None,
        header_curr: str | None,
    ) -> AccountSnapshot:
        has_campaign = any(c in clean_headers for c in ("campaign", "campaign name", "campaign id"))
        has_cost = any(c in clean_headers for c in ("cost", "spend", "amount spent"))
        if not has_campaign or not has_cost:
            raise UIExportError(
                "Google Ads campaign UI CSV missing required Campaign or Cost column"
            )

        campaigns: dict[str, dict[str, Any]] = {}
        budgets: list[dict[str, Any]] = []
        observed_dates: list[date] = []
        currencies: set[str] = set()
        account_ids: set[str] = set()
        account_name = self.context.get("account_name")
        total_spend = Decimal("0")
        total_impressions = Decimal("0")
        total_clicks = Decimal("0")
        total_conversions = Decimal("0")
        total_conv_value = Decimal("0")
        seen_impr = seen_clicks = seen_conv = seen_conv_val = False

        for idx, raw_row in enumerate(data_rows, start=1):
            row = _row_to_dict(headers, raw_row)
            camp_name = _first_present(row, ("campaign", "campaign name")) or ""
            id_raw = _present(_first_present(row, ("campaign id",)))
            camp_id = id_raw or camp_name
            if not camp_id:
                continue
            camp_status = (_first_present(row, ("campaign state", "campaign status", "status")) or "enabled").lower()
            # Without an ID column, two rows with the same name but a different status
            # are different campaigns (for example a paused copy); never merge them.
            camp_key: Any = id_raw if id_raw else (camp_name, camp_status)
            acct = _first_present(row, ("customer id", "account id"))
            if acct and acct.lower() not in _NULL_TOKENS:
                account_ids.add(acct)
            aname = _first_present(row, ("account", "account name", "customer name"))
            if aname and aname.lower() not in _NULL_TOKENS:
                account_name = aname
            curr = _first_present(row, ("currency code", "currency"))
            if curr and re.fullmatch(r"[A-Za-z]{3}", curr):
                currencies.add(curr.upper())

            day_val = _first_present(row, ("day", "date"))
            parsed_day = _parse_date(day_val) if day_val else None
            if parsed_day:
                observed_dates.append(parsed_day)

            spend, c1 = coerce_number(_first_present(row, ("cost", "spend", "amount spent")), "cost", row_number=idx)
            if c1:
                currencies.add(c1)
            spend = spend or Decimal("0")
            total_spend += spend

            impr, _ = coerce_number(_first_present(row, ("impr.", "impressions")), "impressions", row_number=idx)
            clicks, _ = coerce_number(_first_present(row, ("clicks",)), "clicks", row_number=idx)
            convs, _ = coerce_number(_first_present(row, _CONVERSION_ALIASES), "conversions", row_number=idx)
            conv_val, c2 = coerce_number(
                _first_present(row, _CONVERSION_VALUE_ALIASES),
                "conversion_value",
                row_number=idx,
            )
            if c2:
                currencies.add(c2)
            budget, c3 = coerce_number(_first_present(row, ("budget", "daily budget")), "budget", row_number=idx)
            if c3:
                currencies.add(c3)
            target_cpa, c4 = coerce_number(_first_present(row, ("target cpa",)), "target_cpa", row_number=idx)
            if c4:
                currencies.add(c4)
            target_roas, _ = coerce_number(
                _first_present(row, ("target roas",)),
                "target_roas",
                allow_multiplier_pct=True,
                row_number=idx,
            )
            search_is, _ = coerce_number(
                _first_present(row, ("search impr. share", "search impression share")),
                "search_is",
                as_ratio=True,
                row_number=idx,
            )
            lost_budget, _ = coerce_number(
                _first_present(row, ("search lost is (budget)", "search budget lost impression share")),
                "is_lost_budget",
                as_ratio=True,
                row_number=idx,
            )
            lost_rank, _ = coerce_number(
                _first_present(row, ("search lost is (rank)", "search rank lost impression share")),
                "is_lost_rank",
                as_ratio=True,
                row_number=idx,
            )

            entry = campaigns.setdefault(
                camp_key,
                {
                    "campaign_id": camp_id,
                    "name": camp_name or camp_id,
                    "status": camp_status,
                    "spend": Decimal("0"),
                    "_has_id": bool(id_raw),
                    "_ratios": {},
                    "_targets": {},
                },
            )
            entry["spend"] += spend
            bidding = _first_present(row, ("bid strategy type", "bidding strategy", "bid strategy"))
            if bidding and bidding.lower() not in _NULL_TOKENS:
                entry["bidding_strategy"] = bidding.lower().replace(" ", "_")
            channel = _first_present(row, ("campaign type", "advertising channel type"))
            if channel and channel.lower() not in _NULL_TOKENS:
                entry["channel_type"] = channel.lower()
            if impr is not None:
                seen_impr = True
                total_impressions += impr
                entry["impressions"] = entry.get("impressions", Decimal("0")) + impr
            if clicks is not None:
                seen_clicks = True
                total_clicks += clicks
                entry["clicks"] = entry.get("clicks", Decimal("0")) + clicks
            if convs is not None:
                seen_conv = True
                total_conversions += convs
                entry["conversions"] = entry.get("conversions", Decimal("0")) + convs
            if conv_val is not None:
                seen_conv_val = True
                total_conv_value += conv_val
                entry["conversion_value"] = entry.get("conversion_value", Decimal("0")) + conv_val
            for field, value in (("target_cpa", target_cpa), ("target_roas", target_roas)):
                if value is not None:
                    entry["_targets"].setdefault(field, set()).add(value)
            # Share plus both lost shares is 100%, so share can be derived when only the lost columns exist.
            row_share = search_is
            if row_share is None and lost_budget is not None and lost_rank is not None:
                row_share = Decimal("1") - lost_budget - lost_rank
            eligible = _eligible_impressions(impr, row_share)
            for field, value in (("search_is", search_is), ("is_lost_budget", lost_budget), ("is_lost_rank", lost_rank)):
                if value is not None:
                    entry["_ratios"].setdefault(field, []).append((value, eligible))
            if budget is not None:
                budgets.append(
                    {
                        "campaign_id": entry,
                        "date": (parsed_day.isoformat() if parsed_day else self._resolve_window(observed_dates, banner_dates)["start"]),
                        "amount": decimal_to_float(budget, UIExportError),
                    }
                )

        if not campaigns:
            raise UIExportError("export contained no valid campaign rows")
        self._finalize_campaign_entries(campaigns)
        for item in budgets:
            item["campaign_id"] = item["campaign_id"]["campaign_id"]

        account_id = self._resolve_account_id(account_ids, "google-ui-export")
        account: dict[str, Any] = {"platform": self.platform, "account_id": account_id}
        if account_name:
            account["name"] = account_name
        rendered_campaigns = [
            {k: (decimal_to_float(v, UIExportError) if isinstance(v, Decimal) else v) for k, v in camp.items()}
            for camp in sorted(campaigns.values(), key=lambda c: (c["campaign_id"], c["status"]))
        ]
        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": account,
            "window": self._resolve_window(observed_dates, banner_dates),
            "currency": self._resolve_currency(currencies, header_curr),
            "spend": decimal_to_float(total_spend, UIExportError),
            "campaigns": rendered_campaigns,
            "creatives": [],
            "conversions": (
                [{"action": "google_ads_conversions", "count": decimal_to_float(total_conversions, UIExportError)}]
                if seen_conv
                else []
            ),
            "budgets": budgets,
        }
        if seen_impr:
            snapshot["impressions"] = decimal_to_float(total_impressions, UIExportError)
        if seen_clicks:
            snapshot["clicks"] = decimal_to_float(total_clicks, UIExportError)
        if seen_conv_val:
            snapshot["conversion_value"] = decimal_to_float(total_conv_value, UIExportError)
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)

    def _finalize_campaign_entries(self, campaigns: Mapping[Any, dict[str, Any]]) -> None:
        """Resolve per-campaign IDs, ratios, and targets after all rows are read.

        Day-segmented rows are summed for counts, but impression share ratios are
        combined weighted by ELIGIBLE impressions (impressions / search impression
        share), never last-row-wins: a day with 1000 impressions at 50% share had
        2000 eligible impressions. If a row lacks impressions or share and the
        values differ, the ratio is unknown. Differing targets across rows are
        unknown too, with a warning.
        """

        name_counts: dict[str, int] = {}
        for entry in campaigns.values():
            if not entry["_has_id"]:
                name_counts[entry["campaign_id"]] = name_counts.get(entry["campaign_id"], 0) + 1
        for entry in campaigns.values():
            if not entry.pop("_has_id") and name_counts.get(entry["campaign_id"], 0) > 1:
                entry["campaign_id"] = f"{entry['campaign_id']} ({entry['status']})"
            for field, observations in entry.pop("_ratios").items():
                values = [v for v, _ in observations]
                weights = [w for _, w in observations]
                if len(set(values)) == 1:
                    entry[field] = values[0]
                elif all(w is not None for w in weights) and sum(weights) > 0:
                    entry[field] = sum(v * w for v, w in observations) / sum(weights)
                else:
                    self._note(
                        f"campaign {entry['name']!r}: {field} differs across rows without impressions and search "
                        "impression share to weight it; "
                        "recorded as unknown."
                    )
            for field, values in entry.pop("_targets").items():
                if len(values) == 1:
                    entry[field] = next(iter(values))
                else:
                    self._note(
                        f"campaign {entry['name']!r}: {field} changed during the window "
                        f"({', '.join(str(v) for v in sorted(values))}); recorded as unknown."
                    )

    def _parse_google_search_terms_csv(
        self,
        headers: Sequence[str],
        data_rows: Sequence[Sequence[str]],
        banner_dates: tuple[date, date] | None,
        header_curr: str | None,
    ) -> AccountSnapshot:
        search_terms: list[dict[str, Any]] = []
        observed_dates: list[date] = []
        currencies: set[str] = set()
        account_ids: set[str] = set()
        total_spend = Decimal("0")
        total_impr = Decimal("0")
        total_clicks = Decimal("0")
        total_conv = Decimal("0")
        total_conv_val = Decimal("0")
        seen_impr = seen_clicks = seen_conv = seen_conv_val = False

        for idx, raw_row in enumerate(data_rows, start=1):
            row = _row_to_dict(headers, raw_row)
            term = _first_present(row, ("search term",))
            if not term or term.lower() in _NULL_TOKENS:
                continue
            acct = _first_present(row, ("customer id", "account id"))
            if acct and acct.lower() not in _NULL_TOKENS:
                account_ids.add(acct)
            day_val = _first_present(row, ("day", "date"))
            if day_val:
                parsed = _parse_date(day_val)
                if parsed:
                    observed_dates.append(parsed)
            curr = _first_present(row, ("currency code", "currency"))
            if curr and re.fullmatch(r"[A-Za-z]{3}", curr):
                currencies.add(curr.upper())
            spend, c1 = coerce_number(_first_present(row, ("cost", "spend")), "cost", row_number=idx)
            if c1:
                currencies.add(c1)
            impr, _ = coerce_number(_first_present(row, ("impr.", "impressions")), "impressions", row_number=idx)
            clicks, _ = coerce_number(_first_present(row, ("clicks",)), "clicks", row_number=idx)
            convs, _ = coerce_number(_first_present(row, _CONVERSION_ALIASES), "conversions", row_number=idx)
            conv_val, c2 = coerce_number(_first_present(row, _CONVERSION_VALUE_ALIASES), "conversion_value", row_number=idx)
            if c2:
                currencies.add(c2)

            record: dict[str, Any] = {"search_term": term}
            record.update(_scope_identity(row))
            record.update(_search_term_keyword_fields(row))
            mtype = _normalize_match_type(_first_present(row, ("match type",)))
            if mtype:
                record["match_type"] = mtype
            if spend is not None:
                total_spend += spend
                record["spend"] = decimal_to_float(spend, UIExportError)
            if impr is not None:
                seen_impr = True
                total_impr += impr
                record["impressions"] = decimal_to_float(impr, UIExportError)
            if clicks is not None:
                seen_clicks = True
                total_clicks += clicks
                record["clicks"] = decimal_to_float(clicks, UIExportError)
            if convs is not None:
                seen_conv = True
                total_conv += convs
                record["conversions"] = decimal_to_float(convs, UIExportError)
            if conv_val is not None:
                seen_conv_val = True
                total_conv_val += conv_val
                record["conversion_value"] = decimal_to_float(conv_val, UIExportError)
            search_terms.append(record)

        if not search_terms:
            raise UIExportError("search terms CSV contained no valid rows")

        account_id = self._resolve_account_id(account_ids, "google-ui-export")
        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": {"platform": self.platform, "account_id": account_id},
            "window": self._resolve_window(observed_dates, banner_dates),
            "currency": self._resolve_currency(currencies, header_curr),
            "spend": decimal_to_float(total_spend, UIExportError),
            "campaigns": [],
            "creatives": [],
            "conversions": (
                [{"action": "google_ads_conversions", "count": decimal_to_float(total_conv, UIExportError)}]
                if seen_conv
                else []
            ),
            "budgets": [],
            "search_terms": search_terms,
        }
        if seen_impr:
            snapshot["impressions"] = decimal_to_float(total_impr, UIExportError)
        if seen_clicks:
            snapshot["clicks"] = decimal_to_float(total_clicks, UIExportError)
        if seen_conv_val:
            snapshot["conversion_value"] = decimal_to_float(total_conv_val, UIExportError)
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)

    def _parse_google_keywords_csv(
        self,
        banner_lines: Sequence[str],
        headers: Sequence[str],
        clean_headers: set[str],
        data_rows: Sequence[Sequence[str]],
        banner_dates: tuple[date, date] | None,
        header_curr: str | None,
    ) -> AccountSnapshot:
        banner_text = " ".join(banner_lines).lower()
        is_explicit_neg_report = (
            "negative keyword" in clean_headers
            or "negative keyword list" in clean_headers
            or "negative keyword" in banner_text
        )
        has_shared_list_col = "negative keyword list" in clean_headers
        has_explicit_polarity_col = any(
            col in clean_headers for col in ("is_negative", "is negative", "negative", "keyword polarity", "criterion type")
        )
        keywords: list[dict[str, Any]] = []
        observed_dates: list[date] = []
        currencies: set[str] = set()
        account_ids: set[str] = set()
        total_spend = Decimal("0")

        for idx, raw_row in enumerate(data_rows, start=1):
            row = _row_to_dict(headers, raw_row)
            kw_text = _first_present(row, ("negative keyword", "search keyword", "keyword"))
            if not kw_text or kw_text.lower() in _NULL_TOKENS:
                continue
            acct = _first_present(row, ("customer id", "account id"))
            if acct and acct.lower() not in _NULL_TOKENS:
                account_ids.add(acct)
            record: dict[str, Any] = {"keyword": kw_text}
            if is_explicit_neg_report:
                record["is_negative"] = True
            elif has_explicit_polarity_col:
                raw_flag = _first_present(row, ("is_negative", "is negative", "negative", "keyword polarity", "criterion type"))
                criterion = _EDITOR_CRITERION_RE.fullmatch((raw_flag or "").strip().casefold())
                if criterion:
                    # Google Ads Editor: "Exact", "Negative phrase", "Campaign negative broad".
                    record["is_negative"] = bool(criterion.group(2))
                    record["match_type"] = criterion.group(3)
                    if criterion.group(1):
                        record["scope"] = "campaign"
                else:
                    parsed_flag = _parse_bool_flag(raw_flag)
                    if parsed_flag is not None:
                        record["is_negative"] = parsed_flag
            # Note (#75): if polarity is not explicitly indicated, leave is_negative unset!

            mtype = _normalize_match_type(_first_present(row, ("match type",)))
            if mtype:
                record["match_type"] = mtype
            scope = _first_present(row, ("level", "scope"))
            if scope and scope.lower() not in _NULL_TOKENS:
                record["scope"] = scope.lower().replace(" ", "_")
            elif "scope" in record:
                pass
            elif has_shared_list_col:
                record["scope"] = "shared_list"
            record.update(_scope_identity(row))
            status = _first_present(row, ("keyword status", "status"))
            if status and status.lower() not in _NULL_TOKENS:
                record["status"] = status.lower()
            impr, _ = coerce_number(_first_present(row, ("impr.", "impressions")), "impressions", row_number=idx)
            clicks, _ = coerce_number(_first_present(row, ("clicks",)), "clicks", row_number=idx)
            spend, c1 = coerce_number(_first_present(row, ("cost", "spend")), "cost", row_number=idx)
            convs, _ = coerce_number(_first_present(row, _CONVERSION_ALIASES), "conversions", row_number=idx)
            if c1:
                currencies.add(c1)
            if impr is not None:
                record["impressions"] = decimal_to_float(impr, UIExportError)
            if clicks is not None:
                record["clicks"] = decimal_to_float(clicks, UIExportError)
            if spend is not None:
                total_spend += spend
                record["spend"] = decimal_to_float(spend, UIExportError)
            if convs is not None:
                record["conversions"] = decimal_to_float(convs, UIExportError)
            keywords.append(record)

        if not keywords:
            raise UIExportError("keywords CSV contained no valid rows")

        account_id = self._resolve_account_id(account_ids, "google-ui-export")
        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": {"platform": self.platform, "account_id": account_id},
            "window": self._resolve_window(observed_dates, banner_dates),
            "currency": self._resolve_currency(currencies, header_curr),
            "spend": decimal_to_float(total_spend, UIExportError),
            "campaigns": [],
            "creatives": [],
            "conversions": [],
            "budgets": [],
            "keywords": keywords,
        }
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)

    def _parse_google_conversion_actions_csv(
        self,
        headers: Sequence[str],
        data_rows: Sequence[Sequence[str]],
        banner_dates: tuple[date, date] | None,
        header_curr: str | None,
    ) -> AccountSnapshot:
        actions: list[dict[str, Any]] = []
        account_ids: set[str] = set()
        for idx, raw_row in enumerate(data_rows, start=1):
            row = _row_to_dict(headers, raw_row)
            name = _first_present(row, ("conversion action", "name"))
            if not name or name.lower() in _NULL_TOKENS:
                continue
            acct = _first_present(row, ("customer id", "account id"))
            if acct and acct.lower() not in _NULL_TOKENS:
                account_ids.add(acct)
            record: dict[str, Any] = {"name": name}
            opt = _first_present(row, ("action optimization", "primary", "primary_for_goal"))
            if opt:
                lowered = opt.lower()
                if "primary" in lowered or lowered in {"true", "yes"}:
                    record["primary_for_goal"] = True
                elif "secondary" in lowered or lowered in {"false", "no"}:
                    record["primary_for_goal"] = False
            counting = _first_present(row, ("count", "counting type", "counting_type"))
            if counting and counting.lower() not in _NULL_TOKENS:
                record["counting_type"] = counting.lower().replace(" ", "_")
            origin = _first_present(row, ("source", "origin"))
            if origin and origin.lower() not in _NULL_TOKENS:
                record["origin"] = origin.lower().replace(" ", "_")
            mutable_raw = _first_present(row, ("mutable",))
            if mutable_raw is not None and mutable_raw.strip():
                parsed_mut = _parse_bool_flag(mutable_raw)
                if parsed_mut is not None:
                    record["mutable"] = parsed_mut
            status = _first_present(row, ("status", "tracking status"))
            if status and status.lower() not in _NULL_TOKENS:
                record["status"] = status.lower()
            category = _first_present(row, ("category", "goal"))
            if category and category.lower() not in _NULL_TOKENS:
                record["category"] = category.lower()
            actions.append(record)
        if not actions:
            raise UIExportError("conversion actions CSV contained no valid rows")
        account_id = self._resolve_account_id(account_ids, "google-ui-export")
        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": {"platform": self.platform, "account_id": account_id},
            "window": self._resolve_window([], banner_dates),
            "currency": self._resolve_currency(set(), header_curr),
            "spend": 0.0,
            "campaigns": [],
            "creatives": [],
            "conversions": [],
            "budgets": [],
            "conversion_actions": actions,
        }
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)

    def _parse_google_products_csv(
        self,
        headers: Sequence[str],
        data_rows: Sequence[Sequence[str]],
        banner_dates: tuple[date, date] | None,
        header_curr: str | None,
    ) -> AccountSnapshot:
        products: list[dict[str, Any]] = []
        observed_dates: list[date] = []
        currencies: set[str] = set()
        account_ids: set[str] = set()
        total_spend = Decimal("0")
        total_impr = Decimal("0")
        total_clicks = Decimal("0")
        total_conv = Decimal("0")
        total_conv_val = Decimal("0")
        seen_impr = seen_clicks = seen_conv = seen_conv_val = False

        for idx, raw_row in enumerate(data_rows, start=1):
            row = _row_to_dict(headers, raw_row)
            pid = _first_present(row, ("product id", "item id", "offer id", "product_id", "sku"))
            if not pid or pid.lower() in _NULL_TOKENS:
                continue
            acct = _first_present(row, ("customer id", "account id"))
            if acct and acct.lower() not in _NULL_TOKENS:
                account_ids.add(acct)
            day_val = _first_present(row, ("day", "date"))
            if day_val:
                parsed = _parse_date(day_val)
                if parsed:
                    observed_dates.append(parsed)
            curr = _first_present(row, ("currency code", "currency"))
            if curr and re.fullmatch(r"[A-Za-z]{3}", curr):
                currencies.add(curr.upper())
            spend, c1 = coerce_number(_first_present(row, ("cost", "spend")), "cost", row_number=idx)
            if c1:
                currencies.add(c1)
            impr, _ = coerce_number(_first_present(row, ("impr.", "impressions")), "impressions", row_number=idx)
            clicks, _ = coerce_number(_first_present(row, ("clicks",)), "clicks", row_number=idx)
            convs, _ = coerce_number(_first_present(row, _CONVERSION_ALIASES), "conversions", row_number=idx)
            conv_val, c2 = coerce_number(
                _first_present(row, _CONVERSION_VALUE_ALIASES),
                "conversion_value",
                row_number=idx,
            )
            if c2:
                currencies.add(c2)

            record: dict[str, Any] = {
                "product_id": pid,
                "title": _first_present(row, ("title", "product title", "item title")) or pid,
            }
            approval = _first_present(row, ("approval status", "approval_status", "product status", "status"))
            if approval and approval.lower() not in _NULL_TOKENS:
                record["approval_status"] = approval.lower()
            price_comp = _first_present(row, ("price competitiveness", "price_competitiveness", "benchmark price diff"))
            if price_comp and price_comp.lower() not in _NULL_TOKENS:
                record["price_competitiveness"] = price_comp
            if spend is not None:
                total_spend += spend
                record["spend"] = decimal_to_float(spend, UIExportError)
            if impr is not None:
                seen_impr = True
                total_impr += impr
                record["impressions"] = decimal_to_float(impr, UIExportError)
            if clicks is not None:
                seen_clicks = True
                total_clicks += clicks
                record["clicks"] = decimal_to_float(clicks, UIExportError)
            if convs is not None:
                seen_conv = True
                total_conv += convs
                record["conversions"] = decimal_to_float(convs, UIExportError)
            if conv_val is not None:
                seen_conv_val = True
                total_conv_val += conv_val
                record["conversion_value"] = decimal_to_float(conv_val, UIExportError)
            products.append(record)

        if not products:
            raise UIExportError("Shopping products CSV contained no valid rows")

        account_id = self._resolve_account_id(account_ids, "google-ui-export")
        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": {"platform": self.platform, "account_id": account_id},
            "window": self._resolve_window(observed_dates, banner_dates),
            "currency": self._resolve_currency(currencies, header_curr),
            "spend": decimal_to_float(total_spend, UIExportError),
            "campaigns": [],
            "creatives": [],
            "conversions": (
                [{"action": "google_ads_conversions", "count": decimal_to_float(total_conv, UIExportError)}]
                if seen_conv
                else []
            ),
            "budgets": [],
            "products": products,
        }
        if seen_impr:
            snapshot["impressions"] = decimal_to_float(total_impr, UIExportError)
        if seen_clicks:
            snapshot["clicks"] = decimal_to_float(total_clicks, UIExportError)
        if seen_conv_val:
            snapshot["conversion_value"] = decimal_to_float(total_conv_val, UIExportError)
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)

    def _parse_google_pmax_channels_csv(
        self,
        headers: Sequence[str],
        data_rows: Sequence[Sequence[str]],
        banner_dates: tuple[date, date] | None,
        header_curr: str | None,
    ) -> AccountSnapshot:
        channels: list[dict[str, Any]] = []
        observed_dates: list[date] = []
        currencies: set[str] = set()
        account_ids: set[str] = set()
        total_spend = Decimal("0")
        total_impr = Decimal("0")
        total_clicks = Decimal("0")
        total_conv = Decimal("0")
        total_conv_val = Decimal("0")
        seen_impr = seen_clicks = seen_conv = seen_conv_val = False

        for idx, raw_row in enumerate(data_rows, start=1):
            row = _row_to_dict(headers, raw_row)
            channel = _first_present(row, ("channel", "pmax channel", "performance max channel"))
            if not channel or channel.lower() in _NULL_TOKENS:
                continue
            acct = _first_present(row, ("customer id", "account id"))
            if acct and acct.lower() not in _NULL_TOKENS:
                account_ids.add(acct)
            day_val = _first_present(row, ("day", "date"))
            if day_val:
                parsed = _parse_date(day_val)
                if parsed:
                    observed_dates.append(parsed)
            curr = _first_present(row, ("currency code", "currency"))
            if curr and re.fullmatch(r"[A-Za-z]{3}", curr):
                currencies.add(curr.upper())
            spend, c1 = coerce_number(_first_present(row, ("cost", "spend")), "cost", row_number=idx)
            if c1:
                currencies.add(c1)
            impr, _ = coerce_number(_first_present(row, ("impr.", "impressions")), "impressions", row_number=idx)
            clicks, _ = coerce_number(_first_present(row, ("clicks",)), "clicks", row_number=idx)
            convs, _ = coerce_number(_first_present(row, _CONVERSION_ALIASES), "conversions", row_number=idx)
            conv_val, c2 = coerce_number(
                _first_present(row, _CONVERSION_VALUE_ALIASES),
                "conversion_value",
                row_number=idx,
            )
            if c2:
                currencies.add(c2)

            camp_name = _first_present(row, ("campaign", "campaign name", "campaign_name")) or "pmax-campaign"
            camp_id = _first_present(row, ("campaign id", "campaign_id")) or camp_name
            record: dict[str, Any] = {
                "campaign_id": camp_id,
                "campaign_name": camp_name,
                "channel": channel.strip(),
            }
            upd = _parse_bool_flag(_first_present(row, ("using product data", "using_product_data", "product data")))
            if upd is not None:
                record["using_product_data"] = upd
            uvid = _parse_bool_flag(_first_present(row, ("using video", "using_video", "video assets")))
            if uvid is not None:
                record["using_video"] = uvid
            if spend is not None:
                total_spend += spend
                record["spend"] = decimal_to_float(spend, UIExportError)
            if impr is not None:
                seen_impr = True
                total_impr += impr
                record["impressions"] = decimal_to_float(impr, UIExportError)
            if clicks is not None:
                seen_clicks = True
                total_clicks += clicks
                record["clicks"] = decimal_to_float(clicks, UIExportError)
            if convs is not None:
                seen_conv = True
                total_conv += convs
                record["conversions"] = decimal_to_float(convs, UIExportError)
            if conv_val is not None:
                seen_conv_val = True
                total_conv_val += conv_val
                record["conversion_value"] = decimal_to_float(conv_val, UIExportError)
            channels.append(record)

        if not channels:
            raise UIExportError("PMax channels CSV contained no valid rows")

        account_id = self._resolve_account_id(account_ids, "google-ui-export")
        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": {"platform": self.platform, "account_id": account_id},
            "window": self._resolve_window(observed_dates, banner_dates),
            "currency": self._resolve_currency(currencies, header_curr),
            "spend": decimal_to_float(total_spend, UIExportError),
            "campaigns": [],
            "creatives": [],
            "conversions": (
                [{"action": "google_ads_conversions", "count": decimal_to_float(total_conv, UIExportError)}]
                if seen_conv
                else []
            ),
            "budgets": [],
            "pmax_channels": channels,
        }
        if seen_impr:
            snapshot["impressions"] = decimal_to_float(total_impr, UIExportError)
        if seen_clicks:
            snapshot["clicks"] = decimal_to_float(total_clicks, UIExportError)
        if seen_conv_val:
            snapshot["conversion_value"] = decimal_to_float(total_conv_val, UIExportError)
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)

    def _parse_meta_creative_windows_csv(
        self,
        headers: Sequence[str],
        data_rows: Sequence[Sequence[str]],
        banner_dates: tuple[date, date] | None,
        header_curr: str | None,
    ) -> AccountSnapshot:
        windows: list[dict[str, Any]] = []
        observed_dates: list[date] = []
        currencies: set[str] = set()
        account_ids: set[str] = set()
        total_spend = Decimal("0")

        for idx, raw_row in enumerate(data_rows, start=1):
            row = _row_to_dict(headers, raw_row)
            cid = _first_present(row, ("creative id", "creative_id", "ad id", "ad_id", "ad name", "creative name"))
            if not cid or cid.lower() in _NULL_TOKENS:
                continue
            acct = _first_present(row, ("account id", "customer id"))
            if acct and acct.lower() not in _NULL_TOKENS:
                account_ids.add(acct)
            cname = _first_present(row, ("creative name", "creative_name", "ad name", "ad_name")) or cid
            entity_id = _first_present(row, ("entity id", "entity_id", "creative cluster", "concept id"))
            curr = _first_present(row, ("currency", "account currency"))
            if curr and re.fullmatch(r"[A-Za-z]{3}", curr):
                currencies.add(curr.upper())
            for date_col in ("reporting starts", "reporting ends", "day", "date"):
                dval = row.get(date_col)
                if dval:
                    parsed = _parse_date(dval)
                    if parsed:
                        observed_dates.append(parsed)

            record: dict[str, Any] = {"creative_id": cid, "creative_name": cname}
            if entity_id and entity_id.lower() not in _NULL_TOKENS:
                record["entity_id"] = entity_id

            field_specs = (
                ("spend_7d", ("spend 7d", "spend_7d", "amount spent 7d"), False),
                ("impressions_7d", ("impressions 7d", "impressions_7d", "impr. 7d"), False),
                ("clicks_7d", ("clicks 7d", "clicks_7d", "link clicks 7d"), False),
                ("conversions_7d", ("conversions 7d", "conversions_7d", "purchases 7d"), False),
                ("frequency_7d", ("frequency 7d", "frequency_7d"), False),
                ("ctr_7d", ("ctr 7d", "ctr_7d"), True),
                ("cpa_7d", ("cpa 7d", "cpa_7d"), False),
                ("spend_28d", ("spend 28d", "spend_28d", "amount spent 28d"), False),
                ("frequency_28d", ("frequency 28d", "frequency_28d"), False),
                ("ctr_28d", ("ctr 28d", "ctr_28d"), True),
                ("cpa_28d", ("cpa 28d", "cpa_28d"), False),
            )
            for target, aliases, is_ratio in field_specs:
                alias = next((a for a in aliases if a in row), None)
                raw_value = row[alias] if alias is not None else None
                num, inferred = coerce_number(raw_value, target, as_ratio=is_ratio, row_number=idx)
                if inferred:
                    currencies.add(inferred)
                if num is not None and is_ratio:
                    # CTR scale must be explicit so diagnostics never compares a fraction
                    # with a percent. "1.2%" is already a fraction. UI headers ("CTR 28d")
                    # come from Ads Manager / Google Ads, which report CTR as a percent
                    # even without "%". snake_case headers have no known source, so the
                    # value is kept raw with no unit and diagnostics abstains on a mix.
                    if str(raw_value).strip().endswith("%"):
                        record[f"{target}_unit"] = "fraction"
                    elif alias is not None and " " in alias:
                        num = num / Decimal("100")
                        record[f"{target}_unit"] = "fraction"
                if num is not None:
                    record[target] = decimal_to_float(num, UIExportError)
                    if target == "spend_28d":
                        total_spend += num
            if "spend_28d" not in record and "spend_7d" in record:
                total_spend += Decimal(str(record["spend_7d"]))
            windows.append(record)

        if not windows:
            raise UIExportError("Creative fatigue CSV contained no valid rows")

        account_id = self._resolve_account_id(account_ids, "meta-ui-export")
        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": {"platform": self.platform, "account_id": account_id},
            "window": self._resolve_window(observed_dates, banner_dates),
            "currency": self._resolve_currency(currencies, header_curr),
            "spend": decimal_to_float(total_spend, UIExportError),
            "campaigns": [],
            "creatives": [
                {"creative_id": w["creative_id"], "name": w["creative_name"]}
                for w in windows
            ],
            "conversions": [],
            "budgets": [],
            "creative_windows": windows,
        }
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)

    def _parse_meta_ui_csv(
        self,
        headers: Sequence[str],
        clean_headers: set[str],
        data_rows: Sequence[Sequence[str]],
        banner_dates: tuple[date, date] | None,
        header_curr: str | None,
    ) -> AccountSnapshot:
        spend_aliases = [h for h in clean_headers if h == "spend" or h.startswith("amount spent")]
        has_campaign = any(c in clean_headers for c in ("campaign name", "campaign id", "campaign"))
        if not has_campaign or not spend_aliases:
            raise UIExportError("Meta Ads Manager UI CSV missing required Campaign or Amount spent column")

        campaigns: dict[str, dict[str, Any]] = {}
        creatives: dict[str, dict[str, Any]] = {}
        observed_dates: list[date] = []
        currencies: set[str] = set()
        account_ids: set[str] = set()
        account_name = self.context.get("account_name")
        total_spend = Decimal("0")
        totals: dict[str, Decimal] = {}
        conv_unknown_campaigns: set[str] = set()

        for idx, raw_row in enumerate(data_rows, start=1):
            row = _row_to_dict(headers, raw_row)
            camp_name = _first_present(row, ("campaign name", "campaign")) or ""
            camp_id = _first_present(row, ("campaign id",)) or camp_name
            if not camp_id:
                continue
            acct = _first_present(row, ("account id",))
            if acct and acct.lower() not in _NULL_TOKENS:
                account_ids.add(acct)
            aname = _first_present(row, ("account name",))
            if aname and aname.lower() not in _NULL_TOKENS:
                account_name = aname
            curr = _first_present(row, ("currency", "account currency"))
            if curr and re.fullmatch(r"[A-Za-z]{3}", curr):
                currencies.add(curr.upper())

            for date_col in ("reporting starts", "reporting ends", "day", "date", "date_start", "date_stop"):
                dval = row.get(date_col)
                if dval:
                    parsed = _parse_date(dval)
                    if parsed:
                        observed_dates.append(parsed)

            spend, c1 = coerce_number(_first_present(row, spend_aliases), "spend", row_number=idx)
            if c1:
                currencies.add(c1)
            spend = spend or Decimal("0")
            total_spend += spend

            impr, _ = coerce_number(_first_present(row, ("impressions",)), "impressions", row_number=idx)
            clicks, _ = coerce_number(_first_present(row, ("link clicks", "clicks (all)", "clicks")), "clicks", row_number=idx)
            reach, _ = coerce_number(_first_present(row, ("reach",)), "reach", row_number=idx)
            freq, _ = coerce_number(_first_present(row, ("frequency",)), "frequency", row_number=idx)
            convs = self._meta_row_conversions(row, idx, spend, camp_id, conv_unknown_campaigns)
            conv_val, c2 = coerce_number(
                _first_present(
                    row,
                    (
                        "purchases conversion value",
                        "website purchases conversion value",
                        "conversion value",
                        "results value",
                    ),
                ),
                "conversion_value",
                row_number=idx,
            )
            if c2:
                currencies.add(c2)
            conv_1d, _ = coerce_number(
                _first_present(row, ("1-day view", "purchases (1-day view)", "results (1-day view)", "conv_1d_view")),
                "conv_1d_view",
                row_number=idx,
            )
            conv_7d, _ = coerce_number(
                _first_present(row, ("7-day click", "purchases (7-day click)", "results (7-day click)", "conv_7d_click")),
                "conv_7d_click",
                row_number=idx,
            )

            delivery = _first_present(row, ("campaign delivery", "delivery status", "delivery", "campaign status", "status"))
            entry = campaigns.setdefault(
                camp_id,
                {
                    "campaign_id": camp_id,
                    "name": camp_name or camp_id,
                    "status": (delivery or "active").lower(),
                    "spend": Decimal("0"),
                },
            )
            entry["spend"] += spend
            learning = _normalize_learning_status(delivery)
            if learning:
                entry["learning_status"] = learning
            attr = _first_present(row, ("attribution setting",))
            if attr and attr.lower() not in _NULL_TOKENS:
                entry["attribution_setting"] = attr

            for field, val in (
                ("impressions", impr),
                ("clicks", clicks),
                ("reach", reach),
                ("conversions", convs),
                ("conversion_value", conv_val),
                ("conv_1d_view", conv_1d),
                ("conv_7d_click", conv_7d),
            ):
                if val is not None:
                    entry[field] = entry.get(field, Decimal("0")) + val
                    totals[field] = totals.get(field, Decimal("0")) + val
            if freq is not None:
                entry["frequency"] = freq

            ad_id = _first_present(row, ("ad id", "creative id"))
            ad_name = _first_present(row, ("ad name", "creative name"))
            if ad_id or ad_name:
                cid = ad_id or ad_name or ""
                creatives[cid] = {
                    "creative_id": cid,
                    "campaign_id": camp_id,
                    "name": ad_name or cid,
                }

        if not campaigns:
            raise UIExportError("Meta Ads Manager CSV contained no valid campaign rows")
        if conv_unknown_campaigns:
            # Partial conversions would understate CPA: unknown for the campaign and the account.
            for camp_key in conv_unknown_campaigns:
                campaigns[camp_key].pop("conversions", None)
            totals.pop("conversions", None)

        account_id = self._resolve_account_id(account_ids, "meta-ui-export")
        account: dict[str, Any] = {"platform": "meta", "account_id": account_id}
        if account_name:
            account["name"] = account_name
        rendered_campaigns = [
            {k: (decimal_to_float(v, UIExportError) if isinstance(v, Decimal) else v) for k, v in camp.items()}
            for _, camp in sorted(campaigns.items())
        ]
        conversions_list = (
            [{"action": "meta_conversions", "count": decimal_to_float(totals["conversions"], UIExportError)}]
            if "conversions" in totals
            else []
        )
        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": account,
            "window": self._resolve_window(observed_dates, banner_dates),
            "currency": self._resolve_currency(currencies, header_curr),
            "spend": decimal_to_float(total_spend, UIExportError),
            "campaigns": rendered_campaigns,
            "creatives": [c for _, c in sorted(creatives.items())],
            "conversions": conversions_list,
            "budgets": [],
        }
        for key in ("impressions", "clicks", "conversion_value", "reach", "conv_1d_view", "conv_7d_click"):
            if key in totals:
                snapshot[key] = decimal_to_float(totals[key], UIExportError)  # type: ignore[literal-required]
        if "impressions" in totals and "reach" in totals and totals["reach"] > 0:
            snapshot["frequency"] = decimal_to_float(
                (totals["impressions"] / totals["reach"]).quantize(Decimal("0.01")),
                UIExportError,
            )
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)

    def _meta_row_conversions(
        self,
        row: Mapping[str, str],
        idx: int,
        spend: Decimal,
        camp_key: str,
        unknown: set[str],
    ) -> Decimal | None:
        """Conversions for one Meta row, or None (unknown) when they cannot be trusted.

        Purchases / Conversions columns count directly. "Results" counts only when
        the row's Result indicator is a conversion type; a Traffic campaign's
        Results are link clicks and must never be summed as conversions.
        """

        direct = next((a for a in ("purchases", "website purchases", "conversions") if a in row), None)
        if direct is not None:
            value, _ = coerce_number(row[direct], "conversions", row_number=idx)
            if value is not None or "results" not in row:
                return value
            # A blank Purchases cell must not hide a purchase-type Results value.
            indicator = (_first_present(row, ("result indicator", "result type")) or "").strip().lower()
            if indicator and any(tag in indicator for tag in _META_CONVERSION_INDICATORS):
                result_value, _ = coerce_number(row["results"], "conversions", row_number=idx)
                if result_value is not None:
                    self._note(
                        f"Meta conversions taken from Results ({indicator}) for rows with a blank "
                        f"{direct.title()} cell."
                    )
                return result_value
            return None
        if "results" not in row:
            if spend > 0:
                unknown.add(camp_key)
                self._note("no Purchases, Conversions, or Results column: Meta conversions are unknown.")
            return None
        indicator = (_first_present(row, ("result indicator", "result type")) or "").strip().lower()
        if indicator and any(tag in indicator for tag in _META_CONVERSION_INDICATORS):
            value, _ = coerce_number(row["results"], "conversions", row_number=idx)
            return value
        if spend > 0 or (row.get("results") or "").strip().lower() not in _NULL_TOKENS:
            unknown.add(camp_key)
            reason = f"Result indicator {indicator!r} is not a conversion" if indicator else "no Result indicator column"
            self._note(
                f"Meta Results not counted as conversions for some rows ({reason}); conversions for those "
                "campaigns and the account total are unknown."
            )
        return None

    def read_gaql_json_text(self, text: str) -> AccountSnapshot:
        """Normalize Google Ads API v26 GAQL JSON (search or searchStream)."""

        self._take_notes()
        self.__dict__.pop("_window_unknown", None)
        return self._attach_notes(self._read_gaql_json_text(text))

    def _read_gaql_json_text(self, text: str) -> AccountSnapshot:

        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UIExportError(f"cannot parse GAQL JSON: {exc}") from exc

        rows: list[Mapping[str, Any]] = []
        if isinstance(payload, dict) and isinstance(payload.get("results"), list):
            if len(payload["results"]) > MAX_EXPORT_ROWS:
                raise UIExportError(f"export exceeds {MAX_EXPORT_ROWS} row limit")
            rows = [r for r in payload["results"] if isinstance(r, Mapping)]
        elif isinstance(payload, list):
            for item in payload:
                if isinstance(item, Mapping) and isinstance(item.get("results"), list):
                    for r in item["results"]:
                        if isinstance(r, Mapping):
                            if len(rows) >= MAX_EXPORT_ROWS:
                                raise UIExportError(f"export exceeds {MAX_EXPORT_ROWS} row limit")
                            rows.append(r)
                elif isinstance(item, Mapping):
                    if len(rows) >= MAX_EXPORT_ROWS:
                        raise UIExportError(f"export exceeds {MAX_EXPORT_ROWS} row limit")
                    rows.append(item)
        else:
            raise UIExportError("GAQL JSON must be a list of rows or contain a 'results' array")

        if not rows:
            raise UIExportError("GAQL JSON must contain at least one result row")

        campaigns: dict[str, dict[str, Any]] = {}
        search_terms: list[dict[str, Any]] = []
        keywords: list[dict[str, Any]] = []
        conversion_actions: list[dict[str, Any]] = []
        budgets: list[dict[str, Any]] = []
        observed_dates: list[date] = []
        currencies: set[str] = set()
        account_ids: set[str] = set()
        account_name = _sanitize_text(self.context["account_name"]) if "account_name" in self.context else None
        total_spend = Decimal("0")
        totals: dict[str, Decimal] = {}

        for idx, row in enumerate(rows, start=1):
            customer = _get_any(row, "customer") or {}
            if isinstance(customer, Mapping):
                cid = _get_any(customer, "id")
                if cid is not None and str(cid).strip():
                    account_ids.add(_sanitize_text(str(cid)))
                cname = _get_any(customer, "descriptive_name")
                if cname:
                    account_name = _sanitize_text(str(cname))
                ccurr = _get_any(customer, "currency_code")
                if ccurr and re.fullmatch(r"[A-Za-z]{3}", str(ccurr)):
                    currencies.add(str(ccurr).upper())

            segments = _get_any(row, "segments") or {}
            parsed_day: date | None = None
            if isinstance(segments, Mapping) and _get_any(segments, "date"):
                parsed_day = _parse_date(str(_get_any(segments, "date")))
                if parsed_day:
                    observed_dates.append(parsed_day)

            metrics = _get_any(row, "metrics") or {}
            spend = Decimal("0")
            has_spend = False
            if isinstance(metrics, Mapping):
                cost_micros = _get_any(metrics, "cost_micros")
                if cost_micros is not None:
                    val, _ = coerce_number(cost_micros, "cost_micros", row_number=idx)
                    if val is not None:
                        spend = val / Decimal("1000000")
                        has_spend = True

            # Conversion actions
            conv_action = _get_any(row, "conversion_action")
            if isinstance(conv_action, Mapping):
                rec: dict[str, Any] = {
                    "name": _sanitize_text(str(_get_any(conv_action, "name") or _get_any(conv_action, "id") or f"action-{idx}")),
                }
                if _get_any(conv_action, "id") is not None:
                    rec["action_id"] = _sanitize_text(str(_get_any(conv_action, "id")))
                pfg = _get_any(conv_action, "primary_for_goal")
                if isinstance(pfg, bool):
                    rec["primary_for_goal"] = pfg
                ctype = _get_any(conv_action, "counting_type")
                if ctype is not None:
                    rec["counting_type"] = _sanitize_text(str(ctype)).lower()
                origin = _get_any(conv_action, "origin") or _get_any(conv_action, "type")
                if origin is not None:
                    rec["origin"] = _sanitize_text(str(origin)).lower()
                mutable = _get_any(conv_action, "mutable")
                if isinstance(mutable, bool):
                    rec["mutable"] = mutable
                status = _get_any(conv_action, "status")
                if status is not None:
                    rec["status"] = _sanitize_text(str(status)).lower()
                cat = _get_any(conv_action, "category")
                if cat is not None:
                    rec["category"] = _sanitize_text(str(cat)).lower()
                conversion_actions.append(rec)

            # Search term view
            st_view = _get_any(row, "search_term_view")
            if isinstance(st_view, Mapping) and _get_any(st_view, "search_term"):
                st_rec: dict[str, Any] = {"search_term": _sanitize_text(str(_get_any(st_view, "search_term")))}
                camp = _get_any(row, "campaign") or {}
                if isinstance(camp, Mapping) and _get_any(camp, "id") is not None:
                    st_rec["campaign_id"] = _sanitize_text(str(_get_any(camp, "id")))
                if isinstance(camp, Mapping) and _get_any(camp, "name"):
                    st_rec["campaign_name"] = _sanitize_text(str(_get_any(camp, "name")))
                ag = _get_any(row, "ad_group") or {}
                if isinstance(ag, Mapping):
                    if _get_any(ag, "id") is not None:
                        st_rec["ad_group_id"] = _sanitize_text(str(_get_any(ag, "id")))
                    if _get_any(ag, "name"):
                        st_rec["ad_group_name"] = _sanitize_text(str(_get_any(ag, "name")))
                if has_spend:
                    st_rec["spend"] = decimal_to_float(spend, UIExportError)
                    total_spend += spend
                if isinstance(metrics, Mapping):
                    for gfield, target in (
                        ("impressions", "impressions"),
                        ("clicks", "clicks"),
                        ("conversions", "conversions"),
                        ("conversions_value", "conversion_value"),
                    ):
                        raw_m = _get_any(metrics, gfield)
                        if raw_m is not None:
                            num, _ = coerce_number(raw_m, gfield, row_number=idx)
                            if num is not None:
                                st_rec[target] = decimal_to_float(num, UIExportError)
                search_terms.append(st_rec)
                continue

            # Keyword criteria (adGroupCriterion / campaignCriterion / customerNegativeCriterion)
            criterion = (
                _get_any(row, "ad_group_criterion")
                or _get_any(row, "campaign_criterion")
                or _get_any(row, "customer_negative_criterion")
            )
            if isinstance(criterion, Mapping) and isinstance(_get_any(criterion, "keyword"), Mapping):
                kw_obj = _get_any(criterion, "keyword")
                kw_rec: dict[str, Any] = {"keyword": _sanitize_text(str(_get_any(kw_obj, "text") or ""))}
                mtype = _normalize_match_type(str(_get_any(kw_obj, "match_type") or ""))
                if mtype:
                    kw_rec["match_type"] = mtype
                if _get_any(row, "customer_negative_criterion") is not None:
                    kw_rec["is_negative"] = True
                    kw_rec["scope"] = "account"
                else:
                    neg = _get_any(criterion, "negative")
                    if isinstance(neg, bool):
                        kw_rec["is_negative"] = neg
                    kw_rec["scope"] = "ad_group" if _get_any(row, "ad_group_criterion") is not None else "campaign"
                camp = _get_any(row, "campaign") or {}
                if isinstance(camp, Mapping) and _get_any(camp, "id") is not None:
                    kw_rec["campaign_id"] = _sanitize_text(str(_get_any(camp, "id")))
                ag = _get_any(row, "ad_group") or {}
                if isinstance(ag, Mapping) and _get_any(ag, "id") is not None:
                    kw_rec["ad_group_id"] = _sanitize_text(str(_get_any(ag, "id")))
                status = _get_any(criterion, "status")
                if status is not None:
                    kw_rec["status"] = _sanitize_text(str(status)).lower()
                if isinstance(metrics, Mapping):
                    for gfield, target in (("impressions", "impressions"), ("clicks", "clicks"), ("conversions", "conversions")):
                        raw_m = _get_any(metrics, gfield)
                        if raw_m is not None:
                            num, _ = coerce_number(raw_m, gfield, row_number=idx)
                            if num is not None:
                                kw_rec[target] = decimal_to_float(num, UIExportError)
                    if has_spend:
                        kw_rec["spend"] = decimal_to_float(spend, UIExportError)
                        total_spend += spend
                keywords.append(kw_rec)
                continue

            # Campaign row
            camp = _get_any(row, "campaign")
            if isinstance(camp, Mapping) and (_get_any(camp, "id") is not None or _get_any(camp, "name")):
                camp_id = _sanitize_text(str(_get_any(camp, "id") or _get_any(camp, "name")))
                entry = campaigns.setdefault(
                    camp_id,
                    {
                        "campaign_id": camp_id,
                        "name": _sanitize_text(str(_get_any(camp, "name") or camp_id)),
                        "status": _sanitize_text(str(_get_any(camp, "status") or "enabled")).lower(),
                        "spend": Decimal("0"),
                    },
                )
                entry["spend"] += spend
                total_spend += spend
                bst = _get_any(camp, "bidding_strategy_type")
                if bst:
                    entry["bidding_strategy"] = _sanitize_text(str(bst)).lower()
                ch = _get_any(camp, "advertising_channel_type")
                if ch:
                    entry["channel_type"] = _sanitize_text(str(ch)).lower()
                tcpa_micros = None
                tcpa = _get_any(camp, "target_cpa")
                if isinstance(tcpa, Mapping):
                    tcpa_micros = _get_any(tcpa, "target_cpa_micros")
                if tcpa_micros is None:
                    max_conv = _get_any(camp, "maximize_conversions")
                    if isinstance(max_conv, Mapping):
                        tcpa_micros = _get_any(max_conv, "target_cpa_micros")
                if tcpa_micros is not None:
                    num, _ = coerce_number(tcpa_micros, "target_cpa_micros", row_number=idx)
                    if num is not None:
                        entry["target_cpa"] = num / Decimal("1000000")
                troas_val = None
                troas = _get_any(camp, "target_roas")
                if isinstance(troas, Mapping):
                    troas_val = _get_any(troas, "target_roas")
                if troas_val is None:
                    max_cv = _get_any(camp, "maximize_conversion_value")
                    if isinstance(max_cv, Mapping):
                        troas_val = _get_any(max_cv, "target_roas")
                if troas_val is not None:
                    num, _ = coerce_number(troas_val, "target_roas", row_number=idx)
                    if num is not None:
                        entry["target_roas"] = num
                if isinstance(metrics, Mapping):
                    for gfield, target in (
                        ("impressions", "impressions"),
                        ("clicks", "clicks"),
                        ("conversions", "conversions"),
                        ("conversions_value", "conversion_value"),
                    ):
                        raw_m = _get_any(metrics, gfield)
                        if raw_m is not None:
                            num, _ = coerce_number(raw_m, gfield, row_number=idx)
                            if num is not None:
                                entry[target] = entry.get(target, Decimal("0")) + num
                                totals[target] = totals.get(target, Decimal("0")) + num
                    for gfield, target in (
                        ("search_impression_share", "search_is"),
                        ("search_budget_lost_impression_share", "is_lost_budget"),
                        ("search_rank_lost_impression_share", "is_lost_rank"),
                    ):
                        raw_m = _get_any(metrics, gfield)
                        if raw_m is not None:
                            num, _ = coerce_number(raw_m, gfield, as_ratio=True, row_number=idx)
                            if num is not None:
                                entry[target] = num
                cbudget = _get_any(row, "campaign_budget")
                if isinstance(cbudget, Mapping) and _get_any(cbudget, "amount_micros") is not None:
                    num, _ = coerce_number(_get_any(cbudget, "amount_micros"), "amount_micros", row_number=idx)
                    if num is not None:
                        budgets.append(
                            {
                                "campaign_id": camp_id,
                                "date": (parsed_day.isoformat() if parsed_day else self._resolve_window(observed_dates, None)["start"]),
                                "amount": decimal_to_float(num / Decimal("1000000"), UIExportError),
                            }
                        )

        account_id = self._resolve_account_id(account_ids, "google-gaql-export")
        account: dict[str, Any] = {"platform": self.platform, "account_id": account_id}
        if account_name:
            account["name"] = account_name
        rendered_campaigns = [
            {k: (decimal_to_float(v, UIExportError) if isinstance(v, Decimal) else v) for k, v in camp.items()}
            for _, camp in sorted(campaigns.items())
        ]
        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": account,
            "window": self._resolve_window(observed_dates, None),
            "currency": self._resolve_currency(currencies, None),
            "spend": decimal_to_float(total_spend, UIExportError),
            "campaigns": rendered_campaigns,
            "creatives": [],
            "conversions": (
                [{"action": "google_ads_conversions_metric", "count": decimal_to_float(totals["conversions"], UIExportError)}]
                if "conversions" in totals
                else []
            ),
            "budgets": budgets,
        }
        for key in ("impressions", "clicks", "conversion_value"):
            if key in totals:
                snapshot[key] = decimal_to_float(totals[key], UIExportError)  # type: ignore[literal-required]
        if search_terms:
            snapshot["search_terms"] = search_terms
        if keywords:
            snapshot["keywords"] = keywords
        if conversion_actions:
            snapshot["conversion_actions"] = conversion_actions
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)

    def read_meta_json_text(self, text: str) -> AccountSnapshot:
        """Normalize Meta Marketing API insights JSON."""

        self._take_notes()
        self.__dict__.pop("_window_unknown", None)
        return self._attach_notes(self._read_meta_json_text(text))

    def _read_meta_json_text(self, text: str) -> AccountSnapshot:
        """Normalize Meta Marketing API Insights JSON (with actions/action_values)."""

        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UIExportError(f"cannot parse Meta Insights JSON: {exc}") from exc

        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            if len(payload["data"]) > MAX_EXPORT_ROWS:
                raise UIExportError(f"export exceeds {MAX_EXPORT_ROWS} row limit")
            rows = [r for r in payload["data"] if isinstance(r, Mapping)]
        elif isinstance(payload, list):
            if len(payload) > MAX_EXPORT_ROWS:
                raise UIExportError(f"export exceeds {MAX_EXPORT_ROWS} row limit")
            rows = [r for r in payload if isinstance(r, Mapping)]
        else:
            raise UIExportError("Meta Insights JSON must be a list or contain a 'data' array")
        if not rows:
            raise UIExportError("Meta Insights JSON must contain at least one row")

        campaigns: dict[str, dict[str, Any]] = {}
        creatives: dict[str, dict[str, Any]] = {}
        observed_dates: list[date] = []
        currencies: set[str] = set()
        account_ids: set[str] = set()
        total_spend = Decimal("0")
        totals: dict[str, Decimal] = {}
        preferred_actions = (
            "purchase",
            "omni_purchase",
            "offsite_conversion.fb_pixel_purchase",
            "lead",
            "offsite_conversion.fb_pixel_lead",
        )

        for idx, row in enumerate(rows, start=1):
            if row.get("account_id"):
                sanitized_acct = _sanitize_text(str(row["account_id"]))
                if sanitized_acct:
                    account_ids.add(sanitized_acct)
            curr = row.get("account_currency") or row.get("currency")
            if curr and re.fullmatch(r"[A-Za-z]{3}", str(curr)):
                currencies.add(str(curr).upper())
            for dkey in ("date_start", "date_stop"):
                if row.get(dkey):
                    parsed = _parse_date(str(row[dkey]))
                    if parsed:
                        observed_dates.append(parsed)

            camp_id = _sanitize_text(str(row.get("campaign_id") or row.get("campaign_name") or f"campaign-{idx}"))
            camp_name = _sanitize_text(str(row.get("campaign_name") or camp_id))
            status = _sanitize_text(str(row.get("campaign_status") or row.get("effective_status") or "active")).lower()
            entry = campaigns.setdefault(
                camp_id,
                {"campaign_id": camp_id, "name": camp_name, "status": status, "spend": Decimal("0")},
            )
            spend, _ = coerce_number(row.get("spend", 0), "spend", row_number=idx)
            spend = spend or Decimal("0")
            entry["spend"] += spend
            total_spend += spend

            for field in ("impressions", "clicks", "reach"):
                if row.get(field) is not None:
                    num, _ = coerce_number(row[field], field, row_number=idx)
                    if num is not None:
                        entry[field] = entry.get(field, Decimal("0")) + num
                        totals[field] = totals.get(field, Decimal("0")) + num
            if row.get("frequency") is not None:
                freq, _ = coerce_number(row["frequency"], "frequency", row_number=idx)
                if freq is not None:
                    entry["frequency"] = freq

            # Parse Meta actions array (picking first matching primary action type to avoid double counting)
            actions = row.get("actions")
            if isinstance(actions, list):
                by_type = {str(a.get("action_type", "")): a for a in actions if isinstance(a, Mapping)}
                chosen = next((by_type[t] for t in preferred_actions if t in by_type), None)
                if chosen is not None:
                    val, _ = coerce_number(chosen.get("value"), "actions.value", row_number=idx)
                    if val is not None:
                        entry["conversions"] = entry.get("conversions", Decimal("0")) + val
                        totals["conversions"] = totals.get("conversions", Decimal("0")) + val
                    v1d, _ = coerce_number(chosen.get("1d_view"), "actions.1d_view", row_number=idx)
                    if v1d is not None:
                        entry["conv_1d_view"] = entry.get("conv_1d_view", Decimal("0")) + v1d
                        totals["conv_1d_view"] = totals.get("conv_1d_view", Decimal("0")) + v1d
                    c7d, _ = coerce_number(chosen.get("7d_click"), "actions.7d_click", row_number=idx)
                    if c7d is not None:
                        entry["conv_7d_click"] = entry.get("conv_7d_click", Decimal("0")) + c7d
                        totals["conv_7d_click"] = totals.get("conv_7d_click", Decimal("0")) + c7d

            action_values = row.get("action_values")
            if isinstance(action_values, list):
                by_type = {str(a.get("action_type", "")): a for a in action_values if isinstance(a, Mapping)}
                chosen_val = next((by_type[t] for t in preferred_actions if t in by_type), None)
                if chosen_val is not None:
                    cval, _ = coerce_number(chosen_val.get("value"), "action_values.value", row_number=idx)
                    if cval is not None:
                        entry["conversion_value"] = entry.get("conversion_value", Decimal("0")) + cval
                        totals["conversion_value"] = totals.get("conversion_value", Decimal("0")) + cval

            if row.get("ad_id") or row.get("creative_id"):
                cid = _sanitize_text(str(row.get("creative_id") or row.get("ad_id")))
                creatives[cid] = {
                    "creative_id": cid,
                    "campaign_id": camp_id,
                    "name": _sanitize_text(str(row.get("ad_name") or cid)),
                }

        account_id = self._resolve_account_id(account_ids, "meta-insights-export")
        rendered_campaigns = [
            {k: (decimal_to_float(v, UIExportError) if isinstance(v, Decimal) else v) for k, v in camp.items()}
            for _, camp in sorted(campaigns.items())
        ]
        snapshot: AccountSnapshot = {
            "schema_version": "1.0.0",
            "account": {"platform": "meta", "account_id": account_id},
            "window": self._resolve_window(observed_dates, None),
            "currency": self._resolve_currency(currencies, None),
            "spend": decimal_to_float(total_spend, UIExportError),
            "campaigns": rendered_campaigns,
            "creatives": [c for _, c in sorted(creatives.items())],
            "conversions": (
                [{"action": "meta_conversions", "count": decimal_to_float(totals["conversions"], UIExportError)}]
                if "conversions" in totals
                else []
            ),
            "budgets": [],
        }
        for key in ("impressions", "clicks", "conversion_value", "reach", "conv_1d_view", "conv_7d_click"):
            if key in totals:
                snapshot[key] = decimal_to_float(totals[key], UIExportError)  # type: ignore[literal-required]
        if "impressions" in totals and "reach" in totals and totals["reach"] > 0:
            snapshot["frequency"] = decimal_to_float(
                (totals["impressions"] / totals["reach"]).quantize(Decimal("0.01")),
                UIExportError,
            )
        return finalize_account_snapshot(snapshot, error_cls=UIExportError)


def _first_csv_headers(text: str) -> list[str]:
    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        return next(reader, [])
    except csv.Error:
        return []


def ingest_export_text(
    text: str,
    platform: str,
    *,
    fmt: str = "auto",
    context: Mapping[str, str] | None = None,
) -> AccountSnapshot:
    """Single-pipeline ingestion from export text across all supported formats."""

    normalized_platform = platform.strip().lower()
    if fmt == "generic":
        return GenericCSVExportAdapter(normalized_platform).read_snapshot_text(text)
    if fmt == "native":
        return NativeCSVExportAdapter(normalized_platform, context).read_snapshot_text(text)
    if fmt == "ui-csv":
        return ForgivingExportAdapter(normalized_platform, context).read_ui_csv_text(text)
    if fmt == "gaql-json":
        return ForgivingExportAdapter(normalized_platform, context).read_gaql_json_text(text)
    if fmt == "meta-json":
        return ForgivingExportAdapter(normalized_platform, context).read_meta_json_text(text)
    if fmt != "auto":
        raise UIExportError(f"unsupported export format: {fmt!r}")

    stripped = text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        adapter = ForgivingExportAdapter(normalized_platform, context)
        return adapter.read_meta_json_text(text) if normalized_platform == "meta" else adapter.read_gaql_json_text(text)

    headers = _first_csv_headers(text)
    header_set = set(headers)
    if set(REQUIRED_COLUMNS) <= header_set:
        return GenericCSVExportAdapter(normalized_platform).read_snapshot_text(text)

    try:
        profiles = get_native_profiles_for_platform(normalized_platform)
    except ValueError:
        profiles = ()
    for profile in profiles:
        if (
            profile.status != "disabled"
            and set(profile.expected_headers) <= header_set
            and header_set <= set(profile.allowed_headers)
        ):
            return NativeCSVExportAdapter(
                normalized_platform, context, profile_id=profile.profile_id
            ).read_snapshot_text(text)

    return ForgivingExportAdapter(normalized_platform, context).read_ui_csv_text(text)


def ingest_export(
    source: str | PathLike[str],
    platform: str,
    *,
    fmt: str = "auto",
    context: Mapping[str, str] | None = None,
) -> AccountSnapshot:
    """Single-pipeline ingestion from a file path across all supported formats."""

    if fmt == "generic":
        return GenericCSVExportAdapter(platform).read_snapshot(source)
    if fmt == "native":
        return NativeCSVExportAdapter(platform, context).read_snapshot(source)
    raw = read_bounded_bytes(source, error_cls=UIExportError, max_bytes=MAX_EXPORT_BYTES)
    text = decode_export_bytes(raw, error_cls=UIExportError, allow_utf16=True)
    return ingest_export_text(text, platform, fmt=fmt, context=context)
