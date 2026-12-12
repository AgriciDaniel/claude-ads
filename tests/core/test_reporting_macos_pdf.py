"""macOS Homebrew library retry for PDF rendering (issue #105).

On macOS a Homebrew Pango/GLib in /opt/homebrew/lib is invisible to a running
Python because dyld reads DYLD_* only at process start. The renderer then
retries once in a child Python with DYLD_FALLBACK_LIBRARY_PATH extended. These
tests pin when that retry happens, the exact environment it uses, how child
failures map to errors, and that the child keeps the fail closed URL fetcher.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from claude_ads_core import reporting
from claude_ads_core.reporting import (
    PDFDependencyError,
    ReportRenderError,
    _render_pdf_layout,
)

BUNDLE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "reports" / "sanitized-report-bundle.json"
PACKAGE_PARENT = str(Path(reporting.__file__).resolve().parent.parent)
FAKE_PDF = b"%PDF-1.7\nfake\n"
REAL_IMPORT_MODULE = importlib.import_module


def _bundle() -> dict:
    return json.loads(BUNDLE_PATH.read_text(encoding="utf-8"))


def _failing_import(error: BaseException):
    def fake(name: str, *args, **kwargs):
        if name == "weasyprint":
            raise error
        return REAL_IMPORT_MODULE(name, *args, **kwargs)

    return fake


class _RunRecorder:
    def __init__(self, result=None, error: BaseException | None = None) -> None:
        self.calls: list[tuple[list[str], dict]] = []
        self.result = result
        self.error = error

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        if self.error is not None:
            raise self.error
        return self.result


def _completed(returncode: int, stdout: bytes = b"") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=None)


@pytest.fixture()
def macos_library_failure(monkeypatch: pytest.MonkeyPatch):
    """Simulate macOS where importing WeasyPrint fails with a dyld OSError."""

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        "claude_ads_core.reporting.importlib.import_module",
        _failing_import(OSError("cannot load library 'libgobject-2.0-0'")),
    )
    for name in ("DYLD_FALLBACK_LIBRARY_PATH", "HOMEBREW_PREFIX", reporting._PDF_CHILD_MARKER):
        monkeypatch.delenv(name, raising=False)
    existing: set[str] = {"/opt/homebrew/lib"}
    monkeypatch.setattr(reporting, "_directory_exists", lambda path: path in existing)
    recorder = _RunRecorder(result=_completed(0, FAKE_PDF))
    monkeypatch.setattr(reporting.subprocess, "run", recorder)
    return existing, recorder


def test_darwin_library_failure_retries_in_child_with_homebrew_dyld_path(monkeypatch, macos_library_failure):
    existing, recorder = macos_library_failure
    existing.update({"/brew/prefix/lib", "/opt/homebrew/lib"})
    monkeypatch.setenv("DYLD_FALLBACK_LIBRARY_PATH", "/custom/lib")
    monkeypatch.setenv("HOMEBREW_PREFIX", "/brew/prefix")

    assert _render_pdf_layout(_bundle()) == FAKE_PDF

    assert len(recorder.calls) == 1
    args, kwargs = recorder.calls[0]
    assert args == [sys.executable, "-I", "-c", reporting._PDF_CHILD_BOOTSTRAP, PACKAGE_PARENT]
    assert "claude_ads_core._pdf_render_child" in args[3]
    assert kwargs["env"]["DYLD_FALLBACK_LIBRARY_PATH"] == "/custom/lib:/brew/prefix/lib:/opt/homebrew/lib"
    assert kwargs["env"][reporting._PDF_CHILD_MARKER] == "1"
    assert kwargs["input"] == reporting._render_html_layout(_bundle()).encode("utf-8")
    assert kwargs["timeout"] == 120
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert kwargs["check"] is False
    assert not kwargs.get("shell")


def test_darwin_retry_without_existing_value_dedupes_and_keeps_order(monkeypatch, macos_library_failure):
    existing, recorder = macos_library_failure
    existing.update({"/opt/homebrew/lib", "/usr/local/lib"})
    monkeypatch.setenv("HOMEBREW_PREFIX", "/opt/homebrew")

    assert _render_pdf_layout(_bundle()) == FAKE_PDF
    env = recorder.calls[0][1]["env"]
    assert env["DYLD_FALLBACK_LIBRARY_PATH"] == "/opt/homebrew/lib:/usr/local/lib"


def test_darwin_does_not_retry_when_the_variable_would_not_change(monkeypatch, macos_library_failure):
    _existing, recorder = macos_library_failure
    monkeypatch.setenv("DYLD_FALLBACK_LIBRARY_PATH", "/opt/homebrew/lib")
    with pytest.raises(PDFDependencyError, match="brew install pango"):
        _render_pdf_layout(_bundle())
    assert recorder.calls == []


def test_darwin_does_not_retry_without_a_homebrew_library_folder(monkeypatch, macos_library_failure):
    existing, recorder = macos_library_failure
    existing.clear()
    with pytest.raises(PDFDependencyError) as caught:
        _render_pdf_layout(_bundle())
    message = str(caught.value)
    assert "native libraries (Pango/GLib) could not be loaded" in message
    assert "brew install pango" in message
    assert "DYLD_FALLBACK_LIBRARY_PATH" in message
    assert "optional 'weasyprint'" not in message
    assert recorder.calls == []


def test_darwin_does_not_retry_inside_a_render_child(monkeypatch, macos_library_failure):
    _existing, recorder = macos_library_failure
    monkeypatch.setenv(reporting._PDF_CHILD_MARKER, "1")
    with pytest.raises(PDFDependencyError, match="native libraries"):
        _render_pdf_layout(_bundle())
    assert recorder.calls == []


def test_darwin_import_error_does_not_retry_and_says_install_weasyprint(monkeypatch, macos_library_failure):
    _existing, recorder = macos_library_failure
    monkeypatch.setattr(
        "claude_ads_core.reporting.importlib.import_module",
        _failing_import(ModuleNotFoundError("No module named 'weasyprint'")),
    )
    with pytest.raises(PDFDependencyError, match="optional 'weasyprint'"):
        _render_pdf_layout(_bundle())
    assert recorder.calls == []


def test_linux_library_failure_does_not_retry(monkeypatch, macos_library_failure):
    _existing, recorder = macos_library_failure
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(PDFDependencyError) as caught:
        _render_pdf_layout(_bundle())
    message = str(caught.value)
    assert "native libraries (Pango/GLib) could not be loaded" in message
    assert "system package manager" in message
    assert "brew" not in message
    assert recorder.calls == []


@pytest.mark.parametrize(
    ("returncode", "stdout", "error_type", "pattern"),
    [
        (3, b"", PDFDependencyError, "native libraries \\(Pango/GLib\\) could not be loaded"),
        (4, b"", ReportRenderError, "URL fetching is disabled"),
        (5, b"", ReportRenderError, "PDF rendering failed in the renderer process"),
        (6, b"", ReportRenderError, "size limit"),
        (1, b"", ReportRenderError, "exited with status 1"),
        (0, b"", ReportRenderError, "invalid result"),
        (0, b"<html>not a pdf</html>", ReportRenderError, "invalid result"),
    ],
)
def test_child_failures_map_to_existing_error_types(
    macos_library_failure, returncode, stdout, error_type, pattern
):
    _existing, recorder = macos_library_failure
    recorder.result = _completed(returncode, stdout)
    with pytest.raises(error_type, match=pattern) as caught:
        _render_pdf_layout(_bundle())
    if error_type is ReportRenderError:
        assert not isinstance(caught.value, PDFDependencyError)
    assert len(recorder.calls) == 1


def test_child_oversize_output_is_rejected(monkeypatch, macos_library_failure):
    _existing, recorder = macos_library_failure
    monkeypatch.setattr(reporting, "_PDF_CHILD_MAX_BYTES", 32)
    monkeypatch.setattr(reporting, "_render_html_layout", lambda bundle: "<p>x</p>")
    recorder.result = _completed(0, b"%PDF-1.7\n" + b"0" * 64)
    with pytest.raises(ReportRenderError, match="size limit"):
        _render_pdf_layout(_bundle())


def test_child_timeout_maps_to_render_error(macos_library_failure):
    _existing, recorder = macos_library_failure
    recorder.error = subprocess.TimeoutExpired(cmd="python", timeout=120)
    with pytest.raises(ReportRenderError, match="timed out after 120 seconds") as caught:
        _render_pdf_layout(_bundle())
    assert not isinstance(caught.value, PDFDependencyError)


def test_child_spawn_failure_maps_to_render_error(macos_library_failure):
    _existing, recorder = macos_library_failure
    recorder.error = FileNotFoundError("python")
    with pytest.raises(ReportRenderError, match="could not be started"):
        _render_pdf_layout(_bundle())


# End-to-end: the real child entry point, driven exactly as the parent drives it.


def _run_real_child(html: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env[reporting._PDF_CHILD_MARKER] = "1"
    return subprocess.run(
        [sys.executable, "-I", "-c", reporting._PDF_CHILD_BOOTSTRAP, PACKAGE_PARENT],
        input=html.encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=120,
        check=False,
    )


def test_real_child_renders_html_from_stdin_to_pdf_on_stdout():
    pytest.importorskip("weasyprint")
    completed = _run_real_child(reporting._render_html_layout(_bundle()))
    assert completed.returncode == 0
    assert completed.stdout.startswith(b"%PDF-")
    assert len(completed.stdout) > 1_000


def test_real_child_still_denies_resource_fetches():
    pytest.importorskip("weasyprint")
    completed = _run_real_child('<html><body><img src="https://example.com/x.png" alt="x"></body></html>')
    assert completed.returncode == reporting._PDF_CHILD_EXIT_FETCH_DENIED
    assert completed.stdout == b""


def _force_real_child_path(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("weasyprint")
    monkeypatch.setattr(reporting, "_is_macos", lambda: True)
    monkeypatch.setattr(
        "claude_ads_core.reporting.importlib.import_module",
        _failing_import(OSError("cannot load library 'libgobject-2.0-0'")),
    )
    monkeypatch.delenv(reporting._PDF_CHILD_MARKER, raising=False)
    monkeypatch.delenv("DYLD_FALLBACK_LIBRARY_PATH", raising=False)
    monkeypatch.delenv("HOMEBREW_PREFIX", raising=False)
    monkeypatch.setattr(reporting, "_directory_exists", lambda path: path == "/opt/homebrew/lib")


def test_retry_path_renders_through_the_real_child(monkeypatch):
    _force_real_child_path(monkeypatch)
    rendered = _render_pdf_layout(_bundle())
    assert rendered.startswith(b"%PDF-")
    assert len(rendered) > 1_000


def test_retry_path_maps_a_denied_fetch_in_the_real_child(monkeypatch):
    _force_real_child_path(monkeypatch)
    monkeypatch.setattr(
        reporting,
        "_render_html_layout",
        lambda bundle: '<html><body><img src="https://example.com/x.png" alt="x"></body></html>',
    )
    with pytest.raises(ReportRenderError, match="URL fetching is disabled") as caught:
        _render_pdf_layout(_bundle())
    assert not isinstance(caught.value, PDFDependencyError)
