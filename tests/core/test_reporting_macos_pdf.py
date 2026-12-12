"""macOS Homebrew library retry for PDF rendering (issue #105).

On macOS a Homebrew Pango/GLib in /opt/homebrew/lib is invisible to a running
Python because dyld reads DYLD_* only at process start. The renderer then
retries once in a child Python with DYLD_FALLBACK_LIBRARY_PATH extended. These
tests pin when that retry happens, the exact environment it uses, how child
failures map to errors, and that the child keeps the fail closed URL fetcher.
"""

from __future__ import annotations

import importlib
import importlib.util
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
    assert args[:5] == [sys.executable, "-I", "-c", reporting._PDF_CHILD_BOOTSTRAP, PACKAGE_PARENT]
    # The parent's own absolute sys.path entries follow, never the empty entry or cwd.
    assert all(os.path.isabs(entry) for entry in args[5:])
    assert os.getcwd() not in args[5:]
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
    # A value built from scratch keeps dyld's default fallback folders at the end.
    assert env["DYLD_FALLBACK_LIBRARY_PATH"] == "/opt/homebrew/lib:/usr/local/lib:/usr/lib"


@pytest.mark.parametrize("prefix", ["relative/brew", "/brew:/evil", "/brew\0x"])
def test_darwin_ignores_an_unsafe_homebrew_prefix(monkeypatch, macos_library_failure, prefix):
    existing, recorder = macos_library_failure
    existing.update({"relative/brew/lib", "/brew:/evil/lib", "/brew\0x/lib"})
    monkeypatch.setattr(reporting.os, "environ", {**os.environ, "HOMEBREW_PREFIX": prefix})

    assert _render_pdf_layout(_bundle()) == FAKE_PDF
    env = recorder.calls[0][1]["env"]
    assert env["DYLD_FALLBACK_LIBRARY_PATH"] == "/opt/homebrew/lib:/usr/local/lib:/usr/lib"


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
        (7, b"", PDFDependencyError, "optional 'weasyprint' package"),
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


def _require_weasyprint() -> None:
    # find_spec, not importorskip: on macOS without the Homebrew library path the
    # import raises OSError, and these tests must still run there.
    if importlib.util.find_spec("weasyprint") is None:
        pytest.skip("WeasyPrint is not installed")


def _run_real_child(html: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    library_path = reporting._macos_retry_library_path()
    if library_path is not None:
        # Start the child the way the parent would on this Mac.
        env[reporting._DYLD_FALLBACK_VAR] = library_path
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
    _require_weasyprint()
    completed = _run_real_child(reporting._render_html_layout(_bundle()))
    assert completed.returncode == 0
    assert completed.stdout.startswith(b"%PDF-")
    assert len(completed.stdout) > 1_000


def test_real_child_still_denies_resource_fetches():
    _require_weasyprint()
    completed = _run_real_child('<html><body><img src="https://example.com/x.png" alt="x"></body></html>')
    assert completed.returncode == reporting._PDF_CHILD_EXIT_FETCH_DENIED
    assert completed.stdout == b""


def _force_real_child_path(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_weasyprint()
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


def test_weasyprint_import_output_never_reaches_stdout(monkeypatch, capsys):
    def noisy(name: str, *args, **kwargs):
        if name == "weasyprint":
            print("WeasyPrint could not import some external libraries.")
            raise OSError("cannot load library 'libgobject-2.0-0'")
        return REAL_IMPORT_MODULE(name, *args, **kwargs)

    monkeypatch.setattr("claude_ads_core.reporting.importlib.import_module", noisy)
    monkeypatch.setattr(reporting, "_is_macos", lambda: False)
    with pytest.raises(PDFDependencyError):
        _render_pdf_layout(_bundle())
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "could not import some external libraries" in captured.err


def _run_child_with_stub_weasyprint(tmp_path: Path, stub: str) -> subprocess.CompletedProcess:
    # The stub folder goes first on sys.path so it shadows any installed WeasyPrint.
    (tmp_path / "weasyprint.py").write_text(stub, encoding="utf-8")
    bootstrap = "import sys; sys.path.insert(0, sys.argv.pop()); " + reporting._PDF_CHILD_BOOTSTRAP
    env = dict(os.environ)
    env[reporting._PDF_CHILD_MARKER] = "1"
    return subprocess.run(
        [sys.executable, "-I", "-c", bootstrap, PACKAGE_PARENT, str(tmp_path)],
        input=b"<p>x</p>",
        capture_output=True,
        env=env,
        timeout=60,
        check=False,
    )


def test_real_child_keeps_library_noise_off_stdout(tmp_path):
    # A stub that prints from Python and from the stdout file descriptor, then
    # fails like a missing dylib. Only stderr may carry that text.
    stub = (
        "import os\n"
        "print('banner from python')\n"
        "os.write(1, b'banner from fd 1\\n')\n"
        "raise OSError('cannot load library')\n"
    )
    completed = _run_child_with_stub_weasyprint(tmp_path, stub)
    assert completed.returncode == reporting._PDF_CHILD_EXIT_LIBRARY
    assert completed.stdout == b""
    assert b"banner from python" in completed.stderr
    assert b"banner from fd 1" in completed.stderr


def test_real_child_reports_a_missing_package_separately(tmp_path):
    stub = "raise ImportError('No module named weasyprint')\n"
    completed = _run_child_with_stub_weasyprint(tmp_path, stub)
    assert completed.returncode == reporting._PDF_CHILD_EXIT_PACKAGE_MISSING
    assert completed.stdout == b""


def test_real_child_writes_only_the_pdf_when_rendering_prints(tmp_path):
    stub = (
        "class _Doc:\n"
        "    def write_pdf(self):\n"
        "        return b'%PDF-1.7 stub'\n"
        "def HTML(**kwargs):\n"
        "    print('noise while rendering')\n"
        "    return _Doc()\n"
    )
    completed = _run_child_with_stub_weasyprint(tmp_path, stub)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == b"%PDF-1.7 stub"
    assert b"noise while rendering" in completed.stderr


def test_child_bootstrap_appends_the_parent_search_path(tmp_path):
    (tmp_path / "claude_ads_probe_module.py").write_text("CODE = 42\n", encoding="utf-8")
    tail = "from claude_ads_core._pdf_render_child import main; raise SystemExit(main())"
    assert reporting._PDF_CHILD_BOOTSTRAP.endswith(tail)
    bootstrap = reporting._PDF_CHILD_BOOTSTRAP.replace(
        tail, "import claude_ads_probe_module as m; raise SystemExit(m.CODE)"
    )
    completed = subprocess.run(
        [sys.executable, "-I", "-c", bootstrap, PACKAGE_PARENT, str(tmp_path)],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 42, completed.stderr


def test_cli_renders_a_real_pdf_with_only_json_on_stdout(tmp_path, repo_root):
    # End to end through the CLI in a fresh process. On macOS CI with Homebrew
    # Pango this goes through the child retry; elsewhere it renders in process.
    if importlib.util.find_spec("weasyprint") is None:
        pytest.skip("WeasyPrint is not installed")
    from tests.core.test_contracts import registry_report_bundle

    bundle = registry_report_bundle(repo_root)
    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
    root = tmp_path / "runs"
    env = {key: value for key, value in os.environ.items() if key != reporting._PDF_CHILD_MARKER}
    env["PYTHONPATH"] = PACKAGE_PARENT
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "claude_ads_core",
            "render",
            str(bundle_path),
            "--format",
            "pdf",
            "--root",
            str(root),
            "--policy-root",
            str(repo_root),
            "--output",
            "smoke/report.pdf",
        ],
        capture_output=True,
        env=env,
        timeout=180,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert json.loads(completed.stdout)["status"] == "rendered"
    assert (root / "smoke" / "report.pdf").read_bytes().startswith(b"%PDF-")
