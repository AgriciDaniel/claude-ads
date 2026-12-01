"""Unified zero-dependency secret, credential, and PII redaction helpers.

Shared across reporting, cockpit display projection, and runtime CLI scripts so
redaction patterns stay in one place with no duplicate regex maintenance.

Every pattern here must stay linear on hostile input: no nested quantifiers,
key matches anchored at token starts, and value matching done only after a key
has been judged sensitive.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
INVISIBLE_UNICODE_RE = re.compile(
    r"[\x7f-\x9f؜​-‏‪-‮⁠-⁯﻿\U000e0000-\U000e007f]"
)
DISPLAY_CONTROL_CHARS_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f؜​-‏‪-‮⁠-⁯﻿\U000e0000-\U000e007f]"
)

EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}(?![\w.-])")
BEARER_RE = re.compile(r"(?i)\bbearer[ \t]+([A-Za-z0-9._~+/=-]+)")
BASIC_CREDENTIAL_RE = re.compile(r"(?i)\bbasic[ \t]+([A-Za-z0-9+/]{6,}={0,2})(?![A-Za-z0-9+/=])")
_PRIVATE_KEY_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_PRIVATE_KEY_END_RE = re.compile(r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----")

# Provider credential shapes. Each branch starts with a fixed literal prefix, so the
# scanner only attempts a match where a prefix appears.
_PROVIDER_TOKEN_ALTERNATION = (
    r"sk-[A-Za-z0-9_-]{20,}"  # OpenAI (sk-, sk-proj-) and Anthropic (sk-ant-)
    r"|(?:[sr]k_(?:live|test)_|whsec_|gh[pousr]_|AIza)[A-Za-z0-9._-]{8,}"  # Stripe, GitHub, Google API key
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{20,}"  # GitLab
    r"|npm_[A-Za-z0-9]{30,}"
    r"|shp(?:at|ss|ca|pa)_[A-Fa-f0-9]{24,}"  # Shopify
    r"|ya29\.[A-Za-z0-9._-]{10,}"  # Google OAuth access token
    r"|1//0[A-Za-z0-9_-]{20,}"  # Google OAuth refresh token
    r"|GOCSPX-[A-Za-z0-9_-]{10,}"  # Google OAuth client secret
    r"|r8_[A-Za-z0-9]{20,}"
    r"|gsk_[A-Za-z0-9]{20,}"  # Groq
    r"|Atz[ar]\|[A-Za-z0-9_+/=|-]{20,}"  # Amazon Ads (LWA) refresh and access tokens
    r"|EAA[A-Za-z0-9_-]{16,}"  # Meta / Facebook access tokens
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}"  # AWS access key id
    r"|xox[abeprs]-[A-Za-z0-9-]{10,}"  # Slack
    r"|xapp-[A-Za-z0-9-]{10,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"  # JWT
)
PROVIDER_API_KEY_RE = re.compile(r"(?<![\w-])(?:" + _PROVIDER_TOKEN_ALTERNATION + r")(?!\w)")
# Logs are stricter: short sk- / sk_ prefixed values are scrubbed too.
CLI_TOKEN_RE = re.compile(
    r"(?<![\w-])(?:sk[_-](?:live[_-])?[A-Za-z0-9._-]{8,}|"
    + _PROVIDER_TOKEN_ALTERNATION
    + r")(?!\w)"
)

# Key and value scanning for "key = value" / "key: value" / JSON style pairs.
# The key must start at a token boundary, so a failed attempt never rescans the
# same token; the value is matched only after the key is judged sensitive.
_ASSIGNMENT_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])([A-Za-z_][A-Za-z0-9_.\-]*)([\"']?)([ \t]*[:=][ \t]*)"
)
_PLAIN_VALUE_RE = re.compile(r"\"[^\"\r\n]*\"|'[^'\r\n]*'|[\"']?[^\s&;,\"'}\]]+")
# Header style credentials (Authorization, Cookie): the whole credential after the
# scheme must go, so take the rest of the line for "Header: value", and scheme plus
# credential for "key=value" query or form encodings.
_HEADER_COLON_VALUE_RE = re.compile(r"\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\r\n]+")
_HEADER_EQUALS_VALUE_RE = re.compile(
    r"\"[^\"\r\n]*\"|'[^'\r\n]*'"
    r"|[A-Za-z][A-Za-z0-9_-]*(?:[ \t]+|%20|\+)[^\s&\"'<>]+"
    r"|[^\s&\"'<>]+"
)

# Credentials carried inside URLs. Userinfo needs a colon so "https://host/@handle"
# and "user@example.com" style text are left alone; the scheme literal "://"
# anchors every attempt and no class can cross whitespace, "/" or "@".
URL_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{0,15}://)[^\s/@:?#\"'<>]*:[^\s/@?#\"'<>]*@")
# Incoming webhook URLs embed their secret in the path: the whole path is the credential.
WEBHOOK_URL_RE = re.compile(
    r"(?i)\b(https?://hooks\.slack\.com/(?:services|workflows|triggers)/)[A-Za-z0-9_/-]+"
    r"|\b(https?://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/(?:v\d{1,2}/)?webhooks/)[0-9]+/[A-Za-z0-9_-]+"
)
# URL encoded pairs such as "%3Fpassword%3Dvalue". A key starts at a token boundary
# or right after another percent escape; the value runs until an encoded "&"
# (%26), a raw separator, or whitespace.
_URL_ENCODED_KEY_RE = re.compile(
    r"(?:(?<=%[0-9A-Fa-f]{2})|(?<![A-Za-z0-9_.\-]))([A-Za-z_][A-Za-z0-9_.\-]*)%3[Dd]"
)
_URL_ENCODED_VALUE_RE = re.compile(r"(?:[^\s&%\"'<>]|%(?!26)[0-9A-Fa-f]{2})+")

_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_KEY_SPLIT_RE = re.compile(r"[^a-z0-9]+")

_SECRET_KEY_TOKENS = frozenset(
    {
        "token",
        "secret",
        "password",
        "passwd",
        "passphrase",
        "apikey",
        "accesstoken",
        "refreshtoken",
        "idtoken",
        "clientsecret",
        "developertoken",
        "privatekey",
        "sessionid",
        "credential",
        "credentials",
        "authorization",
        "jwt",
        "bearer",
    }
)
_SECRET_KEY_PAIRS = frozenset(
    {
        ("api", "key"),
        ("private", "key"),
        ("access", "key"),
        ("session", "id"),
    }
)
_PII_KEY_TOKENS = frozenset({"email", "phone"})
# Metric style compound keys (phone_calls, email_opt_in_rate, cookie_consent_rate)
# name counts and rates about a sensitive concept, never the sensitive value itself.
_METRIC_KEY_SUFFIXES = frozenset(
    {
        "calls",
        "rate",
        "rates",
        "count",
        "counts",
        "pct",
        "percent",
        "percentage",
        "share",
        "ratio",
        "clicks",
        "conversions",
        "impressions",
        "consent",
        "banner",
    }
)
# "cookie" is a credential only as the HTTP header or a session/auth cookie, not
# as the first word of a consent or banner metric.
_COOKIE_QUALIFIERS = frozenset({"set", "session", "auth", "http", "request", "response"})
_HEADER_KEY_TOKENS = frozenset({"authorization", "cookie"})
_CLI_EXTRA_WHOLE_KEYS = frozenset({"key", "code", "auth", "signature", "sig"})

SENSITIVE_HEADERS = frozenset(
    {
        "authorization",
        "cookie",
        "proxy-authorization",
        "set-cookie",
        "x-api-key",
        "x-auth-token",
    }
)

# Cockpit display helpers: paths and phone numbers.
# Require at least two segments for POSIX paths so slash commands (/ads,
# /ads-google) and spaced ratios (50 /100) are not redacted as paths.
PATH_TEXT_RE = re.compile(
    r'(?<!\w)(?:[A-Za-z]:[\\/][^\s<>"\']+|/+[^\s<>"\'/]+(?:/+[^\s<>"\'/]+)+/*)'
)
URL_TEXT_RE = re.compile(r'(?i)\bhttps?://[^\s<>"\']+')
PHONE_RE = re.compile(r"(?<!\w)(?:\d{4}-\d{2}-\d{2}(?!\d)|\+?\d[\d ()-]{7,}\d(?!\w))")


def _key_tokens(key: str) -> tuple[str, ...]:
    """Split a key name into lowercase words across camelCase, kebab, dotted, and snake."""

    spaced = _CAMEL_BOUNDARY_RE.sub("_", key)
    return tuple(part for part in _KEY_SPLIT_RE.split(spaced.lower()) if part)


def _is_metric_tokens(tokens: tuple[str, ...]) -> bool:
    return bool(tokens) and (tokens[-1] in _METRIC_KEY_SUFFIXES or tokens[-2:] == ("opt", "in"))


def _is_secret_tokens(tokens: tuple[str, ...]) -> bool:
    if not tokens or _is_metric_tokens(tokens):
        return False
    if tokens[-1] in ("cookie", "cookies") and (
        len(tokens) == 1 or tokens[-2] in _COOKIE_QUALIFIERS
    ):
        return True
    if any(token in _SECRET_KEY_TOKENS for token in tokens):
        return True
    if tokens[-1] == "auth":
        return True
    return any(pair in _SECRET_KEY_PAIRS for pair in zip(tokens, tokens[1:]))


def is_sensitive_key(key: str, *, include_pii: bool = True) -> bool:
    """Return True when a structured data key names a credential (or PII when asked).

    Key names are normalized first, so GoogleAdsDeveloperToken, developer-token,
    developer_token and DEVELOPER_TOKEN all match, while login-customer-id does not.
    """

    tokens = _key_tokens(key)
    if _is_secret_tokens(tokens):
        return True
    if not include_pii or _is_metric_tokens(tokens):
        return False
    return any(token in _PII_KEY_TOKENS for token in tokens)


def _redact_private_keys(value: str) -> str:
    """Linear-time PEM private key scrubber (handles closed and truncated blocks)."""
    if "-----BEGIN " not in value:
        return value
    pieces: list[str] = []
    pos = 0
    length = len(value)
    while pos < length:
        begin_match = _PRIVATE_KEY_BEGIN_RE.search(value, pos)
        if begin_match is None:
            pieces.append(value[pos:])
            break
        pieces.append(value[pos : begin_match.start()])
        pieces.append("[REDACTED PRIVATE KEY]")
        search_from = begin_match.end()
        next_begin = _PRIVATE_KEY_BEGIN_RE.search(value, search_from)
        next_begin_pos = next_begin.start() if next_begin is not None else length
        end_idx = value.find("-----END ", search_from, next_begin_pos)
        if end_idx != -1:
            end_match = _PRIVATE_KEY_END_RE.match(value, end_idx)
            if end_match is not None:
                pos = end_match.end()
                continue
        # Truncated PEM block: scrub up to blank line, next BEGIN header, or end of string.
        blank_idx = value.find("\n\n", search_from, next_begin_pos)
        pos = blank_idx if blank_idx != -1 else next_begin_pos
    return "".join(pieces)


# An ordinary word (optionally capitalized, hyphenated, with trailing punctuation),
# as opposed to a credential with digits, symbols, or mixed case.
_PROSE_WORD_RE = re.compile(r"[A-Za-z][a-z]*(?:-[a-z]+)*[.,;!?]?")


def _looks_like_prose(value: str, match: re.Match[str], raw: str) -> bool:
    """True for ad copy such as "Password: never forget" or "Our secret: hand-picked".

    Only an unquoted, ordinary word after a colon qualifies, and only when the
    sentence visibly continues after it or the key itself sits mid sentence.
    """

    if ":" not in match.group(3) or not _PROSE_WORD_RE.fullmatch(raw):
        return False
    end = match.end() + len(raw)
    continues = value[end : end + 1] in (" ", "\t") and value[end + 1 : end + 2].isalpha()
    start = match.start()
    mid_sentence = start >= 2 and value[start - 1] in " \t" and value[start - 2].isalpha()
    return continues or mid_sentence


def _redact_assignments(
    value: str,
    is_sensitive: Callable[[str, tuple[str, ...]], bool],
    render: Callable[[re.Match[str], tuple[str, ...], str], str],
    *,
    allow_prose: bool = False,
) -> str:
    """Scan key/value pairs once, left to right, replacing values of sensitive keys.

    A non sensitive key only advances past its separator, so a value that itself
    contains a sensitive pair (for example "note": "password=x") is still scanned.
    """

    if ":" not in value and "=" not in value:
        return value
    pieces: list[str] = []
    pos = 0
    length = len(value)
    while pos < length:
        match = _ASSIGNMENT_KEY_RE.search(value, pos)
        if match is None:
            break
        key = match.group(1)
        tokens = _key_tokens(key)
        if not is_sensitive(key, tokens):
            pieces.append(value[pos : match.end()])
            pos = match.end()
            continue
        if tokens[-1] == "auth" or any(token in _HEADER_KEY_TOKENS for token in tokens):
            value_re = _HEADER_COLON_VALUE_RE if ":" in match.group(3) else _HEADER_EQUALS_VALUE_RE
        else:
            value_re = _PLAIN_VALUE_RE
        value_match = value_re.match(value, match.end())
        if (
            value_match is None
            or not value_match.group(0).strip()
            or (
                allow_prose
                and value_re is _PLAIN_VALUE_RE
                and _looks_like_prose(value, match, value_match.group(0))
            )
        ):
            pieces.append(value[pos : match.end()])
            pos = match.end()
            continue
        pieces.append(value[pos : match.start()])
        pieces.append(render(match, tokens, value_match.group(0)))
        pos = value_match.end()
    pieces.append(value[pos:])
    return "".join(pieces)


def _redact_url_credentials(value: str) -> str:
    """Scrub URL userinfo passwords and incoming webhook secrets."""
    if "://" not in value:
        return value
    value = URL_USERINFO_RE.sub(lambda m: f"{m.group(1)}[REDACTED]@", value)
    return WEBHOOK_URL_RE.sub(lambda m: f"{m.group(1) or m.group(2)}[REDACTED]", value)


def _redact_url_encoded(
    value: str,
    is_sensitive: Callable[[str, tuple[str, ...]], bool],
    replacement: str,
) -> str:
    """Replace values of sensitive keys written as URL encoded pairs (key%3Dvalue)."""
    if "%3" not in value:
        return value
    pieces: list[str] = []
    pos = 0
    while True:
        match = _URL_ENCODED_KEY_RE.search(value, pos)
        if match is None:
            break
        key = match.group(1)
        if not is_sensitive(key, _key_tokens(key)):
            pieces.append(value[pos : match.end()])
            pos = match.end()
            continue
        value_match = _URL_ENCODED_VALUE_RE.match(value, match.end())
        pieces.append(value[pos : match.end()])
        if value_match is None:
            pos = match.end()
            continue
        pieces.append(replacement)
        pos = value_match.end()
    pieces.append(value[pos:])
    return "".join(pieces)


def _text_key_is_sensitive(key: str, tokens: tuple[str, ...]) -> bool:
    return _is_secret_tokens(tokens)


def _render_text_assignment(match: re.Match[str], tokens: tuple[str, ...], raw: str) -> str:
    quote = raw[0] if len(raw) >= 2 and raw[0] in "\"'" and raw[-1] == raw[0] else ""
    return f"{match.group(0)}{quote}[REDACTED]{quote}"


def _redact_bearer(match: re.Match[str]) -> str:
    token = match.group(1)
    # Real bearer credentials are long or carry digits or symbols; plain words such
    # as "bearer bonds" are left alone.
    if len(token) >= 16 or any(char.isdigit() or char in "._~+/=-" for char in token):
        return "Bearer [REDACTED]"
    return match.group(0)


def _looks_like_basic_credential(token: str) -> bool:
    try:
        decoded = base64.b64decode(token, validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return False
    return ":" in decoded and decoded.isprintable()


def _redact_basic(match: re.Match[str], replacement: str) -> str:
    return replacement if _looks_like_basic_credential(match.group(1)) else match.group(0)


def redact_text(value: str) -> str:
    """Redact credentials, tokens, private keys, invisible Unicode, and emails from report text."""
    value = CONTROL_CHARS_RE.sub("", value).replace("\r\n", "\n").replace("\r", "\n")
    value = INVISIBLE_UNICODE_RE.sub("", value)
    value = _redact_private_keys(value)
    value = _redact_url_credentials(value)
    value = _redact_assignments(
        value, _text_key_is_sensitive, _render_text_assignment, allow_prose=True
    )
    value = _redact_url_encoded(value, _text_key_is_sensitive, "[REDACTED]")
    value = BASIC_CREDENTIAL_RE.sub(lambda m: _redact_basic(m, "Basic [REDACTED]"), value)
    value = BEARER_RE.sub(_redact_bearer, value)
    value = PROVIDER_API_KEY_RE.sub("[REDACTED]", value)
    return EMAIL_RE.sub("[REDACTED EMAIL]", value)


def redact_value(value: Any, *, key: str | None = None) -> Any:
    """Recursively redact sensitive keys and string values in structured data."""
    if key is not None and is_sensitive_key(key):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {
            str(item_key): redact_value(item, key=str(item_key))
            for item_key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_paths(value: str) -> str:
    """Redact filesystem paths while leaving http and https URLs readable."""
    pieces: list[str] = []
    position = 0
    for url in URL_TEXT_RE.finditer(value):
        pieces.append(PATH_TEXT_RE.sub("[REDACTED PATH]", value[position:url.start()]))
        pieces.append(url[0])
        position = url.end()
    pieces.append(PATH_TEXT_RE.sub("[REDACTED PATH]", value[position:]))
    return "".join(pieces)


def redact_display_text(value: Any, *, max_length: int = 2048) -> str:
    """Sanitize arbitrary text for cockpit display surfaces."""
    text = DISPLAY_CONTROL_CHARS_RE.sub(" ", str(value))
    text = redact_text(text)
    text = redact_paths(text)
    text = PHONE_RE.sub(
        lambda m: "[REDACTED NUMBER]" if len(re.sub(r"\D", "", m[0])) >= 10 else m[0],
        text,
    )
    return text[:max_length]


# CLI/HTTP error and URL sanitization (used by runtime scripts). Output keeps the
# compact "name=***" form that log readers and existing tests expect.
CLI_BEARER_RE = re.compile(r"(?i)\bBearer\s+[^\s,;\"'}\]]+")


def _cli_key_is_sensitive(key: str, tokens: tuple[str, ...]) -> bool:
    if _is_secret_tokens(tokens):
        return True
    return key.lower() in _CLI_EXTRA_WHOLE_KEYS or (bool(tokens) and tokens[-1] == "signature")


def _render_cli_assignment(match: re.Match[str], tokens: tuple[str, ...], raw: str) -> str:
    name = match.group(1).lower().replace("-", "_")
    if "authorization" in tokens and raw.strip("\"' \t").lower().startswith("bearer"):
        return f"{name}=Bearer ***"
    return f"{name}=***"


def redact_sensitive_text(value: Any) -> str:
    """Return a log-safe string with common credentials and private keys removed."""
    text = _redact_private_keys(str(value))
    text = _redact_url_credentials(text)
    text = _redact_assignments(text, _cli_key_is_sensitive, _render_cli_assignment)
    text = _redact_url_encoded(text, _cli_key_is_sensitive, "***")
    text = BASIC_CREDENTIAL_RE.sub(lambda m: _redact_basic(m, "Basic ***"), text)
    text = CLI_BEARER_RE.sub(
        lambda m: m.group(0) if m.group(0).endswith("***") else "Bearer ***", text
    )
    return CLI_TOKEN_RE.sub("***", text)


# Backwards compatible names for importers of the previous module surface.
SECRET_ASSIGNMENT_RE = _ASSIGNMENT_KEY_RE
CLI_SENSITIVE_ASSIGNMENT_RE = _ASSIGNMENT_KEY_RE


def sanitize_error(err: Exception) -> str:
    """Strip potential API keys, tokens, and passwords from an exception message."""
    return redact_sensitive_text(err)


def sanitize_headers(headers: Any) -> dict[str, str]:
    """Return response/request headers with credential-bearing values removed."""
    sanitized: dict[str, str] = {}
    for name, value in dict(headers or {}).items():
        key = str(name)
        if key.lower() in SENSITIVE_HEADERS or is_sensitive_key(key, include_pii=False):
            sanitized[key] = "***"
        else:
            sanitized[key] = redact_sensitive_text(value)
    return sanitized


def sanitize_url(url: str) -> str:
    """Strip credentials from a URL string before logging to stdout or stderr."""
    parsed = urlparse(url)
    if parsed.username or parsed.password:
        netloc = parsed.hostname or ""
        try:
            if parsed.port:
                netloc = f"{netloc}:{parsed.port}"
        except ValueError:
            pass
        url = parsed._replace(netloc=netloc).geturl()
    return redact_sensitive_text(url)
