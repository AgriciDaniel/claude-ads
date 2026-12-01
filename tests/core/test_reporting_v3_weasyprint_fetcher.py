"""Real WeasyPrint 70.x regression tests for the fail closed PDF URL fetcher.

Adversarial report content may try to make the renderer read local files or reach
cloud metadata endpoints. These tests drive the installed WeasyPrint (skipped only
when it cannot be imported) and prove that no fetch reaches the network or the
filesystem and that the render fails closed with ReportRenderError.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from claude_ads_core import reporting
from claude_ads_core.reporting import ReportRenderError, _render_pdf_layout

weasyprint = pytest.importorskip("weasyprint")
weasyprint_urls = pytest.importorskip("weasyprint.urls")

BUNDLE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "reports" / "sanitized-report-bundle.json"

HOSTILE_HTML = (
    "<!doctype html><html><head><style>"
    "body { background: url(http://169.254.169.254/latest/meta-data/); }"
    "</style></head><body><p>hostile</p>"
    '<img src="file:///etc/hostname" alt="x">'
    "</body></html>"
)


def _bundle() -> dict:
    return json.loads(BUNDLE_PATH.read_text(encoding="utf-8"))


@pytest.fixture()
def fetch_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record any attempt to reach the network or WeasyPrint's real fetch path."""

    attempts: list[str] = []
    real_fetch = weasyprint_urls.URLFetcher.fetch

    def spy_fetch(self, url, headers=None):
        attempts.append(f"base-fetch:{url}")
        raise AssertionError("base URLFetcher.fetch must never run")

    def spy_connect(self, address, *args, **kwargs):
        attempts.append(f"connect:{address}")
        raise AssertionError("network connect attempted during PDF render")

    monkeypatch.setattr(weasyprint_urls.URLFetcher, "fetch", spy_fetch)
    monkeypatch.setattr(socket.socket, "connect", spy_connect)
    assert real_fetch is not spy_fetch
    return attempts


def test_real_weasyprint_denies_file_and_metadata_fetches(monkeypatch, fetch_spy):
    monkeypatch.setattr(reporting, "_render_html_layout", lambda bundle: HOSTILE_HTML)
    with pytest.raises(ReportRenderError) as caught:
        _render_pdf_layout(_bundle())
    message = str(caught.value)
    assert "URL fetching is disabled" in message
    assert "_fail_on_errors" not in message
    chain = []
    exc: BaseException | None = caught.value
    while exc is not None:
        chain.append(exc)
        exc = exc.__cause__ or exc.__context__
    assert not any(isinstance(item, AttributeError) for item in chain)
    assert fetch_spy == []


def test_real_weasyprint_fetcher_is_a_supported_url_fetcher():
    fetcher = reporting._build_deny_url_fetcher(weasyprint)
    assert isinstance(fetcher, weasyprint_urls.URLFetcher)
    for url in ("file:///etc/hostname", "http://169.254.169.254/", "data:text/plain,hi"):
        with pytest.raises(ReportRenderError, match="URL fetching is disabled"):
            fetcher.fetch(url)
        with pytest.raises(ReportRenderError, match="URL fetching is disabled"):
            fetcher(url)
    assert fetcher.attempted_urls == [
        "file:///etc/hostname",
        "file:///etc/hostname",
        "http://169.254.169.254/",
        "http://169.254.169.254/",
        "data:text/plain,hi",
        "data:text/plain,hi",
    ]


def test_real_weasyprint_plain_report_still_renders(fetch_spy):
    rendered = _render_pdf_layout(_bundle())
    assert rendered.startswith(b"%PDF-")
    assert len(rendered) > 1_000
    assert fetch_spy == []
