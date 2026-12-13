"""Contract tests for the opt-in Atlas Cloud image adapter (ported from PR #60)."""

from __future__ import annotations

import importlib
import json
import struct
import sys
import zlib
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "plugins" / "paid-ads" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
generate_image = importlib.import_module("generate_image")


API_KEY = "ephemeral-atlas-test-key"
MODEL = "qwen-image-3.0/text-to-image"
OUTPUT_URL = "https://cdn.example.com/outputs/result.png"


def _png(width: int = 16, height: int = 16) -> bytes:
    """Build a complete greyscale PNG that passes chunk, CRC, and IDAT validation."""

    def _chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    raster = b"".join(b"\x00" + b"\x80" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raster))
        + _chunk(b"IEND", b"")
    )


PNG = _png()


class FakeResponse:
    def __init__(self, status_code=200, payload=None, body=None, headers=None):
        self.status_code = status_code
        if body is None:
            body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        self._body = body
        self.headers = headers if headers is not None else {}
        self.closed = False

    def iter_content(self, chunk_size):
        assert chunk_size == 64 * 1024
        yield self._body

    def close(self):
        self.closed = True


def _image(body: bytes = PNG, content_type: str = "image/png") -> FakeResponse:
    return FakeResponse(
        body=body,
        headers={"content-type": content_type, "content-length": str(len(body))},
    )


def _submitted(prediction_id: object = "pred-123") -> FakeResponse:
    return FakeResponse(payload={"code": 200, "data": {"id": prediction_id, "status": "created"}})


def _poll(status: object, outputs: object = None) -> FakeResponse:
    return FakeResponse(
        payload={"code": 200, "data": {"id": "pred-123", "status": status, "outputs": outputs}}
    )


class FakeTransport:
    """Record guarded_request calls and replay scripted responses."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.served: list[FakeResponse] = []
        self.calls: list[tuple[str, str, dict]] = []

    def __call__(self, session, method, url, **kwargs):
        del session
        self.calls.append((method, url, kwargs))
        if not self.responses:
            pytest.fail(f"unexpected extra request: {method} {url}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        self.served.append(response)
        return response


@pytest.fixture
def sleeps(monkeypatch):
    recorded: list[float] = []
    monkeypatch.setattr(generate_image.time, "sleep", recorded.append)
    return recorded


def _install(monkeypatch, responses) -> FakeTransport:
    transport = FakeTransport(responses)
    monkeypatch.setattr(generate_image, "guarded_request", transport)
    return transport


def _no_network(monkeypatch):
    monkeypatch.setattr(
        generate_image,
        "guarded_request",
        lambda *args, **kwargs: pytest.fail("network dispatch must not occur"),
    )


def test_atlas_submits_once_polls_and_downloads_without_credentials(monkeypatch, sleeps):
    transport = _install(
        monkeypatch,
        [_submitted(), _poll("processing"), _poll("completed", [OUTPUT_URL]), _image()],
    )

    result = generate_image.generate_atlas("ephemeral prompt", 1024, 1536, API_KEY, MODEL)

    assert result == PNG
    methods = [method for method, _, _ in transport.calls]
    assert methods == ["POST", "GET", "GET", "GET"]
    submit_url = transport.calls[0][1]
    assert submit_url == "https://api.atlascloud.ai/api/v1/model/generateImage"
    assert transport.calls[0][2]["json"] == {
        "model": MODEL,
        "prompt": "ephemeral prompt",
        "size": "1024*1536",
        "n": 1,
    }
    poll_url = "https://api.atlascloud.ai/api/v1/model/prediction/pred-123"
    assert [url for _, url, _ in transport.calls[1:3]] == [poll_url, poll_url]
    for _, _, kwargs in transport.calls[:3]:
        assert kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"
        assert kwargs["timeout"] > 0
    download_url, download_kwargs = transport.calls[3][1], transport.calls[3][2]
    assert download_url == OUTPUT_URL
    assert "headers" not in download_kwargs
    assert API_KEY not in json.dumps(download_kwargs, default=str)
    assert download_kwargs["stream"] is True
    assert all(response.closed for response in transport.served)
    assert sleeps == [generate_image.ATLAS_POLL_INTERVAL_SECONDS]


def test_atlas_dispatch_validates_the_complete_png_and_reports_native_dimensions(
    monkeypatch, sleeps
):
    _install(monkeypatch, [_submitted(), _poll("completed", [OUTPUT_URL]), _image()])

    image, width, height = generate_image.generate_image(
        "ephemeral prompt", "1:1", "atlas", MODEL, API_KEY
    )

    assert image == PNG
    assert (width, height) == (16, 16)
    assert sleeps == []


@pytest.mark.parametrize("status", ["failed", "FAILED", "timeout"])
def test_atlas_terminal_failure_statuses_stop_without_download(monkeypatch, sleeps, status):
    transport = _install(monkeypatch, [_submitted(), _poll(status)])

    with pytest.raises(RuntimeError, match="ended with status") as exc:
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert len(transport.calls) == 2
    assert all(response.closed for response in transport.served)
    assert API_KEY not in str(exc.value)


@pytest.mark.parametrize("status", ["succeeded", "canceled", "running", 7])
def test_atlas_unlisted_status_is_an_error(monkeypatch, sleeps, status):
    transport = _install(monkeypatch, [_submitted(), _poll(status)])

    with pytest.raises(RuntimeError, match="status"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert len(transport.calls) == 2
    assert all(response.closed for response in transport.served)


@pytest.mark.parametrize("status", ["created", "queued", "processing", "unknown", "Processing "])
def test_atlas_pending_statuses_keep_polling(monkeypatch, sleeps, status):
    _install(
        monkeypatch,
        [_submitted(), _poll(status), _poll("completed", [OUTPUT_URL]), _image()],
    )

    assert generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL) == PNG
    assert sleeps == [generate_image.ATLAS_POLL_INTERVAL_SECONDS]


def test_atlas_polling_is_bounded(monkeypatch, sleeps):
    monkeypatch.setattr(generate_image, "ATLAS_MAX_POLL_ATTEMPTS", 3)
    transport = _install(
        monkeypatch,
        [_submitted(), _poll("processing"), _poll("queued"), _poll("processing")],
    )

    with pytest.raises(TimeoutError, match="polling limit"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert [method for method, _, _ in transport.calls] == ["POST", "GET", "GET", "GET"]
    assert sleeps == [generate_image.ATLAS_POLL_INTERVAL_SECONDS] * 2
    assert all(response.closed for response in transport.served)


def test_atlas_default_poll_budget_is_fixed():
    assert generate_image.ATLAS_POLL_INTERVAL_SECONDS == 2
    assert 0 < generate_image.ATLAS_MAX_POLL_ATTEMPTS <= 60


@pytest.mark.parametrize(
    "prediction_id",
    [None, "", 123, "../admin", "a/b", "a?b=c", ".", "..", "x" * 201, "pred 1"],
)
def test_atlas_invalid_prediction_id_stops_before_polling(monkeypatch, sleeps, prediction_id):
    transport = _install(monkeypatch, [_submitted(prediction_id)])

    with pytest.raises(RuntimeError, match="valid prediction ID"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert [method for method, _, _ in transport.calls] == ["POST"]
    assert transport.served[0].closed is True


@pytest.mark.parametrize(
    "outputs",
    [
        ["http://cdn.example.com/result.png"],
        ["ftp://cdn.example.com/result.png"],
        ["//cdn.example.com/result.png"],
        ["cdn.example.com/result.png"],
        ["https:///result.png"],
    ],
)
def test_atlas_rejects_non_https_output_before_download(monkeypatch, sleeps, outputs):
    transport = _install(monkeypatch, [_submitted(), _poll("completed", outputs)])

    with pytest.raises(RuntimeError, match="non-HTTPS"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert len(transport.calls) == 2


@pytest.mark.parametrize("outputs", [None, [], [None], [{"url": OUTPUT_URL}], OUTPUT_URL])
def test_atlas_completed_without_output_url_is_an_error(monkeypatch, sleeps, outputs):
    transport = _install(monkeypatch, [_submitted(), _poll("completed", outputs)])

    with pytest.raises(RuntimeError, match="without an image output URL"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert len(transport.calls) == 2


def test_atlas_output_ssrf_rejection_is_reported_without_url(monkeypatch, sleeps):
    _install(
        monkeypatch,
        [_submitted(), _poll("completed", [OUTPUT_URL]), ValueError(f"blocked {OUTPUT_URL}")],
    )

    with pytest.raises(RuntimeError, match="failed SSRF validation") as exc:
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert OUTPUT_URL not in str(exc.value)


@pytest.mark.parametrize("content_type", ["image/jpeg", "image/webp", "text/html"])
def test_atlas_download_rejects_non_png_content_type(monkeypatch, sleeps, content_type):
    transport = _install(
        monkeypatch,
        [_submitted(), _poll("completed", [OUTPUT_URL]), _image(content_type=content_type)],
    )

    with pytest.raises(RuntimeError, match="unsupported content type"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert all(response.closed for response in transport.served)


def test_atlas_download_rejects_declared_oversize_body(monkeypatch, sleeps):
    oversized = FakeResponse(
        body=PNG,
        headers={
            "content-type": "image/png",
            "content-length": str(generate_image.MAX_GENERATED_IMAGE_BYTES + 1),
        },
    )
    transport = _install(
        monkeypatch, [_submitted(), _poll("completed", [OUTPUT_URL]), oversized]
    )

    with pytest.raises(RuntimeError, match="25 MiB limit"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert oversized.closed is True
    assert all(response.closed for response in transport.served)


def test_atlas_download_rejects_streamed_oversize_body(monkeypatch, sleeps):
    monkeypatch.setattr(generate_image, "MAX_GENERATED_IMAGE_BYTES", 32)
    undeclared = FakeResponse(body=PNG, headers={"content-type": "image/png"})
    _install(monkeypatch, [_submitted(), _poll("completed", [OUTPUT_URL]), undeclared])

    with pytest.raises(RuntimeError, match="25 MiB limit"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert undeclared.closed is True


def test_atlas_download_non_success_is_closed(monkeypatch, sleeps):
    redirect = FakeResponse(status_code=302, headers={"location": "https://elsewhere.example/"})
    _install(monkeypatch, [_submitted(), _poll("completed", [OUTPUT_URL]), redirect])

    with pytest.raises(RuntimeError, match="HTTP 302"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert redirect.closed is True


def test_atlas_png_typed_but_invalid_bytes_fail_final_validation(monkeypatch, sleeps):
    _install(
        monkeypatch,
        [_submitted(), _poll("completed", [OUTPUT_URL]), _image(body=PNG[:-12])],
    )

    with pytest.raises(RuntimeError, match="not a valid supported PNG"):
        generate_image.generate_image("prompt", "1:1", "atlas", MODEL, API_KEY)


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (FakeResponse(status_code=401, payload={"message": "bad key"}), "HTTP 401"),
        (FakeResponse(status_code=503, body=b"<html>busy</html>"), "HTTP 503"),
        (FakeResponse(body=b"not json"), "invalid JSON"),
        (FakeResponse(body=b"\xff\xfe"), "invalid JSON"),
        (FakeResponse(payload=["not", "an", "object"]), "non-object response"),
        (FakeResponse(payload={"code": 429, "data": {"id": "pred-1"}}), "API code 429"),
        (FakeResponse(payload={"code": 200, "data": "pred-1"}), "invalid prediction object"),
        (FakeResponse(payload={"code": 200, "id": "pred-1"}), "invalid prediction object"),
    ],
)
def test_atlas_submission_errors_close_response_and_are_not_retried(
    monkeypatch, sleeps, response, message
):
    transport = _install(monkeypatch, [response])

    with pytest.raises(RuntimeError, match=message) as exc:
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert [method for method, _, _ in transport.calls] == ["POST"]
    assert response.closed is True
    assert API_KEY not in str(exc.value)
    assert sleeps == []


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (FakeResponse(status_code=500, body=b"oops"), "HTTP 500"),
        (FakeResponse(body=b"{truncated"), "invalid JSON"),
    ],
)
def test_atlas_poll_errors_close_every_response(monkeypatch, sleeps, response, message):
    transport = _install(monkeypatch, [_submitted(), response])

    with pytest.raises(RuntimeError, match=message) as exc:
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert len(transport.calls) == 2
    assert all(response.closed for response in transport.served)
    assert API_KEY not in str(exc.value)


def test_atlas_json_response_is_bounded(monkeypatch, sleeps):
    monkeypatch.setattr(generate_image, "ATLAS_MAX_JSON_BYTES", 16)
    response = _submitted()
    _install(monkeypatch, [response])

    with pytest.raises(RuntimeError, match=f"{generate_image.ATLAS_MAX_JSON_BYTES} byte limit"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert response.closed is True


def test_atlas_rejects_reference_image_before_dispatch(monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(
        generate_image,
        "generate_atlas",
        lambda *args, **kwargs: pytest.fail("provider dispatch must not occur"),
    )

    with pytest.raises(ValueError, match="does not declare reference-image support"):
        generate_image.generate_image("prompt", "1:1", "atlas", MODEL, API_KEY, "reference.png")


@pytest.mark.parametrize("ratio", ["4:1", "21:9", "300x600", "2049x1024", "1024x511", "4096x4096"])
def test_atlas_size_outside_schema_range_is_rejected_before_network(monkeypatch, ratio):
    _no_network(monkeypatch)

    with pytest.raises(ValueError, match="512 to 2048 pixels"):
        generate_image.generate_image("prompt", ratio, "atlas", MODEL, API_KEY)


@pytest.mark.parametrize(
    ("ratio", "size"),
    [
        ("1:1", "1080*1080"),
        ("9:16", "1080*1920"),
        ("16:9", "1920*1080"),
        ("4:5", "1080*1350"),
        ("4:3", "1200*900"),
        ("3:4", "900*1200"),
        ("1.91:1", "1200*628"),
        ("512x512", "512*512"),
        ("2048x2048", "2048*2048"),
    ],
)
def test_atlas_supported_ratios_map_to_schema_sizes(ratio, size):
    width, height = generate_image._dims_from_ratio(ratio)
    assert generate_image._atlas_size(width, height) == size


def test_atlas_credential_mapping_and_provider_listing(monkeypatch, capsys):
    monkeypatch.setenv("ATLASCLOUD_API_KEY", API_KEY)
    assert generate_image._get_api_key("atlas") == API_KEY

    with pytest.raises(SystemExit):
        generate_image._get_api_key("not-a-provider")
    assert "atlas" in capsys.readouterr().err

    monkeypatch.delenv("ATLASCLOUD_API_KEY")
    with pytest.raises(SystemExit):
        generate_image._get_api_key("atlas")
    err = capsys.readouterr().err
    assert "ATLASCLOUD_API_KEY not set" in err

    module_doc = generate_image.__doc__ or ""
    assert "Atlas Cloud" in module_doc
    assert "ATLASCLOUD_API_KEY" in module_doc


def test_atlas_adapter_has_no_default_model():
    with pytest.raises(ValueError, match="Image model is required"):
        generate_image._require_selection("atlas", None)
    source = (SCRIPTS_DIR / "generate_image.py").read_text(encoding="utf-8")
    assert "qwen-image" not in source


def _lifecycle() -> dict:
    return {
        "schema_version": "1.0.0",
        "lifecycle_id": "atlas-adapter-test",
        "classification": "internal",
        "retention": {
            "minimum_seconds": 0,
            "mode": "operator-defined",
            "delete_after": "2026-07-12T16:00:00Z",
            "purpose": "Verify the Atlas adapter leaves no output on failure",
            "exception_reason": None,
        },
        "encryption": {
            "at_rest": "verified",
            "in_transit": "verified",
            "evidence_refs": ["operator-attestation:test-encryption"],
        },
        "access": {
            "owner": "test-owner",
            "authorized_roles": ["test-runner"],
            "access_log_locator": None,
        },
        "deletion": {
            "status": "scheduled",
            "method": "Test cleanup",
            "verification_required": True,
            "verification_artifact_locator": None,
        },
        "incident": {
            "owner": "test-owner",
            "reporting_channel": "Private test channel",
            "status": "not-triggered",
            "record_locator": None,
        },
    }


def _failing_script(kind: str) -> list:
    if kind == "http-error":
        return [FakeResponse(status_code=500, body=b"error")]
    if kind == "failed-status":
        return [_submitted(), _poll("failed")]
    if kind == "jpeg":
        return [_submitted(), _poll("completed", [OUTPUT_URL]), _image(content_type="image/jpeg")]
    if kind == "invalid-png":
        return [_submitted(), _poll("completed", [OUTPUT_URL]), _image(body=PNG[:-12])]
    raise AssertionError(kind)


FAILURE_KINDS = ["http-error", "failed-status", "jpeg", "invalid-png"]


def _cli_env(monkeypatch, tmp_path) -> Path:
    lifecycle = tmp_path / "lifecycle.json"
    lifecycle.write_text(json.dumps(_lifecycle()), encoding="utf-8")
    output_root = tmp_path / "out"
    output_root.mkdir()
    monkeypatch.setenv("CLAUDE_ADS_OUTPUT_ROOT", str(output_root))
    monkeypatch.setenv("ATLASCLOUD_API_KEY", API_KEY)
    monkeypatch.delenv("ADS_IMAGE_PROVIDER", raising=False)
    monkeypatch.delenv("ADS_IMAGE_MODEL", raising=False)
    monkeypatch.setattr(generate_image.time, "sleep", lambda _: None)
    return lifecycle


@pytest.mark.parametrize("kind", FAILURE_KINDS)
@pytest.mark.parametrize("preexisting", [False, True])
def test_atlas_cli_failure_leaves_no_output_and_preserves_existing_file(
    monkeypatch, tmp_path, capsys, kind, preexisting
):
    lifecycle = _cli_env(monkeypatch, tmp_path)
    output_root = tmp_path / "out"
    destination = output_root / "asset.png"
    if preexisting:
        destination.write_bytes(b"previous approved asset")
    transport = _install(monkeypatch, _failing_script(kind))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "generate_image.py",
            "ephemeral prompt",
            "--provider",
            "atlas",
            "--model",
            MODEL,
            "--output",
            "asset.png",
            "--data-lifecycle",
            str(lifecycle),
        ],
    )

    with pytest.raises(SystemExit) as exc:
        generate_image.main()

    assert exc.value.code == 1
    assert API_KEY not in capsys.readouterr().err
    assert all(response.closed for response in transport.served)
    if preexisting:
        assert destination.read_bytes() == b"previous approved asset"
        assert sorted(path.name for path in output_root.iterdir()) == ["asset.png"]
    else:
        assert list(output_root.iterdir()) == []


@pytest.mark.parametrize("kind", FAILURE_KINDS)
def test_atlas_batch_failure_leaves_no_output_file(monkeypatch, tmp_path, capsys, kind):
    lifecycle = _cli_env(monkeypatch, tmp_path)
    del lifecycle
    output_root = tmp_path / "out"
    batch = tmp_path / "jobs.json"
    batch.write_text(
        json.dumps([{"prompt": "ephemeral prompt", "ratio": "1:1", "output": "batch.png"}]),
        encoding="utf-8",
    )
    transport = _install(monkeypatch, _failing_script(kind))

    generate_image.run_batch(
        str(batch), "artifacts", "atlas", MODEL, API_KEY, True, _lifecycle()
    )

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload[0]["generation_success"] is False
    assert API_KEY not in captured.out + captured.err
    assert all(response.closed for response in transport.served)
    artifacts = output_root / "artifacts"
    assert list(artifacts.iterdir()) == []


def test_atlas_cli_success_writes_validated_png(monkeypatch, tmp_path, capsys):
    lifecycle = _cli_env(monkeypatch, tmp_path)
    _install(monkeypatch, [_submitted(), _poll("completed", [OUTPUT_URL]), _image()])
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "generate_image.py",
            "ephemeral prompt",
            "--provider",
            "atlas",
            "--model",
            MODEL,
            "--output",
            "asset.png",
            "--json",
            "--data-lifecycle",
            str(lifecycle),
        ],
    )

    generate_image.main()

    payload = json.loads(capsys.readouterr().out)
    assert payload["provider"] == "atlas"
    assert payload["model"] == MODEL
    assert (payload["width"], payload["height"]) == (16, 16)
    output_root = tmp_path / "out"
    assert (output_root / "asset.png").read_bytes() == PNG
    assert sorted(path.name for path in output_root.iterdir()) == ["asset.png"]


@pytest.mark.parametrize("status", [None, "", "starting", "succeeded"])
def test_atlas_missing_or_unlisted_status_stops_polling(monkeypatch, sleeps, status):
    poll = FakeResponse(payload={"code": 200, "data": {"id": "pred-123", "outputs": None}})
    if status is not None:
        poll = _poll(status)
    transport = _install(monkeypatch, [_submitted(), poll])

    with pytest.raises(RuntimeError, match="status"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert [method for method, _, _ in transport.calls] == ["POST", "GET"]
    assert sleeps == []
    assert all(response.closed for response in transport.served)


def test_atlas_poll_without_a_data_object_is_rejected(monkeypatch, sleeps):
    flat = FakeResponse(payload={"code": 200, "id": "pred-123", "status": "completed", "outputs": [OUTPUT_URL]})
    transport = _install(monkeypatch, [_submitted(), flat])

    with pytest.raises(RuntimeError, match="invalid prediction object"):
        generate_image.generate_atlas("prompt", 1024, 1024, API_KEY, MODEL)

    assert [method for method, _, _ in transport.calls] == ["POST", "GET"]
