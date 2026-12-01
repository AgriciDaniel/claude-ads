"""Local subprocess isolation tests, separate from host mod-kit tree tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import sysconfig
import venv

import pytest

SOURCE = Path(__file__).parents[1] / 'hooks' / 'launcher.mjs'
LOADER = re.search(r'PYTHON_LOADER = `(.*?)`;', SOURCE.read_text(), re.S).group(1)


def core(root, *, layout='source'):
    subpath = {
        'source': 'claude_ads_core',
        'plugin': 'plugins/paid-ads/claude_ads_core',
        'standalone': 'scripts/claude_ads_core',
    }[layout]
    package = root / subpath
    package.mkdir(parents=True)
    (package / '__init__.py').write_text('')
    (package / 'cli.py').write_text('''import json, importlib.util

def main(args):
    available = importlib.util.find_spec("cockpit_pdf_dependency") is not None
    print(json.dumps({"args": args, "optional_pdf_dependency_visible": available}))
    return 0
''')


def run(python, root, cwd, env=None):
    return subprocess.run([str(python), '-I', '-S', '-c', LOADER, str(root),
                           'cockpit', 'doctor', '--policy-root', str(root)],
                          cwd=cwd, env=env, text=True, capture_output=True, timeout=20)


@pytest.mark.parametrize('layout', ['source', 'plugin', 'standalone'])
def test_source_plugin_and_verified_standalone_layout(tmp_path, layout):
    root = tmp_path / 'core'
    core(root, layout=layout)
    result = run(sys.executable, root, tmp_path)
    assert result.returncode == 0
    assert json.loads(result.stdout)['args'][:2] == ['cockpit', 'doctor']


def test_ancestor_symlink_root_works_while_nested_symlinks_fail_closed(tmp_path):
    real_parent = tmp_path / 'real-home'
    root = real_parent / 'repo'
    core(root, layout='plugin')
    ancestor_link = tmp_path / 'home-link'
    try:
        ancestor_link.symlink_to(real_parent, target_is_directory=True)
    except OSError:
        pytest.skip('symlink creation unavailable on this host')
    through_ancestor = ancestor_link / 'repo'
    result = run(sys.executable, through_ancestor, tmp_path)
    assert result.returncode == 0
    assert json.loads(result.stdout)['args'][:2] == ['cockpit', 'doctor']

    # A symlinked relative path inside the root must still fail closed.
    outside = tmp_path / 'outside-core'
    outside.mkdir()
    (outside / '__init__.py').write_text('')
    (outside / 'cli.py').write_text('def main(args): return 0\n')
    linked_pkg = root / 'plugins' / 'paid-ads' / 'claude_ads_core' / 'evil.py'
    linked_pkg.symlink_to(outside / 'cli.py')
    result = run(sys.executable, through_ancestor, tmp_path)
    assert result.returncode == 2
    assert json.loads(result.stdout) == {'error': 'Trusted core unavailable or configuration unsafe'}


def test_environment_and_working_directory_import_poisoning(tmp_path):
    root = tmp_path / 'core'
    core(root)
    poison = tmp_path / 'poison'
    poison.mkdir()
    for module in ['json', 'pathlib', 'tempfile', 'sysconfig', 'sitecustomize', 'usercustomize']:
        (poison / f'{module}.py').write_text('raise RuntimeError("poison imported")')
    (poison / 'claude_ads_core').mkdir()
    (poison / 'claude_ads_core' / '__init__.py').write_text('raise RuntimeError("poison core imported")')
    env = {**os.environ, 'PYTHONPATH':str(poison), 'PYTHONHOME':str(poison),
           'PYTHONUSERBASE':str(poison), 'PYTHONSTARTUP':str(poison / 'sitecustomize.py')}
    result = run(sys.executable, root, poison, env)
    assert result.returncode == 0
    assert 'poison imported' not in result.stdout + result.stderr


def _venv_site_dir(environment: Path) -> Path:
    scheme = 'venv' if 'venv' in sysconfig.get_scheme_names() else ('nt' if os.name == 'nt' else 'posix_prefix')
    paths = sysconfig.get_paths(scheme=scheme, vars={'base': str(environment), 'platbase': str(environment)})
    return Path(paths['purelib'])


def test_bound_venv_dependencies_visible_without_pth_execution(tmp_path):
    root = tmp_path / 'core'
    core(root)
    environment = tmp_path / 'trusted-python'
    venv.EnvBuilder(with_pip=False).create(environment)
    python = environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    site = _venv_site_dir(environment)
    site.mkdir(parents=True, exist_ok=True)
    (site / 'cockpit_pdf_dependency.py').write_text('AVAILABLE = True')
    marker = tmp_path / 'pth-executed'
    (site / 'untrusted.pth').write_text(f'import pathlib; pathlib.Path({str(marker)!r}).touch()\n')
    result = run(python, root, tmp_path)
    assert result.returncode == 0
    assert json.loads(result.stdout)['optional_pdf_dependency_visible'] is True
    assert not marker.exists()


def test_symlinked_core_and_dependency_escape_fail_closed(tmp_path):
    root = tmp_path / 'core'
    core(root)
    link = tmp_path / 'linked-core'
    try:
        link.symlink_to(root, target_is_directory=True)
    except OSError:
        pytest.skip('symlink creation unavailable on this host')
    result = run(sys.executable, link, tmp_path)
    assert result.returncode == 2
    assert json.loads(result.stdout) == {'error':'Trusted core unavailable or configuration unsafe'}
    assert str(tmp_path) not in result.stdout
    environment = tmp_path / 'trusted-python'
    venv.EnvBuilder(with_pip=False).create(environment)
    python = environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    site = _venv_site_dir(environment)
    for path in site.iterdir():
        assert path.name in {'README.txt'}
        path.unlink()
    site.rmdir()
    external = tmp_path / 'external-site'
    external.mkdir()
    site.symlink_to(external, target_is_directory=True)
    result = run(python, root, tmp_path)
    assert result.returncode == 2
    assert json.loads(result.stdout)['error'] == 'Trusted core unavailable or configuration unsafe'


def demo_call(python, root, *args, env=None):
    return subprocess.run([str(python), '-I', '-S', '-c', LOADER, str(root), *args],
                          cwd=root, env=env, text=True, capture_output=True, timeout=20)


def test_demo_preparation_ignores_tmpdir_and_uses_bound_fresh_destination(tmp_path):
    root = tmp_path / 'core'
    core(root)
    env = {**os.environ, 'TMPDIR':str(root), 'TEMP':str(root), 'TMP':str(root)}
    result = demo_call(sys.executable, root, 'demo-prepare', str(root), env=env)
    if os.name == 'nt' and result.returncode != 0:
        pytest.skip('conventional isolated Windows temp directory unavailable')
    assert result.returncode == 0
    prepared = json.loads(result.stdout)
    destination = Path(prepared['runs_root'])
    assert destination.name == 'runs'
    assert destination.parent.name.startswith('claude-ads-demo-')
    assert not destination.exists()
    assert not destination.is_relative_to(root)
    assert prepared['policy_root'] == str(destination / '_policy')
    (root / 'claude_ads_core' / 'cockpit.py').write_text('''def create_demo(destination, policy_root):
    return {"interface_version":"1.0.0", "runs_root":str(destination), "policy_root":str(destination / "_policy"), "steps":[]}
''')
    setup = demo_call(sys.executable, root, 'demo-setup', str(destination))
    assert setup.returncode == 0
    assert json.loads(setup.stdout)['runs_root'] == prepared['runs_root']
    cleanup = demo_call(sys.executable, root, 'demo-cleanup', str(destination))
    assert cleanup.returncode == 0
    assert json.loads(cleanup.stdout)['cleaned'] is True
    assert not destination.parent.exists()


def test_demo_cleanup_refuses_non_demo_targets(tmp_path):
    root = tmp_path / 'core'
    core(root)
    client_dir = tmp_path / 'client-runs'
    client_dir.mkdir()
    result = demo_call(sys.executable, root, 'demo-cleanup', str(client_dir))
    assert result.returncode == 2
    assert client_dir.exists()


def test_demo_loader_refuses_helper_root_substitution(tmp_path):
    root = tmp_path / 'core'
    core(root)
    (root / 'claude_ads_core' / 'cockpit.py').write_text('''def create_demo(destination, policy_root):
    return {"interface_version":"1.0.0", "runs_root":str(policy_root), "policy_root":str(policy_root / "_policy"), "steps":[]}
''')
    allocation = demo_call(sys.executable, root, 'demo-prepare')
    if os.name == 'nt' and allocation.returncode != 0:
        pytest.skip('conventional isolated Windows temp directory unavailable')
    prepared = json.loads(allocation.stdout)
    result = demo_call(sys.executable, root, 'demo-setup', prepared['runs_root'])
    assert result.returncode == 2
    assert json.loads(result.stdout) == {'error':'Trusted core unavailable or configuration unsafe'}
    assert str(root) not in result.stdout


def test_demo_loader_refuses_arbitrary_or_existing_destination(tmp_path):
    root = tmp_path / 'core'
    core(root)
    (root / 'claude_ads_core' / 'cockpit.py').write_text('def create_demo(*args):\n    raise AssertionError("must not enter core helper")\n')
    result = demo_call(sys.executable, root, 'demo-setup', str(root / 'runs'))
    assert result.returncode == 2
    allocation = demo_call(sys.executable, root, 'demo-prepare')
    if os.name == 'nt' and allocation.returncode != 0:
        pytest.skip('conventional isolated Windows temp directory unavailable')
    prepared = json.loads(allocation.stdout)
    Path(prepared['runs_root']).mkdir()
    result = demo_call(sys.executable, root, 'demo-setup', prepared['runs_root'])
    assert result.returncode == 2


def test_demo_setup_refuses_destination_outside_demo_temp_base(tmp_path):
    root = tmp_path / 'core'
    core(root)
    (root / 'claude_ads_core' / 'cockpit.py').write_text(
        'def create_demo(*args):\n    raise AssertionError("must not enter core helper outside temp_base")\n'
    )
    outside_parent = tmp_path / 'nested' / 'claude-ads-demo-escape'
    outside_parent.mkdir(parents=True)
    target = outside_parent / 'runs'
    result = demo_call(sys.executable, root, 'demo-setup', str(target))
    assert result.returncode == 2
    assert json.loads(result.stdout) == {'error': 'Trusted core unavailable or configuration unsafe'}
    assert not target.exists()


def test_venv_loader_uses_venv_scheme_even_when_default_scheme_is_posix_local(tmp_path):
    root = tmp_path / 'core'
    core(root)
    environment = tmp_path / 'ubuntu-style-venv'
    venv.EnvBuilder(with_pip=False).create(environment)
    python = environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    site = _venv_site_dir(environment)
    site.mkdir(parents=True, exist_ok=True)
    (site / 'cockpit_pdf_dependency.py').write_text('AVAILABLE = True')

    # Simulate Debian/Ubuntu where default sysconfig.get_paths() returns <base>/local/.../dist-packages
    # unless scheme="venv" is explicitly passed.
    harness = f"""import sys, sysconfig
orig_get_paths = sysconfig.get_paths
def debian_like_get_paths(scheme=None, vars=None, expand=True):
    if scheme is None:
        base = (vars or {{}}).get("base", sys.prefix)
        return {{"purelib": base + "/local/lib/python3/dist-packages", "platlib": base + "/local/lib/python3/dist-packages"}}
    return orig_get_paths(scheme=scheme, vars=vars, expand=expand)
sysconfig.get_paths = debian_like_get_paths
exec({LOADER!r}, {{"__name__": "__main__"}})
"""
    result = subprocess.run(
        [str(python), '-I', '-S', '-c', harness, str(root), 'cockpit', 'doctor', '--policy-root', str(root)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout)['optional_pdf_dependency_visible'] is True


def test_system_python_skips_external_usr_local_symlink_and_runs_cleanly(tmp_path):
    root = tmp_path / 'core'
    core(root)
    # Verify real /usr/bin/python3 on POSIX hosts (including Fedora Atomic where /usr/local -> /var/usrlocal).
    system_python = Path('/usr/bin/python3')
    if os.name == 'posix' and system_python.is_file():
        live = run(system_python, root, tmp_path)
        assert live.returncode == 0
        assert json.loads(live.stdout)['args'][:2] == ['cockpit', 'doctor']

    # Also simulate Fedora Atomic where /usr/local/lib/.../site-packages exists and resolves to /var/usrlocal/...
    # outside sys.base_prefix: loader must skip the external path rather than crashing or adding it to sys.path.
    external_usrlocal = tmp_path / 'var_usrlocal' / 'site-packages'
    external_usrlocal.mkdir(parents=True)
    (external_usrlocal / 'cockpit_pdf_dependency.py').write_text('AVAILABLE = True')
    harness = f"""import pathlib, sys, sysconfig
orig_get_paths = sysconfig.get_paths
orig_exists = pathlib.Path.exists
def fake_exists(self):
    if self.name == "pyvenv.cfg":
        return False
    return orig_exists(self)
def atomic_get_paths(scheme=None, vars=None, expand=True):
    if scheme is None:
        return {{"purelib": {str(external_usrlocal)!r}, "platlib": {str(external_usrlocal)!r}}}
    return orig_get_paths(scheme=scheme, vars=vars, expand=expand)
pathlib.Path.exists = fake_exists
sysconfig.get_paths = atomic_get_paths
exec({LOADER!r}, {{"__name__": "__main__"}})
"""
    result = subprocess.run(
        [str(sys.executable), '-I', '-S', '-c', harness, str(root), 'cockpit', 'doctor', '--policy-root', str(root)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload['args'][:2] == ['cockpit', 'doctor']
    assert payload['optional_pdf_dependency_visible'] is False
