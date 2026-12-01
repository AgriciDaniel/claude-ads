from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "plugins/paid-ads/scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

VERIFY_SPEC = importlib.util.spec_from_file_location(
    "verify_managed_install", SCRIPTS_DIR / "verify_managed_install.py"
)
assert VERIFY_SPEC is not None and VERIFY_SPEC.loader is not None
verify_managed_install = importlib.util.module_from_spec(VERIFY_SPEC)
VERIFY_SPEC.loader.exec_module(verify_managed_install)

WRITE_SPEC = importlib.util.spec_from_file_location(
    "write_install_receipt", SCRIPTS_DIR / "write_install_receipt.py"
)
assert WRITE_SPEC is not None and WRITE_SPEC.loader is not None
write_install_receipt = importlib.util.module_from_spec(WRITE_SPEC)
WRITE_SPEC.loader.exec_module(write_install_receipt)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _component() -> dict[str, object]:
    return {
        "name": "alpha",
        "version": "1.0",
        "artifact": {
            "filename": "alpha-1.0-py3-none-any.whl",
            "url": "https://files.pythonhosted.org/packages/alpha-1.0-py3-none-any.whl",
            "sha256": "a" * 64,
        },
    }


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _fixture(tmp_path: Path, *, python_version: str = "3.12") -> tuple[Path, Path]:
    repository = tmp_path / "repository"
    skill_dir = tmp_path / "skill"
    lock = repository / "plugins/paid-ads/requirements.lock"
    python = skill_dir / ".venv/bin/python"
    report_path = skill_dir / ".venv/install-report.json"
    probe_path = skill_dir / ".venv/probe.json"
    installed_core = skill_dir / "scripts/claude_ads_core/__init__.py"
    lock.parent.mkdir(parents=True)
    python.parent.mkdir(parents=True)
    installed_core.parent.mkdir(parents=True)
    lock.write_text(
        "alpha==1.0 ; platform_python_implementation == 'CPython' \\\n"
        "    --hash=sha256:" + "a" * 64 + "\n"
        "pypy-only==2.0 ; platform_python_implementation != 'CPython' \\\n"
        "    --hash=sha256:" + "b" * 64 + "\n",
        encoding="utf-8",
    )
    installed_core.write_text('__version__ = "3.0.0"\n', encoding="utf-8")
    component = _component()
    abi = f"cp{python_version.replace('.', '')}"
    target_id = f"runtime-linux-{abi}"
    target = {
        "python_version": python_version,
        "implementation": "CPython",
        "os": "linux",
        "arch": "x86_64",
        "abi": abi,
    }
    report = {
        "version": "1",
        "pip_version": "26.0",
        "install": [
            {
                "download_info": {
                    "url": component["artifact"]["url"],
                    "archive_info": {"hashes": {"sha256": component["artifact"]["sha256"]}},
                },
                "metadata": {"name": "alpha", "version": "1.0"},
            }
        ],
    }
    _write_json(report_path, report)
    probe = {
        "python_full_version": f"{python_version}.9",
        "python_version": python_version,
        "implementation": "CPython",
        "system": "Linux",
        "machine": "x86_64",
        "abi": abi,
        "pip_version": "26.0",
        "claude_ads_core_version": "3.0.0",
        "claude_ads_core_file": str(installed_core.resolve()),
        "installed": [
            {"name": "alpha", "version": "1.0"},
            {"name": "pip", "version": "26.0"},
        ],
    }
    _write_json(probe_path, probe)
    python.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"-I\" ] && [ \"$2\" = \"-c\" ]; then cat \"$(dirname \"$0\")/../probe.json\"; exit 0; fi\n"
        "if [ \"$1\" = \"-I\" ] && [ \"$2\" = \"-m\" ] && [ \"$3\" = \"pip\" ] && [ \"$4\" = \"check\" ]; then exit 0; fi\n"
        "exit 9\n",
        encoding="utf-8",
    )
    python.chmod(0o755)
    receipt = {
        "schema_version": "1.0.0",
        "receipt_class": "managed-python-runtime-install",
        "target_id": target_id,
        "target": target,
        "resolver": "pip / PyPI",
        "python_full_version": f"{python_version}.9",
        "pip_version": "26.0",
        "requirements_lock_sha256": _sha256(lock),
        "pip_install_report_sha256": _sha256(report_path),
        "components": [component],
    }
    _write_json(skill_dir / "managed-runtime-receipt.json", receipt)
    return repository, skill_dir


def _mutate_json(path: Path, mutate) -> None:
    value = json.loads(path.read_text(encoding="utf-8"))
    mutate(value)
    _write_json(path, value)


@pytest.mark.skipif(os.name == "nt", reason="fixture uses a POSIX executable shim")
@pytest.mark.parametrize("python_version", ["3.11", "3.12", "3.13"])
def test_verifier_binds_complete_receipt_directly_to_lock_report_and_interpreter(
    tmp_path: Path, python_version: str
) -> None:
    repository, skill_dir = _fixture(tmp_path, python_version=python_version)

    receipt = verify_managed_install.verify(repository, skill_dir)

    assert receipt["target_id"] == f"runtime-linux-cp{python_version.replace('.', '')}"
    assert receipt["components"] == [_component()]


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("Linux", "x86_64", ("linux", "linux", "x86_64")),
        ("Linux", "aarch64", ("linux-arm64", "linux", "arm64")),
        ("Linux", "arm64", ("linux-arm64", "linux", "arm64")),
        ("Darwin", "x86_64", ("macos-x86", "macos", "x86_64")),
        ("Darwin", "arm64", ("macos-arm", "macos", "arm64")),
        ("Windows", "AMD64", ("windows", "windows", "amd64")),
    ],
)
@pytest.mark.parametrize("python_version", ["3.11", "3.12", "3.13"])
def test_native_platform_identity_and_supported_python_versions(
    monkeypatch,
    system: str,
    machine: str,
    expected: tuple[str, str, str],
    python_version: str,
) -> None:
    monkeypatch.setattr(verify_managed_install.platform, "system", lambda: system)
    monkeypatch.setattr(verify_managed_install.platform, "machine", lambda: machine)

    assert verify_managed_install._native_platform() == expected
    abi = f"cp{python_version.replace('.', '')}"
    assert verify_managed_install._target_id(python_version) == f"runtime-{expected[0]}-{abi}"


def test_write_install_receipt_verifies_directly_against_lock_without_inventory(
    tmp_path: Path, monkeypatch
) -> None:
    lock = tmp_path / "requirements.lock"
    lock.write_text(
        "alpha==1.0 --hash=sha256:" + "a" * 64 + "\n",
        encoding="utf-8",
    )
    report_path = tmp_path / "install-report.json"
    _write_json(
        report_path,
        {
            "version": "1",
            "pip_version": "26.0",
            "install": [
                {
                    "download_info": {
                        "url": "https://files.pythonhosted.org/packages/alpha-1.0-py3-none-any.whl",
                        "archive_info": {"hashes": {"sha256": "a" * 64}},
                    },
                    "metadata": {"name": "alpha", "version": "1.0"},
                }
            ],
        },
    )
    output = tmp_path / "managed-runtime-receipt.json"
    monkeypatch.setattr(
        write_install_receipt,
        "native_target_metadata",
        lambda: (
            "runtime-linux-cp312",
            {
                "python_version": "3.12",
                "implementation": "CPython",
                "os": "linux",
                "arch": "x86_64",
                "abi": "cp312",
            },
        ),
    )
    monkeypatch.setattr(
        write_install_receipt.metadata,
        "version",
        lambda name: "26.0" if name == "pip" else "1.0",
    )
    monkeypatch.setattr(
        write_install_receipt.metadata,
        "distributions",
        lambda: [
            SimpleNamespace(metadata={"Name": "alpha"}, version="1.0"),
            SimpleNamespace(metadata={"Name": "pip"}, version="26.0"),
        ],
    )

    receipt = write_install_receipt.write_receipt(lock, report_path, output)
    assert output.is_file()
    assert receipt["requirements_lock_sha256"] == _sha256(lock)
    assert "dependency_inventory_sha256" not in receipt
    assert receipt["components"] == [_component()]
    assert not hasattr(write_install_receipt, "EXPECTED_INVENTORY_SHA256")


@pytest.mark.skipif(os.name == "nt", reason="fixture uses a POSIX executable shim")
@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        (
            "target",
            {
                "python_version": "3.12",
                "implementation": "CPython",
                "os": "windows",
                "arch": "arm64",
                "abi": "cp312",
            },
            "target metadata mismatch",
        ),
        ("python_full_version", "0.0.0", "Python version mismatch"),
        ("pip_version", "0.0.0", "pip version mismatch"),
        ("pip_install_report_sha256", "f" * 64, "pip report binding mismatch"),
        ("requirements_lock_sha256", "f" * 64, "lock binding mismatch"),
    ],
)
def test_verifier_rejects_forged_receipt_attestations(
    tmp_path: Path, field: str, value: object, message: str
) -> None:
    repository, skill_dir = _fixture(tmp_path)
    receipt_path = skill_dir / "managed-runtime-receipt.json"
    _mutate_json(receipt_path, lambda receipt: receipt.__setitem__(field, value))

    with pytest.raises(ValueError, match=message):
        verify_managed_install.verify(repository, skill_dir)


@pytest.mark.skipif(os.name == "nt", reason="fixture uses a POSIX executable shim")
@pytest.mark.parametrize(
    "mutation",
    ["name", "version", "url", "sha256", "extra-field"],
)
def test_verifier_rejects_every_forged_component_attestation(
    tmp_path: Path, mutation: str
) -> None:
    repository, skill_dir = _fixture(tmp_path)
    receipt_path = skill_dir / "managed-runtime-receipt.json"

    def forge(receipt: dict[str, object]) -> None:
        component = receipt["components"][0]
        if mutation in {"name", "version"}:
            component[mutation] = "forged"
        elif mutation == "extra-field":
            component["evidence"] = "forged"
        elif mutation == "url":
            component["artifact"]["url"] = "http://insecure.example/alpha.whl"
        else:
            component["artifact"][mutation] = "f" * 64

    _mutate_json(receipt_path, forge)
    with pytest.raises(ValueError, match="closure mismatch"):
        verify_managed_install.verify(repository, skill_dir)


@pytest.mark.skipif(os.name == "nt", reason="fixture uses a POSIX executable shim")
def test_verifier_validates_retained_report_contents_after_hash_binding(tmp_path: Path) -> None:
    repository, skill_dir = _fixture(tmp_path)
    report_path = skill_dir / ".venv/install-report.json"
    receipt_path = skill_dir / "managed-runtime-receipt.json"
    _mutate_json(
        report_path,
        lambda report: report["install"][0]["download_info"].__setitem__(
            "url", "https://files.pythonhosted.org/packages/forged.whl"
        ),
    )
    _mutate_json(
        receipt_path,
        lambda receipt: receipt.__setitem__("pip_install_report_sha256", _sha256(report_path)),
    )

    with pytest.raises(ValueError, match="pip report artifact mismatch"):
        verify_managed_install.verify(repository, skill_dir)


@pytest.mark.skipif(os.name == "nt", reason="fixture uses a POSIX executable shim")
def test_verifier_fails_clearly_when_retained_report_is_missing(tmp_path: Path) -> None:
    repository, skill_dir = _fixture(tmp_path)
    (skill_dir / ".venv/install-report.json").unlink()

    with pytest.raises(ValueError, match="pip install report is missing"):
        verify_managed_install.verify(repository, skill_dir)


@pytest.mark.skipif(os.name == "nt", reason="fixture uses a POSIX executable shim")
def test_verifier_rejects_managed_interpreter_closure_drift(tmp_path: Path) -> None:
    repository, skill_dir = _fixture(tmp_path)
    probe_path = skill_dir / ".venv/probe.json"
    _mutate_json(
        probe_path,
        lambda probe: probe["installed"][0].__setitem__("version", "9.9"),
    )

    with pytest.raises(ValueError, match="interpreter closure mismatch"):
        verify_managed_install.verify(repository, skill_dir)


@pytest.mark.skipif(os.name == "nt", reason="fixture uses a POSIX executable shim")
def test_verifier_rejects_core_imported_outside_installed_skill(tmp_path: Path) -> None:
    repository, skill_dir = _fixture(tmp_path)
    probe_path = skill_dir / ".venv/probe.json"
    _mutate_json(
        probe_path,
        lambda probe: probe.__setitem__(
            "claude_ads_core_file", str(repository / "plugins/paid-ads/claude_ads_core/__init__.py")
        ),
    )

    with pytest.raises(ValueError, match="imported core outside the installed skill"):
        verify_managed_install.verify(repository, skill_dir)


@pytest.mark.skipif(os.name == "nt", reason="fixture uses a POSIX executable shim")
def test_zero_exit_interpreter_shim_without_structured_probe_is_rejected(tmp_path: Path) -> None:
    repository, skill_dir = _fixture(tmp_path)
    python = skill_dir / ".venv/bin/python"
    python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    python.chmod(0o755)

    with pytest.raises(ValueError, match="did not return JSON"):
        verify_managed_install.verify(repository, skill_dir)


def test_cli_requires_explicit_source_repository(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "verify_managed_install.py"),
            "--skill-dir",
            str(tmp_path / "skill"),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert "--repository" in result.stderr


def test_native_ci_verifier_calls_supply_the_required_source_repository() -> None:
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    calls = [
        shlex.split(line.strip())
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        for line in step.get("run", "").splitlines()
        if "verify_managed_install.py" in line
    ]
    assert calls, "native CI must verify the installed managed runtime"
    for arguments in calls:
        assert "--repository" in arguments, "CI verifier invocation lacks its required checkout root"
        assert arguments[arguments.index("--repository") + 1] == "."


@pytest.mark.skipif(os.name == "nt", reason="fixture uses a POSIX executable shim")
@pytest.mark.parametrize(
    ("filename", "pattern"),
    [
        ("evil.pth", "unexpected .pth file"),
        ("sitecustomize.py", "forbidden startup hook"),
        ("usercustomize.py", "forbidden startup hook"),
    ],
)
def test_verifier_rejects_unexpected_pth_and_sitecustomize_hooks(
    tmp_path: Path, filename: str, pattern: str
) -> None:
    repository, skill_dir = _fixture(tmp_path)
    site_dir = skill_dir / ".venv/lib/python3.12/site-packages"
    site_dir.mkdir(parents=True)
    (site_dir / "claude-ads-core.pth").write_text(str(skill_dir / "scripts") + "\n", encoding="utf-8")
    (site_dir / filename).write_text("# injected\n", encoding="utf-8")

    with pytest.raises(ValueError, match=pattern):
        verify_managed_install.verify(repository, skill_dir)


def test_write_install_receipt_rejects_parenthesized_marker_without_packaging(monkeypatch) -> None:
    import builtins

    real_import = builtins.__import__

    def block_packaging(name, *args, **kwargs):
        if name == "packaging" or name.startswith("packaging."):
            raise ImportError("blocked for test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", block_packaging)
    with pytest.raises(ValueError, match="parenthesized environment marker"):
        write_install_receipt._evaluate_marker(
            "(sys_platform == 'linux' or sys_platform == 'darwin') and python_version >= '3.11'",
            {"sys_platform": "linux", "python_version": "3.12"},
        )


def test_write_install_receipt_uses_0600_atomic_temp_file_not_predictable_tmp(
    tmp_path: Path, monkeypatch
) -> None:
    import stat

    lock = tmp_path / "requirements.lock"
    lock.write_text("alpha==1.0 --hash=sha256:" + "a" * 64 + "\n", encoding="utf-8")
    report_path = tmp_path / "install-report.json"
    _write_json(
        report_path,
        {
            "version": "1",
            "pip_version": "26.0",
            "install": [
                {
                    "download_info": {
                        "url": "https://files.pythonhosted.org/packages/alpha-1.0-py3-none-any.whl",
                        "archive_info": {"hashes": {"sha256": "a" * 64}},
                    },
                    "metadata": {"name": "alpha", "version": "1.0"},
                }
            ],
        },
    )
    output = tmp_path / "managed-runtime-receipt.json"
    decoy_target = tmp_path / "decoy.txt"
    decoy_target.write_text("untouched\n", encoding="utf-8")
    if os.name != "nt":
        output.with_suffix(output.suffix + ".tmp").symlink_to(decoy_target)

    monkeypatch.setattr(
        write_install_receipt,
        "native_target_metadata",
        lambda: (
            "runtime-linux-cp312",
            {
                "python_version": "3.12",
                "implementation": "CPython",
                "os": "linux",
                "arch": "x86_64",
                "abi": "cp312",
            },
        ),
    )
    monkeypatch.setattr(
        write_install_receipt.metadata,
        "version",
        lambda name: "26.0" if name == "pip" else "1.0",
    )
    monkeypatch.setattr(
        write_install_receipt.metadata,
        "distributions",
        lambda: [
            SimpleNamespace(metadata={"Name": "alpha"}, version="1.0"),
            SimpleNamespace(metadata={"Name": "pip"}, version="26.0"),
        ],
    )

    write_install_receipt.write_receipt(lock, report_path, output)
    assert decoy_target.read_text(encoding="utf-8") == "untouched\n"
    if os.name != "nt":
        assert stat.S_IMODE(output.stat().st_mode) == 0o600
