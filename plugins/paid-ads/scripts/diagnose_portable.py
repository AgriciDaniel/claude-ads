#!/usr/bin/env python3
"""Self-contained stdlib-only paid-media diagnostics for portable execution.

Designed for claude.ai Code Execution or any Python 3.11+ environment without
third-party packages or a .venv. Exposes forgiving UI-CSV parsing, 1/2/3-gram
search-term waste aggregation, Budget/IS and post-Aug-17-2026 Smart Bidding
loose-target triage, Shopping SKU bucketing, PMax channel bleed analysis,
Meta 7d vs 28d creative fatigue + entity diversity, and exact-Decimal
CPA/ROAS/MER/Meta view-through math.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from contextvars import ContextVar
import csv
import heapq
import io
import json
import os
import re
import stat
import sys
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Mapping, Sequence

MAX_EXPORT_BYTES = 50 * 1024 * 1024
# Same measured bound as claude_ads_core.adapters.ui_export (about 1 GB peak RSS
# on worst-case unique search terms); 500k rows peaked at 1.8 GB.
MAX_EXPORT_ROWS = 250_000
MAX_EXPORT_COLUMNS = 128
MAX_TEXT_LENGTH = 512

NULL_TOKENS = frozenset({"", "--", "-", "n/a", "na", "null", "none", "not applicable"})
# Longest prefixes first; a bare "$" or yen sign is a currency family, not a code.
CURRENCY_SYMBOLS = {
    "US$": "USD", "CA$": "CAD", "AU$": "AUD", "NZ$": "NZD", "HK$": "HKD", "MX$": "MXN",
    "R$": "BRL", "C$": "CAD", "A$": "AUD", "S$": "SGD",
    "$": "$", "\u20ac": "EUR", "\u00a3": "GBP", "\u00a5": "\u00a5",
}
CURRENCY_FAMILIES = {
    "$": frozenset(
        {"USD", "CAD", "AUD", "NZD", "HKD", "SGD", "MXN", "ARS", "CLP", "COP", "UYU", "TWD", "BRL", "FJD", "BSD", "BBD", "BZD", "JMD", "TTD", "LRD", "NAD", "SBD", "XCD", "KYD", "BMD", "SRD", "GYD", "DOP", "CUP"}
    ),
    "\u00a5": frozenset({"JPY", "CNY"}),
}
CONVERSION_ALIASES = (
    "conversions", "conv.", "conversions (by conv. time)", "conv. (by conv. time)",
    "all conv.", "all conversions", "all conv. (by conv. time)", "purchases", "website purchases",
    "conversiones", "konversionen", "conversioni", "conversies", "convers\u00f5es", "konwersje",
)
CONVERSION_VALUE_ALIASES = (
    "conv. value", "conversion value", "conv. value (by conv. time)", "conversion value (by conv. time)",
    "all conv. value", "all conversion value", "all conv. value (by conv. time)", "revenue",
    "valor de conv.", "konv.-wert", "valeur de conv.", "valore conv.",
)
META_CONVERSION_INDICATORS = (
    "purchase", "lead", "complete_registration", "subscribe", "start_trial", "submit_application",
    "schedule", "offsite_conversion.custom", "onsite_conversion.messaging_conversation_started",
    "app_install", "add_payment_info", "contact", "donate",
)
CONTEXT_HEADER_NAMES = frozenset(
    {
        "currency code", "currency", "account currency", "reporting starts", "reporting ends", "day",
        "date", "week", "month", "account", "account id", "account name", "customer id", "customer name",
    }
)
ISO_CURRENCY_CODES = frozenset(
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
INACTIVE_CAMPAIGN_STATUSES = frozenset({"paused", "removed", "deleted"})
# Parity note: the blocks below mirror claude_ads_core.adapters.ui_export (number
# convention, total rows, duplicate and refund rows, row sanity) and
# claude_ads_core.diagnostics (CTR scale, n-gram aggregation, budget triage).
# tests/core/test_engine_parity.py runs both on one fixture corpus.
COUNT_FIELDS = frozenset({"impressions", "clicks", "reach", "impressions_7d", "clicks_7d"})
COUNT_HEADERS = frozenset(
    {
        "impr.", "impressions", "clicks", "link clicks", "clicks (all)", "reach",
        "impressions 7d", "impressions_7d", "impr. 7d", "clicks 7d", "clicks_7d", "link clicks 7d",
    }
)
COST_HEADERS = frozenset(
    {
        "cost", "spend", "amount spent", "spend 7d", "spend_7d", "amount spent 7d",
        "spend 28d", "spend_28d", "amount spent 28d",
    }
)
IMPRESSION_HEADERS = ("impr.", "impressions")
CLICK_HEADERS = ("clicks", "link clicks", "clicks (all)")
METRIC_HEADER_WORDS = frozenset(
    {
        "cost", "spend", "spent", "amount", "budget", "value", "revenue", "price", "cpc", "cpa",
        "cpm", "cpv", "roas", "impr", "impression", "impressions", "click", "clicks", "conv",
        "conversion", "conversions", "ctr", "rate", "share", "frequency", "reach", "purchases",
        "results", "view", "views", "target", "lost", "interactions", "engagements",
    }
)
TOTAL_MARKERS = (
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
UNCONDITIONAL_TOTALS = frozenset({"grand total", "all campaigns", "all account", "all accounts"})
TOTAL_MARKER_RE = re.compile(
    r"^(" + "|".join(re.escape(m) for m in sorted(TOTAL_MARKERS, key=len, reverse=True)) + r")"
    r"(\s*[:\uff1a]\s*.*|\s+-\s+.*)?$"
)
NUMBER_CONVENTION: ContextVar[str] = ContextVar("diagnose_portable_number_convention", default="legacy")
CONVENTION_PATTERNS = {
    "us": re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?$"),
    "eu": re.compile(r"^[+-]?(?:\d{1,3}(?:\.\d{3})+|\d+)?(?:,\d+)?$"),
}
UNSAFE_TEXT_CHARS_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\U000e0000-\U000e007f]"
)
NUMERIC_LIKE_RE = re.compile(r"^[<>]?\s*[$€£¥]?\s*[\d.,]+\s*[%xX]?(?:\s*[A-Za-z]{3})?$")
PATH_TEXT_RE = re.compile(r'(?<!\w)(?:[A-Za-z]:[\\/][^\s<>"\']+|/(?:[^\s<>"\']+))')
TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
CURRENCY_HEADER_RE = re.compile(r"\(([A-Z]{3})\)")
CURRENCY_SUFFIX_RE = re.compile(r"\s+\(([A-Za-z]{3})\)$")
ISO_PREFIX_RE = re.compile(r"^([A-Za-z]{3})\s+(.+)$")
ISO_SUFFIX_RE = re.compile(r"^(.+)\s+([A-Za-z]{3})$")
US_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
EU_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:\.\d{3})+,\d+$")
EU_DECIMAL_RE = re.compile(r"^[+-]?\d+,\d+$")
PLAIN_DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?$")
DATE_BANNER_RE = re.compile(
    r"(?:[A-Za-z]{3,9}\s+\d{1,2},\s*\d{4}|\d{4}-\d{2}-\d{2})\s*(?:-|to)\s*(?:[A-Za-z]{3,9}\s+\d{1,2},\s*\d{4}|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)

DISAPPROVED_STATUSES = frozenset({"disapproved", "rejected", "suspended", "limited", "error", "not approved"})
PMAX_CHANNEL_ALIASES = {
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
PMAX_CANONICAL_ORDER = ("SEARCH", "SHOPPING", "YOUTUBE", "DISPLAY", "DISCOVER", "GMAIL", "MAPS", "SEARCH_PARTNERS")
PMAX_BLEED_CHANNELS = frozenset({"DISPLAY", "YOUTUBE", "SEARCH_PARTNERS"})
PMAX_CORE_CHANNELS = frozenset({"SEARCH", "SHOPPING"})


def _q(value: Decimal | None, places: str = "0.01") -> float | None:
    if value is None:
        return None
    return float(value.quantize(Decimal(places), rounding=ROUND_HALF_UP))


def _clean_header(name: str) -> str:
    collapsed = re.sub(r"\s+", " ", name.strip())
    match = CURRENCY_SUFFIX_RE.search(collapsed)
    if match:
        code = match.group(1)
        if code.lower() != "all" and code.upper() in ISO_CURRENCY_CODES:
            collapsed = collapsed[: match.start()]
    return collapsed.lower()


def normalize_text(text: Any) -> str:
    """NFKC, U+0130 to "i", then casefold; combining marks kept (package parity)."""
    return unicodedata.normalize("NFKC", str(text)).replace("\u0130", "i").casefold()


def _tokens(text: str) -> tuple[str, ...]:
    cleaned = normalize_text(text).strip().strip("[]\"'+")
    tokens: list[str] = []
    current: list[str] = []
    for ch in cleaned:
        if (ch.isalnum() and ch != "_") or unicodedata.category(ch).startswith("M"):
            current.append(ch)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return tuple(tokens)


def term_key(text: str) -> str:
    toks = _tokens(text)
    return " ".join(toks) if toks else normalize_text(text).strip()


class AmbiguousNumberError(InvalidOperation):
    """A cell such as "1,234" whose meaning depends on the file's decimal convention."""


def _number_style(text: str) -> str | None:
    body = text.strip().lstrip("+-")
    has_comma, has_dot = "," in body, "." in body
    if not has_comma and not has_dot:
        return None
    if has_comma and has_dot:
        return "us" if body.rfind(".") > body.rfind(",") else "eu"
    sep = "," if has_comma else "."
    parts = body.split(sep)
    if len(parts) > 2:
        return "us" if sep == "," else "eu"
    head, tail = parts
    if len(tail) == 3 and 1 <= len(head) <= 3 and not head.startswith("0"):
        return "ambiguous"
    return "eu" if sep == "," else "us"


def _parse_with_convention(text: str, convention: str) -> Decimal:
    if not CONVENTION_PATTERNS[convention].fullmatch(text) or not any(ch.isdigit() for ch in text):
        if convention == "us" and PLAIN_DECIMAL_RE.fullmatch(text):
            return Decimal(text)
        raise InvalidOperation(f"unsupported numeric format for {convention.upper()} convention: {text!r}")
    if convention == "us":
        return Decimal(text.replace(",", ""))
    return Decimal(text.replace(".", "").replace(",", "."))


def _parse_locale_decimal(text: str) -> Decimal:
    """Parse under the file-level decimal convention (per cell only outside a file read)."""
    s = text.strip()
    if not s:
        raise InvalidOperation("empty numeric string")
    convention = NUMBER_CONVENTION.get()
    if convention in CONVENTION_PATTERNS:
        return _parse_with_convention(s, convention)
    if convention == "unknown":
        style = _number_style(s)
        if style == "ambiguous":
            raise AmbiguousNumberError(s)
        if style in CONVENTION_PATTERNS:
            return _parse_with_convention(s, style)
    if US_THOUSANDS_RE.fullmatch(s):
        return Decimal(s.replace(",", ""))
    if EU_THOUSANDS_RE.fullmatch(s):
        return Decimal(s.replace(".", "").replace(",", "."))
    if EU_DECIMAL_RE.fullmatch(s):
        return Decimal(s.replace(",", "."))
    if PLAIN_DECIMAL_RE.fullmatch(s):
        return Decimal(s)
    raise InvalidOperation(f"unsupported numeric format: {s!r}")


def _parse_bool_flag(raw: Any) -> bool | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    lowered = str(raw).strip().lower()
    if lowered in {"true", "yes", "1"}:
        return True
    if lowered in {"false", "no", "0"}:
        return False
    return None


def _sanitize_text(value: str, *, max_length: int = MAX_TEXT_LENGTH) -> str:
    """Strip invisible/control/bidi/Unicode Tag Block characters and bound text length."""
    cleaned = UNSAFE_TEXT_CHARS_RE.sub("", value).strip()
    return cleaned[:max_length] if len(cleaned) > max_length else cleaned


def _sanitize_error_message(message: str) -> str:
    return PATH_TEXT_RE.sub("[REDACTED PATH]", message)


def _ratio_dec(raw: Any) -> Decimal | None:
    num = coerce_number(raw, as_ratio=True)
    if num is None:
        return None
    return num / Decimal("100") if num > Decimal("1") else num


def _ctr_side(raw: Any, unit: Any, impressions: Decimal | None, clicks: Decimal | None) -> tuple[Decimal | None, bool]:
    """Return ``(ctr, scale_known)``; a known scale is always a 0..1 fraction."""
    if isinstance(raw, str) and raw.strip().endswith("%"):
        return coerce_number(raw, as_ratio=True), True
    value = coerce_number(raw)
    unit_text = str(unit).strip().lower() if isinstance(unit, str) else None
    if value is not None:
        if unit_text == "percent":
            return value / Decimal("100"), True
        if unit_text == "fraction":
            return value, True
        return value, False
    if impressions and clicks is not None:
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
    """Same scale rules as the package: never compare a known fraction with an
    undeclared value of 1 or less, because Meta exports CTR as a percent without "%"."""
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


def parse_gross_margin(value: Any) -> Decimal | None:
    """Gross margin as a fraction in (0, 1]: bare numbers are fractions, percents need "%".

    Mirrors claude_ads_core.math_engine.parse_gross_margin: a bare value above 1
    (such as 40 or 1.01) is ambiguous and rejected instead of guessed.
    """
    if value is None:
        return None
    if isinstance(value, str) and value.strip().endswith("%"):
        pct = _validate_non_negative_decimal(value.strip()[:-1].strip(), "gross_margin")
        if pct is None or pct <= 0 or pct > Decimal("100"):
            raise ValueError("gross_margin percent must be in (0%, 100%]")
        return pct / Decimal("100")
    margin = _validate_non_negative_decimal(value, "gross_margin")
    if margin is None:
        return None
    if margin > Decimal("1"):
        raise ValueError(
            f"gross_margin {value!r} is ambiguous: pass a fraction such as 0.35, or a percent "
            "with an explicit % suffix such as 35%"
        )
    if margin <= 0:
        raise ValueError("gross_margin must be in (0, 1] as a fraction, or (0%, 100%] with a % suffix")
    return margin


def _validate_non_negative_decimal(value: Any, name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    try:
        num = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not num.is_finite() or num < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return num


def _read_bounded_text(source: str | Path, *, max_bytes: int = MAX_EXPORT_BYTES) -> str:
    """Read a regular CSV file safely within MAX_EXPORT_BYTES without TOCTOU/FIFO DoS."""
    path = Path(source)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise OSError("cannot open input file") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("input path must be a regular file")
        if st.st_size > max_bytes:
            raise ValueError(f"input exceeds {max_bytes} byte limit")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(max_bytes + 1)
    finally:
        os.close(fd)
    if len(raw) > max_bytes:
        raise ValueError(f"input exceeds {max_bytes} byte limit")
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeError as exc:
            raise ValueError("input is not valid UTF-16 text") from exc
    try:
        return raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise ValueError("input is not valid UTF-8 text") from exc


def _invalid_number(raw: Any, exc: InvalidOperation) -> ValueError:
    if isinstance(exc, AmbiguousNumberError):
        return ValueError(
            f"value {raw!r} is ambiguous: cannot infer the file's decimal separator "
            "(no cell shows whether ',' or '.' is the decimal mark); re-export with decimals shown"
        )
    return ValueError(f"invalid numeric value: {raw!r}")


def coerce_number(
    raw: Any,
    *,
    as_ratio: bool = False,
    allow_multiplier_pct: bool = False,
    field: str | None = None,
) -> Decimal | None:
    """Coerce formatted UI CSV numbers ($, ISO codes, commas, %, < 10%, > 90%, --) to Decimal."""

    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError("boolean value is not numeric")
    if isinstance(raw, (int, float, Decimal)):
        num = Decimal(str(raw))
        if not num.is_finite() or num < 0:
            raise ValueError(f"non-finite or negative numeric value: {raw!r}")
        return num
    text = str(raw).strip()
    if text.lower() in NULL_TOKENS:
        return None
    for sym in CURRENCY_SYMBOLS:
        text = text.replace(sym, "")
    cleaned = text.strip()
    if cleaned.startswith("<"):
        inner = cleaned[1:].strip()
        is_pct = inner.endswith("%")
        inner = inner[:-1].strip() if is_pct else inner
        try:
            val = _parse_locale_decimal(inner)
        except InvalidOperation as exc:
            raise _invalid_number(raw, exc) from exc
        if not val.is_finite() or val < 0:
            raise ValueError(f"non-finite or negative numeric value: {raw!r}")
        if is_pct and (as_ratio or allow_multiplier_pct):
            out = (val / Decimal("100")) - Decimal("0.0001")
            if out < Decimal("0"):
                out = Decimal("0")
            if as_ratio and out > Decimal("1"):
                out = Decimal("1")
            return out
        return val
    if cleaned.startswith(">"):
        inner = cleaned[1:].strip()
        is_pct = inner.endswith("%")
        inner = inner[:-1].strip() if is_pct else inner
        try:
            val = _parse_locale_decimal(inner)
        except InvalidOperation as exc:
            raise _invalid_number(raw, exc) from exc
        if not val.is_finite() or val < 0:
            raise ValueError(f"non-finite or negative numeric value: {raw!r}")
        if is_pct and (as_ratio or allow_multiplier_pct):
            out = (val / Decimal("100")) + Decimal("0.0001")
            if as_ratio:
                out = max(Decimal("0"), min(Decimal("1"), out))
            return out
        return val
    is_pct = cleaned.endswith("%")
    if is_pct:
        cleaned = cleaned[:-1].strip()
    if allow_multiplier_pct and cleaned.lower().endswith("x"):
        cleaned = cleaned[:-1].strip()
    prefix_match = ISO_PREFIX_RE.match(cleaned)
    if prefix_match and prefix_match.group(1).upper() in ISO_CURRENCY_CODES:
        cleaned = prefix_match.group(2).strip()
    else:
        suffix_match = ISO_SUFFIX_RE.match(cleaned)
        if suffix_match and suffix_match.group(2).upper() in ISO_CURRENCY_CODES:
            cleaned = suffix_match.group(1).strip()
    try:
        num = _parse_locale_decimal(cleaned)
    except InvalidOperation as exc:
        raise _invalid_number(raw, exc) from exc
    if not num.is_finite() or num < 0:
        raise ValueError(f"non-finite or negative numeric value: {raw!r}")
    if is_pct and (as_ratio or allow_multiplier_pct):
        return num / Decimal("100")
    if field in COUNT_FIELDS and NUMBER_CONVENTION.get() != "legacy" and num != num.to_integral_value():
        raise ValueError(
            f"{field} must be a whole number but reads as {num} from {raw!r}; "
            "the row is impossible or the file's number format was misread"
        )
    return num


def _is_total_row(values: Sequence[str], headers: Sequence[str] | None = None) -> bool:
    """Summary row only when a total marker sits in a dimension cell and every other
    dimension cell is empty or a placeholder (package parity)."""
    stripped_cells = [c.strip() for c in values]
    if not any(stripped_cells):
        return True
    if headers is not None:
        candidates = [i for i, h in enumerate(headers) if h and not _metric_column(h)]
        dims = [i for i in candidates if headers[i] not in CONTEXT_HEADER_NAMES]
    else:
        candidates = [
            i for i, c in enumerate(stripped_cells)
            if c and not NUMERIC_LIKE_RE.match(c.lower()) and c.upper() not in ISO_CURRENCY_CODES
            and c.lower() not in NULL_TOKENS
        ]
        dims = candidates
    for idx in candidates:
        if idx >= len(stripped_cells) or idx >= 5:
            continue
        cell = stripped_cells[idx]
        if not cell or TOTAL_MARKER_RE.fullmatch(cell.casefold()) is None:
            continue
        others = [stripped_cells[i] for i in dims if i != idx and i < len(stripped_cells)]
        if all(not c or c.lower() in NULL_TOKENS for c in others):
            return True
    return False


MONETARY_HEADER_TOKENS = (
    "cost", "spend", "spent", "cpc", "cpa", "cpm", "value", "revenue",
    "budget", "price", "amount", "bid", "roas",
)


def _header_currency(raw_headers: Sequence[str]) -> str | None:
    """First ISO code suffix on a money header, e.g. "Cost (EUR)" (package parity)."""
    for header in raw_headers:
        if not any(token in header.lower() for token in MONETARY_HEADER_TOKENS):
            continue
        match = CURRENCY_HEADER_RE.search(header)
        if match and match.group(1) in ISO_CURRENCY_CODES:
            return match.group(1)
    return None


def parse_ui_csv(text: str) -> tuple[list[str], list[dict[str, str]]]:
    headers, rows, _ = _parse_ui_csv_raw(text)
    return headers, rows


FOOTER_RE = re.compile(r"^(\u00a9|\(c\)\s*\d{4}|copyright\b)|all rights reserved", re.IGNORECASE)


def _is_footer_row(row: Sequence[str]) -> bool:
    """A lone copyright or rights notice under the data (Microsoft Advertising footer)."""

    non_empty = [cell.strip() for cell in row if cell.strip()]
    return len(non_empty) == 1 and FOOTER_RE.search(non_empty[0]) is not None


def _parse_ui_csv_raw(
    text: str, notes: list[str] | None = None
) -> tuple[list[str], list[dict[str, str]], list[str]]:
    """Strip leading UI banners, trailing Total rows and footers; return normalized headers and row dicts.

    When ``notes`` is given, a warning is appended if a row labeled only with a bare
    marker such as "Total" was dropped (package parity).
    """

    sample_lines: list[str] = []
    pos = 0
    while len(sample_lines) < 10 and pos < len(text):
        nl = text.find("\n", pos)
        if nl == -1:
            sample_lines.append(text[pos:].rstrip("\r"))
            break
        sample_lines.append(text[pos:nl].rstrip("\r"))
        pos = nl + 1
    delimiter = "\t" if any(line.count("\t") >= 2 for line in sample_lines) else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, skipinitialspace=True)
    headers: list[str] | None = None
    try:
        for idx, row in enumerate(reader):
            if idx >= 12:
                break
            non_empty = [c.strip() for c in row if c.strip()]
            if not non_empty:
                continue
            rejoined = ", ".join(non_empty) if delimiter == "," else " ".join(non_empty)
            if idx < 6 and DATE_BANNER_RE.search(rejoined):
                continue
            if len(row) >= 2 and len(non_empty) >= 2:
                raw_headers = [_sanitize_text(h) for h in row]
                headers = [_clean_header(h) for h in raw_headers]
                break
        if headers is None:
            raise ValueError("CSV does not contain a valid header row")
        if len(headers) > MAX_EXPORT_COLUMNS:
            raise ValueError(f"CSV exceeds {MAX_EXPORT_COLUMNS} column limit")
        rows: list[dict[str, str]] = []
        bare_totals: list[str] = []
        raw_scanned = 0
        max_raw_scan = MAX_EXPORT_ROWS + 10_000
        for raw_row in reader:
            raw_scanned += 1
            if raw_scanned > max_raw_scan:
                raise ValueError(f"CSV exceeds {MAX_EXPORT_ROWS} row limit")
            if not any(c.strip() for c in raw_row):
                continue
            if _is_footer_row(raw_row):
                continue
            if _is_total_row(raw_row, headers):
                labels = [c.strip() for c in raw_row if c.strip() and c.strip().casefold() in TOTAL_MARKERS]
                if labels:
                    bare_totals.append(labels[0])
                continue
            if len(rows) >= MAX_EXPORT_ROWS:
                raise ValueError(f"CSV exceeds {MAX_EXPORT_ROWS} row limit")
            record: dict[str, str] = {}
            for i, h in enumerate(headers):
                if h and h not in record:
                    record[h] = _sanitize_text(raw_row[i]) if i < len(raw_row) else ""
            rows.append(record)
    except csv.Error as exc:
        raise ValueError(f"cannot parse CSV: {exc}") from exc
    if notes is not None and bare_totals:
        labels = ", ".join(sorted({repr(label) for label in bare_totals}))
        notes.append(
            f"dropped {len(bare_totals)} row(s) labeled only {labels} as summary rows; if a real search term "
            "or campaign has that exact name, it was excluded."
        )
    return headers, rows, raw_headers


def _pick(row: Mapping[str, str], keys: Sequence[str]) -> str | None:
    for key in keys:
        if key in row:
            return row[key]
    return None


def compute_math(
    *,
    spend: Decimal,
    impressions: Decimal | None = None,
    clicks: Decimal | None = None,
    conversions: Decimal | None = None,
    conversion_value: Decimal | None = None,
    business_revenue: Decimal | None = None,
    gross_margin: Decimal | None = None,
    customer_ltv: Decimal | None = None,
    new_customers: Decimal | None = None,
    conv_1d_view: Decimal | None = None,
    conv_7d_click: Decimal | None = None,
) -> dict[str, Any]:
    """Compute deterministic CPA, ROAS, CTR, CVR, CPC, CPM, MER, and view-through share."""

    spend = _validate_non_negative_decimal(spend, "spend")
    assert spend is not None
    impressions = _validate_non_negative_decimal(impressions, "impressions")
    clicks = _validate_non_negative_decimal(clicks, "clicks")
    conversions = _validate_non_negative_decimal(conversions, "conversions")
    conversion_value = _validate_non_negative_decimal(conversion_value, "conversion_value")
    business_revenue = _validate_non_negative_decimal(business_revenue, "business_revenue")
    gross_margin = parse_gross_margin(gross_margin)
    customer_ltv = _validate_non_negative_decimal(customer_ltv, "customer_ltv")
    new_customers = _validate_non_negative_decimal(new_customers, "new_customers")
    conv_1d_view = _validate_non_negative_decimal(conv_1d_view, "conv_1d_view")
    conv_7d_click = _validate_non_negative_decimal(conv_7d_click, "conv_7d_click")

    cpa = None if not conversions else spend / conversions
    roas = None if not spend or conversion_value is None else conversion_value / spend
    ctr = None if not impressions or clicks is None else clicks / impressions
    cvr = None if not clicks or conversions is None else conversions / clicks
    cpc = None if not clicks else spend / clicks
    cpm = None if not impressions else (spend / impressions) * Decimal("1000")
    break_even_roas = None
    if gross_margin is not None:
        break_even_roas = Decimal("1") / gross_margin
    cac = (spend / new_customers) if new_customers else cpa
    ltv_cac = (customer_ltv / cac) if (customer_ltv is not None and cac) else None

    out: dict[str, Any] = {
        "spend": _q(spend),
        "cpa": _q(cpa),
        "roas": _q(roas),
        "ctr": _q(ctr, "0.0001"),
        "ctr_pct": _q(None if ctr is None else ctr * Decimal("100")),
        "cvr": _q(cvr, "0.0001"),
        "cvr_pct": _q(None if cvr is None else cvr * Decimal("100")),
        "cpc": _q(cpc),
        "cpm": _q(cpm),
        "break_even_roas": _q(break_even_roas),
        "cac": _q(cac),
        "ltv_cac_ratio": _q(ltv_cac),
    }
    # Package parity: claude_ads_core reports these under math.unit_metrics.
    out["unit_metrics"] = dict(out)
    if business_revenue is not None:
        blended_mer = None if not spend else business_revenue / spend
        plat_rev = conversion_value
        overclaim_pct = (
            None
            if (plat_rev is None or business_revenue == 0)
            else ((plat_rev - business_revenue) / business_revenue) * Decimal("100")
        )
        out["mer_reconciliation"] = {
            "platform_revenue": _q(plat_rev),
            "business_revenue": _q(business_revenue),
            "platform_roas": _q(roas),
            "blended_mer": _q(blended_mer),
            "attribution_overclaim_pct": _q(overclaim_pct),
            "overclaim_flag": bool(overclaim_pct is not None and overclaim_pct > Decimal("20")),
            "ncac": _q(None if not new_customers else spend / new_customers),
        }
    if conv_1d_view is not None and conv_7d_click is not None:
        total = conv_1d_view + conv_7d_click
        view_share = None if total == 0 else (conv_1d_view / total) * Decimal("100")
        out["meta_attribution_inflation"] = {
            "conv_1d_view": _q(conv_1d_view),
            "conv_7d_click": _q(conv_7d_click),
            "total_conversions": _q(total),
            "view_through_share_pct": _q(view_share),
            "abstained": total < Decimal("30"),
            "flagged": bool(total >= Decimal("30") and view_share is not None and view_share >= Decimal("30")),
        }
    return out


def _norm_scope_name(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    cleaned = normalize_text(value).strip()
    return cleaned or None


MICROS = Decimal(1_000_000)


def _micros(value: Decimal) -> Any:
    scaled = value * MICROS
    return int(scaled) if scaled == scaled.to_integral_value() else scaled


def _from_micros(value: Any) -> Decimal:
    return (value if isinstance(value, Decimal) else Decimal(value)) / MICROS


def _row_conversions_unknown(row: Mapping[str, Any]) -> bool:
    """A row with delivery but no conversions value: conversions unknown, never zero."""
    if coerce_number(row.get("conversions")) is not None:
        return False
    spend = coerce_number(row.get("spend")) or Decimal("0")
    clicks = coerce_number(row.get("clicks")) or Decimal("0")
    return spend > 0 or clicks > 0


def _entity_key(entity_id: Any, entity_name: Any) -> str:
    """ID when present, else the name, so name-only campaigns stay apart."""
    if entity_id is not None and not isinstance(entity_id, bool) and str(entity_id).strip():
        return f"id:{str(entity_id).strip()}"
    name = _norm_scope_name(entity_name)
    return f"name:{name}" if name is not None else ""


def analyze_ngrams(rows: Sequence[Mapping[str, Any]], top_n: int = 15) -> dict[str, Any]:
    """Compute 1-gram, 2-gram, and 3-gram search-term waste aggregation (package parity)."""

    total_spend = total_clicks = total_impressions = total_conversions = total_conv_value = Decimal("0")
    zero_conv_spend = Decimal("0")
    aggregated: dict[tuple[str, str, str], dict[str, Any]] = {}
    conversions_known = True
    for row in rows:
        term = str(row.get("search_term") or "").strip()
        if not term:
            continue
        if _row_conversions_unknown(row):
            conversions_known = False
        camp_id = row.get("campaign_id")
        ag_id = row.get("ad_group_id")
        key = (
            term_key(term),
            _entity_key(camp_id, row.get("campaign_name")),
            _entity_key(ag_id, row.get("ad_group_name")),
        )
        entry = aggregated.get(key)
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
            aggregated[key] = entry
        else:
            if not entry.get("campaign_name") and row.get("campaign_name"):
                entry["campaign_name"] = row.get("campaign_name")
            if not entry.get("ad_group_name") and row.get("ad_group_name"):
                entry["ad_group_name"] = row.get("ad_group_name")
        entry["spend"] += coerce_number(row.get("spend")) or Decimal("0")
        entry["clicks"] += coerce_number(row.get("clicks"), field="clicks") or Decimal("0")
        entry["impressions"] += coerce_number(row.get("impressions"), field="impressions") or Decimal("0")
        entry["conversions"] += coerce_number(row.get("conversions")) or Decimal("0")
        entry["conversion_value"] += coerce_number(row.get("conversion_value")) or Decimal("0")

    # Compact buckets of exact integer micros (package parity, see claude_ads_core).
    grams_by_n: tuple[dict[str, list[Any]], ...] = ({}, {}, {})
    wasted_terms: list[dict[str, Any]] = []
    for entry in aggregated.values():
        term = entry["search_term"]
        spend, clicks, impr = entry["spend"], entry["clicks"], entry["impressions"]
        convs, conv_val = entry["conversions"], entry["conversion_value"]
        total_spend += spend
        total_clicks += clicks
        total_impressions += impr
        total_conversions += convs
        total_conv_value += conv_val
        is_zero_conv = conversions_known and convs == 0
        if is_zero_conv and spend > 0:
            zero_conv_spend += spend
            item: dict[str, Any] = {
                "search_term": term,
                "campaign_id": entry["campaign_id"],
                "spend": _q(spend),
                "clicks": _q(clicks),
                "impressions": _q(impr),
                "conversions": 0.0,
            }
            if entry.get("campaign_name"):
                item["campaign_name"] = entry["campaign_name"]
            if entry.get("ad_group_id") is not None:
                item["ad_group_id"] = entry["ad_group_id"]
            if entry.get("ad_group_name"):
                item["ad_group_name"] = entry["ad_group_name"]
            wasted_terms.append(item)
        values = (_micros(spend), _micros(clicks), _micros(impr), _micros(convs), _micros(conv_val))
        zero_m = values[0] if is_zero_conv else 0
        toks = _tokens(term)
        for n in (1, 2, 3):
            if len(toks) < n:
                continue
            grams = grams_by_n[n - 1]
            seen: set[str] = set()
            for idx in range(len(toks) - n + 1):
                gram = " ".join(toks[idx : idx + n])
                if gram in seen:
                    continue
                seen.add(gram)
                bucket = grams.get(gram)
                if bucket is None:
                    grams[gram] = [1, *values, zero_m]
                    continue
                bucket[0] += 1
                for pos in range(5):
                    bucket[pos + 1] += values[pos]
                bucket[6] += zero_m

    def _rank(item: tuple[int, str, list[Any]]) -> tuple[Any, ...]:
        n, gram, bucket = item
        return (-bucket[6], -bucket[1], n, gram)

    def _serialize(item: tuple[int, str, list[Any]]) -> dict[str, Any]:
        n, gram, b = item
        sp, cv, val = _from_micros(b[1]), _from_micros(b[4]), _from_micros(b[5])
        return {
            "n": n,
            "ngram": gram,
            "term_count": b[0],
            "spend": _q(sp),
            "clicks": _q(_from_micros(b[2])),
            "impressions": _q(_from_micros(b[3])),
            "conversions": _q(cv),
            "conversion_value": _q(val),
            "zero_conv_spend": _q(_from_micros(b[6])),
            "cpa": _q(None if cv == 0 else sp / cv),
            "roas": _q(None if sp == 0 else val / sp),
        }

    by_n = {
        f"{n}gram": [
            _serialize(item)
            for item in heapq.nsmallest(top_n, ((n, g, b) for g, b in grams_by_n[n - 1].items()), key=_rank)
        ]
        for n in (1, 2, 3)
    }
    top_wasted = heapq.nsmallest(
        top_n,
        ((n, g, b) for n in (1, 2, 3) for g, b in grams_by_n[n - 1].items() if b[6] > 0),
        key=_rank,
    )
    wasted_terms.sort(
        key=lambda item: (
            -(item["spend"] or 0.0),
            item["search_term"],
            str(item.get("campaign_id") or ""),
            str(item.get("ad_group_id") or ""),
        )
    )
    share = None if total_spend == 0 else (zero_conv_spend / total_spend) * Decimal("100")
    return {
        "term_count": len(aggregated),
        "conversions_known": conversions_known,
        "total_spend": _q(total_spend),
        "total_clicks": _q(total_clicks),
        "total_impressions": _q(total_impressions),
        "total_conversions": _q(total_conversions) if conversions_known else None,
        "total_conversion_value": _q(total_conv_value),
        "zero_conversion_spend": _q(zero_conv_spend) if conversions_known else None,
        "zero_conversion_spend_share_pct": _q(share) if conversions_known else None,
        "top_wasted_terms": wasted_terms[:top_n],
        "ngrams": by_n,
        "top_wasted_ngrams": [_serialize(item) for item in top_wasted],
    }


def analyze_budget_triage(campaigns: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Classify Budget vs Rank IS constraints and post-Aug-17-2026 loose-target risk."""

    out: list[dict[str, Any]] = []
    loose_alerts: list[dict[str, Any]] = []
    for camp in campaigns:
        status = str(camp.get("status") or "enabled").strip().lower()
        if status in INACTIVE_CAMPAIGN_STATUSES:
            continue
        spend = coerce_number(camp.get("spend")) or Decimal("0")
        convs = coerce_number(camp.get("conversions"))
        conv_val = coerce_number(camp.get("conversion_value"))
        lost_b = coerce_number(camp.get("is_lost_budget"), as_ratio=True)
        lost_r = coerce_number(camp.get("is_lost_rank"), as_ratio=True)
        tcpa = coerce_number(camp.get("target_cpa"))
        troas = coerce_number(camp.get("target_roas"), allow_multiplier_pct=True)
        if lost_b is None and lost_r is None:
            constraint = "unknown"
        else:
            lb, lr = lost_b or Decimal("0"), lost_r or Decimal("0")
            if lb >= Decimal("0.20") and lr >= Decimal("0.20"):
                constraint = "dual_limited"
            elif lb >= Decimal("0.20"):
                constraint = "budget_limited"
            elif lr >= Decimal("0.20"):
                constraint = "rank_limited"
            else:
                constraint = "healthy"
        actual_cpa = (spend / convs) if (convs and convs > 0 and spend > 0) else None
        actual_roas = (conv_val / spend) if (spend > 0 and conv_val and conv_val > 0) else None
        budget_flag = lost_b is not None and lost_b >= Decimal("0.10")
        cold = (tcpa is not None or troas is not None) and (convs is None or convs < Decimal("15"))
        loose = False
        if not cold and budget_flag:
            if tcpa is not None and actual_cpa is not None and tcpa > Decimal("1.25") * actual_cpa:
                loose = True
            if troas is not None and actual_roas is not None and troas < Decimal("0.80") * actual_roas:
                loose = True
        camp_id = str(camp.get("campaign_id") or camp.get("name") or "unknown")
        rec = {
            "campaign": camp.get("name") or camp.get("campaign_id"),
            "campaign_id": camp_id,
            "name": str(camp.get("name") or camp_id),
            "status": status,
            "constraint": constraint,
            "is_lost_budget": _q(lost_b, "0.0001"),
            "is_lost_rank": _q(lost_r, "0.0001"),
            "actual_cpa": _q(actual_cpa),
            "target_cpa": _q(tcpa),
            "actual_roas": _q(actual_roas),
            "target_roas": _q(troas),
            "loose_target_risk": loose,
        }
        out.append(rec)
        if loose:
            loose_alerts.append(rec)
    return {"campaigns": out, "loose_target_alerts": loose_alerts}


def analyze_shopping_products(
    products: Sequence[Mapping[str, Any]],
    *,
    bleeder_min_spend: Decimal = Decimal("20"),
    bleeder_min_clicks: Decimal = Decimal("10"),
    top_n: int = 15,
) -> dict[str, Any]:
    """Bucket Shopping SKUs into disapproved, zombie, bleeder, and top performers."""

    total_spend = total_impr = total_clicks = total_convs = total_val = Decimal("0")
    bleeder_spend = zero_conv_spend = Decimal("0")
    disapproved_skus: list[dict[str, Any]] = []
    zombie_skus: list[dict[str, Any]] = []
    bleeder_skus: list[dict[str, Any]] = []
    performers: list[dict[str, Any]] = []

    conversions_known = not any(_row_conversions_unknown(row) for row in products)
    aggregated: dict[str, dict[str, Any]] = {}
    for row in products:
        pid = str(row.get("product_id") or row.get("title") or "unknown").strip()
        title = str(row.get("title") or pid).strip()
        spend = coerce_number(row.get("spend")) or Decimal("0")
        impr = coerce_number(row.get("impressions")) or Decimal("0")
        clicks = coerce_number(row.get("clicks")) or Decimal("0")
        convs = coerce_number(row.get("conversions")) or Decimal("0")
        conv_val = coerce_number(row.get("conversion_value")) or Decimal("0")
        approval = str(row.get("approval_status") or "").strip().lower() or None
        row_disapproved = bool(
            approval
            and (
                approval in DISAPPROVED_STATUSES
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
                "price_competitiveness": row.get("price_competitiveness"),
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
            if entry["price_competitiveness"] is None and row.get("price_competitiveness") is not None:
                entry["price_competitiveness"] = row.get("price_competitiveness")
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
        is_disapproved = entry["is_disapproved"]

        total_spend += spend
        total_impr += impr
        total_clicks += clicks
        total_convs += convs
        total_val += conv_val

        summary = {
            "product_id": pid,
            "title": title,
            "approval_status": approval,
            "price_competitiveness": entry["price_competitiveness"],
            "impressions": _q(impr),
            "clicks": _q(clicks),
            "spend": _q(spend),
            "conversions": _q(convs),
            "conversion_value": _q(conv_val),
            "roas": _q(None if spend <= 0 else conv_val / spend),
            "cpa": _q(None if convs <= 0 else spend / convs),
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

    disapproved_skus.sort(key=lambda i: (-(i["spend"] or 0.0), i["product_id"]))
    zombie_skus.sort(key=lambda i: i["product_id"])
    bleeder_skus.sort(key=lambda i: (-(i["spend"] or 0.0), i["product_id"]))
    performers.sort(key=lambda i: (-(i["conversion_value"] or 0.0), -(i["conversions"] or 0.0), i["product_id"]))
    waste_share = None if total_spend == 0 else (bleeder_spend / total_spend) * Decimal("100")

    return {
        "product_count": len(aggregated),
        "total_spend": _q(total_spend),
        "total_impressions": _q(total_impr),
        "total_clicks": _q(total_clicks),
        "total_conversions": _q(total_convs),
        "total_conversion_value": _q(total_val),
        "disapproved_count": len(disapproved_skus),
        "zombie_count": len(zombie_skus),
        "bleeder_count": len(bleeder_skus),
        "bleeder_spend": _q(bleeder_spend),
        "bleeder_spend_share_pct": _q(waste_share),
        "waste_spend_share_pct": _q(waste_share),
        "conversions_known": conversions_known,
        "zero_conversion_spend": _q(zero_conv_spend) if conversions_known else None,
        "disapproved_skus": disapproved_skus,
        "zombie_skus": zombie_skus,
        "bleeder_skus": bleeder_skus,
        "top_performers": performers[:top_n],
    }


def _normalize_pmax_channel(raw: Any) -> str:
    cleaned = re.sub(r"\s+", " ", str(raw or "UNKNOWN").strip().lower())
    return PMAX_CHANNEL_ALIASES.get(cleaned, cleaned.upper().replace(" ", "_"))


def analyze_pmax_channels(
    pmax_channels: Sequence[Mapping[str, Any]],
    *,
    bleed_share_threshold_pct: Decimal = Decimal("25"),
) -> dict[str, Any]:
    """Compute PMax channel spend/ROAS/CPA mix, feed-only vs full-asset mode, and bleed alerts."""

    total_spend = total_convs = total_val = Decimal("0")
    by_channel: dict[str, dict[str, Decimal]] = {}
    by_campaign: dict[str, dict[str, Any]] = {}

    for row in pmax_channels:
        ch = _normalize_pmax_channel(row.get("channel"))
        camp_id = str(row.get("campaign_id") or row.get("campaign_name") or "pmax-campaign")
        camp_name = str(row.get("campaign_name") or camp_id)
        spend = coerce_number(row.get("spend")) or Decimal("0")
        impr = coerce_number(row.get("impressions")) or Decimal("0")
        clicks = coerce_number(row.get("clicks")) or Decimal("0")
        convs = coerce_number(row.get("conversions")) or Decimal("0")
        conv_val = coerce_number(row.get("conversion_value")) or Decimal("0")

        total_spend += spend
        total_convs += convs
        total_val += conv_val

        b = by_channel.setdefault(
            ch,
            {"spend": Decimal("0"), "impressions": Decimal("0"), "clicks": Decimal("0"), "conversions": Decimal("0"), "conversion_value": Decimal("0")},
        )
        b["spend"] += spend
        b["impressions"] += impr
        b["clicks"] += clicks
        b["conversions"] += convs
        b["conversion_value"] += conv_val

        c = by_campaign.setdefault(
            camp_id,
            {"campaign_id": camp_id, "campaign_name": camp_name, "total_spend": Decimal("0"), "non_shopping_spend": Decimal("0"), "using_product_data": None, "using_video": None, "channels_seen": set()},
        )
        c["total_spend"] += spend
        c["channels_seen"].add(ch)
        if ch not in {"SHOPPING", "SEARCH"}:
            c["non_shopping_spend"] += spend
        upd = _parse_bool_flag(row.get("using_product_data"))
        if upd is not None:
            c["using_product_data"] = bool(c["using_product_data"] or upd)
        uvid = _parse_bool_flag(row.get("using_video"))
        if uvid is not None:
            c["using_video"] = bool(c["using_video"] or uvid)

    order_map = {name: idx for idx, name in enumerate(PMAX_CANONICAL_ORDER)}
    channel_rows = []
    for ch, m in sorted(by_channel.items(), key=lambda kv: (order_map.get(kv[0], 99), -kv[1]["spend"], kv[0])):
        sp, cv, val = m["spend"], m["conversions"], m["conversion_value"]
        channel_rows.append(
            {
                "channel": ch,
                "spend": _q(sp),
                "spend_share_pct": _q(None if total_spend == 0 else (sp / total_spend) * Decimal("100")),
                "impressions": _q(m["impressions"]),
                "clicks": _q(m["clicks"]),
                "conversions": _q(cv),
                "conversion_value": _q(val),
                "roas": _q(None if sp <= 0 else val / sp),
                "cpa": _q(None if cv <= 0 else sp / cv),
            }
        )

    campaigns_out = []
    for _, c in sorted(by_campaign.items()):
        non_shop_share = Decimal("0") if c["total_spend"] == 0 else (c["non_shopping_spend"] / c["total_spend"]) * Decimal("100")
        if c["using_product_data"] is True and c["using_video"] is False and non_shop_share < Decimal("5"):
            mode = "feed_only"
        elif c["using_video"] is True or non_shop_share >= Decimal("5"):
            mode = "full_asset"
        elif c["using_product_data"] is True and c["channels_seen"] <= {"SHOPPING", "SEARCH"}:
            mode = "feed_only"
        else:
            mode = "unknown"
        campaigns_out.append(
            {
                "campaign_id": c["campaign_id"],
                "campaign_name": c["campaign_name"],
                "asset_mode": mode,
                "using_product_data": c["using_product_data"],
                "using_video": c["using_video"],
                "total_spend": _q(c["total_spend"]),
                "channels": sorted(c["channels_seen"]),
            }
        )

    bleed_spend = sum((m["spend"] for ch, m in by_channel.items() if ch in PMAX_BLEED_CHANNELS), Decimal("0"))
    bleed_convs = sum((m["conversions"] for ch, m in by_channel.items() if ch in PMAX_BLEED_CHANNELS), Decimal("0"))
    bleed_val = sum((m["conversion_value"] for ch, m in by_channel.items() if ch in PMAX_BLEED_CHANNELS), Decimal("0"))
    core_spend = sum((m["spend"] for ch, m in by_channel.items() if ch in PMAX_CORE_CHANNELS), Decimal("0"))
    core_convs = sum((m["conversions"] for ch, m in by_channel.items() if ch in PMAX_CORE_CHANNELS), Decimal("0"))
    core_val = sum((m["conversion_value"] for ch, m in by_channel.items() if ch in PMAX_CORE_CHANNELS), Decimal("0"))

    bleed_share = None if total_spend == 0 else (bleed_spend / total_spend) * Decimal("100")
    bleed_roas = None if bleed_spend <= 0 else bleed_val / bleed_spend
    bleed_cpa = None if bleed_convs <= 0 else bleed_spend / bleed_convs
    core_roas = None if core_spend <= 0 else core_val / core_spend
    core_cpa = None if core_convs <= 0 else core_spend / core_convs

    bleed_flagged = False
    if bleed_share is not None and bleed_share >= bleed_share_threshold_pct:
        if bleed_convs == 0 and bleed_spend > 0:
            bleed_flagged = True
        elif core_roas is not None and core_roas > 0 and bleed_roas is not None and bleed_roas < core_roas * Decimal("0.5"):
            bleed_flagged = True
        elif core_cpa is not None and bleed_cpa is not None and bleed_cpa > core_cpa * Decimal("1.5"):
            bleed_flagged = True
        elif (core_roas is None or core_roas == 0) and core_cpa is None and bleed_roas is not None and bleed_roas < Decimal("1.0"):
            bleed_flagged = True

    return {
        "total_spend": _q(total_spend),
        "total_conversions": _q(total_convs),
        "total_conversion_value": _q(total_val),
        "channels": channel_rows,
        "campaigns": campaigns_out,
        "non_search_shopping_bleed": {
            "channels": sorted(PMAX_BLEED_CHANNELS),
            "spend": _q(bleed_spend),
            "spend_share_pct": _q(bleed_share),
            "conversions": _q(bleed_convs),
            "roas": _q(bleed_roas),
            "cpa": _q(bleed_cpa),
            "core_roas": _q(core_roas),
            "core_cpa": _q(core_cpa),
            "flagged": bleed_flagged,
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
    """Detect rolling 7d vs 28d creative fatigue and entity-ID spend concentration."""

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

        spend_7d = coerce_number(row.get("spend_7d")) or Decimal("0")
        impr_7d = coerce_number(row.get("impressions_7d"), field="impressions_7d")
        clicks_7d = coerce_number(row.get("clicks_7d"), field="clicks_7d")
        convs_7d = coerce_number(row.get("conversions_7d"))
        freq_7d = coerce_number(row.get("frequency_7d"))
        ctr_7d, ctr_28d = _normalize_ctr_pair(
            row.get("ctr_7d"),
            row.get("ctr_28d"),
            impr_7d,
            clicks_7d,
            unit_7d=row.get("ctr_7d_unit"),
            unit_28d=row.get("ctr_28d_unit"),
            impr_28d=coerce_number(row.get("impressions_28d")),
            clicks_28d=coerce_number(row.get("clicks_28d")),
        )
        cpa_7d = coerce_number(row.get("cpa_7d"))
        if cpa_7d is None and convs_7d and spend_7d > 0:
            cpa_7d = spend_7d / convs_7d

        spend_28d = coerce_number(row.get("spend_28d"))
        freq_28d = coerce_number(row.get("frequency_28d"))
        cpa_28d = coerce_number(row.get("cpa_28d"))

        basis_spend = spend_28d if spend_28d is not None else spend_7d
        entity_spend[entity] += basis_spend
        entity_creatives[entity].append(cid)
        total_entity_spend += basis_spend

        sufficient_volume = spend_7d >= min_spend_7d and (impr_7d is None or impr_7d >= min_impressions_7d)
        if sufficient_volume:
            evaluated_count += 1

        freq_rising = bool(freq_7d is not None and freq_28d is not None and freq_7d > freq_28d)
        ctr_drop_pct = None if (ctr_7d is None or ctr_28d is None or ctr_28d == 0) else ((ctr_28d - ctr_7d) / ctr_28d) * Decimal("100")
        cpa_inc_pct = None if (cpa_7d is None or cpa_28d is None or cpa_28d == 0) else ((cpa_7d - cpa_28d) / cpa_28d) * Decimal("100")
        is_fatigued = bool(
            sufficient_volume
            and freq_rising
            and (
                (ctr_drop_pct is not None and ctr_drop_pct >= ctr_decay_threshold_pct)
                or (cpa_inc_pct is not None and cpa_inc_pct >= cpa_spike_threshold_pct)
            )
        )
        item = {
            "creative_id": cid,
            "creative_name": cname,
            "entity_id": entity,
            "spend_7d": _q(spend_7d),
            "frequency_7d": _q(freq_7d),
            "frequency_28d": _q(freq_28d),
            "ctr_drop_pct": _q(ctr_drop_pct),
            "cpa_increase_pct": _q(cpa_inc_pct),
            "sufficient_volume": sufficient_volume,
            "fatigued": is_fatigued,
        }
        creatives_out.append(item)
        if is_fatigued:
            fatigued.append(item)

    ranked_entities = sorted(entity_spend.items(), key=lambda kv: (-kv[1], kv[0]))
    top_2_spend = sum((sp for _, sp in ranked_entities[:2]), Decimal("0"))
    top_2_share = None if total_entity_spend == 0 else (top_2_spend / total_entity_spend) * Decimal("100")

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
            "concentration_warning": bool(top_2_share is not None and top_2_share > concentration_threshold_pct),
            "entity_clusters": [
                {
                    "entity_id": ent,
                    "creative_count": len(entity_creatives[ent]),
                    "spend": _q(sp),
                    "spend_share_pct": _q(None if total_entity_spend == 0 else (sp / total_entity_spend) * Decimal("100")),
                }
                for ent, sp in ranked_entities
            ],
        },
    }


def diagnose_csv_text(
    text: str,
    *,
    business_revenue: Decimal | None = None,
    gross_margin: Decimal | None = None,
    customer_ltv: Decimal | None = None,
    new_customers: Decimal | None = None,
) -> dict[str, Any]:
    """Run portable diagnostics directly on a Google Ads or Meta UI CSV string.

    Fails closed like the package: conflicting currencies, mixed or ambiguous
    decimal conventions, and fractional counts raise ValueError. Keyword exports
    abstain instead of being misread as campaign reports.
    """

    strip_notes: list[str] = []
    headers, rows, raw_headers = _parse_ui_csv_raw(text, strip_notes)
    if not rows:
        raise ValueError("export must contain at least one data row after removing summary rows")
    rows, quality_warnings = _drop_duplicate_and_refund_rows(headers, rows)
    quality_warnings = strip_notes + quality_warnings
    convention = _infer_number_convention(headers, rows)
    token = NUMBER_CONVENTION.set(convention)
    try:
        quality_warnings.extend(_row_sanity_warnings(headers, rows))
        _check_currency_conflict(headers, rows, _header_currency(raw_headers))
        result = _diagnose_rows(
            headers,
            rows,
            business_revenue=business_revenue,
            gross_margin=gross_margin,
            customer_ltv=customer_ltv,
            new_customers=new_customers,
        )
    finally:
        NUMBER_CONVENTION.reset(token)
    quality_warnings.extend(n for n in result.pop("data_quality_warnings", []) if n not in quality_warnings)
    quality_warnings.extend(_conversion_notes(headers, result))
    if quality_warnings:
        result["data_quality_warnings"] = quality_warnings
    return result


def _conversion_notes(headers: Sequence[str], result: Mapping[str, Any]) -> list[str]:
    """Same conversion-column notes as the package for Google-style reports."""
    header_set = set(headers)
    if result.get("report_type") not in {"campaigns", "search_terms", "shopping_products", "pmax_channels"}:
        return []
    if any(h.startswith("amount spent") or h == "reporting starts" for h in header_set):
        return []
    conv_header = next((a for a in CONVERSION_ALIASES if a in header_set), None)
    if conv_header is None:
        return [
            "no recognized conversions column (Conversions, Conv., All conv., Conversions (by conv. time)); "
            "conversions are unknown, so zero-conversion waste, negative keywords, and bleeder calls are skipped."
        ]
    if conv_header not in ("conversions", "conv."):
        return [
            f"conversions taken from the {conv_header!r} column, which counts differently from Conversions; "
            "compare only with exports that use the same column."
        ]
    return []


def _numeric_body(cell: str) -> str | None:
    text = cell.strip()
    if text.lower() in NULL_TOKENS:
        return None
    for sym in CURRENCY_SYMBOLS:
        text = text.replace(sym, "")
    text = text.strip().lstrip("<>").strip()
    if text.endswith("%"):
        text = text[:-1].strip()
    if text[-1:] in {"x", "X"}:
        text = text[:-1].strip()
    prefix_match = ISO_PREFIX_RE.match(text)
    if prefix_match and prefix_match.group(1).upper() in ISO_CURRENCY_CODES:
        text = prefix_match.group(2).strip()
    else:
        suffix_match = ISO_SUFFIX_RE.match(text)
        if suffix_match and suffix_match.group(2).upper() in ISO_CURRENCY_CODES:
            text = suffix_match.group(1).strip()
    text = text.replace(" ", "")
    if re.fullmatch(r"\(?[+-]?[\d.,]+\)?", text) and any(ch.isdigit() for ch in text):
        return text
    return None


def _drop_duplicate_and_refund_rows(
    headers: Sequence[str],
    rows: Sequence[dict[str, str]],
) -> tuple[list[dict[str, str]], list[str]]:
    """Drop exact duplicate rows and negative-cost refund rows with warnings (package parity)."""
    warnings: list[str] = []
    seen: set[tuple[str, ...]] = set()
    duplicates: list[int] = []
    unique: list[tuple[int, dict[str, str]]] = []
    for number, row in enumerate(rows, start=1):
        key = tuple(v.strip() for v in row.values())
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
    cost_cols = [h for h in headers if h in COST_HEADERS]
    kept: list[dict[str, str]] = []
    for number, row in unique:
        refund_cell = None
        for col in cost_cols:
            body = _numeric_body(row.get(col, ""))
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
        raise ValueError(
            "export contains no delivery rows: every row has a negative (refund or adjustment) cost, "
            "and delivery costs must be non-negative"
        )
    return kept, warnings


def _metric_column(header: str) -> bool:
    return bool(set(re.findall(r"[a-z0-9]+", header)) & METRIC_HEADER_WORDS)


def _infer_number_convention(headers: Sequence[str], rows: Sequence[Mapping[str, str]]) -> str:
    """One decimal convention per file from unambiguous metric cells (package parity)."""
    votes: dict[str, tuple[int, str, str]] = {}
    columns = [(h, h in COUNT_HEADERS) for h in dict.fromkeys(headers) if h and _metric_column(h)]
    for number, row in enumerate(rows, start=1):
        for header, is_count in columns:
            cell = row.get(header)
            if cell is None:
                continue
            body = _numeric_body(cell)
            if body is None:
                continue
            style = _number_style(body.strip("()"))
            if style == "ambiguous" and is_count:
                style = "us" if "," in body else "eu"
            if style in CONVENTION_PATTERNS and style not in votes:
                votes[style] = (number, header, cell.strip())
        if len(votes) > 1:
            us_row, us_col, us_val = votes["us"]
            eu_row, eu_col, eu_val = votes["eu"]
            raise ValueError(
                "cannot infer the file's decimal separator: mixed number formats "
                f"(data row {us_row} {us_col!r} = {us_val!r} uses '.' as the decimal mark, "
                f"data row {eu_row} {eu_col!r} = {eu_val!r} uses ',')"
            )
    return next(iter(votes)) if votes else "unknown"


def _row_sanity_warnings(headers: Sequence[str], rows: Sequence[Mapping[str, str]]) -> list[str]:
    impr_col = next((h for h in IMPRESSION_HEADERS if h in headers), None)
    click_col = next((h for h in CLICK_HEADERS if h in headers), None)
    if impr_col is None or click_col is None:
        return []
    flagged: list[int] = []
    for number, row in enumerate(rows, start=1):
        impr = coerce_number(row.get(impr_col), field="impressions")
        clicks = coerce_number(row.get(click_col), field="clicks")
        if impr is not None and clicks is not None and clicks > impr:
            flagged.append(number)
    if not flagged:
        return []
    shown = ", ".join(str(n) for n in flagged[:10]) + (" ..." if len(flagged) > 10 else "")
    return [
        f"{len(flagged)} row(s) report clicks that exceed impressions (data rows {shown}); "
        "verify the export before acting on these rows."
    ]


def _check_currency_conflict(
    headers: Sequence[str],
    rows: Sequence[Mapping[str, str]],
    header_currency: str | None = None,
) -> None:
    """Fail closed on mixed currencies exactly like the package adapter."""
    currencies: set[str] = set()
    currency_cols = [h for h in headers if h in ("currency code", "currency", "account currency")]
    money_cols = [h for h in dict.fromkeys(headers) if h and _metric_column(h)]
    for row in rows:
        for col in currency_cols:
            value = (row.get(col) or "").strip()
            if re.fullmatch(r"[A-Za-z]{3}", value):
                currencies.add(value.upper())
        for col in money_cols:
            cell = (row.get(col) or "").strip()
            if not cell or cell.lower() in NULL_TOKENS:
                continue
            for sym, code in CURRENCY_SYMBOLS.items():
                if sym in cell:
                    currencies.add(code)
                    cell = cell.replace(sym, "")
                    break
            cell = cell.strip().lstrip("<>").rstrip("%xX").strip()
            prefix_match = ISO_PREFIX_RE.match(cell)
            suffix_match = ISO_SUFFIX_RE.match(cell)
            if prefix_match and prefix_match.group(1).upper() in ISO_CURRENCY_CODES:
                currencies.add(prefix_match.group(1).upper())
            elif suffix_match and suffix_match.group(2).upper() in ISO_CURRENCY_CODES:
                currencies.add(suffix_match.group(2).upper())
    markers = {c for c in currencies if c in CURRENCY_FAMILIES}
    explicit = currencies - markers
    if header_currency:
        # Same precedence as the package: a header code is explicit, like the
        # Currency code column, and must agree with every cell code and symbol.
        explicit.add(header_currency)
    if len(explicit) > 1:
        raise ValueError(f"export contains conflicting currencies: {', '.join(sorted(explicit))}")
    for marker in markers:
        if explicit and not explicit <= CURRENCY_FAMILIES[marker]:
            raise ValueError(
                f"export contains conflicting currencies: {', '.join(sorted(explicit))} and {marker!r} amounts"
            )
    if len(markers) > 1:
        raise ValueError("export contains conflicting currencies: '$' and '\u00a5' amounts")


def _pick_alias(row: Mapping[str, str], keys: Sequence[str]) -> tuple[str | None, str | None]:
    for key in keys:
        if key in row:
            return key, row[key]
    return None, None


def _ctr_unit(alias: str | None, value: str | None) -> str | None:
    """UI CTR columns ("ctr 28d") are percents even without "%"; snake_case is unknown."""
    if value is None or alias is None or value.strip().endswith("%"):
        return None
    return "percent" if " " in alias else None


def _diagnose_rows(
    headers: Sequence[str],
    rows: Sequence[dict[str, str]],
    *,
    business_revenue: Decimal | None,
    gross_margin: Decimal | None,
    customer_ltv: Decimal | None,
    new_customers: Decimal | None,
) -> dict[str, Any]:
    header_set = set(headers)

    has_7d = any(col in header_set for col in ("frequency 7d", "frequency_7d", "ctr 7d", "ctr_7d", "cpa 7d", "cpa_7d", "spend 7d", "spend_7d"))
    has_28d = any(col in header_set for col in ("frequency 28d", "frequency_28d", "ctr 28d", "ctr_28d", "cpa 28d", "cpa_28d", "spend 28d", "spend_28d"))
    if has_7d and has_28d:
        cw_rows = []
        for r in rows:
            ctr7_alias, ctr7 = _pick_alias(r, ("ctr 7d", "ctr_7d"))
            ctr28_alias, ctr28 = _pick_alias(r, ("ctr 28d", "ctr_28d"))
            cw_rows.append({
                "creative_id": _pick(r, ("creative id", "creative_id", "ad id", "ad_id", "ad name", "creative name")) or "",
                "creative_name": _pick(r, ("creative name", "creative_name", "ad name", "ad_name")) or "",
                "entity_id": _pick(r, ("entity id", "entity_id", "creative cluster", "concept id")),
                "spend_7d": _pick(r, ("spend 7d", "spend_7d", "amount spent 7d")),
                "impressions_7d": _pick(r, ("impressions 7d", "impressions_7d", "impr. 7d")),
                "clicks_7d": _pick(r, ("clicks 7d", "clicks_7d", "link clicks 7d")),
                "conversions_7d": _pick(r, ("conversions 7d", "conversions_7d", "purchases 7d")),
                "frequency_7d": _pick(r, ("frequency 7d", "frequency_7d")),
                "ctr_7d": ctr7,
                "ctr_7d_unit": _ctr_unit(ctr7_alias, ctr7),
                "cpa_7d": _pick(r, ("cpa 7d", "cpa_7d")),
                "spend_28d": _pick(r, ("spend 28d", "spend_28d", "amount spent 28d")),
                "frequency_28d": _pick(r, ("frequency 28d", "frequency_28d")),
                "ctr_28d": ctr28,
                "ctr_28d_unit": _ctr_unit(ctr28_alias, ctr28),
                "cpa_28d": _pick(r, ("cpa 28d", "cpa_28d")),
            })
        return {"report_type": "creative_fatigue", "meta_creative_fatigue": analyze_meta_creative_fatigue(cw_rows)}

    if any(col in header_set for col in ("product id", "item id", "offer id", "product_id")):
        prod_rows = [
            {
                "product_id": _pick(r, ("product id", "item id", "offer id", "product_id", "sku")) or "",
                "title": _pick(r, ("title", "product title", "item title")) or "",
                "impressions": _pick(r, ("impr.", "impressions")),
                "clicks": _pick(r, ("clicks",)),
                "spend": _pick(r, ("cost", "spend")),
                "conversions": _pick(r, CONVERSION_ALIASES),
                "conversion_value": _pick(r, CONVERSION_VALUE_ALIASES),
                "approval_status": _pick(r, ("approval status", "approval_status", "product status", "status")),
                "price_competitiveness": _pick(r, ("price competitiveness", "price_competitiveness", "benchmark price diff")),
            }
            for r in rows
        ]
        return {"report_type": "shopping_products", "shopping_products": analyze_shopping_products(prod_rows)}

    # Routing order mirrors the package: search terms, then keyword exports, then PMax.
    if "search term" in header_set:
        st_rows = []
        for r in rows:
            st_row: dict[str, Any] = {
                "search_term": _pick(r, ("search term",)) or "",
                "spend": _pick(r, ("cost", "spend")),
                "impressions": _pick(r, ("impr.", "impressions")),
                "clicks": _pick(r, ("clicks",)),
                "conversions": _pick(r, CONVERSION_ALIASES),
                "conversion_value": _pick(r, CONVERSION_VALUE_ALIASES),
            }
            # IDs and names stay in their own fields (never a name in *_id).
            for prefix, id_keys, name_keys in (
                ("campaign", ("campaign id",), ("campaign", "campaign name")),
                ("ad_group", ("ad group id",), ("ad group", "ad group name")),
            ):
                ident = _pick(r, id_keys)
                label = _pick(r, name_keys)
                if ident and ident.strip().lower() not in NULL_TOKENS:
                    st_row[f"{prefix}_id"] = ident.strip()
                if label and label.strip().lower() not in NULL_TOKENS:
                    st_row[f"{prefix}_name"] = label.strip()
            st_rows.append(st_row)
        return {"report_type": "search_terms", "search_term_ngrams": analyze_ngrams(st_rows)}

    has_neg_keyword_col = any(col in header_set for col in ("negative keyword", "negative keyword list"))
    has_keyword_col = any(col in header_set for col in ("keyword", "search keyword"))
    has_campaign_col = any(col in header_set for col in ("campaign", "campaign name", "campaign id"))
    if has_neg_keyword_col or (has_keyword_col and has_campaign_col):
        # The #75 self-blocking guard (polarity, scope, like-for-like IDs) lives only in
        # the package. Abstain rather than misread keyword rows as campaign spend.
        return {
            "report_type": "keywords",
            "keyword_self_blocking": {
                "abstained": True,
                "abstain_reason": (
                    "keyword exports are not evaluated by the portable script; run "
                    "`claude-ads-core diagnose` for the #75 positive/negative self-blocking check"
                ),
                "conflicts": [],
            },
        }

    is_explicit_pmax = any(col in header_set for col in ("pmax channel", "performance max channel"))
    has_pmax_signal = any(
        col in header_set
        for col in ("using product data", "using_product_data", "using video", "using_video")
    )
    has_campaign_only_cols = any(
        col in header_set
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
        "channel" in header_set
        and any(col in header_set for col in ("cost", "spend", "using product data", "using_product_data", "using video", "using_video"))
        and (has_pmax_signal or not has_campaign_only_cols)
    ):
        pm_rows = [
            {
                "campaign_id": _pick(r, ("campaign id", "campaign_id", "campaign", "campaign name")) or "pmax-campaign",
                "campaign_name": _pick(r, ("campaign name", "campaign_name", "campaign")) or "pmax-campaign",
                "channel": _pick(r, ("channel", "pmax channel", "performance max channel")) or "",
                "spend": _pick(r, ("cost", "spend")),
                "impressions": _pick(r, ("impr.", "impressions")),
                "clicks": _pick(r, ("clicks",)),
                "conversions": _pick(r, CONVERSION_ALIASES),
                "conversion_value": _pick(r, CONVERSION_VALUE_ALIASES),
                "using_product_data": _pick(r, ("using product data", "using_product_data", "product data")),
                "using_video": _pick(r, ("using video", "using_video", "video assets")),
            }
            for r in rows
        ]
        return {"report_type": "pmax_channels", "pmax_channels": analyze_pmax_channels(pm_rows)}

    spend_cols = [h for h in header_set if h in {"cost", "spend", "amount spent"} or h.startswith("amount spent")]
    has_campaign = any(c in header_set for c in ("campaign", "campaign name", "campaign id"))
    if not spend_cols or not has_campaign:
        raise ValueError("CSV missing required Campaign or Spend/Cost column")

    aggregated_campaigns: dict[Any, dict[str, Any]] = {}
    tot_spend = tot_impr = tot_clicks = tot_conv = tot_val = Decimal("0")
    tot_1dv = tot_7dc = Decimal("0")
    seen_impr = seen_clicks = seen_conv = seen_val = seen_1dv = seen_7dc = False
    meta_like = any(h.startswith("amount spent") or h == "reporting starts" for h in header_set)
    direct_conv = next((a for a in ("purchases", "website purchases", "conversions") if a in header_set), None)
    if not meta_like:
        direct_conv = next((a for a in CONVERSION_ALIASES if a in header_set), None)
    conv_unknown_keys: set[Any] = set()
    parser_notes: list[str] = []

    def _note(message: str) -> None:
        if message not in parser_notes:
            parser_notes.append(message)

    for r in rows:
        camp_name = _pick(r, ("campaign", "campaign name")) or ""
        id_raw = (_pick(r, ("campaign id",)) or "").strip()
        if id_raw.lower() in NULL_TOKENS:
            id_raw = ""
        camp_id = id_raw or camp_name
        if not camp_id or camp_id.lower() in NULL_TOKENS:
            continue
        status_val = (_pick(r, ("campaign state", "campaign status", "status")) or "enabled").strip().lower()
        if meta_like:
            status_val = (
                _pick(r, ("campaign delivery", "delivery status", "delivery", "campaign status", "status")) or "active"
            ).strip().lower()
        # Package parity: Google rows without an ID split by status; Meta rows key by name.
        camp_key: Any = id_raw if id_raw else (camp_name if meta_like else (camp_name, status_val))

        sp = coerce_number(_pick(r, spend_cols)) or Decimal("0")
        impr = coerce_number(_pick(r, ("impr.", "impressions")), field="impressions")
        cl = coerce_number(_pick(r, ("link clicks", "clicks (all)", "clicks")), field="clicks")
        cv = coerce_number(r.get(direct_conv)) if direct_conv is not None else None
        if direct_conv is not None and (cv is not None or not (meta_like and "results" in r)):
            pass
        elif direct_conv is not None:
            # Package parity: a blank Purchases cell must not hide a purchase-type Results value.
            indicator = (_pick(r, ("result indicator", "result type")) or "").strip().lower()
            if indicator and any(tag in indicator for tag in META_CONVERSION_INDICATORS):
                cv = coerce_number(r.get("results"))
                if cv is not None:
                    _note(
                        f"Meta conversions taken from Results ({indicator}) for rows with a blank "
                        f"{direct_conv.title()} cell."
                    )
        elif meta_like and "results" in r:
            indicator = (_pick(r, ("result indicator", "result type")) or "").strip().lower()
            if indicator and any(tag in indicator for tag in META_CONVERSION_INDICATORS):
                cv = coerce_number(r.get("results"))
            else:
                cv = None
                if sp > 0 or (r.get("results") or "").strip().lower() not in NULL_TOKENS:
                    conv_unknown_keys.add(camp_key)
                    reason = f"Result indicator {indicator!r} is not a conversion" if indicator else "no Result indicator column"
                    _note(
                        f"Meta Results not counted as conversions for some rows ({reason}); conversions for those "
                        "campaigns and the account total are unknown."
                    )
        else:
            cv = None
            if sp > 0 and meta_like:
                conv_unknown_keys.add(camp_key)
                _note("no Purchases, Conversions, or Results column: Meta conversions are unknown.")
        val = coerce_number(
            _pick(
                r,
                CONVERSION_VALUE_ALIASES
                + ("purchases conversion value", "website purchases conversion value", "results value"),
            )
        )
        v1d = coerce_number(_pick(r, ("1-day view", "purchases (1-day view)", "results (1-day view)", "conv_1d_view")))
        c7d = coerce_number(_pick(r, ("7-day click", "purchases (7-day click)", "results (7-day click)", "conv_7d_click")))
        tot_spend += sp
        if impr is not None:
            seen_impr = True
            tot_impr += impr
        if cl is not None:
            seen_clicks = True
            tot_clicks += cl
        if cv is not None:
            seen_conv = True
            tot_conv += cv
        if val is not None:
            seen_val = True
            tot_val += val
        if v1d is not None:
            seen_1dv = True
            tot_1dv += v1d
        if c7d is not None:
            seen_7dc = True
            tot_7dc += c7d

        entry = aggregated_campaigns.setdefault(
            camp_key,
            {
                "campaign_id": camp_id,
                "name": camp_name or camp_id,
                "status": status_val,
                "spend": Decimal("0"),
                "conversions": None,
                "conversion_value": None,
                "is_lost_budget": None,
                "is_lost_rank": None,
                "target_cpa": None,
                "target_roas": None,
                "_has_id": bool(id_raw),
                "_ratios": {},
                "_targets": {},
            },
        )
        entry["spend"] += sp
        if cv is not None:
            entry["conversions"] = (entry["conversions"] or Decimal("0")) + cv
        if val is not None:
            entry["conversion_value"] = (entry["conversion_value"] or Decimal("0")) + val

        lb = coerce_number(_pick(r, ("search lost is (budget)", "is_lost_budget")), as_ratio=True)
        lr = coerce_number(_pick(r, ("search lost is (rank)", "is_lost_rank")), as_ratio=True)
        tcpa = coerce_number(_pick(r, ("target cpa", "target_cpa")))
        troas = coerce_number(_pick(r, ("target roas", "target_roas")), allow_multiplier_pct=True)
        # Package parity: lost shares are weighted by ELIGIBLE impressions
        # (impressions / search impression share); share plus both lost shares is 100%.
        share = coerce_number(_pick(r, ("search impr. share", "search impression share")), as_ratio=True)
        if share is None and lb is not None and lr is not None:
            share = Decimal("1") - lb - lr
        eligible = impr / share if (impr is not None and share is not None and share > 0) else None
        for field, value in (("is_lost_budget", lb), ("is_lost_rank", lr)):
            if value is not None:
                entry["_ratios"].setdefault(field, []).append((value, eligible))
        for field, value in (("target_cpa", tcpa), ("target_roas", troas)):
            if value is not None:
                entry["_targets"].setdefault(field, set()).add(value)

    if not aggregated_campaigns:
        raise ValueError("CSV contained no valid campaign rows")
    for key in conv_unknown_keys:
        aggregated_campaigns[key]["conversions"] = None
    if conv_unknown_keys:
        seen_conv = False
    name_counts: dict[str, int] = {}
    for entry in aggregated_campaigns.values():
        if not entry["_has_id"]:
            name_counts[entry["campaign_id"]] = name_counts.get(entry["campaign_id"], 0) + 1
    for entry in aggregated_campaigns.values():
        if not entry.pop("_has_id") and name_counts.get(entry["campaign_id"], 0) > 1:
            entry["campaign_id"] = f"{entry['campaign_id']} ({entry['status']})"
        for field, observations in entry.pop("_ratios").items():
            values = [v for v, _ in observations]
            weights = [w for _, w in observations]
            if len(set(values)) == 1:
                entry[field] = values[0]
            elif all(w is not None for w in weights) and sum(weights) > 0:
                entry[field] = sum(v * w for v, w in observations) / sum(weights)
        for field, values in entry.pop("_targets").items():
            if len(values) == 1:
                entry[field] = next(iter(values))

    campaigns = sorted(aggregated_campaigns.values(), key=lambda c: (c["campaign_id"], c["status"]))
    result = {
        "report_type": "campaigns",
        "math": compute_math(
            spend=tot_spend,
            impressions=tot_impr if seen_impr else None,
            clicks=tot_clicks if seen_clicks else None,
            conversions=tot_conv if seen_conv else None,
            conversion_value=tot_val if seen_val else None,
            business_revenue=business_revenue,
            gross_margin=gross_margin,
            customer_ltv=customer_ltv,
            new_customers=new_customers,
            conv_1d_view=tot_1dv if seen_1dv else None,
            conv_7d_click=tot_7dc if seen_7dc else None,
        ),
        "budget_is_triage": analyze_budget_triage(campaigns),
    }
    if parser_notes:
        result["data_quality_warnings"] = parser_notes
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="diagnose_portable.py", description="Stdlib-only paid-media diagnostics")
    parser.add_argument("path", help="Path to Google Ads / Meta UI CSV file")
    parser.add_argument("--business-revenue")
    parser.add_argument("--gross-margin")
    parser.add_argument("--ltv")
    parser.add_argument("--new-customers")
    args = parser.parse_args(argv)
    try:
        business_revenue = _validate_non_negative_decimal(args.business_revenue, "business_revenue")
        gross_margin = parse_gross_margin(args.gross_margin)
        customer_ltv = _validate_non_negative_decimal(args.ltv, "ltv")
        new_customers = _validate_non_negative_decimal(args.new_customers, "new_customers")
        text = _read_bounded_text(args.path)
        result = diagnose_csv_text(
            text,
            business_revenue=business_revenue,
            gross_margin=gross_margin,
            customer_ltv=customer_ltv,
            new_customers=new_customers,
        )
    except (OSError, ValueError, InvalidOperation, csv.Error) as exc:
        print(
            json.dumps({"status": "invalid", "error": _sanitize_error_message(str(exc))}, sort_keys=True),
            file=sys.stderr,
        )
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
