"""Private child process entry point for PDF rendering.

``reporting._render_pdf_in_child`` starts this in a fresh ``python -I`` whose
environment adds the Homebrew library folders to DYLD_FALLBACK_LIBRARY_PATH on
macOS. It reads UTF-8 HTML from stdin, renders it with the same fail closed URL
fetcher as the in-process path, and writes only PDF bytes to stdout. Failures
are reported through exit codes, never through stdout.
"""

from __future__ import annotations

import os
import sys

from . import reporting


def _claim_stdout() -> int:
    """Keep the real stdout for the PDF and point fd 1 and sys.stdout at stderr.

    Anything a library prints, from Python or from C, then lands on stderr and
    can never corrupt the PDF bytes the parent reads from stdout.
    """

    sys.stdout.flush()
    pdf_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return pdf_fd


def main() -> int:
    pdf_fd = _claim_stdout()
    limit = reporting._PDF_CHILD_MAX_BYTES
    payload = sys.stdin.buffer.read(limit + 1)
    if len(payload) > limit:
        return reporting._PDF_CHILD_EXIT_OVERSIZE
    try:
        source = payload.decode("utf-8")
    except UnicodeDecodeError:
        return reporting._PDF_CHILD_EXIT_RENDER_FAILED
    try:
        weasyprint = reporting._import_weasyprint()
    except ImportError:
        return reporting._PDF_CHILD_EXIT_PACKAGE_MISSING
    except OSError:
        return reporting._PDF_CHILD_EXIT_LIBRARY
    try:
        result = reporting._write_pdf(weasyprint, source)
    except reporting.ReportRenderError as exc:
        if str(exc) == reporting._URL_FETCH_DENIED:
            return reporting._PDF_CHILD_EXIT_FETCH_DENIED
        return reporting._PDF_CHILD_EXIT_RENDER_FAILED
    if len(result) > limit:
        return reporting._PDF_CHILD_EXIT_OVERSIZE
    with os.fdopen(pdf_fd, "wb") as pdf_out:
        pdf_out.write(result)
    return 0
