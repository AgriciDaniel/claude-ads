"""Local cockpit security, contracts and real artifact-flow checks."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from claude_ads_core.cockpit import (CockpitError, action, compare, create_demo, doctor,
                                     publish, snapshot, _source_state, _claim_state)
from claude_ads_core.cockpit_contracts import (CockpitContractError, validate_cockpit_contract)
from claude_ads_core.cockpit_io import Directory, MAX_BYTES, decode, digest, encode
from claude_ads_core.contracts import PLATFORMS, validate_contract

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Descriptor IO intentionally fails closed on non-POSIX hosts')


@pytest.fixture
def demo(tmp_path, repo_root):
    result = create_demo(tmp_path / 'runs', repo_root)
    return Path(result['runs_root']), Path(result['policy_root'])


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    path.write_bytes(encode(value))


def reindex(root, run='demo-current'):
    index = read(root / run / 'cockpit.json')
    for row in index['inputs'] + index['artifacts']:
        path = root / run / row['path']
        if path.exists():
            row['sha256'] = digest(path.read_bytes())
    write(root / run / 'cockpit.json', index)


def change_manifest(root, function, run='demo-current'):
    manifest = read(root / run / 'manifest.json')
    function(manifest)
    write(root / run / 'manifest.json', manifest)
    report = read(root / run / 'report.json')
    report['run_manifest'] = manifest
    write(root / run / 'report.json', report)
    reindex(root, run)


def test_demo_isolated_and_profiles_disabled(demo, repo_root):
    root, policy = demo
    assert policy != repo_root
    result = doctor(policy, root)
    assert result['status'] == 'ok'
    assert {p['platform'] for p in result['profiles']} == PLATFORMS
    assert all(p['status'] == 'disabled' for p in result['profiles'])
    assert {r['id'] for r in result['runs']} == {'demo-current', 'demo-baseline', 'demo-corrected', 'demo-stale', 'demo-needs-input', 'demo-partial', 'demo-showcase'}
    assert snapshot(root, 'demo-current', policy)['workflow_status'] == 'completed'
    assert snapshot(root, 'demo-needs-input', policy)['workflow_status'] == 'running'
    assert snapshot(root, 'demo-stale', policy)['findings'][0]['evidence_status'] == 'stale'
    assert snapshot(root, 'demo-partial', policy)['workflow_status'] == 'failed'
    with pytest.raises(CockpitError, match='fresh'):
        create_demo(root, repo_root)


def test_demo_policy_does_not_change_source(tmp_path, repo_root):
    policy = repo_root / 'plugins/paid-ads/control-plane/manifests/scoring-profiles.json'
    before = policy.read_bytes()
    create_demo(tmp_path / 'runs', repo_root)
    assert before == policy.read_bytes()


def test_registered_hash_tampering_is_fatal(demo):
    root, policy = demo
    (root / 'demo-current/account.json').write_text('{}')
    with pytest.raises(CockpitError, match='hash mismatch'):
        snapshot(root, 'demo-current', policy)


def test_artifact_hash_tampering_is_fatal(demo):
    root, policy = demo
    (root / 'demo-current/worker.json').write_text('{}')
    with pytest.raises(CockpitError, match='hash mismatch'):
        snapshot(root, 'demo-current', policy)


def test_missing_input_is_disclosed_and_not_validated(demo):
    root, policy = demo
    (root / 'demo-current/account.json').unlink()
    state = snapshot(root, 'demo-current', policy)
    assert state['inputs'][0]['validation'] == 'missing'
    receipt = action(root, 'demo-current', policy, 'validate-input', input_id='account', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'failed'


def test_missing_artifact_is_fatal(demo):
    root, policy = demo
    (root / 'demo-current/worker.json').unlink()
    with pytest.raises(CockpitError, match='missing'):
        snapshot(root, 'demo-current', policy)


def test_index_is_required(demo):
    root, policy = demo
    (root / 'demo-current/cockpit.json').unlink()
    with pytest.raises(CockpitError, match='Incompatible'):
        snapshot(root, 'demo-current', policy)


@pytest.mark.parametrize('relative', ['../account.json', '/absolute.json', 'a//b.json', 'a/./b.json', 'a/../b.json', 'a\\b.json', 'C:evil.json', 'cockpit/reports/x.json', 'manifest.json'])
def test_unsafe_index_paths_rejected(demo, relative):
    root, policy = demo
    index = read(root / 'demo-current/cockpit.json')
    index['inputs'][0]['path'] = relative
    write(root / 'demo-current/cockpit.json', index)
    with pytest.raises(CockpitError):
        snapshot(root, 'demo-current', policy)


@pytest.mark.parametrize('target', ['account.json', 'worker.json', 'manifest.json', 'cockpit.json'])
def test_symlink_files_rejected(demo, tmp_path, target):
    root, policy = demo
    selected = root / 'demo-current' / target
    outside = tmp_path / 'outside.json'
    outside.write_bytes(selected.read_bytes())
    selected.unlink()
    selected.symlink_to(outside)
    with pytest.raises(CockpitError):
        snapshot(root, 'demo-current', policy)


def test_fifo_and_hardlinks_are_rejected_without_blocking(demo, tmp_path):
    root, policy = demo
    target = root / 'demo-current/account.json'
    target.unlink()
    os.mkfifo(target)
    with pytest.raises(CockpitError, match='regular'):
        snapshot(root, 'demo-current', policy)
    target.unlink()
    source = tmp_path / 'outside'
    source.write_bytes(b'{}')
    os.link(source, target)
    with pytest.raises(CockpitError, match='one link'):
        snapshot(root, 'demo-current', policy)


def test_symlink_root_and_policy_component_rejected(demo, tmp_path):
    root, policy = demo
    link = tmp_path / 'linked'
    link.symlink_to(root, target_is_directory=True)
    with pytest.raises(CockpitError):
        snapshot(link, 'demo-current', policy)
    manifest = policy / 'control-plane/manifests/claim-ledger.json'
    outside = tmp_path / 'claims.json'
    outside.write_bytes(manifest.read_bytes())
    manifest.unlink()
    manifest.symlink_to(outside)
    assert doctor(policy)['status'] == 'blocked'


def test_duplicate_keys_nonfinite_and_size_bounds(demo):
    root, policy = demo
    for value in (b'{"schema_version":"1.0.0","schema_version":"9"}', b'{"bad":NaN}'):
        with pytest.raises(CockpitError):
            decode(value)
    (root / 'demo-current/account.json').write_bytes(b'x' * (MAX_BYTES + 1))
    with pytest.raises(CockpitError, match='bounded'):
        snapshot(root, 'demo-current', policy)


def test_file_substitution_after_read_is_rejected(tmp_path):
    p = tmp_path / 'file.json'
    p.write_bytes(b'{}')
    with Directory(tmp_path) as directory:
        directory.read('file.json')
        p.unlink()
        p.write_bytes(b'{}')
        with pytest.raises(CockpitError, match='changed'):
            directory.verify()


def test_unregistered_files_never_parsed_or_fingerprinted(demo):
    root, policy = demo
    before = snapshot(root, 'demo-current', policy)
    (root / 'demo-current/unregistered.json').write_text('{broken private input')
    after = snapshot(root, 'demo-current', policy)
    assert before['fingerprint'] == after['fingerprint']


def test_unknown_contract_not_inferred_from_valid_content(demo):
    root, policy = demo
    index = read(root / 'demo-current/cockpit.json')
    index['inputs'][0]['contract'] = None
    write(root / 'demo-current/cockpit.json', index)
    assert snapshot(root, 'demo-current', policy)['inputs'][0]['validation'] == 'unchecked'


def test_report_score_and_control_forgery_rejected(demo):
    root, policy = demo
    report = read(root / 'demo-current/report.json')
    report['scoring']['health_score'] = 100
    write(root / 'demo-current/report.json', report)
    reindex(root)
    with pytest.raises(CockpitError, match='canonical'):
        snapshot(root, 'demo-current', policy)


def test_v2_era_report_gets_a_regenerate_message(demo):
    """v2 reports score differently; the error must offer the regenerate path, not only imply tampering."""
    root, policy = demo
    report = read(root / 'demo-current/report.json')
    report['scoring']['evidence_coverage'] = 0.5
    write(root / 'demo-current/report.json', report)
    reindex(root)
    with pytest.raises(CockpitError, match='older Claude Ads.*re-run the audit'):
        snapshot(root, 'demo-current', policy)


def test_worker_and_report_disagreement_rejected(demo):
    root, policy = demo
    worker = read(root / 'demo-current/worker.json')
    worker['findings'][0]['status'] = 'pass'
    write(root / 'demo-current/worker.json', worker)
    reindex(root)
    with pytest.raises(CockpitError, match='disagree'):
        snapshot(root, 'demo-current', policy)


def test_declared_completion_without_result_becomes_partial(demo):
    root, policy = demo
    change_manifest(root, lambda m: m['worker_status'].update(tracking='completed'))
    state = snapshot(root, 'demo-current', policy)
    assert state['completeness'] == 'partial'
    assert state['workflow_status'] == 'unknown'


def test_future_start_and_expired_retention_block(demo):
    root, policy = demo
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    change_manifest(root, lambda m: m['data_lifecycle']['retention'].update(delete_after=past))
    with pytest.raises(CockpitError, match='deadline'):
        snapshot(root, 'demo-current', policy)


def test_verified_deletion_blocks_without_deleting_client_files(demo):
    root, policy = demo
    change_manifest(root, lambda m: m['data_lifecycle']['deletion'].update(status='verified', verification_artifact_locator='deletion.json'))
    before = (root / 'demo-current/account.json').read_bytes()
    with pytest.raises(CockpitError, match='verified deletion'):
        snapshot(root, 'demo-current', policy)
    assert before == (root / 'demo-current/account.json').read_bytes()


def test_future_and_inverted_support_dates_cannot_be_current():
    today = datetime.now(timezone.utc).date()
    row = {'retrieved_at': today.isoformat(), 'refresh_due': today.isoformat()}
    assert _source_state(row, today) == 'current'
    row['retrieved_at'] = (today + timedelta(days=1)).isoformat()
    assert _source_state(row, today) == 'provisional'
    row['retrieved_at'] = today.isoformat()
    row['refresh_due'] = (today - timedelta(days=1)).isoformat()
    assert _source_state(row, today) == 'provisional'
    row = {'verdict': 'verified', 'source_ids': ['source'], 'last_verified': today.isoformat(), 'refresh_due': today.isoformat()}
    assert _claim_state(row, {'source': 'current'}, today) == 'current'
    assert _claim_state(row, {'source': 'stale'}, today) == 'stale'
    assert _claim_state(row, {}, today) == 'missing'
    row['verdict'] = 'demoted'
    assert _claim_state(row, {'source': 'current'}, today) == 'demoted'


def test_evaluation_override_disclosed_and_fingerprint_bound(demo):
    root, policy = demo
    today = datetime.now(timezone.utc).date()
    state = snapshot(root, 'demo-current', policy, as_of=(today + timedelta(days=1)).isoformat())
    assert any('Evaluation-date override' in s for s in state['limitations'])
    receipt = action(root, 'demo-current', policy, 'validate-run', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'blocked'
    assert 'stale' in receipt['diagnostics'][0]
    with pytest.raises(CockpitError):
        snapshot(root, 'demo-current', policy, as_of='invalid')


def test_policy_drift_invalidates_authorization(demo):
    root, policy = demo
    state = snapshot(root, 'demo-current', policy)
    p = policy / 'control-plane/manifests/source-ledger.json'
    payload = read(p)
    payload['generated_at'] = '2026-01-01'
    write(p, payload)
    receipt = action(root, 'demo-current', policy, 'validate-run', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'blocked'
    assert receipt['policy_fingerprint'] != state['policy_fingerprint']


@pytest.mark.parametrize('format', ['markdown', 'html'])
def test_render_outputs_and_receipts_preserved_excluded_from_fingerprint(demo, format):
    root, policy = demo
    state = snapshot(root, 'demo-current', policy)
    receipts = [action(root, 'demo-current', policy, 'render-report', format=format, expected_fingerprint=state['fingerprint']) for _ in range(2)]
    assert all(r['outcome'] == 'succeeded' for r in receipts)
    assert receipts[0]['outputs'][0]['path'] != receipts[1]['outputs'][0]['path']
    for receipt in receipts:
        saved = read(root / 'demo-current/cockpit/receipts' / (receipt['action_id'] + '.json'))
        assert saved == receipt
        output = receipt['outputs'][0]
        data = (root / 'demo-current' / output['path']).read_bytes()
        assert output['sha256'] == digest(data) and output['size'] == len(data)
        assert b'synthetic-demo-account' not in data
    assert snapshot(root, 'demo-current', policy)['fingerprint'] == state['fingerprint']


def test_pdf_missing_dependency_records_blocked_receipt(demo, monkeypatch):
    root, policy = demo
    import claude_ads_core.cockpit as cockpit
    monkeypatch.setattr(
        cockpit.subprocess,
        'run',
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 3, b'', b'untrusted detail'),
    )
    state = snapshot(root, 'demo-current', policy)
    receipt = action(root, 'demo-current', policy, 'render-report', format='pdf', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'blocked' and receipt['outputs'] == []
    assert 'untrusted detail' not in str(receipt)


def test_pdf_bytes_use_same_safe_writer(demo, monkeypatch):
    root, policy = demo
    import claude_ads_core.cockpit as cockpit
    monkeypatch.setattr(
        cockpit.subprocess,
        'run',
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, b'%PDF-1.7\nsynthetic\n', b''),
    )
    state = snapshot(root, 'demo-current', policy)
    receipt = action(root, 'demo-current', policy, 'render-report', format='pdf', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'succeeded'
    assert (root / 'demo-current' / receipt['outputs'][0]['path']).read_bytes().startswith(b'%PDF')


def test_render_failure_records_redacted_receipt(demo, monkeypatch):
    root, policy = demo
    import claude_ads_core.cockpit as cockpit
    monkeypatch.setattr(
        cockpit.subprocess,
        'run',
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args[0], 2, b'', b'password=do-not-print /private/file user@example.com'
        ),
    )
    state = snapshot(root, 'demo-current', policy)
    receipt = action(root, 'demo-current', policy, 'render-report', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'failed'
    assert 'do-not-print' not in str(receipt) and '/private' not in str(receipt)


def test_control_characters_paths_contacts_secrets_redacted(demo):
    root, policy = demo
    report = read(root / 'demo-current/report.json')
    worker = read(root / 'demo-current/worker.json')
    secret = '\x1b[31m password=private-token user@example.com /private/example +12345678910 synthetic-demo-account'
    for document in (report, worker):
        document['findings'][0]['observation'] = secret
    write(root / 'demo-current/report.json', report)
    write(root / 'demo-current/worker.json', worker)
    reindex(root)
    state = snapshot(root, 'demo-current', policy)
    text = json.dumps(state)
    assert all(s not in text for s in ('private-token', 'user@example.com', '/private/example', '+12345678910', 'synthetic-demo-account', '\\u001b'))


def test_three_action_allowlist_and_mandatory_fingerprint(demo):
    root, policy = demo
    with pytest.raises(CockpitError, match='Unsupported'):
        action(root, 'demo-current', policy, 'apply', expected_fingerprint='0' * 64)
    with pytest.raises(CockpitError, match='fingerprint'):
        action(root, 'demo-current', policy, 'validate-run', expected_fingerprint='')


def test_concurrent_action_is_refused_while_the_lock_is_held(demo):
    root, policy = demo
    state = snapshot(root, 'demo-current', policy)
    with Directory(root / 'demo-current') as directory, directory.lock(exclusive=True):
        with pytest.raises(CockpitError, match='busy'):
            action(root, 'demo-current', policy, 'validate-run', expected_fingerprint=state['fingerprint'])
    receipt = action(root, 'demo-current', policy, 'validate-run', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'succeeded'


def test_action_lock_recovers_after_the_holding_process_crashes(demo, repo_root):
    root, policy = demo
    run = root / 'demo-current'
    state = snapshot(root, 'demo-current', policy)
    # The child takes the exclusive lock and dies with os._exit, so no context
    # manager or finalizer runs. Only the OS can release the advisory lock.
    code = ("import os,sys;sys.path.insert(0,sys.argv[1]);"
            "from claude_ads_core.cockpit_io import Directory;"
            "d=Directory(sys.argv[2]);c=d.lock(exclusive=True);c.__enter__();"
            "print('locked',flush=True);sys.stdin.readline();os._exit(3)")
    child = subprocess.Popen([sys.executable, '-I', '-c', code, str(repo_root / 'plugins/paid-ads'), str(run)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'locked'
        with pytest.raises(CockpitError, match='busy'):
            action(root, 'demo-current', policy, 'validate-run', expected_fingerprint=state['fingerprint'])
        assert not (run / 'cockpit').exists()
        child.stdin.write('\n')
        child.stdin.flush()
        assert child.wait(timeout=30) == 3
    finally:
        child.kill()
        child.wait()
        child.stdout.close()
        child.stdin.close()
    assert (run / '.cockpit.lock').is_file()
    receipt = action(root, 'demo-current', policy, 'validate-run', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'succeeded'


def test_unsafe_output_directory_fails_without_overwrite(demo, tmp_path):
    root, policy = demo
    state = snapshot(root, 'demo-current', policy)
    (root / 'demo-current/cockpit').symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(CockpitError, match='history directory'):
        snapshot(root, 'demo-current', policy)
    with pytest.raises(CockpitError):
        action(root, 'demo-current', policy, 'render-report', expected_fingerprint=state['fingerprint'])
    assert not list(tmp_path.glob('reports/*'))


def test_compare_identity_windows_and_absence(demo):
    root, policy = demo
    state = compare(root, 'demo-current', 'demo-baseline', policy)
    assert state['comparison']['findings'][0]['change'] == 'new_failure'
    report = read(root / 'demo-current/report.json')
    worker = read(root / 'demo-current/worker.json')
    report['findings'] = []
    worker['findings'] = []
    write(root / 'demo-current/report.json', report)
    write(root / 'demo-current/worker.json', worker)
    reindex(root)
    state = compare(root, 'demo-current', 'demo-baseline', policy)
    assert state['comparison']['findings'][0]['change'] == 'not_retested'
    account = read(root / 'demo-current/account.json')
    account['account']['account_id'] = 'different-synthetic-account'
    report['account_snapshot'] = account
    write(root / 'demo-current/account.json', account)
    write(root / 'demo-current/report.json', report)
    reindex(root)
    with pytest.raises(CockpitError, match='identities'):
        compare(root, 'demo-current', 'demo-baseline', policy)


def test_compare_window_and_scope_differences_disclosed(demo):
    root, policy = demo
    account = read(root / 'demo-current/account.json')
    report = read(root / 'demo-current/report.json')
    account['window']['start'] = (datetime.now(timezone.utc).date() - timedelta(days=9)).isoformat()
    report['account_snapshot'] = account
    write(root / 'demo-current/account.json', account)
    write(root / 'demo-current/report.json', report)
    change_manifest(root, lambda m: m.update(scopes=['audit', 'google', 'tracking']))
    reindex(root)
    comparison = compare(root, 'demo-current', 'demo-baseline', policy)['comparison']
    assert comparison['comparable'] is False
    assert any('scope differs' in d for d in comparison['differences'])
    assert any('window or currency differs' in d for d in comparison['differences'])


def test_publisher_validates_then_preserves_prior_metadata(demo):
    root, policy = demo
    state = snapshot(root, 'demo-current', policy)
    manifest = read(root / 'demo-current/manifest.json')
    index = read(root / 'demo-current/cockpit.json')
    index['phase'] = 'Actual producer phase'
    result = publish(root, 'demo-current', policy, manifest, index, expected_fingerprint=state['fingerprint'])
    state = snapshot(root, 'demo-current', policy)
    assert result['fingerprint'] == state['fingerprint']
    assert state['phase'] == 'Actual producer phase'
    assert len(list((root / 'demo-current/cockpit/recovery').glob('*/manifest.json'))) == 1
    index['artifacts'][0]['sha256'] = '0' * 64
    before = (root / 'demo-current/cockpit.json').read_bytes()
    with pytest.raises(CockpitError):
        publish(root, 'demo-current', policy, manifest, index, expected_fingerprint=state['fingerprint'])
    assert (root / 'demo-current/cockpit.json').read_bytes() == before


def test_interrupted_publication_fails_closed(demo):
    root, policy = demo
    write(root / 'demo-current/.cockpit-publishing', {'publication_id': 'synthetic-interrupted'})
    with pytest.raises(CockpitError, match='Interrupted'):
        snapshot(root, 'demo-current', policy)


@pytest.mark.parametrize('platform', sorted(PLATFORMS))
def test_all_twelve_profiles_recompute_disabled_canonical_scores(demo, platform):
    root, policy = demo
    run = root / 'demo-current'
    account = read(run / 'account.json')
    account['account']['platform'] = platform
    manifest = read(run / 'manifest.json')
    manifest['adapters'] = [{'platform': platform, 'mode': 'export'}]
    manifest['worker_status'] = {platform: 'completed'}
    worker = read(run / 'worker.json')
    worker.update(platform=platform, findings=[])
    report = read(run / 'report.json')
    report.update(account_snapshot=account, run_manifest=manifest, control_definitions=[], findings=[])
    index = read(run / 'cockpit.json')
    index['inputs'][0]['platform'] = platform
    for name, value in [('account.json', account), ('manifest.json', manifest), ('worker.json', worker), ('report.json', report), ('cockpit.json', index)]:
        write(run / name, value)
    reindex(root)
    scoring = snapshot(root, 'demo-current', policy)['scoring']
    assert scoring == [{'platform': platform, 'health_score': None, 'evidence_coverage': 0.0, 'status': 'insufficient_evidence', 'profile_status': 'disabled'}]


def test_schema_validator_parity_required_unknown_fields_and_literals(demo, repo_root):
    jsonschema = pytest.importorskip('jsonschema')
    root, policy = demo
    state = snapshot(root, 'demo-current', policy)
    receipt = action(root, 'demo-current', policy, 'validate-run', expected_fingerprint=state['fingerprint'])
    payloads = {'cockpit-index': read(root / 'demo-current/cockpit.json'), 'cockpit-snapshot': state, 'cockpit-action-receipt': receipt}
    for name, payload in payloads.items():
        schema = read(repo_root / 'plugins/paid-ads/claude_ads_core/schemas/v1' / (name + '.schema.json'))
        checker = jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())
        validate_cockpit_contract(name, payload)
        checker.validate(payload)
        for key in schema['required']:
            broken = copy.deepcopy(payload)
            del broken[key]
            with pytest.raises(CockpitContractError):
                validate_cockpit_contract(name, broken)
            assert not checker.is_valid(broken)
        for broken in ({**payload, 'unexpected': True}, {**payload, 'schema_version': '9.0.0'}):
            with pytest.raises(CockpitContractError):
                validate_cockpit_contract(name, broken)
            assert not checker.is_valid(broken)
    bad = copy.deepcopy(state)
    bad['findings'][0]['finding']['evidence'] = []
    with pytest.raises(CockpitContractError):
        validate_cockpit_contract('cockpit-snapshot', bad)
    assert not jsonschema.Draft202012Validator(read(repo_root / 'plugins/paid-ads/claude_ads_core/schemas/v1/cockpit-snapshot.schema.json')).is_valid(bad)


def add_packet(root, packet, name):
    path = root / 'demo-current' / name
    write(path, packet)
    index = read(root / 'demo-current/cockpit.json')
    index['artifacts'].append({'id': name.removesuffix('.json'), 'path': name, 'contract': packet['artifact_type'], 'sha256': digest(path.read_bytes())})
    write(root / 'demo-current/cockpit.json', index)


def orchestration_packets(root, repo_root):
    templates = read(repo_root / 'tests/fixtures/workflows/valid-artifacts.json')
    run = copy.deepcopy(templates['orchestration-run'])
    task = copy.deepcopy(templates['orchestration-task'])
    result = copy.deepcopy(templates['orchestration-result'])
    manifest = read(root / 'demo-current/manifest.json')
    account = read(root / 'demo-current/cockpit.json')['inputs'][0]
    for packet in (run, task, result):
        packet['run_id'] = 'demo-current'
    run['privacy_class'] = 'public'
    run['data_lifecycle'] = manifest['data_lifecycle']
    task['privacy_class'] = 'public'
    task['inputs'] = [{'artifact_id': 'account', 'sha256': account['sha256']}]
    result['output_artifacts'] = [{'path': 'orun.json', 'contract': 'orchestration-run', 'sha256': digest(encode(run))}]
    return run, task, result


def test_orchestration_latest_supersedes_and_canonical_gate(demo, repo_root):
    root, policy = demo
    from claude_ads_core.orchestration import evaluate_artifact_gate
    run, task, first = orchestration_packets(root, repo_root)
    second = copy.deepcopy(first)
    second.update(result_id='later-result', supersedes=first['result_id'], created_at='2026-07-11T10:12:00Z')
    gate = evaluate_artifact_gate(run, [task], [first, second], gate_id='test-gate', stage='planning', required_task_ids=[task['task_id']], evaluated_at='2026-07-11T10:13:00Z')
    for packet, name in [(run, 'orun.json'), (task, 'task.json'), (first, 'first.json'), (second, 'second.json'), (gate, 'gate.json')]:
        add_packet(root, packet, name)
    change_manifest(root, lambda m: m['worker_status'].update({'build-plan': 'completed'}))
    state = snapshot(root, 'demo-current', policy)
    assert next(w for w in state['workers'] if w['id'] == 'build-plan')['result_status'] == 'ok'


@pytest.mark.parametrize('failure', ['missing_prior', 'fork', 'role', 'subject', 'task_input', 'result_contract', 'duplicate_root', 'forged_gate'])
def test_orchestration_chain_subject_and_reference_failures(demo, repo_root, failure):
    root, policy = demo
    run, task, result = orchestration_packets(root, repo_root)
    if failure == 'missing_prior':
        result['supersedes'] = 'not-present'
    elif failure == 'role':
        result['role'] = 'different-role'
    elif failure == 'subject':
        result['run_id'] = 'different-run'
    elif failure == 'task_input':
        task['inputs'][0]['sha256'] = '0' * 64
    elif failure == 'result_contract':
        result['output_artifacts'][0]['contract'] = 'media-plan'
    for packet, name in [(run, 'orun.json'), (task, 'task.json'), (result, 'first.json')]:
        add_packet(root, packet, name)
    if failure in {'fork', 'duplicate_root'}:
        for number in range(2 if failure == 'fork' else 1):
            later = copy.deepcopy(result)
            later.update(result_id='later-' + str(number), supersedes=result['result_id'] if failure == 'fork' else None, created_at='2026-07-11T10:12:00Z')
            add_packet(root, later, 'later-' + str(number) + '.json')
    elif failure == 'forged_gate':
        from claude_ads_core.orchestration import evaluate_artifact_gate
        gate = evaluate_artifact_gate(run, [task], [result], gate_id='forged-gate', stage='planning', required_task_ids=[task['task_id']], evaluated_at='2026-07-11T10:13:00Z')
        gate['checks'][0]['message'] = 'Forged verification message'
        add_packet(root, gate, 'gate.json')
    with pytest.raises(CockpitError, match='Orchestration|orchestration'):
        snapshot(root, 'demo-current', policy)


def test_nested_registered_file_and_portable_csv_normalization(demo, repo_root):
    root, policy = demo
    source = repo_root / 'tests/fixtures/exports/google.csv'
    if not source.exists():
        source = next((repo_root / 'tests/fixtures/exports').glob('*google*.csv'))
    run = root / 'demo-current'
    # Remove the report to permit an independent CSV fixture account identity.
    index = read(run / 'cockpit.json')
    index['artifacts'] = [r for r in index['artifacts'] if r['contract'] != 'report-bundle']
    index['inputs'] = [{'id': 'csv', 'path': 'nested/export.csv', 'kind': 'csv', 'contract': 'account-snapshot', 'platform': 'google', 'sha256': digest(source.read_bytes())}]
    (run / 'nested').mkdir()
    (run / 'nested/export.csv').write_bytes(source.read_bytes())
    write(run / 'cockpit.json', index)
    state = snapshot(root, 'demo-current', policy)
    assert state['inputs'][0]['validation'] == 'valid'
    assert state['accounts'][0]['platform'] == 'google'
    receipt = action(root, 'demo-current', policy, 'validate-input', input_id='csv', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'succeeded'


def test_invalid_csv_and_wrong_platform_are_disclosed(demo):
    root, policy = demo
    run = root / 'demo-current'
    index = read(run / 'cockpit.json')
    (run / 'export.csv').write_bytes(b'bad,header\nprivate,body\n')
    index['inputs'].append({'id': 'csv', 'path': 'export.csv', 'kind': 'csv', 'contract': 'account-snapshot', 'platform': 'google', 'sha256': digest((run / 'export.csv').read_bytes())})
    write(run / 'cockpit.json', index)
    state = snapshot(root, 'demo-current', policy)
    assert state['inputs'][-1]['validation'] == 'invalid'
    assert 'private' not in str(state['inputs'])


def test_output_create_is_exclusive(tmp_path):
    with Directory(tmp_path) as directory:
        directory.write('generated/report.md', b'first output')
        with pytest.raises(CockpitError, match='overwrite'):
            directory.write('generated/report.md', b'second output')
    assert (tmp_path / 'generated/report.md').read_bytes() == b'first output'


def test_publisher_second_rename_failure_restores_pair(demo, monkeypatch):
    root, policy = demo
    state = snapshot(root, 'demo-current', policy)
    manifest = read(root / 'demo-current/manifest.json')
    index = read(root / 'demo-current/cockpit.json')
    index['phase'] = 'Uncommitted producer update'
    original = Directory.write
    failed = False
    def fail_once(self, path, data, **kwargs):
        nonlocal failed
        if path == 'cockpit.json' and kwargs.get('replace') and not failed:
            failed = True
            raise CockpitError('Simulated local write failure')
        return original(self, path, data, **kwargs)
    monkeypatch.setattr(Directory, 'write', fail_once)
    with pytest.raises(CockpitError, match='Simulated'):
        publish(root, 'demo-current', policy, manifest, index, expected_fingerprint=state['fingerprint'])
    assert snapshot(root, 'demo-current', policy)['fingerprint'] == state['fingerprint']


def test_shipped_synthetic_run_fixture_is_valid(repo_root):
    state = snapshot(repo_root / 'tests/fixtures/cockpit', 'synthetic-run', repo_root, as_of='2026-10-08')
    assert state['workflow_status'] == 'completed'
    assert state['scoring'][0]['profile_status'] == 'enabled'
    assert state['scoring'][0]['health_score'] is None
    assert state['scoring'][0]['status'] == 'insufficient_evidence'
    assert state['inputs'][0]['validation'] == 'valid'


def test_publisher_exposes_actual_worker_and_phase_updates(demo):
    root, policy = demo
    target = root / 'producer-run'
    target.mkdir()
    manifest = read(root / 'demo-current/manifest.json')
    manifest.update(run_id='producer-run', worker_status={'google': 'pending'}, completeness='partial')
    index = {'schema_version': '1.0.0', 'run_id': 'producer-run', 'phase': 'Intake', 'inputs': [], 'artifacts': []}
    publish(root, 'producer-run', policy, manifest, index)
    state = snapshot(root, 'producer-run', policy)
    assert state['workflow_status'] == 'pending' and state['phase'] == 'Intake'
    manifest['worker_status']['google'] = 'running'
    index['phase'] = 'Producer analysis'
    publish(root, 'producer-run', policy, manifest, index, expected_fingerprint=state['fingerprint'])
    state = snapshot(root, 'producer-run', policy)
    assert state['workflow_status'] == 'running' and state['phase'] == 'Producer analysis'


@pytest.mark.parametrize('field,value', [('currency', 'EUR'), ('window', {'start':'2026-01-01','end':'2026-01-02'})])
def test_duplicate_account_inputs_reject_window_and_currency_conflicts(demo, field, value):
    root, policy = demo
    account = read(root / 'demo-current/account.json')
    account[field] = value
    write(root / 'demo-current/duplicate.json', account)
    index = read(root / 'demo-current/cockpit.json')
    index['inputs'].append({**index['inputs'][0], 'id':'duplicate', 'path':'duplicate.json', 'sha256':digest(encode(account))})
    write(root / 'demo-current/cockpit.json', index)
    with pytest.raises(CockpitError, match='windows or currencies conflict'):
        snapshot(root, 'demo-current', policy)


@pytest.mark.parametrize('with_findings', [True, False])
def test_compare_rejects_platform_worker_without_actual_account_identity(demo, with_findings):
    root, policy = demo
    worker = read(root / 'demo-current/worker.json')
    worker['platform'] = 'meta'
    if with_findings:
        worker['findings'][0]['control_id'] = 'M01'
    else:
        worker['findings'] = []
    write(root / 'demo-current/meta.json', worker)
    index = read(root / 'demo-current/cockpit.json')
    index['artifacts'].append({'id':'meta','path':'meta.json','contract':'audit-worker-result','sha256':digest(encode(worker))})
    write(root / 'demo-current/cockpit.json', index)
    change_manifest(root, lambda m: m['worker_status'].update(meta='completed'))
    with pytest.raises(CockpitError, match='established account identity'):
        compare(root, 'demo-current', 'demo-baseline', policy)


@pytest.mark.parametrize('status,expected', [('failed','failed'), ('blocked','blocked'), ('needs_input','blocked')])
def test_non_ok_orchestration_result_downgrades_manifest_completeness(demo, repo_root, status, expected):
    root, policy = demo
    run, task, result = orchestration_packets(root, repo_root)
    result.update(status=status, blockers=['Synthetic missing evidence'], recovery_hints=['Supply synthetic evidence'])
    for packet, name in [(run,'orun.json'),(task,'task.json'),(result,'result.json')]:
        add_packet(root, packet, name)
    change_manifest(root, lambda m: m['worker_status'].update({'build-plan':'completed'}))
    state = snapshot(root, 'demo-current', policy)
    assert state['workflow_status'] == expected
    assert state['completeness'] == 'partial'


def test_phone_redaction_preserves_iso_dates(demo):
    root, policy = demo
    from claude_ads_core.cockpit import _safe_text
    assert _safe_text('2026-10-08 2026-10-09 +12345678910') == '2026-10-08 2026-10-09 [REDACTED NUMBER]'
    assert _safe_text('8 October 2026') == '8 October 2026'
    state = compare(root, 'demo-current','demo-baseline',policy)
    date = datetime.now(timezone.utc).date().isoformat()
    assert any('on ' + date in row for row in state['comparison']['differences'])


def test_huge_spend_is_bounded_in_snapshot_and_action(demo):
    root, policy = demo
    state = snapshot(root, 'demo-current', policy)
    account = read(root / 'demo-current/account.json')
    report = read(root / 'demo-current/report.json')
    account['spend'] = 10 ** 1000
    report['account_snapshot'] = account
    write(root / 'demo-current/account.json', account)
    write(root / 'demo-current/report.json', report)
    reindex(root)
    with pytest.raises(CockpitError):
        snapshot(root, 'demo-current', policy)
    receipt = action(root,'demo-current',policy,'validate-run',expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] in {'blocked','failed'}
    assert '10000000' not in str(receipt)


@pytest.mark.parametrize('outcome', ['succeeded','failed','blocked'])
def test_reopen_projects_canonical_history_and_keeps_original_fingerprint(demo, monkeypatch, outcome):
    root, policy = demo
    import claude_ads_core.cockpit as cockpit
    state = snapshot(root, 'demo-current', policy)
    if outcome == 'failed':
        monkeypatch.setattr(
            cockpit.subprocess,
            'run',
            lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 2, b'', b'private detail'),
        )
    elif outcome == 'blocked':
        monkeypatch.setattr(
            cockpit.subprocess,
            'run',
            lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 3, b'', b'pdf unavailable'),
        )
    receipt = action(
        root,
        'demo-current',
        policy,
        'render-report',
        format='pdf' if outcome == 'blocked' else 'markdown',
        expected_fingerprint=state['fingerprint'],
    )
    assert receipt['outcome'] == outcome
    reopened = snapshot(root,'demo-current',policy)
    assert reopened['fingerprint'] == state['fingerprint']
    row = reopened['receipts'][0]
    assert row['receipt'] == receipt
    assert row['sha256'] == digest((root/'demo-current'/row['path']).read_bytes())
    assert any(a['path'] == row['path'] and a['kind']=='cockpit-action-receipt' for a in reopened['artifacts'])
    if outcome == 'succeeded':
        assert any(a['kind']=='rendered-report' for a in reopened['artifacts'])


@pytest.mark.parametrize('mutation', ['run','operation','inverted_time','future_time','name','output_subject','output_size','output_bytes','output_symlink','receipt_symlink','directory_symlink','extra_file'])
def test_reopen_rejects_unsafe_or_tampered_generated_history(demo, tmp_path, mutation):
    root, policy = demo
    state = snapshot(root,'demo-current',policy)
    receipt = action(root,'demo-current',policy,'render-report',expected_fingerprint=state['fingerprint'])
    selected = root/'demo-current'
    path = selected/'cockpit/receipts'/(receipt['action_id']+'.json')
    output = selected/receipt['outputs'][0]['path']
    if mutation == 'run':
        receipt['run_id'] = 'different-run'
    elif mutation == 'operation':
        receipt['operation'] = 'validate-input'
    elif mutation == 'inverted_time':
        receipt['finished_at'] = '2000-01-01T00:00:00Z'
    elif mutation == 'future_time':
        receipt['finished_at'] = '2099-01-01T00:00:00Z'
    elif mutation == 'output_subject':
        receipt['outputs'][0]['path'] = 'account.json'
    elif mutation == 'output_size':
        receipt['outputs'][0]['size'] += 1
    elif mutation == 'name':
        path.rename(path.with_name('different.json'))
    elif mutation == 'output_bytes':
        output.write_bytes(b'tampered')
    elif mutation in {'output_symlink','receipt_symlink'}:
        target = output if mutation=='output_symlink' else path
        outside = tmp_path/'outside'
        outside.write_bytes(target.read_bytes())
        target.unlink()
        target.symlink_to(outside)
    elif mutation == 'directory_symlink':
        folder = selected/'cockpit/receipts'
        folder.rename(selected/'cockpit/previous')
        folder.symlink_to(selected/'cockpit/previous',target_is_directory=True)
    elif mutation == 'extra_file':
        (path.parent/'unexpected.txt').write_text('not a canonical receipt')
    if mutation in {'run','operation','inverted_time','future_time','output_subject','output_size'}:
        write(path,receipt)
    with pytest.raises(CockpitError):
        snapshot(root,'demo-current',policy)


def test_history_listing_is_bounded_and_reverified(tmp_path):
    folder = tmp_path/'cockpit/receipts'
    folder.mkdir(parents=True)
    for name in ('a.json','b.json'):
        (folder/name).write_text('{}')
    with Directory(tmp_path) as directory:
        with pytest.raises(CockpitError,match='directory limit'):
            directory.list_files('cockpit/receipts',limit=1)
        assert directory.list_files('cockpit/receipts') == ('a.json','b.json')
        (folder/'c.json').write_text('{}')
        with pytest.raises(CockpitError,match='history changed'):
            directory.verify()


@pytest.mark.parametrize('failure', ['interrupt','timeout'])
def test_local_renderer_interruption_and_deadline_preserve_receipt_and_release_lock(demo, monkeypatch, failure):
    root, policy = demo
    import claude_ads_core.cockpit as cockpit
    import time
    if failure == 'interrupt':
        monkeypatch.setattr(
            cockpit,
            '_RENDER_SUBPROCESS_CODE',
            'raise SystemExit(4)',
        )
    else:
        monkeypatch.setattr(
            cockpit,
            '_RENDER_SUBPROCESS_CODE',
            'import time; time.sleep(5)',
        )
    monkeypatch.setattr(cockpit,'RENDER_TIMEOUT_SECONDS',0.05)
    state = snapshot(root,'demo-current',policy)
    before = time.monotonic()
    receipt = action(root,'demo-current',policy,'render-report',expected_fingerprint=state['fingerprint'])
    assert time.monotonic()-before < 2
    assert receipt['outcome'] == ('failed' if failure=='interrupt' else 'blocked')
    assert receipt['outputs'] == []
    assert snapshot(root,'demo-current',policy)['receipts'][0]['receipt'] == receipt
    assert action(root,'demo-current',policy,'validate-run',expected_fingerprint=state['fingerprint'])['outcome']=='succeeded'


def test_historical_policy_fingerprint_is_retained_without_authorizing_current_state(demo):
    root, policy = demo
    before = snapshot(root,'demo-current',policy)
    receipt = action(root,'demo-current',policy,'validate-run',expected_fingerprint=before['fingerprint'])
    target = policy/'control-plane/manifests/scoring-profiles.json'
    profiles = read(target)
    profiles['generated_at'] = '2026-01-01'
    write(target,profiles)
    after = snapshot(root,'demo-current',policy)
    assert after['policy_fingerprint'] != before['policy_fingerprint']
    assert after['receipts'][0]['receipt'] == receipt
    assert after['receipts'][0]['receipt']['policy_fingerprint'] != after['policy_fingerprint']


def test_doctor_and_snapshot_never_start_renderer_child(demo, monkeypatch):
    root, policy = demo
    import multiprocessing
    import claude_ads_core.cockpit as cockpit
    def forbidden(*args, **kwargs):
        raise AssertionError('read-only call started a child')
    monkeypatch.setattr(multiprocessing,'get_context',forbidden)
    monkeypatch.setattr(cockpit.subprocess,'run',forbidden)
    assert doctor(policy,root)['status']=='ok'
    assert snapshot(root,'demo-current',policy)['receipts']==[]


def test_renderer_child_closes_client_directory_and_action_lock_descriptors(tmp_path, monkeypatch):
    import claude_ads_core.cockpit as cockpit
    with Directory(tmp_path) as directory, directory.lock(exclusive=True):
        descriptors = (directory.fd,*directory.lock_fds)
        assert len(descriptors)==2
        probe_code = (
            "import os, sys\n"
            f"for fd in {descriptors!r}:\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "    except OSError:\n"
            "        continue\n"
            "    raise SystemExit(9)\n"
            "sys.stdout.buffer.write(b'rendered without client descriptors')\n"
        )
        monkeypatch.setattr(cockpit, '_RENDER_SUBPROCESS_CODE', probe_code)
        assert cockpit._render_local({},'markdown',close_fds=descriptors)==b'rendered without client descriptors'
        directory.verify()


def test_parent_keyboard_interrupt_records_failure_receipt(demo, monkeypatch):
    root, policy = demo
    import claude_ads_core.cockpit as cockpit
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(cockpit,'_render_local',interrupted)
    state = snapshot(root,'demo-current',policy)
    receipt = action(root,'demo-current',policy,'render-report',expected_fingerprint=state['fingerprint'])
    assert receipt['outcome']=='failed'
    assert snapshot(root,'demo-current',policy)['receipts'][0]['receipt']==receipt


def test_multiple_report_bundles_share_one_render_deadline(demo, monkeypatch):
    root, policy = demo
    import claude_ads_core.cockpit as cockpit
    state = snapshot(root,'demo-current',policy)
    original = cockpit._collect
    def two_reports(*args, **kwargs):
        snapshot_state, reports, manifest, index, *rest = original(*args, **kwargs)
        return snapshot_state, reports*2, manifest, index, *rest
    monkeypatch.setattr(cockpit,'_collect',two_reports)
    monkeypatch.setattr(cockpit,'RENDER_TIMEOUT_SECONDS',0.15)
    monkeypatch.setattr(
        cockpit,
        '_RENDER_SUBPROCESS_CODE',
        "import sys, time; time.sleep(0.12); sys.stdout.buffer.write(b'synthetic report')",
    )
    receipt = action(root,'demo-current',policy,'render-report',expected_fingerprint=state['fingerprint'])
    assert receipt['outcome']=='blocked'
    assert receipt['outputs']==[]
    assert 'time limit' in receipt['diagnostics'][0]


def refuse_lifecycle(manifest, kind):
    lifecycle = manifest['data_lifecycle']
    if kind == 'expired':
        lifecycle['retention']['delete_after'] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    elif kind == 'deleted':
        lifecycle['deletion'].update(status='verified', verification_artifact_locator='deletion.json')
    elif kind == 'restricted':
        manifest['privacy_class'] = lifecycle['classification'] = 'restricted'
        lifecycle['encryption'] = {'at_rest': 'verified', 'in_transit': 'verified', 'evidence_refs': ['synthetic-evidence']}
    else:
        lifecycle['incident'].update(status='open', record_locator='synthetic-incident-record')


@pytest.mark.parametrize('kind,message', [('expired', 'deadline'), ('deleted', 'verified deletion'), ('restricted', 'Restricted lifecycle prohibits persisted cockpit processing'), ('incident', 'incident')])
def test_action_never_writes_into_a_lifecycle_refused_run(demo, kind, message):
    root, policy = demo
    change_manifest(root, lambda m: refuse_lifecycle(m, kind))
    run = root / 'demo-current'
    before = sorted(str(p.relative_to(run)) for p in run.rglob('*'))
    # A junk but well-formed fingerprint must not matter: the gate is lifecycle.
    for operation in ('validate-run', 'render-report'):
        with pytest.raises(CockpitError, match=message):
            action(root, 'demo-current', policy, operation, expected_fingerprint='0' * 64)
    assert sorted(str(p.relative_to(run)) for p in run.rglob('*')) == before
    assert not (run / '.cockpit.lock').exists()
    assert not (run / 'cockpit').exists()


def test_preflight_rejection_returns_blocked_receipt_without_persisting_on_disk(demo):
    root, policy = demo
    state = snapshot(root, 'demo-current', policy)
    stale = action(root, 'demo-current', policy, 'validate-run', expected_fingerprint='0' * 64)
    assert stale['outcome'] == 'blocked' and 'stale' in stale['diagnostics'][0]
    assert not (root / 'demo-current/cockpit/receipts' / (stale['action_id'] + '.json')).exists()
    assert 'export-editor' not in state['permitted_actions']
    disallowed = action(root, 'demo-current', policy, 'export-editor', expected_fingerprint=state['fingerprint'])
    assert disallowed['outcome'] == 'blocked' and 'unavailable' in disallowed['diagnostics'][0]
    assert not (root / 'demo-current/cockpit/receipts' / (disallowed['action_id'] + '.json')).exists()
    assert snapshot(root, 'demo-current', policy)['receipts'] == []


def seed_receipts(root, receipt, count):
    folder = root / 'demo-current/cockpit/receipts'
    for _ in range(count):
        copy_ = {**receipt, 'action_id': uuid.uuid4().hex}
        write(folder / (copy_['action_id'] + '.json'), copy_)


def test_receipt_history_is_counted_once_and_failure_says_what_to_archive(demo):
    root, policy = demo
    state = snapshot(root, 'demo-current', policy)
    receipt = action(root, 'demo-current', policy, 'validate-run', expected_fingerprint=state['fingerprint'])
    registered = len(state['artifacts'])
    # Each receipt is one listed artifact. Counting it twice used to fail near 500.
    seed_receipts(root, receipt, 700 - 1)
    reopened = snapshot(root, 'demo-current', policy)
    assert len(reopened['receipts']) == 700
    assert len(reopened['artifacts']) == registered + 700
    seed_receipts(root, receipt, 1000 - registered - 700)
    assert len(snapshot(root, 'demo-current', policy)['receipts']) == 1000 - registered
    seed_receipts(root, receipt, 1)
    for call in (lambda: snapshot(root, 'demo-current', policy), lambda: compare(root, 'demo-current', 'demo-baseline', policy)):
        with pytest.raises(CockpitError, match='archive older receipts') as caught:
            call()
        assert 'cockpit/receipts' in str(caught.value) and 'cockpit/reports' in str(caught.value)


def test_ancestor_symlink_in_base_root_canonicalizes_while_inner_symlinks_are_refused(demo, tmp_path):
    root, policy = demo
    link = tmp_path / 'ancestor-link'
    link.symlink_to(root.parent, target_is_directory=True)
    through_link = link / root.name
    # OS-level ancestor symlinks (such as /home -> /var/home on Fedora Atomic or
    # /tmp -> /private/tmp on macOS) canonicalize cleanly at startup.
    assert snapshot(through_link, 'demo-current', policy)['run_id'] == 'demo-current'
    with Directory(through_link) as pinned:
        assert pinned.root == root.resolve()
    # A direct leaf symlink root or a symlinked run directory beneath the root
    # is still strictly refused.
    direct_link = tmp_path / 'direct-link'
    direct_link.symlink_to(root, target_is_directory=True)
    with pytest.raises(CockpitError):
        Directory(direct_link)
    with pytest.raises(CockpitError):
        snapshot(direct_link, 'demo-current', policy)
    symlinked_run = root / 'linked-run'
    symlinked_run.symlink_to(root / 'demo-current', target_is_directory=True)
    with pytest.raises(CockpitError):
        snapshot(through_link, 'linked-run', policy)


def test_embedded_nul_in_a_path_argument_is_a_bounded_error(tmp_path, repo_root):
    with pytest.raises(CockpitError):
        Directory(str(tmp_path) + '/a\x00b')
    with Directory(tmp_path) as directory:
        for call in (lambda: directory.read('a\x00b.json'), lambda: directory.list_files('a\x00b'), lambda: directory.write('a\x00b/c.json', b'{}')):
            with pytest.raises(CockpitError):
                call()
    with pytest.raises(CockpitError):
        create_demo(tmp_path / 'fresh\x00demo', repo_root)
    assert not list(tmp_path.glob('fresh*'))


def test_failed_demo_creation_cleans_up_only_its_own_destination(tmp_path, repo_root, monkeypatch):
    import claude_ads_core.cockpit as cockpit
    bystander = tmp_path / 'bystander.txt'
    bystander.write_text('keep')
    existing = tmp_path / 'existing'
    existing.mkdir()
    (existing / 'client.json').write_text('{}')
    with pytest.raises(CockpitError, match='fresh'):
        create_demo(existing, repo_root)
    assert (existing / 'client.json').read_text() == '{}'
    destination = tmp_path / 'demo'
    original = cockpit.snapshot
    def broken(*args, **kwargs):
        raise CockpitError('Simulated failure after partial build')
    monkeypatch.setattr(cockpit, 'snapshot', broken)
    with pytest.raises(CockpitError, match='Simulated'):
        create_demo(destination, repo_root)
    assert not destination.exists() and bystander.read_text() == 'keep'
    monkeypatch.setattr(cockpit, 'snapshot', original)
    assert (Path(create_demo(destination, repo_root)['runs_root']) / 'demo-current/manifest.json').is_file()


def test_doctor_lists_unreadable_runs_as_blocked_instead_of_hiding_them(demo):
    root, policy = demo
    (root / 'demo-current/manifest.json').write_text('{broken')
    (root / 'demo-baseline/manifest.json').unlink()
    (root / 'demo-baseline/manifest.json').symlink_to(root / 'demo-stale/manifest.json')
    (root / 'not-a-run').mkdir()
    (root / 'not-a-run/notes.txt').write_text('private')
    result = doctor(policy, root)
    rows = {row['id']: row['status'] for row in result['runs']}
    assert rows['demo-current'] == 'blocked' and rows['demo-baseline'] == 'blocked'
    assert rows['demo-stale'] in {'complete', 'partial', 'failed'}
    assert 'not-a-run' not in rows
    assert result['status'] == 'ok'
    assert len(result['diagnostics']) == 1 and result['diagnostics'][0].startswith('2 run directories')
    assert 'private' not in json.dumps(result)


def test_doctor_with_only_corrupt_runs_is_not_an_empty_chooser(demo):
    root, policy = demo
    for run in root.iterdir():
        if run.name != '_policy':
            (run / 'manifest.json').write_text('{broken')
    result = doctor(policy, root)
    assert len(result['runs']) == 7 and all(row['status'] == 'blocked' for row in result['runs'])


def test_doctor_reports_an_unsupported_platform_explicitly(demo, monkeypatch):
    root, policy = demo
    monkeypatch.delattr(os, 'O_NOFOLLOW')
    result = doctor(policy, root)
    assert result['status'] == 'blocked' and result['runs'] == []
    assert result['diagnostics'] and 'Unsupported platform' in result['diagnostics'][0]
    assert 'unavailable or invalid' not in result['diagnostics'][0]


def test_doctor_reports_unavailable_policy_with_its_own_diagnostic(tmp_path):
    result = doctor(tmp_path / 'missing')
    assert result['status'] == 'blocked' and 'Trusted policy' in result['diagnostics'][0]


def test_urls_survive_display_redaction_while_filesystem_paths_do_not():
    from claude_ads_core.cockpit import _display, _safe_text
    assert _safe_text('see https://example.com/shoes?size=9 and http://example.com/a/b.') == 'see https://example.com/shoes?size=9 and http://example.com/a/b.'
    home = '/' + 'home'
    text = _safe_text(f'opened {home}/someone/client/export.csv and C:\\Users\\someone\\export.csv and D:/data/export.csv')
    assert text == 'opened [REDACTED PATH] and [REDACTED PATH] and [REDACTED PATH]'
    mixed = _safe_text('fetch https://example.com/shoes then read /etc/passwd')
    assert mixed == 'fetch https://example.com/shoes then read [REDACTED PATH]'
    assert _safe_text(f'file://{home}/someone/export.csv') == 'file:[REDACTED PATH]'
    assert _display({'link': 'https://example.com/shoes'}) == {'link': 'https://example.com/shoes'}


def test_display_keeps_every_entry_when_redacted_keys_collide():
    from claude_ads_core.cockpit import _display
    home = '/' + 'var/home'
    shown = _display({f'{home}/a/x': 'first', f'{home}/b/y': 'second', f'{home}/c/z': 'third', 'plain': 'fourth'})
    assert sorted(shown.values()) == ['first', 'fourth', 'second', 'third']
    assert len(shown) == 4 and all('/var' not in key for key in shown)


def test_provider_style_api_keys_are_redacted_without_hiding_ordinary_words():
    from claude_ads_core.cockpit import _safe_text
    key = 'sk-' + 'a1B2c3D4' * 4
    assert _safe_text('token ' + key + ' end') == 'token [REDACTED] end'
    assert _safe_text('sk-ant-api03-' + 'x' * 30) == '[REDACTED]'
    assert _safe_text('risk-assessment-and-mitigation-plan and sk-short') == 'risk-assessment-and-mitigation-plan and sk-short'


def test_operator_insights_and_export_editor_action_with_formula_protection(demo):
    root, policy = demo
    run = root / 'demo-current'
    account = read(run / 'account.json')
    account['spend'] = 1000.0
    account['conversion_value'] = 6000.0
    account['business_revenue'] = 4000.0
    account['search_terms'] = [
        {'search_term': '=HYPERLINK("http://evil.example","free")', 'campaign_name': 'Search Core', 'spend': 185.5, 'clicks': 40, 'conversions': 0},
        {'search_term': 'cheap shoes synthetic-demo-account', 'campaign_name': '+Main Campaign', 'spend': 192.25, 'clicks': 30, 'conversions': 0},
        {'search_term': 'free shoes download', 'campaign_name': 'Search Core', 'spend': 200.0, 'clicks': 50, 'conversions': 0},
        {'search_term': 'converting query', 'campaign_name': 'Search Core', 'spend': 40.0, 'clicks': 12, 'conversions': 10},
    ]
    # Negatives fail closed without a positive keyword inventory (#75), so supply one.
    account['keywords'] = [{'keyword': 'search core brand', 'is_negative': False, 'match_type': 'exact', 'campaign_name': 'Search Core', 'status': 'enabled'}]
    account['shopping_skus'] = [
        {'sku': 'SKU-BLEED-1', 'campaign_name': 'Shopping All', 'spend': 140.0, 'conversions': 0, 'impressions': 500},
        {'sku': 'SKU-ZOMBIE-9', 'campaign_name': 'Shopping All', 'spend': 0.0, 'conversions': 0, 'impressions': 0},
    ]
    account['creatives'] = [
        {'creative_id': 'cr-1', 'name': 'Hero Video A', 'spend': 220.0, 'frequency': 4.6, 'ctr_drop_pct': 28.0},
    ]
    report = read(run / 'report.json')
    report['account_snapshot'] = account
    write(run / 'account.json', account)
    write(run / 'report.json', report)
    reindex(root)

    state = snapshot(root, 'demo-current', policy)
    validate_cockpit_contract('cockpit-snapshot', state)
    assert 'export-editor' in state['permitted_actions']
    insights = state['operator_insights']
    waste = insights['top_wasted_spend']
    assert waste['search_term_bleed_count'] == 3
    assert waste['bleeder_sku_count'] == 1
    assert waste['zombie_sku_count'] == 1
    assert waste['fatigued_creative_count'] == 1
    assert waste['total_wasted_spend'] == pytest.approx(937.75)
    assert 'synthetic-demo-account' not in json.dumps(insights)

    mer = insights['mer_summary']
    assert mer['spend'] == pytest.approx(1000.0)
    assert mer['platform_revenue'] == pytest.approx(6000.0)
    assert mer['business_revenue'] == pytest.approx(4000.0)
    assert mer['blended_mer'] == pytest.approx(4.0)
    assert mer['overclaim_flag'] is True

    receipt = action(root, 'demo-current', policy, 'export-editor', expected_fingerprint=state['fingerprint'])
    validate_cockpit_contract('cockpit-action-receipt', receipt)
    assert receipt['outcome'] == 'succeeded'
    assert receipt['review_status'] == 'draft_for_human_review'
    assert len(receipt['outputs']) == 1
    output = receipt['outputs'][0]
    assert output['path'].startswith(f"cockpit/exports/{receipt['action_id']}/editor-draft-1.csv")
    csv_text = (run / output['path']).read_text(encoding='utf-8')
    # Identity cells that start with a formula character are refused, never rewritten:
    # Google Ads Editor matches these cells literally, so an apostrophe prefix would change them.
    assert "''=" not in csv_text
    assert 'HYPERLINK' not in csv_text
    assert 'Main Campaign' not in csv_text
    assert 'free shoes download' in csv_text
    assert 'synthetic-demo-account' not in csv_text
    assert 'draft for human review' in csv_text.lower() or 'draft_for_human_review' in csv_text

    reopened = snapshot(root, 'demo-current', policy)
    assert reopened['fingerprint'] == state['fingerprint']
    assert any(a['kind'] == 'editor-export-csv' and a['path'] == output['path'] for a in reopened['artifacts'])
    assert any(r['receipt']['operation'] == 'export-editor' and r['receipt']['review_status'] == 'draft_for_human_review' for r in reopened['receipts'])

    stale = action(root, 'demo-current', policy, 'export-editor', expected_fingerprint='0' * 64)
    assert stale['outcome'] == 'blocked'
    assert stale['review_status'] == 'draft_for_human_review'
    assert stale['outputs'] == []
    assert not (run / 'cockpit/receipts' / (stale['action_id'] + '.json')).exists()


def test_export_editor_explains_evidence_floor_instead_of_blaming_75(demo):
    root, policy = demo
    run = root / 'demo-current'
    account = read(run / 'account.json')
    account['search_terms'] = [
        {'search_term': 'thin evidence term', 'campaign_name': 'Search Core', 'spend': 3.0, 'clicks': 2, 'conversions': 0},
        {'search_term': 'converting query', 'campaign_name': 'Search Core', 'spend': 40.0, 'clicks': 12, 'conversions': 4},
    ]
    # Negatives fail closed without a positive keyword inventory (#75), so supply one.
    account['keywords'] = [{'keyword': 'search core brand', 'is_negative': False, 'match_type': 'exact', 'campaign_name': 'Search Core', 'status': 'enabled'}]
    report = read(run / 'report.json')
    report['account_snapshot'] = account
    write(run / 'account.json', account)
    write(run / 'report.json', report)
    reindex(root)
    state = snapshot(root, 'demo-current', policy)
    if 'export-editor' not in state['permitted_actions']:
        pytest.skip('no export candidates surfaced for this demo variant')
    receipt = action(root, 'demo-current', policy, 'export-editor', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'blocked'
    text = ' '.join(receipt['diagnostics'])
    assert 'evidence floor' in text
    assert '#75' not in text


def test_export_editor_fails_closed_on_missing_75_polarity_and_all_blocked_candidates(demo):
    root, policy = demo
    run = root / 'demo-current'

    # Case 1: Missing #75 boolean is_negative polarity MUST fail closed (never fall through).
    account = read(run / 'account.json')
    account['search_terms'] = [
        {'search_term': 'running shoes', 'campaign_id': 'c1', 'campaign_name': 'Search', 'spend': 85.0, 'conversions': 0},
    ]
    account['keywords'] = [
        {'keyword': 'running shoes', 'campaign_id': 'c1', 'match_type': 'exact'},
    ]
    report = read(run / 'report.json')
    report['account_snapshot'] = account
    write(run / 'account.json', account)
    write(run / 'report.json', report)
    reindex(root)

    state = snapshot(root, 'demo-current', policy)
    assert 'export-editor' in state['permitted_actions']
    blocked_polarity = action(root, 'demo-current', policy, 'export-editor', expected_fingerprint=state['fingerprint'])
    assert blocked_polarity['outcome'] == 'blocked'
    assert blocked_polarity['outputs'] == []
    assert '#75' in blocked_polarity['diagnostics'][0] or 'is_negative' in blocked_polarity['diagnostics'][0]

    # Case 2: All candidates conflict with active positive keywords -> fail closed, no raw fallback CSV!
    account['keywords'] = [
        {'keyword': 'running shoes', 'campaign_id': 'c1', 'match_type': 'exact', 'is_negative': False, 'status': 'enabled'},
    ]
    report['account_snapshot'] = account
    write(run / 'account.json', account)
    write(run / 'report.json', report)
    reindex(root)

    state = snapshot(root, 'demo-current', policy)
    blocked_all = action(root, 'demo-current', policy, 'export-editor', expected_fingerprint=state['fingerprint'])
    assert blocked_all['outcome'] == 'blocked'
    assert blocked_all['outputs'] == []
    assert '#75' in blocked_all['diagnostics'][0]

    # Case 3: One blocked + one safe -> succeeds with only the safe row, RFC-4180 CRLF, and conflict count in diagnostics.
    account['search_terms'].append(
        {'search_term': 'free shoe repair manual', 'campaign_id': 'c1', 'campaign_name': 'Search', 'spend': 55.0, 'conversions': 0}
    )
    report['account_snapshot'] = account
    write(run / 'account.json', account)
    write(run / 'report.json', report)
    reindex(root)

    state = snapshot(root, 'demo-current', policy)
    ok = action(root, 'demo-current', policy, 'export-editor', expected_fingerprint=state['fingerprint'])
    assert ok['outcome'] == 'succeeded'
    assert '1 row' in ok['diagnostics'][0]
    assert '1 #75 conflict skipped' in ok['diagnostics'][0]
    csv_bytes = (run / ok['outputs'][0]['path']).read_bytes()
    assert b'\r\n' in csv_bytes
    assert b'free shoe repair manual' in csv_bytes
    assert b'running shoes' not in csv_bytes


def test_operator_insights_delegates_creative_windows_and_shopping_thresholds(demo):
    root, policy = demo
    run = root / 'demo-current'
    account = read(run / 'account.json')
    account['products'] = [
        {'product_id': 'SKU-DISAPPROVED', 'title': 'Disapproved Item', 'approval_status': 'disapproved', 'spend': 12.0, 'impressions': 100, 'clicks': 3, 'conversions': 0},
        {'product_id': 'SKU-TINY', 'title': 'Below Threshold Item', 'approval_status': 'approved', 'spend': 5.0, 'impressions': 100, 'clicks': 2, 'conversions': 0},
        {'product_id': 'SKU-BLEED', 'title': 'Bleeder Item', 'approval_status': 'approved', 'spend': 25.0, 'impressions': 400, 'clicks': 4, 'conversions': 0},
        {'product_id': 'SKU-ZOMBIE', 'title': 'Zombie Item', 'approval_status': 'approved', 'spend': 0.0, 'impressions': 0, 'clicks': 0, 'conversions': 0},
    ]
    account['creative_windows'] = [
        {
            'creative_id': 'cr-win-1',
            'creative_name': 'Meta UGC Hook 1',
            'spend_7d': 310.0,
            'impressions_7d': 12000,
            'frequency_7d': 3.8,
            'frequency_28d': 2.1,
            'ctr_7d': 0.012,
            'ctr_28d': 0.022,
            'cpa_7d': 45.0,
            'cpa_28d': 30.0,
        },
        {
            'creative_id': 'cr-win-healthy',
            'creative_name': 'Healthy Creative',
            'spend_7d': 200.0,
            'impressions_7d': 10000,
            'frequency_7d': 1.5,
            'frequency_28d': 1.8,
            'ctr_7d': 0.025,
            'ctr_28d': 0.024,
        },
    ]
    report = read(run / 'report.json')
    report['account_snapshot'] = account
    write(run / 'account.json', account)
    write(run / 'report.json', report)
    reindex(root)

    state = snapshot(root, 'demo-current', policy)
    validate_cockpit_contract('cockpit-snapshot', state)
    waste = state['operator_insights']['top_wasted_spend']
    assert waste['disapproved_sku_count'] == 1
    assert waste['bleeder_sku_count'] == 1
    assert waste['zombie_sku_count'] == 1
    assert waste['fatigued_creative_count'] == 1
    labels = {item['label'] for item in waste['items']}
    assert 'SKU-TINY' not in labels
    assert {'SKU-DISAPPROVED', 'SKU-BLEED', 'SKU-ZOMBIE', 'Meta UGC Hook 1'} <= labels


def test_operator_insights_suppresses_mixed_currency_totals_and_mer(demo):
    root, policy = demo
    run = root / 'demo-current'
    google_acct = read(run / 'account.json')
    google_acct['currency'] = 'USD'
    google_acct['spend'] = 1000.0
    google_acct['conversion_value'] = 4000.0
    google_acct['business_revenue'] = 3500.0
    google_acct['search_terms'] = [
        {'search_term': 'bad usd term', 'campaign_name': 'US Search', 'spend': 100.0, 'conversions': 0},
    ]
    meta_acct = copy.deepcopy(google_acct)
    meta_acct['account'] = {'platform': 'meta', 'account_id': 'synthetic-meta-eur', 'name': 'Meta EU'}
    meta_acct['currency'] = 'EUR'
    meta_acct['spend'] = 500.0
    meta_acct['conversion_value'] = 1800.0
    meta_acct.pop('search_terms', None)
    meta_acct['creative_windows'] = [
        {
            'creative_id': 'cr-eu-1',
            'creative_name': 'EU Fatigued Video',
            'spend_7d': 150.0,
            'impressions_7d': 8000,
            'frequency_7d': 4.1,
            'frequency_28d': 2.3,
            'ctr_7d': 0.010,
            'ctr_28d': 0.020,
        },
    ]

    report = read(run / 'report.json')
    report['account_snapshot'] = google_acct
    write(run / 'account.json', google_acct)
    write(run / 'meta-account.json', meta_acct)
    write(run / 'report.json', report)
    index = read(run / 'cockpit.json')
    index['inputs'].append({
        'id': 'meta-account',
        'path': 'meta-account.json',
        'kind': 'json',
        'contract': 'account-snapshot',
        'platform': 'meta',
        'sha256': digest((run / 'meta-account.json').read_bytes()),
    })
    write(run / 'cockpit.json', index)
    reindex(root)

    state = snapshot(root, 'demo-current', policy)
    validate_cockpit_contract('cockpit-snapshot', state)
    insights = state['operator_insights']
    waste = insights['top_wasted_spend']
    assert waste['currency'] is None
    assert waste['total_wasted_spend'] is None
    assert insights['mer_summary'] is None
    assert 'EUR, USD' in waste['mixed_currency_note']
    assert any('Mixed currencies' in note for note in state['limitations'])
    assert {item['currency'] for item in waste['items']} == {'USD', 'EUR'}


@pytest.mark.parametrize('missing_file', ['cockpit.json', 'manifest.json'])
def test_publish_fails_closed_on_half_populated_run_directory(demo, missing_file):
    root, policy = demo
    run = root / 'demo-current'
    manifest = read(run / 'manifest.json')
    index = read(run / 'cockpit.json')
    (run / missing_file).unlink()
    with pytest.raises(CockpitError, match='half-populated'):
        publish(root, 'demo-current', policy, manifest, index)
    assert not (run / missing_file).exists()


def test_policy_loader_remains_pure_and_does_not_mutate_v2_registry(repo_root):
    from claude_ads_core.cockpit import _policy
    with _policy(repo_root) as state:
        assert state['payloads']['control-registry.json']['registry_version'] == '2.0.0'
        assert len(state['registry'].entries) > 0


def test_directory_read_rejects_mid_run_stamp_modification(tmp_path):
    target = tmp_path / 'input.json'
    target.write_bytes(b'{"v":1}')
    with Directory(tmp_path) as directory:
        assert directory.read('input.json') == b'{"v":1}'
        # Re-reading identical unmodified bytes succeeds.
        assert directory.read('input.json') == b'{"v":1}'
        # Replacing the file mid-run must fail closed instead of overwriting the pinned stamp.
        target.unlink()
        target.write_bytes(b'{"v":2}')
        with pytest.raises(CockpitError, match='changed during operation'):
            directory.read('input.json')
    # Transitioning from missing -> present or present -> missing must also fail closed.
    ghost = tmp_path / 'ghost.json'
    with Directory(tmp_path) as directory:
        assert directory.read('ghost.json', missing=True) is None
        ghost.write_bytes(b'{}')
        with pytest.raises(CockpitError, match='changed during operation'):
            directory.read('ghost.json', missing=True)


def test_export_editor_uses_verified_in_memory_snapshots_without_reread(demo, monkeypatch):
    root, policy = demo
    run = root / 'demo-current'
    account = read(run / 'account.json')
    account['search_terms'] = [
        {'search_term': 'free template', 'campaign_id': 'c1', 'campaign_name': 'Search', 'spend': 65.0, 'conversions': 0},
    ]
    account['keywords'] = [
        {'keyword': 'enterprise crm', 'campaign_id': 'c1', 'match_type': 'exact', 'is_negative': False, 'status': 'enabled'},
    ]
    report = read(run / 'report.json')
    report['account_snapshot'] = account
    write(run / 'account.json', account)
    write(run / 'report.json', report)
    reindex(root)

    state = snapshot(root, 'demo-current', policy)
    read_counts = {}
    original_read = Directory.read

    def tracked_read(self, relative, *, missing=False):
        read_counts[relative] = read_counts.get(relative, 0) + 1
        return original_read(self, relative, missing=missing)

    monkeypatch.setattr(Directory, 'read', tracked_read)
    receipt = action(root, 'demo-current', policy, 'export-editor', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'succeeded'
    assert read_counts.get('account.json') == 1


def test_export_editor_propagates_75_warning_when_keywords_absent_and_blocks_unsafe_fallback(demo):
    from claude_ads_core.cockpit import _build_editor_csv

    root, policy = demo
    run = root / 'demo-current'
    account = read(run / 'account.json')
    account['search_terms'] = [
        {'search_term': 'free sample', 'campaign_id': 'c1', 'campaign_name': 'Search', 'spend': 75.0, 'conversions': 0},
    ]
    account.pop('keywords', None)
    report = read(run / 'report.json')
    report['account_snapshot'] = account
    write(run / 'account.json', account)
    write(run / 'report.json', report)
    reindex(root)

    state = snapshot(root, 'demo-current', policy)
    receipt = action(root, 'demo-current', policy, 'export-editor', expected_fingerprint=state['fingerprint'])
    validate_cockpit_contract('cockpit-action-receipt', receipt)
    # Without any positive keyword inventory, negatives now fail closed (#75) instead of
    # exporting an unverified draft with a warning.
    assert receipt['outcome'] == 'blocked'
    assert receipt['outputs'] == []
    assert '#75' in receipt['diagnostics'][0]
    assert 'keyword inventory' in receipt['diagnostics'][0]

    # Fallback allowlist must reject disguised negative-keyword phrasings when search_terms is absent.
    no_terms_snap = copy.deepcopy(account)
    no_terms_snap.pop('search_terms', None)
    for blocked_type in ('Neg Exact', 'Exclude', 'Exact negative', 'Keyword exclusion'):
        with pytest.raises(CockpitError, match='No safe negative-keyword candidates'):
            _build_editor_csv(
                [{'campaign': 'Search', 'ad_group': '', 'keyword': 'running shoes', 'criterion_type': blocked_type}],
                google_snapshot=no_terms_snap,
            )

    # Explicit non-keyword exclusions remain allowed in the fallback path.
    csv_bytes, meta = _build_editor_csv(
        [
            {'campaign': 'Shopping', 'ad_group': '', 'keyword': 'SKU-1', 'criterion_type': 'Product group exclusion'},
            {'campaign': 'Display', 'ad_group': '', 'keyword': 'bad-site.example', 'criterion_type': 'Placement exclusion'},
            {'campaign': 'Search', 'ad_group': '', 'keyword': 'sneaky', 'criterion_type': 'Neg Exact'},
        ],
        google_snapshot=no_terms_snap,
    )
    assert meta['row_count'] == 2
    assert meta['positive_keywords_checked'] is None
    assert b'SKU-1' in csv_bytes
    assert b'bad-site.example' in csv_bytes
    assert b'sneaky' not in csv_bytes


def test_publish_initial_rollback_cleans_manifest_and_marker_and_blocks_lingering_marker(demo, monkeypatch):
    root, policy = demo
    target = root / 'initial-fail-run'
    target.mkdir()
    manifest = read(root / 'demo-current/manifest.json')
    manifest.update(run_id='initial-fail-run', worker_status={'google': 'pending'}, completeness='partial')
    index = {'schema_version': '1.0.0', 'run_id': 'initial-fail-run', 'phase': 'Intake', 'inputs': [], 'artifacts': []}

    original = Directory.write
    failed = False

    def fail_index_once(self, path, data, **kwargs):
        nonlocal failed
        if path == 'cockpit.json' and kwargs.get('replace') and not failed:
            failed = True
            raise CockpitError('Simulated initial index failure')
        return original(self, path, data, **kwargs)

    monkeypatch.setattr(Directory, 'write', fail_index_once)
    with pytest.raises(CockpitError, match='Simulated initial index failure'):
        publish(root, 'initial-fail-run', policy, manifest, index)
    assert not (target / 'manifest.json').exists()
    assert not (target / 'cockpit.json').exists()
    assert not (target / '.cockpit-publishing').exists()

    # Subsequent retry must succeed cleanly without manual cleanup.
    published = publish(root, 'initial-fail-run', policy, manifest, index)
    assert published['run_id'] == 'initial-fail-run'
    assert snapshot(root, 'initial-fail-run', policy)['fingerprint'] == published['fingerprint']

    # A lingering .cockpit-publishing marker on an uninitialized directory must fail closed at the top of publish().
    wedged = root / 'wedged-run'
    wedged.mkdir()
    write(wedged / '.cockpit-publishing', {'publication_id': 'interrupted-initial'})
    manifest_w = {**manifest, 'run_id': 'wedged-run'}
    index_w = {**index, 'run_id': 'wedged-run'}
    with pytest.raises(CockpitError, match='Interrupted publication'):
        publish(root, 'wedged-run', policy, manifest_w, index_w)
    assert not (wedged / 'manifest.json').exists()


def test_display_preserves_structural_fields_and_versions_for_short_account_ids(demo):
    from claude_ads_core.cockpit import _display

    payload = {
        'schema_version': '1.0.0',
        'status': 'pass',
        'confidence': 'high',
        'source_classification': 'primary',
        'control_id': 'G01',
        'action': 'pause',
        'kind': 'search_term',
        'platform': 'google',
        'severity': 'high',
        'account_id': '1',
        'observation': 'Account 1 spent 100.00 on 2026-01-01 under version 1.0.0',
    }
    shown = _display(payload, identities=['1', 'pass', 'google', 'G01', 'high', 'pause'])
    assert shown['schema_version'] == '1.0.0'
    assert shown['status'] == 'pass'
    assert shown['confidence'] == 'high'
    assert shown['source_classification'] == 'primary'
    assert shown['control_id'] == 'G01'
    assert shown['action'] == 'pause'
    assert shown['kind'] == 'search_term'
    assert shown['platform'] == 'google'
    assert shown['severity'] == 'high'
    assert shown['account_id'] == '[REDACTED ACCOUNT]'
    assert shown['observation'] == 'Account [REDACTED ACCOUNT] spent 100.00 on 2026-01-01 under version 1.0.0'

    # End-to-end snapshot and render-report with account_id="1" must keep schema_version intact.
    root, policy = demo
    run = root / 'demo-current'
    account = read(run / 'account.json')
    account['account']['account_id'] = '1'
    report = read(run / 'report.json')
    report['account_snapshot'] = account
    write(run / 'account.json', account)
    write(run / 'report.json', report)
    reindex(root)
    state = snapshot(root, 'demo-current', policy)
    assert state['schema_version'] == '1.0.0'
    receipt = action(root, 'demo-current', policy, 'render-report', expected_fingerprint=state['fingerprint'])
    assert receipt['outcome'] == 'succeeded'
