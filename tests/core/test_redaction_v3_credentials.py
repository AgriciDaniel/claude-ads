"""Regression tests for v3 credential redaction coverage.

Assume adversarial or careless content reaches the redaction layer: provider
error bodies, pasted configs, HTTP headers, and structured API payloads. Every
synthetic secret below is assembled by concatenation so the release audit, which
scans the tests tree for secret shaped literals, never sees a whole token.
"""

from __future__ import annotations

import base64
import time

import pytest

from claude_ads_core.redaction import (
    redact_display_text,
    redact_sensitive_text,
    redact_text,
    redact_value,
)

BODY = "Q7xK2mN9pL4vR8tW1zY6bC3dF5gH0jS"  # 31 chars, no secret prefix on its own

SYNTHETIC_TOKENS = {
    "google_oauth_access": "ya29" + "." + "a0AfH6SM" + BODY,
    "google_refresh": "1//0" + "4gXk" + BODY,
    "google_client_secret": "GOCSPX" + "-" + BODY[:28],
    "gitlab_pat": "glpat" + "-" + BODY[:20],
    "npm": "npm" + "_" + BODY + "abcde",
    "shopify_access": "shpat" + "_" + "0123456789abcdef0123456789abcdef",
    "shopify_shared_secret": "shpss" + "_" + "fedcba9876543210fedcba9876543210",
    "stripe_test_secret": "sk" + "_test_" + BODY,
    "stripe_live_secret": "sk" + "_live_" + BODY,
    "stripe_restricted_live": "rk" + "_live_" + BODY,
    "stripe_restricted_test": "rk" + "_test_" + BODY,
    "stripe_webhook": "whsec" + "_" + BODY,
    "aws_access_key_id": "AKIA" + "IOSFODNN7EXAMPLE",
    "github_classic": "ghp" + "_" + BODY + "abcde",
    "github_oauth": "gho" + "_" + BODY + "abcde",
    "github_fine_grained": "github" + "_pat_" + "11ABCDEFG0" + BODY,
    "slack_bot": "xox" + "b-" + "1234567890-" + BODY,
    "openai": "sk" + "-proj-" + BODY,
    "anthropic": "sk" + "-ant-api03-" + BODY,
    "meta_long_lived": "EAA" + "BwzLixnjYBO" + BODY,
    "jwt": "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxMjM0In0" + "." + "dBjftJeZ4CVPmB92K27uhbUJU1p1r",
}


@pytest.mark.parametrize("name", sorted(SYNTHETIC_TOKENS))
def test_bare_provider_tokens_are_redacted_in_prose(name: str) -> None:
    token = SYNTHETIC_TOKENS[name]
    text = f"Provider said: credential {token} was rejected."
    for redactor in (redact_text, redact_display_text, redact_sensitive_text):
        out = redactor(text)
        assert token not in out, (name, redactor.__name__, out)
        # No meaningful tail of the secret survives either.
        assert token[-12:] not in out, (name, redactor.__name__, out)
        assert "was rejected." in out


@pytest.mark.parametrize(
    "key",
    [
        "access_token",
        "accessToken",
        "refresh_token",
        "refreshToken",
        "client_secret",
        "clientSecret",
        "developer_token",
        "developer-token",
        "GoogleAdsDeveloperToken",
        "bearerToken",
        "aws_secret_access_key",
        "x-api-key",
        "apiKey",
        "password",
        "TIKTOK_ACCESS_TOKEN",
        "linkedin.access_token",
    ],
)
def test_key_value_text_forms_are_redacted(key: str) -> None:
    secret = "v4lue" + "Q7xK2mN9pL4"
    for template in ("{k}={v}&next=1", "{k}: {v}", '"{k}": "{v}"', "'{k}': '{v}'"):
        text = template.format(k=key, v=secret)
        out = redact_text(text)
        assert secret not in out, (template, out)
        assert "[REDACTED]" in out
        cli = redact_sensitive_text(text)
        assert secret not in cli, (template, cli)


@pytest.mark.parametrize("scheme", ["Basic", "Bearer", "Token", "Digest", "AWS4-HMAC-SHA256", "Custom"])
def test_authorization_header_redacts_whole_credential_for_any_scheme(scheme: str) -> None:
    credential = base64.b64encode(b"user" + b":" + b"pass-Q7xK2").decode()
    for text in (
        f"Authorization: {scheme} {credential}",
        f"authorization={scheme} {credential}&x=1",
        f"Proxy-Authorization: {scheme} {credential}",
        f'{{"Authorization": "{scheme} {credential}"}}',
    ):
        for redactor in (redact_text, redact_display_text, redact_sensitive_text):
            out = redactor(text)
            assert credential not in out, (redactor.__name__, out)
            assert credential[:8] not in out, (redactor.__name__, out)


def test_basic_header_exact_regression() -> None:
    raw = "Authorization: Basic " + "dXNlcjpwYXNz"
    out = redact_text(raw)
    assert "dXNlcjpwYXNz" not in out
    assert out == "Authorization: [REDACTED]"


def test_digest_header_with_parameters_is_fully_redacted() -> None:
    raw = 'Authorization: Digest username="ann", response="6629fae49393a053", nonce="abc"'
    out = redact_text(raw)
    assert "6629fae49393a053" not in out
    assert "ann" not in out


def test_standalone_basic_credential_is_redacted_but_basic_word_is_not() -> None:
    credential = base64.b64encode(b"admin" + b":" + b"hunter2-Q7x").decode()
    assert credential not in redact_text(f"sent Basic {credential} to proxy")
    plain = "Basic Search campaign and Basic Shopping budget"
    assert redact_text(plain) == plain


@pytest.mark.parametrize(
    "key",
    [
        "GoogleAdsDeveloperToken",
        "bearerToken",
        "clientSecret",
        "refreshToken",
        "accessToken",
        "developer_token",
        "developer-token",
        "DEVELOPER_TOKEN",
        "apiKey",
        "X-Api-Key",
        "privateKey",
        "aws_secret_access_key",
        "sessionId",
        "Set-Cookie",
        "contactEmail",
        "phoneNumber",
    ],
)
def test_redact_value_normalizes_key_names(key: str) -> None:
    secret = "opaque" + "Q7xK2mN9"
    assert redact_value({key: secret}) == {key: "[REDACTED]"}
    assert redact_value({"outer": [{key: {"nested": secret}}]}) == {"outer": [{key: "[REDACTED]"}]}


@pytest.mark.parametrize(
    "key",
    [
        "login-customer-id",
        "login_customer_id",
        "loginCustomerId",
        "customer_id",
        "campaign_name",
        "keyword",
        "keyword_text",
        "ad_group",
        "final_url",
        "input_tokens",
        "monkey",
        "turkey_campaign",
        "secretary_ads",
        "tokenizer",
    ],
)
def test_redact_value_keeps_non_secret_keys(key: str) -> None:
    assert redact_value({key: "1234567890"}) == {key: "1234567890"}


def test_no_false_positive_on_realistic_campaign_report_row() -> None:
    row = {
        "customer_id": "123-456-7890",
        "login-customer-id": "9876543210",
        "campaign_name": "Brand | Search | Exact | Token Rewards Q4",
        "ad_group": "Basic Plan Keywords",
        "keyword_text": "secret santa gifts for coworkers",
        "match_type": "PHRASE",
        "final_url": "https://shop.example.com/collections/gifts?utm_source=google&utm_campaign=q4_brand",
        "impressions": 18234,
        "clicks": 912,
        "cost_micros": 412330000,
        "conversions": 37.5,
        "ctr": "5.00%",
        "status": "ENABLED",
        "notes": "Bearer bonds theme tested; key=value pairs in UTM look fine; risk-assessment ok.",
        "headline": "Password Manager for Teams: Try Free",
        "description": "Skip the API key hassle. Developer tools, refresh token rotation, all built in.",
    }
    assert redact_value(row) == row
    for value in row.values():
        if isinstance(value, str):
            assert redact_text(value) == value, value


def test_redaction_stays_linear_on_adversarial_input() -> None:
    hostile = [
        "a" * 200_000,
        ("x=" * 100_000),
        ("Authorization: " + "B" * 200_000),
        ("ya29." + "." * 200_000),
        ("1//0" + "-" * 200_000),
        ("token" * 40_000) + "=",
        ("aB" * 100_000) + ":",
        ("eyJ" + "a" * 50_000 + ".") * 4,
        "Basic " + "A" * 200_000,
    ]
    for payload in hostile:
        start = time.perf_counter()
        redact_text(payload)
        redact_value({"accessToken" * 1000: payload})
        redact_sensitive_text(payload)
        assert time.perf_counter() - start < 2.0, payload[:40]


def test_secret_pair_nested_inside_non_secret_value_is_still_redacted() -> None:
    secret = "hunt" + "er2Q7xK2"
    for text in (
        '{"note": "password=' + secret + '"}',
        "comment='client_secret: " + secret + "'",
        "x=y=z=refreshToken=" + secret,
    ):
        assert secret not in redact_text(text), text
        assert secret not in redact_sensitive_text(text), text
