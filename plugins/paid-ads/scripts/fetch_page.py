#!/usr/bin/env python3
"""
Fetch a landing page for ad campaign quality analysis.

Usage:
    python fetch_page.py https://example.com/landing
    python fetch_page.py https://example.com/landing --output page.html
"""

import argparse
import sys
from urllib.parse import urljoin, urlparse

from url_utils import (
    artifact_locator,
    guarded_request,
    sanitize_error,
    sanitize_headers,
    sanitize_url,
    write_output_atomic,
)

try:
    import requests
except ImportError:
    print("Error: requests library required. Install with: pip install -r requirements.txt")
    sys.exit(1)


MAX_PAGE_BYTES = 10 * 1024 * 1024  # 10 MiB hard cap on fetched page body

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; ClaudeAds/3.0.0; +https://github.com/AgriciDaniel/claude-ads)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
}


def _read_bounded_body(response) -> str:
    """Read a streamed HTTP response body up to MAX_PAGE_BYTES and close it."""
    try:
        headers = getattr(response, "headers", {}) or {}
        content_length = headers.get("Content-Length") or headers.get("content-length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except (TypeError, ValueError):
                declared = None
            if declared is not None and declared > MAX_PAGE_BYTES:
                raise ValueError(
                    f"Page response exceeds maximum allowed size ({MAX_PAGE_BYTES} bytes)"
                )

        body = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            if not chunk:
                continue
            body.extend(chunk)
            if len(body) > MAX_PAGE_BYTES:
                raise ValueError(
                    f"Page response exceeds maximum allowed size ({MAX_PAGE_BYTES} bytes)"
                )
        encoding = getattr(response, "encoding", None) or "utf-8"
        if not isinstance(encoding, str):
            encoding = "utf-8"
        try:
            return body.decode(encoding, errors="replace")
        except LookupError:
            return body.decode("utf-8", errors="replace")
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()


def fetch_page(
    url: str,
    timeout: int = 30,
    follow_redirects: bool = True,
    max_redirects: int = 5,
) -> dict:
    """
    Fetch a landing page and return response details relevant to ad quality checks.

    Returns:
        Dictionary with url, status_code, content, headers, redirect_chain, error
    """
    current_url = url.strip() if isinstance(url, str) else url
    if isinstance(current_url, str) and current_url and not urlparse(current_url).scheme:
        current_url = f"https://{current_url}"

    result = {
        "url": sanitize_url(current_url) if isinstance(current_url, str) else "",
        "status_code": None,
        "content": None,
        "headers": {},
        "redirect_chain": [],
        "error": None,
    }

    try:
        session = requests.Session()
        # Ignore ambient HTTP(S)_PROXY settings. They can route validated
        # public URLs through an unexpected internal proxy and leak headers.
        session.trust_env = False
        redirect_chain = []
        response = None

        # Manual redirect loop with per-hop SSRF validation and DNS pinning
        # inside guarded_request (one DNS lookup per hop).
        for hop in range(max_redirects + 1):
            try:
                response = guarded_request(
                    session,
                    "GET",
                    current_url,
                    headers=DEFAULT_HEADERS,
                    timeout=timeout,
                    stream=True,
                )
            except ValueError as e:
                if hop > 0:
                    result["error"] = f"Blocked redirect: {sanitize_error(e)}"
                else:
                    result["error"] = sanitize_error(e)
                return result

            response_url = getattr(response, "url", None)
            if isinstance(response_url, str) and response_url:
                current_url = response_url

            if not follow_redirects or response.status_code not in (301, 302, 303, 307, 308):
                break

            location = response.headers.get("Location")
            if not location:
                break

            close = getattr(response, "close", None)
            if callable(close):
                close()
            next_url = urljoin(current_url, location)
            redirect_chain.append(current_url)
            current_url = next_url
        else:
            result["error"] = f"Too many redirects (max {max_redirects})"
            return result

        try:
            content = _read_bounded_body(response)
        except ValueError as e:
            result["error"] = sanitize_error(e)
            return result

        result["url"] = sanitize_url(current_url)
        result["status_code"] = response.status_code
        result["content"] = content
        result["headers"] = sanitize_headers(response.headers)
        result["redirect_chain"] = [sanitize_url(item) for item in redirect_chain]

    except requests.exceptions.Timeout:
        result["error"] = f"Request timed out after {timeout} seconds"
    except requests.exceptions.SSLError as e:
        result["error"] = f"SSL error: {sanitize_error(e)}"
    except requests.exceptions.ConnectionError as e:
        result["error"] = f"Connection error: {sanitize_error(e)}"
    except requests.exceptions.RequestException as e:
        result["error"] = f"Request failed: {sanitize_error(e)}"

    return result


def main():
    parser = argparse.ArgumentParser(description="Fetch a landing page for ad quality analysis")
    parser.add_argument("url", help="URL to fetch")
    parser.add_argument("--output", "-o", help="Output file path")
    parser.add_argument("--timeout", "-t", type=int, default=30, help="Timeout in seconds")
    parser.add_argument("--no-redirects", action="store_true", help="Don't follow redirects")

    args = parser.parse_args()

    result = fetch_page(
        args.url,
        timeout=args.timeout,
        follow_redirects=not args.no_redirects,
    )

    if result["error"]:
        print(f"Error: {result['error']}", file=sys.stderr)
        sys.exit(1)

    if args.output:
        try:
            output_path = write_output_atomic(args.output, result["content"])
        except (OSError, ValueError) as exc:
            print(f"Error: {sanitize_error(exc)}", file=sys.stderr)
            sys.exit(1)
        print(f"Saved to {artifact_locator(output_path)}")
    else:
        print(result["content"])

    print(f"\nURL: {sanitize_url(result['url'])}", file=sys.stderr)
    print(f"Status: {result['status_code']}", file=sys.stderr)
    if result["redirect_chain"]:
        sanitized_chain = [sanitize_url(u) for u in result["redirect_chain"]]
        print(f"Redirects: {' -> '.join(sanitized_chain)}", file=sys.stderr)


if __name__ == "__main__":
    main()
