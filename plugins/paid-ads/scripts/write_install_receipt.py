#!/usr/bin/env python3
"""Validate an actual managed install against requirements.lock and write its receipt."""

from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import sys
import tempfile
from typing import Any
from urllib.parse import urlparse


SUPPORTED_PYTHON_VERSIONS = {"3.11", "3.12", "3.13"}
BOOTSTRAP_COMPONENTS = {"pip", "setuptools", "wheel"}
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_LOCK_LINE_RE = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)(.*)$")
_HASH_RE = re.compile(r"--hash=sha256:([a-f0-9]{64})")
_MARKER_CLAUSE_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(==|!=|<=|>=|<|>|not\s+in|in)\s*['\"]([^'\"]*)['\"]\s*$"
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).casefold()


def canonical_native_identity(system: str, machine: str) -> tuple[str, str, str]:
    system_norm = system.lower()
    machine_norm = machine.lower()
    if system_norm == "linux" and machine_norm in {"x86_64", "amd64"}:
        return "linux", "linux", "x86_64"
    if system_norm == "linux" and machine_norm in {"aarch64", "arm64"}:
        return "linux-arm64", "linux", "arm64"
    if system_norm == "darwin" and machine_norm in {"x86_64", "amd64"}:
        return "macos-x86", "macos", "x86_64"
    if system_norm == "darwin" and machine_norm in {"arm64", "aarch64"}:
        return "macos-arm", "macos", "arm64"
    if system_norm == "windows" and machine_norm in {"amd64", "x86_64"}:
        return "windows", "windows", "amd64"
    raise ValueError(f"no managed install target for {system}/{machine}")


def native_target_metadata(
    *,
    python_version: str | None = None,
    implementation: str | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> tuple[str, dict[str, str]]:
    version = python_version or f"{sys.version_info.major}.{sys.version_info.minor}"
    if version not in SUPPORTED_PYTHON_VERSIONS:
        raise ValueError(
            "managed install requires CPython "
            + ", ".join(sorted(SUPPORTED_PYTHON_VERSIONS))
        )
    impl = implementation or platform.python_implementation()
    if impl != "CPython":
        raise ValueError("managed install requires CPython")
    platform_id, os_name, arch = canonical_native_identity(
        system or platform.system(),
        machine or platform.machine(),
    )
    abi = f"cp{version.replace('.', '')}"
    target_id = f"runtime-{platform_id}-{abi}"
    return target_id, {
        "python_version": version,
        "implementation": impl,
        "os": os_name,
        "arch": arch,
        "abi": abi,
    }


def _default_marker_env() -> dict[str, str]:
    return {
        "implementation_name": sys.implementation.name,
        "os_name": os.name,
        "platform_machine": platform.machine(),
        "platform_python_implementation": platform.python_implementation(),
        "platform_system": platform.system(),
        "python_full_version": platform.python_version(),
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
        "sys_platform": sys.platform,
    }


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", value))


def _evaluate_marker(marker_expr: str, env: dict[str, str]) -> bool:
    try:
        from packaging.markers import Marker

        return bool(Marker(marker_expr).evaluate(env))
    except ImportError:
        pass

    # Safe zero-dependency PEP 508 subset evaluator (no eval()).
    if "(" in marker_expr or ")" in marker_expr:
        raise ValueError(
            f"parenthesized environment marker requires packaging: {marker_expr}"
        )
    for or_part in re.split(r"\bor\b", marker_expr):
        and_clauses = re.split(r"\band\b", or_part)
        all_true = True
        for clause in and_clauses:
            cleaned = clause.strip()
            match = _MARKER_CLAUSE_RE.match(cleaned)
            if not match:
                raise ValueError(f"unsupported environment marker: {marker_expr}")
            var_name, op, rhs = match.group(1), re.sub(r"\s+", " ", match.group(2)), match.group(3)
            if var_name not in env:
                raise ValueError(f"unknown environment marker variable: {var_name}")
            lhs = env[var_name]
            if op == "==":
                ok = lhs == rhs
            elif op == "!=":
                ok = lhs != rhs
            elif op == "in":
                ok = lhs in rhs
            elif op == "not in":
                ok = lhs not in rhs
            elif op in {"<", "<=", ">", ">="}:
                lt, rt = _version_tuple(lhs), _version_tuple(rhs)
                ok = (
                    (lt < rt) if op == "<"
                    else (lt <= rt) if op == "<="
                    else (lt > rt) if op == ">"
                    else (lt >= rt)
                )
            else:
                raise ValueError(f"unsupported environment marker operator: {op}")
            if not ok:
                all_true = False
                break
        if all_true:
            return True
    return False


def parse_lock(
    lock_path: Path,
    *,
    env: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Parse a hash-pinned requirements.lock for the target environment."""
    if not lock_path.is_file():
        raise ValueError(f"requirements lock is missing: {lock_path}")
    marker_env = _default_marker_env() if env is None else env
    logical = lock_path.read_text(encoding="utf-8").replace("\\\n", " ")
    entries: dict[str, dict[str, Any]] = {}
    for raw in logical.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _LOCK_LINE_RE.match(line)
        if not match:
            raise ValueError(f"lock entry is not exact: {line[:80]}")
        name = canonical(match.group(1))
        version = match.group(2)
        remainder = match.group(3)
        hashes = frozenset(_HASH_RE.findall(remainder))
        if not hashes:
            raise ValueError(f"lock entry lacks sha256 hashes: {name}")
        marker_part = remainder.split("--hash=", 1)[0].strip()
        if marker_part.startswith(";"):
            marker_expr = marker_part[1:].strip()
            if marker_expr and not _evaluate_marker(marker_expr, marker_env):
                continue
        elif marker_part:
            raise ValueError(f"unsupported lock syntax for {name}: {marker_part}")
        if name in entries:
            raise ValueError(f"duplicate lock component for target environment: {name}")
        entries[name] = {
            "name": name,
            "version": version,
            "hashes": hashes,
        }
    if not entries:
        raise ValueError("requirements lock resolved to zero components")
    return entries


def write_receipt(
    lock_path: Path,
    report_path: Path,
    output: Path,
    *,
    target_id: str | None = None,
) -> dict[str, Any]:
    native_id, target_meta = native_target_metadata()
    resolved_target_id = target_id or native_id
    if resolved_target_id != native_id:
        raise ValueError(
            f"target_id mismatch: expected native target {native_id}, got {resolved_target_id}"
        )

    expected = parse_lock(lock_path)
    report_data = report_path.read_bytes()
    report = json.loads(report_data)
    pip_version = metadata.version("pip")
    if report.get("pip_version") != pip_version:
        raise ValueError("pip report resolver version mismatch")

    selected: dict[str, dict[str, Any]] = {}
    for item in report.get("install", []):
        item_meta = item.get("metadata", {})
        download = item.get("download_info", {})
        name = canonical(str(item_meta.get("name", "")))
        component = expected.get(name)
        if component is None or name in selected:
            raise ValueError(f"unexpected or duplicate installed component: {name}")
        version = item_meta.get("version")
        url = download.get("url")
        sha256 = download.get("archive_info", {}).get("hashes", {}).get("sha256")
        if (
            version != component["version"]
            or not isinstance(url, str)
            or not url.startswith("https://")
            or not isinstance(sha256, str)
            or not _SHA256_RE.fullmatch(sha256)
            or sha256 not in component["hashes"]
        ):
            raise ValueError(f"installed artifact mismatch: {name}")
        filename = PurePosixPath(urlparse(url).path).name
        if not filename:
            raise ValueError(f"installed artifact filename missing: {name}")
        if metadata.version(name) != component["version"]:
            raise ValueError(f"installed version mismatch: {name}")
        selected[name] = {
            "name": name,
            "version": component["version"],
            "artifact": {
                "filename": filename,
                "url": url,
                "sha256": sha256,
            },
        }

    if set(selected) != set(expected):
        raise ValueError("installed closure does not equal requirements.lock")

    installed = {
        canonical(distribution.metadata.get("Name", "")): distribution.version
        for distribution in metadata.distributions()
        if distribution.metadata.get("Name")
    }
    unexpected = sorted(set(installed) - set(expected) - BOOTSTRAP_COMPONENTS)
    missing = sorted(set(expected) - set(installed))
    if unexpected or missing:
        raise ValueError(
            f"managed environment closure mismatch: missing={missing}, unexpected={unexpected}"
        )
    for name, component in expected.items():
        if installed[name] != component["version"]:
            raise ValueError(f"managed environment version mismatch: {name}")

    receipt = {
        "schema_version": "1.0.0",
        "receipt_class": "managed-python-runtime-install",
        "target_id": resolved_target_id,
        "target": target_meta,
        "resolver": "pip / PyPI",
        "python_full_version": platform.python_version(),
        "pip_version": pip_version,
        "requirements_lock_sha256": digest(lock_path),
        "pip_install_report_sha256": hashlib.sha256(report_data).hexdigest(),
        "components": [selected[name] for name in sorted(selected)],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=output.parent,
            prefix=".paid-ads-receipt.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            if os.name != "nt":
                os.chmod(tmp_path, 0o600)
            handle.write(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
        os.replace(tmp_path, output)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--pip-report", type=Path, required=True)
    parser.add_argument("--target-id", default=None)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        write_receipt(
            args.lock,
            args.pip_report,
            args.output,
            target_id=args.target_id,
        )
    except Exception as exc:
        print(f"install receipt validation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
