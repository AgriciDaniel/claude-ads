"""Private child process entry point for PDF rendering.

``reporting._render_pdf_in_child`` starts this in a fresh ``python -I`` whose
environment adds the Homebrew library folders to DYLD_FALLBACK_LIBRARY_PATH on
macOS. It reads UTF-8 HTML from stdin, renders it with the same fail closed URL
fetcher as the in-process path, and writes only PDF bytes to stdout. Failures
are reported through exit codes, never through stdout.
"""

from __future__ import annotations

import importlib
import sys

from . import reporting


def main() -> int:
    limit = reporting._PDF_CHILD_MAX_BYTES
    payload = sys.stdin.buffer.read(limit + 1)
    if len(payload) > limit:
        return reporting._PDF_CHILD_EXIT_OVERSIZE
    try:
        source = payload.decode("utf-8")
    except UnicodeDecodeError:
        return reporting._PDF_CHILD_EXIT_RENDER_FAILED
    try:
        weasyprint = importlib.import_module("weasyprint")
    except (ImportError, OSError):
        return reporting._PDF_CHILD_EXIT_LIBRARY
    try:
        result = reporting._write_pdf(weasyprint, source)
    except reporting.ReportRenderError as exc:
        if str(exc) == reporting._URL_FETCH_DENIED:
            return reporting._PDF_CHILD_EXIT_FETCH_DENIED
        return reporting._PDF_CHILD_EXIT_RENDER_FAILED
    if len(result) > limit:
        return reporting._PDF_CHILD_EXIT_OVERSIZE
    sys.stdout.buffer.write(result)
    sys.stdout.buffer.flush()
    return 0
