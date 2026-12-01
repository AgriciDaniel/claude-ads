"""Extra v3 redaction coverage: URL userinfo, webhook URLs, Groq and Google keys,
and URL encoded key=value secrets.

Synthetic secrets are assembled by concatenation so the release audit, which
scans the tests tree for secret shaped literals, never sees a whole token.
"""

from __future__ import annotations

import pytest

from claude_ads_core.redaction import redact_display_text, redact_sensitive_text, redact_text

BODY = "Q7xK2mN9pL4vR8tW1zY6bC3dF5gH0jS"

USERINFO_URL = "https://" + "admin" + ":" + "Hunter2" + "pw" + "@" + "db.example.com/path?x=1"
SLACK_HOOK = (
    "https://hooks.slack.com/services/" + "T0" + "1234ABC" + "/" + "B0" + "5678DEF" + "/" + BODY[:24]
)
DISCORD_HOOK = "https://discord.com/api/webhooks/" + "1234567890" + "12345678" + "/" + BODY + "_abc-XYZ"
DISCORDAPP_HOOK = "https://discordapp.com/api/webhooks/" + "98765432" + "10987654" + "/" + BODY
GROQ_KEY = "gsk" + "_" + BODY + "abcdefghij"
GOOGLE_KEY = "AI" + "za" + "Sy" + BODY[:33]


@pytest.mark.parametrize(
    "secret_text, secret_part",
    [
        (USERINFO_URL, "Hunter2" + "pw"),
        ("see " + SLACK_HOOK + " for alerts", BODY[:24]),
        ("hook: " + DISCORD_HOOK, BODY),
        (DISCORDAPP_HOOK, BODY),
        ("GROQ " + GROQ_KEY, GROQ_KEY),
        ("key " + GOOGLE_KEY, GOOGLE_KEY),
        ("https://example.com/login?next=%2Fhome%3Fpassword%3D" + "s3cr3t" + "Value", "s3cr3t" + "Value"),
        ("redirect=%3Ftoken%3D" + "abc123" + "XYZ%26page%3D2", "abc123" + "XYZ"),
        ("q=api_key%3d" + "lowerhex" + "99", "lowerhex" + "99"),
    ],
)
def test_redact_text_scrubs_extra_secret_shapes(secret_text: str, secret_part: str) -> None:
    for redactor in (redact_text, redact_display_text, redact_sensitive_text):
        out = redactor(secret_text)
        assert secret_part not in out, (redactor.__name__, out)


def test_userinfo_url_keeps_host_and_path() -> None:
    out = redact_text("connect to " + USERINFO_URL)
    assert "db.example.com/path?x=1" in out
    assert "admin" not in out


def test_url_encoded_redaction_keeps_neighbouring_parameters() -> None:
    out = redact_text("redirect=%3Ftoken%3D" + "abc123" + "XYZ%26page%3D2")
    assert "page%3D2" in out


@pytest.mark.parametrize(
    "benign",
    [
        "https://example.com/products?utm_source=google&utm_campaign=spring_sale",
        "https://hooks.slack.com/",
        "https://discord.com/invite/abcdef",
        "https://www.example.com/blog/how-to-write-ad-copy",
        "Visit https://shop.example.com:8443/cart today",
        "Save 20% on shoes. Free shipping over $50.",
        "Email the team at the address on file, user@ is not a credential",
        "https://example.com/search?q=gsk_ guide",
        "Our AIzawa product line launches today",
        "https://example.com/path%3Fref%3Dnewsletter",
        "Use @handle on https://twitter.com/@brand for support",
    ],
)
def test_benign_ad_text_and_urls_are_untouched(benign: str) -> None:
    assert redact_text(benign) == benign


# Reviewer round: false positives on real ad data and Amazon Ads tokens.

from claude_ads_core.redaction import is_sensitive_key, redact_value  # noqa: E402


@pytest.mark.parametrize(
    "metric_key",
    [
        "phone_calls",
        "email_opt_in_rate",
        "cookie_consent_rate",
        "cookie_banner",
        "phone_call_conversions",
        "email_clicks",
        "email_share",
        "cookie_count",
        "phone_pct",
        "email_opt_in",
        "cookie_consent",
    ],
)
def test_metric_like_keys_are_not_sensitive(metric_key: str) -> None:
    assert is_sensitive_key(metric_key) is False
    assert redact_value({metric_key: 42}) == {metric_key: 42}


@pytest.mark.parametrize(
    "secret_key",
    ["cookie", "Cookie", "set-cookie", "Set-Cookie", "session_cookie", "sessionCookie", "email", "phone", "api_key", "password", "refresh_token"],
)
def test_real_sensitive_keys_still_sensitive(secret_key: str) -> None:
    assert is_sensitive_key(secret_key) is True


@pytest.mark.parametrize(
    "prose",
    [
        "cookie_banner: present, CMP=OneTrust, server_side=yes",
        "Password: never forget your login again with our app",
        "Our secret: hand-picked beans roasted daily",
        "Our secret: hand-picked",
        "The secret: small batches and patience",
        "cookie_consent_rate: 0.42",
    ],
)
def test_ad_copy_and_metric_lines_are_not_redacted(prose: str) -> None:
    assert redact_text(prose) == prose


@pytest.mark.parametrize(
    "secret_text, secret_part",
    [
        ("password: " + "hunter2" + "xyz", "hunter2" + "xyz"),
        ("secret: " + "s3cr3t" + "Value99", "s3cr3t" + "Value99"),
        ("Password: " + "Tr0ub4dor" + "&3 is mine", "Tr0ub4dor"),
        ("Cookie: sid=" + "abc123" + "def; theme=dark", "abc123" + "def"),
        ("Set-Cookie: session=" + "zzz999" + "yyy; Path=/", "zzz999" + "yyy"),
        ("token: " + "ab12" + "CD34ef56", "ab12" + "CD34ef56"),
        ('password="' + "hello" + ' world"', "hello" + " world"),
        ("AMAZON " + "Atzr" + "|" + "IwEBI" + BODY + "-_x", "IwEBI" + BODY),
        ("Atza" + "|" + "IwEBI" + BODY + "abc", "IwEBI" + BODY),
    ],
)
def test_true_positives_still_redacted(secret_text: str, secret_part: str) -> None:
    for redactor in (redact_text, redact_sensitive_text):
        assert secret_part not in redactor(secret_text), redactor.__name__
