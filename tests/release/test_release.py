"""Tests for Paid Ads v3 release audit, build-time SBOM, packaging, and CI security."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile

import pytest
import yaml

RELEASE_SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "release.py"
SPEC = importlib.util.spec_from_file_location("claude_ads_release", RELEASE_SCRIPT)
assert SPEC and SPEC.loader
release = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = release
SPEC.loader.exec_module(release)

ReleaseError = release.ReleaseError
audit_repository = release.audit_repository
build_release = release.build_release
build_sbom = release.build_sbom
evaluate_release_gate = release.evaluate_release_gate
validate_portable_path = release.validate_portable_path
verify_release = release.verify_release
check_grounding_and_capabilities = release._check_grounding_and_capabilities
check_vulnerability_exceptions = release._check_vulnerability_exceptions

REPO_ROOT = RELEASE_SCRIPT.parents[1]
MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _commit(root: Path) -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()


def _write(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


def _write_bytes(root: Path, relative: str, content: bytes) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _populate_fixture_tree(root: Path, *, version: str = "3.0.0", plugin_name: str = "paid-ads") -> None:
    _write(root, ".gitignore", "*.egg-info/\nuv.lock\n")
    _write(
        root,
        "pyproject.toml",
        f'[project]\nname = "claude-ads-core"\nversion = "{version}"\n',
    )
    _write(
        root,
        "plugins/paid-ads/claude_ads_core/__init__.py",
        f'__version__ = "{version}"\n',
    )
    _write(
        root,
        "plugins/paid-ads/.claude-plugin/plugin.json",
        json.dumps(
            {
                "name": plugin_name,
                "version": version,
                "description": "Portable paid-media operations plugin.",
                "author": {"name": "AgriciDaniel"},
                "license": "MIT",
                "repository": "https://example.invalid/claude-ads",
                "skills": ["./skills/"],
            }
        ),
    )
    _write_bytes(root, "plugins/paid-ads/.claude-plugin/icon.png", MINIMAL_PNG)
    _write(
        root,
        ".claude-plugin/marketplace.json",
        json.dumps(
            {
                "name": "ai-marketing-hub-claude-ads",
                "metadata": {"version": version},
                "plugins": [
                    {
                        "name": plugin_name,
                        "source": "./plugins/paid-ads",
                        "version": version,
                        "license": "MIT",
                        "repository": "https://example.invalid/claude-ads",
                    }
                ],
            }
        ),
    )
    _write(
        root,
        "plugins/paid-ads/control-plane/manifests/product-manifest.json",
        json.dumps({"name": plugin_name, "version": version}),
    )
    _write(
        root,
        "plugins/paid-ads/scripts/fetch_page.py",
        f'UA = "Mozilla/5.0 (compatible; ClaudeAds/{version}; +https://example.invalid)"\n',
    )
    _write(
        root,
        "plugins/paid-ads/scripts/generate_report.py",
        f'__version__ = "{version}"\n',
    )
    _write(
        root,
        "plugins/paid-ads/skills/ads/SKILL.md",
        "---\nname: ads\ndescription: Main paid ads conductor.\n---\n# Paid Ads\n",
    )
    _write(
        root,
        "plugins/paid-ads/skills/ads/references/google-audit.md",
        "# Google Audit Reference\n",
    )
    _write(
        root,
        "plugins/paid-ads/skills/ads-google/SKILL.md",
        "---\nname: ads-google\ndescription: Google Ads audit workflow.\n---\n# Google Ads\n",
    )
    _write(
        root,
        "plugins/paid-ads/skills/ads-plan/SKILL.md",
        "---\nname: ads-plan\ndescription: Planning workflow.\n---\n# Plan\n",
    )
    _write(
        root,
        "plugins/paid-ads/skills/ads-plan/assets/saas.md",
        "# SaaS Planning Aid\n",
    )
    _write(
        root,
        ".github/workflows/ci.yml",
        (
            "name: CI\n"
            "on: [push]\n"
            "permissions:\n"
            "  contents: read\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
        ),
    )
    _write(root, "README.md", "# Paid Ads\n")
    _write(root, "plugins/paid-ads/README.md", "# Paid Ads Plugin\n")
    _write(root, "LICENSE", "MIT\n")
    _write(root, "requirements.txt", (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8"))
    _write(
        root,
        "plugins/paid-ads/requirements.lock",
        (REPO_ROOT / "plugins/paid-ads/requirements.lock").read_text(encoding="utf-8"),
    )
    _write(root, "plugins/paid-ads/skills/ads/research-sources/raw.md", "Excluded research.\n")
    _write(root, "research/private.md", "Tracked research does not ship.\n")
    _write(root, "tests/not-packaged.txt", "Tracked tests do not ship.\n")


def _repository(tmp_path: Path, *, git_init: bool = True) -> Path:
    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)
    if git_init:
        _git(root, "init", "--quiet")
        _git(root, "config", "user.name", "Release Test")
        _git(root, "config", "user.email", "release-test@example.invalid")
    _populate_fixture_tree(root)
    if git_init:
        _git(root, "add", ".")
        _git(root, "commit", "--quiet", "-m", "fixture")
    return root


def _single_version(root: Path, relative: str, pattern: str) -> str:
    text = (root / relative).read_text(encoding="utf-8")
    matches = re.findall(pattern, text, flags=re.MULTILINE)
    assert len(matches) == 1, f"expected exactly one version in {relative}"
    return matches[0]


def test_single_source_version_parity_on_live_repo() -> None:
    assert release._audit_version_parity(REPO_ROOT) == []
    plugin = json.loads(
        (REPO_ROOT / "plugins/paid-ads/.claude-plugin/plugin.json").read_text(encoding="utf-8")
    )
    marketplace = json.loads(
        (REPO_ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8")
    )
    product = json.loads(
        (REPO_ROOT / "plugins/paid-ads/control-plane/manifests/product-manifest.json").read_text(
            encoding="utf-8"
        )
    )
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    versions = {
        plugin["version"],
        marketplace["metadata"]["version"],
        marketplace["plugins"][0]["version"],
        product["version"],
        project["project"]["version"],
        _single_version(
            REPO_ROOT, "plugins/paid-ads/claude_ads_core/__init__.py", r'^__version__ = "([^"]+)"$'
        ),
        _single_version(
            REPO_ROOT, "plugins/paid-ads/scripts/generate_report.py", r'^__version__ = "([^"]+)"$'
        ),
        _single_version(
            REPO_ROOT, "plugins/paid-ads/scripts/fetch_page.py", r"ClaudeAds/([0-9]+\.[0-9]+\.[0-9]+)"
        ),
    }
    assert versions == {"3.0.0"}


def test_version_parity_fails_closed_on_drift(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    _write(root, "plugins/paid-ads/scripts/generate_report.py", '__version__ = "2.9.9"\n')
    errors = audit_repository(root, run_claude_cli=False)
    assert any("version parity mismatch" in error for error in errors), errors


@pytest.mark.parametrize("bad_prefix", ["claude-ads", "anthropic-ads", "anthropics-ads", "cc-plugin-ads"])
def test_reserved_plugin_prefix_is_rejected(tmp_path: Path, bad_prefix: str) -> None:
    root = tmp_path / bad_prefix
    root.mkdir()
    _populate_fixture_tree(root, plugin_name=bad_prefix)
    errors = audit_repository(root, run_claude_cli=False)
    assert any("reserved prefix" in error for error in errors), errors


def test_missing_plugin_icon_is_rejected(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    (root / "plugins/paid-ads/.claude-plugin/icon.png").unlink()
    errors = audit_repository(root, run_claude_cli=False)
    assert any("icon" in error for error in errors), errors


def test_workflow_security_check_rejects_unpinned_action_and_id_token_write(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    _write(
        root,
        ".github/workflows/ci.yml",
        (
            "name: CI\n"
            "on: [push]\n"
            "permissions:\n"
            "  contents: read\n"
            "  id-token: write\n"
            "jobs:\n"
            "  test:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: actions/checkout@v4\n"
        ),
    )
    errors = audit_repository(root, run_claude_cli=False)
    assert any("40-char commit SHA" in error for error in errors), errors
    assert any("id-token: write" in error for error in errors), errors


def test_no_dependabot_automerge_workflow() -> None:
    assert not (REPO_ROOT / ".github/workflows/dependabot-automerge.yml").exists()
    for workflow_path in (REPO_ROOT / ".github/workflows").glob("*.yml"):
        workflow = workflow_path.read_text(encoding="utf-8")
        assert "gh pr merge" not in workflow
        assert "gh pr review" not in workflow


def test_live_workflows_are_valid_sha_pinned_and_v3_aligned() -> None:
    ci = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    canary = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/freshness-canary.yml").read_text(encoding="utf-8")
    )
    workflow_files = [
        p.relative_to(REPO_ROOT).as_posix()
        for p in sorted((REPO_ROOT / ".github/workflows").glob("*.yml"))
    ]
    assert release._audit_workflows(REPO_ROOT, workflow_files) == []

    jobs = ci["jobs"]
    assert "ecosystem-live" not in jobs
    assert "verify_target_lock.py" not in (REPO_ROOT / ".github/workflows/ci.yml").read_text(
        encoding="utf-8"
    )
    assert jobs["core-tests"]["strategy"]["matrix"]["python-version"] == ["3.11", "3.12", "3.13"]
    installer_matrix = jobs["installer-matrix"]["strategy"]["matrix"]
    assert "macos-15-intel" not in installer_matrix["os"]
    assert "ubuntu-24.04-arm" in installer_matrix["os"]
    assert installer_matrix["python-version"] == ["3.12", "3.13"]
    assert "changes" in jobs["installer-matrix"]["needs"]
    assert "changes" in jobs["managed-install-matrix"]["needs"]
    assert "changes" in jobs["macos-pdf"]["needs"]
    assert jobs["macos-pdf"]["runs-on"] == "macos-15"
    assert "macos-pdf" in jobs["validate"]["needs"]
    validate_step = jobs["validate"]["steps"][0]
    assert "RUN_MACOS_PDF" in validate_step["env"]
    assert "MACOS_PDF_RESULT" in validate_step["env"]
    assert "$MACOS_PDF_RESULT" in validate_step["run"]
    assert "pip install --no-deps -e ." not in (REPO_ROOT / ".github/workflows/ci.yml").read_text(
        encoding="utf-8"
    )

    # Every checkout across all workflows must disable persisted credentials
    for wf_name in ("ci.yml", "codeql.yml", "freshness-canary.yml"):
        wf_doc = yaml.safe_load((REPO_ROOT / ".github/workflows" / wf_name).read_text(encoding="utf-8"))
        for job_id, job in wf_doc["jobs"].items():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    assert step.get("with", {}).get("persist-credentials") is False, (
                        f"{wf_name}#{job_id} checkout must set persist-credentials: false"
                    )

    # Freshness canary splits read-only audit from issues:write notify
    assert canary["permissions"] == {}
    assert canary["jobs"]["audit"]["permissions"] == {"contents": "read"}
    assert canary["jobs"]["notify"]["permissions"] == {"issues": "write"}
    assert "audit" in canary["jobs"]["notify"]["needs"]
    canary_text = (REPO_ROOT / ".github/workflows/freshness-canary.yml").read_text(encoding="utf-8")
    assert '--author "app/github-actions"' in canary_text
    assert '--label "freshness-canary"' in canary_text
    assert any(
        entry.get("cron") == "0 9 * * 1" for entry in canary[True]["schedule"]
    )

    # CodeQL uses job-level permissions and covers python, javascript-typescript, and actions
    codeql = yaml.safe_load((REPO_ROOT / ".github/workflows/codeql.yml").read_text(encoding="utf-8"))
    assert codeql["permissions"] == {}
    assert codeql["jobs"]["analyze"]["permissions"] == {
        "contents": "read",
        "security-events": "write",
    }
    assert codeql["jobs"]["analyze"]["strategy"]["matrix"]["language"] == [
        "python",
        "javascript-typescript",
        "actions",
    ]


@pytest.mark.parametrize(
    "path",
    ["../escape", "/absolute", r"windows\separator", "aux.txt", "safe/../escape"],
)
def test_portable_paths_reject_unsafe_names(path: str) -> None:
    assert validate_portable_path(path)


def test_audit_checks_frontmatter_sensitive_content_codenames_and_dashes(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    assert audit_repository(root, run_claude_cli=False) == []

    skill = root / "plugins/paid-ads/skills/ads-google/SKILL.md"
    skill.write_text(
        "---\nname: wrong-name\ndescription: Google Ads.\n---\n",
        encoding="utf-8",
    )
    assert any("frontmatter name" in error for error in audit_repository(root, run_claude_cli=False))

    skill.write_text(
        "---\nname: ads-google\ndescription: Google Ads.\nmodel: opus\n---\n",
        encoding="utf-8",
    )
    assert any(
        "non-portable frontmatter" in error
        for error in audit_repository(root, run_claude_cli=False)
    )

    skill.write_text(
        "---\nname: ads-google\ndescription: Google Ads.\n---\n"
        "Local file: /var/ho" + "me/someone/private.txt\n",
        encoding="utf-8",
    )
    assert any("Unix home path" in error for error in audit_repository(root, run_claude_cli=False))

    skill.write_text(
        "---\nname: ads-google\ndescription: Google Ads.\n---\n"
        "Private source: ~/Docu" + "ments/client-research.txt\n",
        encoding="utf-8",
    )
    assert any(
        "personal tilde path" in error for error in audit_repository(root, run_claude_cli=False)
    )

    skill.write_text(
        "---\nname: ads-google\ndescription: Google Ads.\n---\n"
        "Typographic dash \u2014 rejected.\n",
        encoding="utf-8",
    )
    assert any(
        "typographic em/en dash" in error
        for error in audit_repository(root, run_claude_cli=False)
    )

    skill.write_text(
        "---\nname: ads-google\ndescription: Google Ads.\n---\n"
        "Internal note: " + "Fa" + "ble reference.\n",
        encoding="utf-8",
    )
    assert any(
        "internal codename" in error for error in audit_repository(root, run_claude_cli=False)
    )


def test_audit_rejects_sensitive_artifacts_and_binary_tokens(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    database = root / "assets/cache.sqlite3"
    database.parent.mkdir(parents=True, exist_ok=True)
    database.write_bytes(b"SQLite format 3\x00")
    _git(root, "add", "-f", "assets/cache.sqlite3")
    assert any(
        "sensitive artifact" in error for error in audit_repository(root, run_claude_cli=False)
    )

    binary_root = tmp_path / "binary"
    binary_root.mkdir()
    root = _repository(binary_root)
    binary = root / "assets/provider-response.bin"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(b"\x00\x01gh" + b"p_" + b"A" * 24 + b"\x00")
    _git(root, "add", "assets/provider-response.bin")
    assert any(
        "possible GitHub token" in error for error in audit_repository(root, run_claude_cli=False)
    )


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-16"])
def test_audit_rejects_utf16_encoded_tokens(tmp_path: Path, encoding: str) -> None:
    root = _repository(tmp_path)
    token = "gh" + "p_" + "A" * 24
    fixture = root / "assets/exported-settings.bin"
    fixture.parent.mkdir(parents=True, exist_ok=True)
    fixture.write_bytes(f"token={token}\n".encode(encoding))
    assert token.encode("utf-8") not in fixture.read_bytes()
    _git(root, "add", "assets/exported-settings.bin")
    errors = audit_repository(root, run_claude_cli=False)
    assert any(
        "possible GitHub token" in error and "utf-16" in error for error in errors
    ), errors


def test_audit_rejects_case_insensitive_path_collisions(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    blob = (
        subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=root,
            input=b"---\nname: Ads-Google\ndescription: collision fixture.\n---\n",
            check=True,
            capture_output=True,
        )
        .stdout.decode("ascii")
        .strip()
    )
    _git(
        root,
        "update-index",
        "--add",
        "--cacheinfo",
        f"100644,{blob},plugins/paid-ads/skills/Ads-Google/SKILL.md",
    )
    errors = audit_repository(root, include_untracked=False, run_claude_cli=False)
    assert any("case-insensitive path collision" in error for error in errors)


def test_package_emits_deterministic_release_and_single_root_claude_ai_skill_zip(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    first = build_release(root, tmp_path / "dist-a", run_claude_cli=False)
    second = build_release(root, tmp_path / "dist-b", run_claude_cli=False)

    assert first["archive"].name == "paid-ads-3.0.0.zip"
    assert first["skill_archive"].name == "paid-ads-3.0.0-claude-ai-skill.zip"
    assert hashlib.sha256(first["archive"].read_bytes()).digest() == hashlib.sha256(
        second["archive"].read_bytes()
    ).digest()
    assert hashlib.sha256(first["skill_archive"].read_bytes()).digest() == hashlib.sha256(
        second["skill_archive"].read_bytes()
    ).digest()
    assert first["manifest"].read_bytes() == second["manifest"].read_bytes()
    assert first["sbom"].read_bytes() == second["sbom"].read_bytes()
    assert first["checksums"].read_bytes() == second["checksums"].read_bytes()
    verify_release(tmp_path / "dist-a", expected_commit=_commit(root), repository_root=root)

    with zipfile.ZipFile(first["archive"]) as archive:
        names = archive.namelist()
        assert "paid-ads-3.0.0/plugins/paid-ads/skills/ads/SKILL.md" in names
        assert not any(
            excluded in name
            for name in names
            for excluded in ("research/", "research-sources/", "tests/")
        )
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist())

    with zipfile.ZipFile(first["skill_archive"]) as skill_zip:
        skill_names = skill_zip.namelist()
        assert "ads/SKILL.md" in skill_names
        assert "ads/references/google-audit.md" in skill_names
        assert "ads/skills/ads-google/SKILL.md" in skill_names
        assert "ads/skills/ads-plan/assets/saas.md" in skill_names
        assert "ads-google/SKILL.md" not in skill_names
        assert "ads-plan/assets/saas.md" not in skill_names
        assert all(name.startswith("ads/") for name in skill_names)
        assert {name.split("/", 1)[0] for name in skill_names} == {"ads"}
        assert not any(name.endswith(".py") for name in skill_names)
        assert not any(name.startswith("paid-ads-") for name in skill_names)
        assert all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in skill_zip.infolist())

    sbom = json.loads(first["sbom"].read_text(encoding="utf-8"))
    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["specVersion"] == "1.5"
    component_names = {c["name"] for c in sbom["components"]}
    assert {"requests", "urllib3", "cryptography", "pillow", "weasyprint"} <= component_names
    assert "pytest" not in component_names
    assert all(component["scope"] == "required" for component in sbom["components"])


def test_verify_rejects_multi_root_claude_ai_skill_zip(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    dist = tmp_path / "dist-multiroot"
    artifacts = build_release(root, dist, run_claude_cli=False)
    skill_zip_path = artifacts["skill_archive"]

    # Rewrite skill zip with a forbidden second top-level directory (ads-google/SKILL.md)
    with zipfile.ZipFile(skill_zip_path, "r") as original:
        entries = [(info, original.read(info.filename)) for info in original.infolist()]
    with zipfile.ZipFile(skill_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as rewritten:
        for info, data in entries:
            name = (
                "ads-google/SKILL.md"
                if info.filename == "ads/skills/ads-google/SKILL.md"
                else info.filename
            )
            new_info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            rewritten.writestr(new_info, data)

    new_bytes = skill_zip_path.read_bytes()
    manifest = json.loads(artifacts["manifest"].read_text(encoding="utf-8"))
    manifest["skill_archive"]["sha256"] = hashlib.sha256(new_bytes).hexdigest()
    manifest["skill_archive"]["size"] = len(new_bytes)
    artifacts["manifest"].write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    checksum_lines = []
    for target_name in sorted(
        (
            artifacts["archive"].name,
            artifacts["skill_archive"].name,
            "release-manifest.json",
            "sbom.cdx.json",
        )
    ):
        digest = hashlib.sha256((dist / target_name).read_bytes()).hexdigest()
        checksum_lines.append(f"{digest}  {target_name}")
    artifacts["checksums"].write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")

    with pytest.raises(ReleaseError, match="exactly one top-level directory 'ads'"):
        verify_release(dist, expected_commit=_commit(root), repository_root=root)


def test_audit_package_verify_and_sbom_work_without_git(tmp_path: Path) -> None:
    root = _repository(tmp_path, git_init=False)
    assert not (root / ".git").exists()
    assert audit_repository(root, run_claude_cli=False) == []

    sbom = build_sbom(root, "paid-ads", "3.0.0")
    assert sbom["bomFormat"] == "CycloneDX"
    assert any(
        prop == {"name": "claude-ads:source-commit", "value": "non-git-snapshot"}
        for prop in sbom["metadata"]["properties"]
    )

    artifacts = build_release(root, tmp_path / "dist-nogit", run_claude_cli=False)
    verify_release(tmp_path / "dist-nogit", repository_root=root)
    assert (tmp_path / "dist-nogit/paid-ads-3.0.0.zip").is_file()
    assert (tmp_path / "dist-nogit/paid-ads-3.0.0-claude-ai-skill.zip").is_file()
    assert (tmp_path / "dist-nogit/sbom.cdx.json").is_file()
    assert (tmp_path / "dist-nogit/SHA256SUMS").is_file()
    assert len(artifacts) == 5


def test_verify_detects_archive_and_sbom_tampering(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    artifacts = build_release(root, tmp_path / "dist", run_claude_cli=False)
    artifacts["archive"].write_bytes(artifacts["archive"].read_bytes() + b"tampered")
    with pytest.raises(ReleaseError, match="checksum mismatch"):
        verify_release(tmp_path / "dist", expected_commit=_commit(root), repository_root=root)

    second_dir = tmp_path / "dist2"
    artifacts2 = build_release(root, second_dir, run_claude_cli=False)
    sbom = json.loads(artifacts2["sbom"].read_text(encoding="utf-8"))
    sbom["components"][0]["scope"] = "optional"
    artifacts2["sbom"].write_text(
        json.dumps(sbom, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    lines = artifacts2["checksums"].read_text(encoding="utf-8").splitlines()
    artifacts2["checksums"].write_text(
        "\n".join(
            f"{hashlib.sha256(artifacts2['sbom'].read_bytes()).hexdigest()}  sbom.cdx.json"
            if line.endswith("  sbom.cdx.json")
            else line
            for line in lines
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ReleaseError, match="requirements.lock projection"):
        verify_release(second_dir, expected_commit=_commit(root), repository_root=root)


def test_package_requires_clean_head_subject_by_default(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    (root / "README.md").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(ReleaseError, match="clean index and worktree"):
        build_release(root, tmp_path / "dist", run_claude_cli=False)


def test_sensitive_artifact_ignore_patterns_are_present() -> None:
    patterns = {
        line.strip()
        for line in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert {
        "*.log",
        "*.db",
        "*.sqlite",
        "*.sqlite3",
        "credentials*",
        "secrets*",
        "config.local.*",
        ".audit-venv/",
        "venv/",
        "google-ads.yaml",
        "*.p8",
        "token.json",
        ".netrc",
        ".npmrc",
        ".mypy_cache/",
        ".ruff_cache/",
        ".coverage",
    } <= patterns


def test_release_grounding_and_vulnerability_gates_on_live_repo() -> None:
    as_of = date(2026, 12, 12)
    result = check_grounding_and_capabilities(REPO_ROOT, as_of)
    assert result["platform_count"] == 12
    assert result["enabled_scoring_profile_count"] == 2
    assert result["disabled_scoring_profile_count"] == 10
    assert result["registered_control_count"] > 0

    vuln = check_vulnerability_exceptions(REPO_ROOT, as_of)
    assert vuln["exception_count"] == 0
    assert date.fromisoformat(str(vuln["expires_at"])) >= as_of

    with pytest.raises(ReleaseError, match="expired"):
        check_vulnerability_exceptions(
            REPO_ROOT, date.fromisoformat(str(vuln["expires_at"])) + timedelta(days=1)
        )


def test_live_release_gate_passes() -> None:
    report = evaluate_release_gate(
        REPO_ROOT, as_of=date(2026, 12, 12), run_claude_cli=False
    )
    assert report["release_gate_satisfied"] is True, report
    assert "tree_sha" in report["subject"]
    assert len(str(report["subject"]["tree_sha"])) == 40


def test_release_gate_report_is_accepted_by_product_status(tmp_path: Path) -> None:
    from claude_ads_core.product_status import evaluate_product_status

    report = evaluate_release_gate(
        REPO_ROOT, as_of=date(2026, 12, 12), run_claude_cli=False
    )
    gate_path = tmp_path / "gate.json"
    gate_path.write_text(json.dumps(report), encoding="utf-8")
    status = evaluate_product_status(
        REPO_ROOT, as_of=date(2026, 12, 12), release_gate_path=gate_path
    )
    assert status["release_gate"]["release_gate_satisfied"] is True


def test_release_cli_catches_subprocess_timeout_cleanly(tmp_path: Path, monkeypatch) -> None:
    root = _repository(tmp_path)
    monkeypatch.setattr(release.shutil, "which", lambda _cmd: "/usr/bin/claude")
    monkeypatch.delenv("CLAUDE_ADS_SKIP_CLAUDE_CLI", raising=False)
    real_run = subprocess.run

    def raise_timeout_on_claude(*args, **kwargs):
        cmd = args[0] if args else kwargs.get("args", [])
        if cmd and cmd[0] == "claude":
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=30)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(release.subprocess, "run", raise_timeout_on_claude)
    errors = audit_repository(root, run_claude_cli=True)
    assert any("timed out" in err for err in errors), errors


def test_release_verifier_agent_scopes_bash_tools() -> None:
    text = (REPO_ROOT / ".claude/agents/release-verifier.md").read_text(encoding="utf-8")
    tools_line = next(line for line in text.splitlines() if line.startswith("tools:"))
    tokens = [tok.strip() for tok in tools_line.split(":", 1)[1].split(",")]
    assert "Bash" not in tokens
    assert "Bash(pytest:*)" in tokens
    assert "Bash(python3 tools/release.py audit:*)" in tokens


def test_plugin_readme_is_required_and_packaged(tmp_path: Path) -> None:
    root = _repository(tmp_path)
    artifacts = build_release(root, tmp_path / "dist", run_claude_cli=False)
    with zipfile.ZipFile(artifacts["archive"]) as archive:
        assert "paid-ads-3.0.0/plugins/paid-ads/README.md" in archive.namelist()

    (root / "plugins/paid-ads/README.md").unlink()
    errors = audit_repository(root, run_claude_cli=False)
    assert any("plugins/paid-ads/README.md" in error for error in errors), errors


def test_ci_metadata_and_lockfile_alignment() -> None:
    pr_template = (REPO_ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text(encoding="utf-8")
    assert "python tools/release.py audit" in pr_template
    assert "scripts/release.py" not in pr_template

    ci_text = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert r"plugins/paid-ads/control-plane/runtime-resources\.txt" in ci_text
    assert r"pyproject\.toml" in ci_text

    codeql = yaml.safe_load((REPO_ROOT / ".github/workflows/codeql.yml").read_text(encoding="utf-8"))
    assert codeql[True]["push"]["branches"] == ["main"]
    assert codeql[True]["pull_request"]["branches"] == ["main"]

    dependabot = yaml.safe_load((REPO_ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))
    pip_entries = [u for u in dependabot["updates"] if u["package-ecosystem"] == "pip"]
    assert {entry["directory"] for entry in pip_entries} >= {"/", "/plugins/paid-ads"}
    assert all(entry["open-pull-requests-limit"] == 0 for entry in pip_entries)

    runtime_lock = release._parse_hash_lock(REPO_ROOT / "plugins/paid-ads/requirements.lock")
    dev_lock = release._parse_hash_lock(REPO_ROOT / "requirements-dev.lock")
    schema_lock = release._parse_hash_lock(REPO_ROOT / ".github/requirements-schema-tests.lock")
    assert dev_lock["cffi"]["version"] == runtime_lock["cffi"]["version"]
    assert dev_lock["cryptography"]["version"] == runtime_lock["cryptography"]["version"]
    assert dev_lock["pycparser"]["version"] == runtime_lock["pycparser"]["version"]
    assert dev_lock["rpds-py"]["version"] == schema_lock["rpds-py"]["version"]


def test_claude_ai_skill_zip_rewrites_subskill_links_and_binds_contents(tmp_path: Path) -> None:
    """Blocker 2: nested sub-skill relative links resolve inside Skill ZIP and verify_release binds bytes."""
    root = _repository(tmp_path)
    # Add a realistic sub-skill referencing ../ads/references/ and ../ads/SKILL.md
    sub_dir = root / "plugins/paid-ads/skills/ads-google"
    sub_dir.mkdir(parents=True, exist_ok=True)
    (sub_dir / "SKILL.md").write_text(
        "---\n"
        "name: ads-google\n"
        "description: Google Ads audit sub-skill.\n"
        "---\n\n"
        "Load `../ads/references/google-audit.md` and `../ads/SKILL.md`.\n",
        encoding="utf-8",
    )
    ref_dir = root / "plugins/paid-ads/skills/ads/references"
    ref_dir.mkdir(parents=True, exist_ok=True)
    (ref_dir / "google-audit.md").write_text("# Google Audit\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "add subskill with relative references")

    dist = tmp_path / "dist"
    artifacts = build_release(root, dist, run_claude_cli=False)
    verify_release(dist, repository_root=root)

    skill_zip_path = artifacts["skill_archive"]
    with zipfile.ZipFile(skill_zip_path) as zf:
        sub_text = zf.read("ads/skills/ads-google/SKILL.md").decode("utf-8")
    assert "../../references/google-audit.md" in sub_text
    assert "../../SKILL.md" in sub_text
    assert "../ads/references/" not in sub_text
    assert "../ads/SKILL.md" not in sub_text

    # Tampering the Skill ZIP bytes (even if manifest + SHA256SUMS are re-signed) must fail verify_release
    tampered_bytes = skill_zip_path.read_bytes()
    with zipfile.ZipFile(skill_zip_path, "r") as zin:
        items = [(info, zin.read(info.filename)) for info in zin.infolist()]
    with zipfile.ZipFile(skill_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info, raw in items:
            if info.filename == "ads/skills/ads-google/SKILL.md":
                raw = raw + b"\nTampered line.\n"
            zout.writestr(info, raw)
    # Recompute manifest + SHA256SUMS for the tampered Skill ZIP so only member-binding catches it
    new_bytes = skill_zip_path.read_bytes()
    new_sha = release._sha256(new_bytes)
    manifest_path = dist / "release-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["skill_archive"]["sha256"] = new_sha
    manifest["skill_archive"]["size"] = len(new_bytes)
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    sums_lines = []
    for fname in sorted(
        [
            manifest["archive"]["file"],
            manifest["skill_archive"]["file"],
            "release-manifest.json",
            "sbom.cdx.json",
        ]
    ):
        sums_lines.append(f"{release._sha256((dist / fname).read_bytes())}  {fname}")
    (dist / "SHA256SUMS").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
    assert tampered_bytes != new_bytes

    with pytest.raises(ReleaseError, match="differs from verified release source"):
        verify_release(dist, repository_root=root)


def test_package_includes_contributing_guide() -> None:
    assert "CONTRIBUTING.md" in release.PACKAGE_FILES
    assert release.package_files(["CONTRIBUTING.md"]) == ["CONTRIBUTING.md"]


def test_packaged_root_documents_only_link_to_packaged_files() -> None:
    link_re = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")
    root_docs = sorted(
        path for path in release.PACKAGE_FILES if "/" not in path and path.endswith(".md")
    )
    assert {"README.md", "SUPPORT.md", "CONTRIBUTING.md"} <= set(root_docs)
    missing: list[str] = []
    for relative in root_docs:
        text = (REPO_ROOT / relative).read_text(encoding="utf-8")
        for target in link_re.findall(text):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith("/"):
                continue
            target = target.rstrip("/")
            if not (REPO_ROOT / target).exists():
                missing.append(f"{relative} -> {target} (absent from repository)")
                continue
            if (REPO_ROOT / target).is_dir():
                if not any(prefix.rstrip("/") == target for prefix in release.PACKAGE_PREFIXES) and not (
                    target.startswith(tuple(release.PACKAGE_PREFIXES))
                ):
                    missing.append(f"{relative} -> {target}/ (directory not packaged)")
                continue
            if not release.package_files([target]):
                missing.append(f"{relative} -> {target} (not packaged)")
    assert missing == []
