"""Focused regression tests for fetch_page.py and capture_screenshot.py hardening."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "plugins" / "paid-ads" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import capture_screenshot  # noqa: E402
import fetch_page  # noqa: E402


class _FakeResponse:
    def __init__(
        self,
        *,
        status_code: int,
        url: str = "",
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ) -> None:
        self.status_code = status_code
        self.url = url
        self.headers = headers or {}
        self._body = body
        self.encoding = "utf-8"
        self.closed = False

    def iter_content(self, chunk_size: int = 65536):
        if self._body:
            yield self._body

    def close(self) -> None:
        self.closed = True


def test_fetch_page_normalizes_schemeless_url_and_resolves_relative_redirect(monkeypatch) -> None:
    seen_urls: list[str] = []

    def fake_guarded_request(_session, _method, url, **_kwargs):
        seen_urls.append(url)
        if len(seen_urls) == 1:
            return _FakeResponse(
                status_code=301,
                url="https://example.com/",
                headers={"Location": "/landing"},
            )
        return _FakeResponse(
            status_code=200,
            url="https://example.com/landing",
            headers={"Content-Type": "text/html"},
            body=b"<html><body>Landing OK</body></html>",
        )

    monkeypatch.setattr(fetch_page, "guarded_request", fake_guarded_request)

    result = fetch_page.fetch_page("example.com")
    assert result["error"] is None
    assert result["status_code"] == 200
    assert seen_urls == ["https://example.com", "https://example.com/landing"]
    assert result["url"] == "https://example.com/landing"
    assert result["redirect_chain"] == ["https://example.com/"]
    assert "Landing OK" in (result["content"] or "")


def test_fetch_page_uses_response_url_for_relative_path_redirect(monkeypatch) -> None:
    seen_urls: list[str] = []

    def fake_guarded_request(_session, _method, url, **_kwargs):
        seen_urls.append(url)
        if len(seen_urls) == 1:
            return _FakeResponse(
                status_code=302,
                url="https://example.com/campaigns/spring/index.html",
                headers={"Location": "offer.html"},
            )
        return _FakeResponse(
            status_code=200,
            url="https://example.com/campaigns/spring/offer.html",
            body=b"<html>ok</html>",
        )

    monkeypatch.setattr(fetch_page, "guarded_request", fake_guarded_request)

    result = fetch_page.fetch_page("example.com/start")
    assert result["error"] is None
    assert seen_urls == [
        "https://example.com/start",
        "https://example.com/campaigns/spring/offer.html",
    ]
    assert result["url"] == "https://example.com/campaigns/spring/offer.html"


def test_capture_screenshot_main_normalizes_schemeless_url_and_exits_on_failure(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("CLAUDE_ADS_OUTPUT_ROOT", str(tmp_path))
    recorded: list[tuple[str, str, str]] = []

    def fake_capture(url, output_path, *, viewport="desktop", **_kwargs):
        recorded.append((url, Path(output_path).name, viewport))
        if viewport == "tablet":
            return {
                "success": False,
                "error": "simulated viewport failure",
                "output_locator": None,
                "receipt_locator": None,
            }
        return {
            "success": True,
            "error": None,
            "output_locator": f"shots/{Path(output_path).name}",
            "receipt_locator": f"shots/{Path(output_path).name}.receipt.json",
        }

    monkeypatch.setattr(capture_screenshot, "capture_screenshot", fake_capture)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "capture_screenshot.py",
            "example.com/landing",
            "--output",
            "shots",
            "--all",
            "--allow-local-browser",
        ],
    )

    with pytest.raises(SystemExit) as exc:
        capture_screenshot.main()
    assert exc.value.code == 1
    assert recorded == [
        ("https://example.com/landing", "example_com_desktop.png", "desktop"),
        ("https://example.com/landing", "example_com_tablet.png", "tablet"),
        ("https://example.com/landing", "example_com_mobile.png", "mobile"),
    ]


def test_capture_screenshot_main_succeeds_for_schemeless_url_when_all_pass(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("CLAUDE_ADS_OUTPUT_ROOT", str(tmp_path))
    recorded: list[tuple[str, str]] = []

    def fake_capture(url, output_path, **_kwargs):
        recorded.append((url, Path(output_path).name))
        return {
            "success": True,
            "error": None,
            "output_locator": f"shots/{Path(output_path).name}",
            "receipt_locator": f"shots/{Path(output_path).name}.receipt.json",
        }

    monkeypatch.setattr(capture_screenshot, "capture_screenshot", fake_capture)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "capture_screenshot.py",
            "example.com/promo",
            "--output",
            "shots",
            "--viewport",
            "mobile",
            "--allow-local-browser",
        ],
    )

    capture_screenshot.main()
    assert recorded == [("https://example.com/promo", "example_com_mobile.png")]


def test_fetch_page_handles_unknown_charset_gracefully(monkeypatch) -> None:
    def fake_guarded_request(_session, _method, url, **_kwargs):
        resp = _FakeResponse(
            status_code=200,
            url=url,
            headers={"Content-Type": "text/html; charset=bogus-encoding-xyz"},
            body=b"<html><body>Fallback UTF-8</body></html>",
        )
        resp.encoding = "bogus-encoding-xyz"
        return resp

    monkeypatch.setattr(fetch_page, "guarded_request", fake_guarded_request)
    result = fetch_page.fetch_page("https://example.com/weird-charset")
    assert result["error"] is None
    assert result["status_code"] == 200
    assert "Fallback UTF-8" in (result["content"] or "")
