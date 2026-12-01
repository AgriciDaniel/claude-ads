#!/usr/bin/env python3
"""Verify a completed managed installer result directly against requirements.lock."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from write_install_receipt import (  # noqa: E402
    BOOTSTRAP_COMPONENTS,
    SUPPORTED_PYTHON_VERSIONS,
    canonical as _canonical_name,
    canonical_native_identity as _canonical_native_identity,
    parse_lock as _parse_lock,
)


RECEIPT_FIELDS = {
    "schema_version",
    "receipt_class",
    "target_id",
    "target",
    "resolver",
    "python_full_version",
    "pip_version",
    "requirements_lock_sha256",
    "pip_install_report_sha256",
    "components",
}
TARGET_FIELDS = ("python_version", "implementation", "os", "arch", "abi")
PROBE_FIELDS = {
    "python_full_version",
    "python_version",
    "implementation",
    "system",
    "machine",
    "abi",
    "pip_version",
    "claude_ads_core_version",
    "claude_ads_core_file",
    "installed",
}
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _native_platform() -> tuple[str, str, str]:
    return _canonical_native_identity(platform.system(), platform.machine())


def _target_id(python_version: str | None = None) -> str:
    version = python_version or f"{sys.version_info.major}.{sys.version_info.minor}"
    if version not in SUPPORTED_PYTHON_VERSIONS:
        raise ValueError(
            "managed install verification requires CPython "
            + ", ".join(sorted(SUPPORTED_PYTHON_VERSIONS))
        )
    platform_id, _, _ = _native_platform()
    return f"runtime-{platform_id}-cp{version.replace('.', '')}"


def _read_json(path: Path, label: str) -> Any:
    if not path.is_file():
        raise ValueError(f"{label} is missing: {path}")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _resolve_lock_path(repository: Path) -> Path:
    candidates = [
        repository / "plugins/paid-ads/requirements.lock",
        repository / "requirements.lock",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ValueError(f"requirements.lock is missing under repository: {repository}")


def _managed_python(skill_dir: Path) -> Path:
    windows = platform.system().lower() == "windows"
    python = skill_dir / ".venv" / ("Scripts/python.exe" if windows else "bin/python")
    if not python.is_file():
        raise ValueError("managed runtime interpreter is missing")
    return python


def _probe_interpreter(python: Path, skill_dir: Path) -> dict[str, Any]:
    probe = r'''
import json
from importlib import metadata
import platform
import re
import sys
for candidate in sys.argv[1:]:
    if candidate:
        sys.path.insert(0, candidate)
import claude_ads_core

def canonical(value):
    return re.sub(r"[-_.]+", "-", value).casefold()

installed = sorted(
    {
        (canonical(dist.metadata.get("Name", "")), dist.version)
        for dist in metadata.distributions()
        if dist.metadata.get("Name")
    }
)
print(json.dumps({
    "python_full_version": platform.python_version(),
    "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
    "implementation": platform.python_implementation(),
    "system": platform.system(),
    "machine": platform.machine(),
    "abi": f"cp{sys.version_info.major}{sys.version_info.minor}",
    "pip_version": metadata.version("pip"),
    "claude_ads_core_version": str(claude_ads_core.__version__),
    "claude_ads_core_file": str(claude_ads_core.__file__),
    "installed": [{"name": name, "version": version} for name, version in installed],
}, sort_keys=True))
'''
    result = subprocess.run(
        [str(python), "-I", "-c", probe, str(skill_dir), str(skill_dir / "scripts")],
        check=False,
        text=True,
        capture_output=True,
    )
    if result.returncode:
        raise ValueError(f"managed runtime interpreter probe failed: {result.stderr.strip()}")
    try:
        observed = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("managed runtime interpreter probe did not return JSON") from exc
    if not isinstance(observed, dict) or set(observed) != PROBE_FIELDS:
        raise ValueError("managed runtime interpreter probe fields mismatch")
    for field in PROBE_FIELDS - {"installed"}:
        if not isinstance(observed[field], str) or not observed[field]:
            raise ValueError(f"managed runtime interpreter probe {field} is invalid")
    expected_cores = {
        candidate.resolve()
        for candidate in (
            skill_dir / "scripts/claude_ads_core/__init__.py",
            skill_dir / "claude_ads_core/__init__.py",
        )
        if candidate.is_file()
    }
    if not expected_cores or Path(observed["claude_ads_core_file"]).resolve() not in expected_cores:
        raise ValueError("managed runtime interpreter imported core outside the installed skill")
    installed = observed["installed"]
    if not isinstance(installed, list):
        raise ValueError("managed runtime interpreter installed closure is invalid")
    seen: set[str] = set()
    for component in installed:
        if (
            not isinstance(component, dict)
            or set(component) != {"name", "version"}
            or not isinstance(component["name"], str)
            or not component["name"]
            or not isinstance(component["version"], str)
            or not component["version"]
            or component["name"] in seen
        ):
            raise ValueError("managed runtime interpreter installed closure is invalid")
        seen.add(component["name"])
    return observed


def _marker_env_for_probe(probe: dict[str, Any]) -> dict[str, str]:
    system = probe["system"].lower()
    sys_platform = "darwin" if system == "darwin" else "win32" if system == "windows" else "linux"
    os_name = "nt" if system == "windows" else "posix"
    return {
        "implementation_name": probe["implementation"].lower(),
        "os_name": os_name,
        "platform_machine": probe["machine"],
        "platform_python_implementation": probe["implementation"],
        "platform_system": probe["system"],
        "python_full_version": probe["python_full_version"],
        "python_version": probe["python_version"],
        "sys_platform": sys_platform,
    }


def _validate_receipt_components(
    components: Any,
    lock_entries: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if not isinstance(components, list):
        raise ValueError("managed runtime receipt closure mismatch")
    validated: list[dict[str, Any]] = []
    seen: set[str] = set()
    for component in components:
        if not isinstance(component, dict) or set(component) != {"name", "version", "artifact"}:
            raise ValueError("managed runtime receipt closure mismatch")
        name = component.get("name")
        version = component.get("version")
        artifact = component.get("artifact")
        if (
            not isinstance(name, str)
            or not name
            or name != _canonical_name(name)
            or name in seen
            or name not in lock_entries
            or not isinstance(version, str)
            or version != lock_entries[name]["version"]
            or not isinstance(artifact, dict)
            or set(artifact) != {"filename", "url", "sha256"}
            or not all(isinstance(artifact[field], str) and artifact[field] for field in artifact)
            or not artifact["url"].startswith("https://")
            or not _SHA256_RE.fullmatch(artifact["sha256"])
            or artifact["sha256"] not in lock_entries[name]["hashes"]
        ):
            raise ValueError("managed runtime receipt closure mismatch")
        seen.add(name)
        validated.append(component)
    if seen != set(lock_entries):
        raise ValueError("managed runtime receipt closure mismatch")
    if validated != sorted(validated, key=lambda item: item["name"]):
        raise ValueError("managed runtime receipt closure mismatch")
    return validated


def _validate_pip_report(
    report: Any,
    expected_components: list[dict[str, Any]],
    pip_version: str,
) -> None:
    if not isinstance(report, dict) or report.get("pip_version") != pip_version:
        raise ValueError("managed runtime pip report resolver version mismatch")
    install = report.get("install")
    if not isinstance(install, list):
        raise ValueError("managed runtime pip report install closure is invalid")
    expected = {component["name"]: component for component in expected_components}
    observed: set[str] = set()
    for item in install:
        if not isinstance(item, dict):
            raise ValueError("managed runtime pip report component is invalid")
        item_meta = item.get("metadata")
        download = item.get("download_info")
        if not isinstance(item_meta, dict) or not isinstance(download, dict):
            raise ValueError("managed runtime pip report component is invalid")
        name = _canonical_name(str(item_meta.get("name", "")))
        component = expected.get(name)
        archive_info = download.get("archive_info")
        hashes = archive_info.get("hashes", {}) if isinstance(archive_info, dict) else {}
        if component is None or name in observed:
            raise ValueError(f"managed runtime pip report has unexpected or duplicate component: {name}")
        artifact = component["artifact"]
        if (
            item_meta.get("version") != component["version"]
            or download.get("url") != artifact["url"]
            or hashes.get("sha256") != artifact["sha256"]
        ):
            raise ValueError(f"managed runtime pip report artifact mismatch: {name}")
        observed.add(name)
    if observed != set(expected):
        raise ValueError("managed runtime pip report closure mismatch")


def _check_site_packages_hygiene(venv_dir: Path) -> None:
    """Reject unexpected .pth files or sitecustomize/usercustomize hooks in .venv."""
    site_dirs: list[Path] = []
    for candidate in (
        venv_dir / "Lib" / "site-packages",
        venv_dir / "purelib",
    ):
        if candidate.is_dir():
            site_dirs.append(candidate)
    lib_dir = venv_dir / "lib"
    if lib_dir.is_dir():
        for child in lib_dir.iterdir():
            sp = child / "site-packages"
            if sp.is_dir():
                site_dirs.append(sp)
    for site_dir in site_dirs:
        for entry in site_dir.iterdir():
            name_lower = entry.name.lower()
            if name_lower in {"sitecustomize.py", "usercustomize.py"}:
                raise ValueError(
                    f"managed runtime contains forbidden startup hook: {entry.name}"
                )
            if name_lower.endswith(".pth") and entry.name != "claude-ads-core.pth":
                raise ValueError(
                    f"managed runtime contains unexpected .pth file: {entry.name}"
                )


def verify(repository: Path, skill_dir: Path) -> dict[str, object]:
    receipt_path = skill_dir / "managed-runtime-receipt.json"
    receipt = _read_json(receipt_path, "managed runtime receipt")
    if not isinstance(receipt, dict) or set(receipt) != RECEIPT_FIELDS:
        raise ValueError("managed runtime receipt fields mismatch")
    if (
        receipt.get("schema_version") != "1.0.0"
        or receipt.get("receipt_class") != "managed-python-runtime-install"
    ):
        raise ValueError("managed runtime receipt identity mismatch")

    python = _managed_python(skill_dir)
    probe = _probe_interpreter(python, skill_dir)
    if probe["implementation"] != "CPython":
        raise ValueError("managed runtime interpreter implementation mismatch")
    target_id = _target_id(probe["python_version"])
    if receipt.get("target_id") != target_id:
        raise ValueError("managed runtime receipt native target mismatch")

    host_identity = _native_platform()
    probe_identity = _canonical_native_identity(probe["system"], probe["machine"])
    _, native_os, native_arch = host_identity
    probe_target = {
        "python_version": probe["python_version"],
        "implementation": probe["implementation"],
        "os": probe_identity[1],
        "arch": probe_identity[2],
        "abi": probe["abi"],
    }
    if receipt.get("target") != probe_target:
        raise ValueError("managed runtime receipt target metadata mismatch")
    if (
        probe_identity != host_identity
        or probe_target["os"] != native_os
        or probe_target["arch"] != native_arch
    ):
        raise ValueError("managed runtime interpreter does not match native target")
    if receipt.get("resolver") != "pip / PyPI":
        raise ValueError("managed runtime receipt resolver mismatch")
    if receipt.get("python_full_version") != probe["python_full_version"]:
        raise ValueError("managed runtime receipt Python version mismatch")
    if receipt.get("pip_version") != probe["pip_version"]:
        raise ValueError("managed runtime receipt pip version mismatch")

    lock_path = _resolve_lock_path(repository)
    if receipt.get("requirements_lock_sha256") != _sha256(lock_path):
        raise ValueError("managed runtime receipt lock binding mismatch")

    lock_entries = _parse_lock(lock_path, env=_marker_env_for_probe(probe))
    expected_components = _validate_receipt_components(receipt.get("components"), lock_entries)

    report_path = skill_dir / ".venv" / "install-report.json"
    report = _read_json(report_path, "managed runtime pip install report")
    if receipt.get("pip_install_report_sha256") != _sha256(report_path):
        raise ValueError("managed runtime receipt pip report binding mismatch")
    _validate_pip_report(report, expected_components, probe["pip_version"])

    expected_versions = {
        component["name"]: component["version"] for component in expected_components
    }
    installed_versions = {
        component["name"]: component["version"] for component in probe["installed"]
    }
    unexpected = sorted(set(installed_versions) - set(expected_versions) - BOOTSTRAP_COMPONENTS)
    missing = sorted(set(expected_versions) - set(installed_versions))
    mismatched = sorted(
        name
        for name in set(expected_versions) & set(installed_versions)
        if expected_versions[name] != installed_versions[name]
    )
    if unexpected or missing or mismatched:
        raise ValueError(
            "managed runtime interpreter closure mismatch: "
            f"missing={missing}, unexpected={unexpected}, mismatched={mismatched}"
        )

    _check_site_packages_hygiene(skill_dir / ".venv")

    check = subprocess.run(
        [str(python), "-I", "-m", "pip", "check"],
        check=False,
        text=True,
        capture_output=True,
    )
    if check.returncode:
        raise ValueError(f"managed runtime execution check failed: {check.stderr.strip()}")
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--repository",
        type=Path,
        required=True,
        help="source checkout containing requirements.lock",
    )
    parser.add_argument("--skill-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        receipt = verify(args.repository.resolve(), args.skill_dir.resolve())
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"managed install verification failed: {exc}", file=sys.stderr)
        return 1
    print(f"verified managed install: {receipt['target_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
