"""Exercise the off-host R2 transfer protocol without sending HTTP requests."""

import hashlib
import json
from pathlib import Path
import sys

import pytest

from deploy.offsite.r2_storage import R2Storage, R2StorageError


FAKE_CURL = """
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

args = sys.argv[1:]
config = sys.stdin.read()
assert args[:3] == ["--disable", "--config", "-"]
assert config == 'user = "fake-key:fake-secret"\\naws-sigv4 = "aws:amz:auto:s3"\\n'
assert not any("fake-secret" in value or "fake-key" in value for value in args)
assert args[args.index("--proto") + 1] == "=https"
bucket = Path(os.environ["FAKE_R2_STORE"])
url = urlsplit(args[args.index("--url") + 1])
assert url.netloc == "0" * 32 + ".r2.cloudflarestorage.com"
key = url.path.removeprefix("/predict/")
target = bucket / key
conflict = False
exit_code = 0
if "--upload-file" in args:
    assert "If-None-Match: *" in args
    content = Path(args[args.index("--upload-file") + 1]).read_bytes()
    assert "x-amz-content-sha256: " + hashlib.sha256(content).hexdigest() in args
    conflict = target.exists()
    if not conflict:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    sys.stdout.write("412" if conflict else "200")
    verb = "PUT"
elif "--head" in args:
    assert args[args.index("--dump-header") + 1] == "-"
    assert args[args.index("--write-out") + 1] == "%{http_code}"
    verb = "HEAD"
    code = os.environ.get("FAKE_R2_HEAD_STATUS", "200" if target.is_file() else "404")
    headers = os.environ.get("FAKE_R2_HEAD_HEADERS")
    if headers is None:
        length = target.stat().st_size if target.is_file() else 0
        headers = f"HTTP/2 {code} \\r\\nContent-Length: {length}\\r\\n\\r\\n"
    sys.stdout.buffer.write((headers + code).encode("ascii"))
    exit_code = int(os.environ.get("FAKE_R2_CONTROL_EXIT", "0"))
elif "--request" in args:
    assert args[args.index("--request") + 1] == "DELETE"
    assert args[args.index("--write-out") + 1] == "%{http_code}"
    verb = "DELETE"
    code = os.environ.get("FAKE_R2_DELETE_STATUS", "204")
    if code == "204":
        target.unlink(missing_ok=True)
    sys.stdout.write(code)
    exit_code = int(os.environ.get("FAKE_R2_CONTROL_EXIT", "0"))
else:
    assert args[args.index("--write-out") + 1] == "%{stderr}%{http_code}"
    verb = "GET"
    if target.is_file():
        sys.stdout.buffer.write(target.read_bytes())
        sys.stderr.write("200")
    else:
        sys.stderr.write("404")
        exit_code = 22
with (bucket / ".requests").open("a") as log:
    log.write(json.dumps({"verb": verb, "key": key, "already_exists": conflict}) + "\\n")
raise SystemExit(exit_code)
"""


@pytest.fixture
def fake_store(tmp_path, monkeypatch):
    bucket = tmp_path / 'bucket'
    bucket.mkdir()
    settings = tmp_path / 'settings.json'
    settings.write_text(json.dumps({
        'bucket': 'predict', 'endpoint': f'https://{"0" * 32}.r2.cloudflarestorage.com/',
        'access_key_id': 'fake-key', 'secret_access_key': 'fake-secret',
    }))
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    curl = bin_dir / 'curl'
    curl.write_text(f'#!{sys.executable}\n' + FAKE_CURL)
    curl.chmod(0o700)
    monkeypatch.setenv('PATH', str(bin_dir), prepend=':')
    monkeypatch.setenv('FAKE_R2_STORE', str(bucket))
    return R2Storage(settings), bucket


def test_exact_put_duplicate_and_restore(fake_store, tmp_path):
    storage, bucket = fake_store
    source = tmp_path / 'original.dump'
    content = (b'PostgreSQL witness contents\x00\xf8\x00') * 50_000
    source.write_bytes(content)
    key = 'db/2026-12-03/snapshot.dump'
    digest = hashlib.sha256(content).hexdigest()
    expected = {'key': key, 'sha256': digest, 'bytes': len(content)}

    assert storage.put_verified(source, key) == expected
    assert storage.put_verified(source, key) == expected
    destination = tmp_path / 'restored.dump'
    assert storage.get_verified(key, destination, digest) == expected
    assert destination.read_bytes() == content
    assert destination.stat().st_mode & 0o777 == 0o600
    requests = [json.loads(line) for line in (bucket / '.requests').read_text().splitlines()]
    assert [(request['verb'], request['already_exists']) for request in requests] == [
        ('PUT', False), ('GET', False), ('PUT', True), ('GET', False), ('GET', False),
    ]


def test_duplicate_different_bytes_is_a_conflict(fake_store, tmp_path):
    storage, bucket = fake_store
    source = tmp_path / 'original.dump'
    source.write_bytes(b'good')
    bad_object = bucket / 'snapshot.dump'
    bad_object.write_bytes(b'evil')

    with pytest.raises(R2StorageError, match='differs'):
        storage.put_verified(source, bad_object.name)
    assert bad_object.read_bytes() == b'evil'


def test_streaming_verification_rejects_same_length_remote_drift(fake_store):
    storage, bucket = fake_store
    remote = bucket / 'snapshot.dump'
    remote.write_bytes(b'good')
    expected_sha = hashlib.sha256(b'good').hexdigest()
    assert storage.verify_object(remote.name, expected_sha, 4) is None
    remote.write_bytes(b'evil')

    with pytest.raises(R2StorageError, match='does not match its verified SHA-256 and size'):
        storage.verify_object(remote.name, expected_sha, 4)


def test_restore_does_not_publish_bad_or_replace_existing_file(fake_store, tmp_path):
    storage, bucket = fake_store
    (bucket / 'snapshot.dump').write_bytes(b'archive')
    destination = tmp_path / 'restored.dump'
    with pytest.raises(R2StorageError, match='digest did not match'):
        storage.get_verified('snapshot.dump', destination, '0' * 64)
    assert not destination.exists()
    assert not list(tmp_path.glob('.predict-restore-*'))

    destination.write_bytes(b'existing')
    with pytest.raises(R2StorageError, match='already exists'):
        storage.get_verified('snapshot.dump', destination, hashlib.sha256(b'archive').hexdigest())
    assert destination.read_bytes() == b'existing'
    assert not list(tmp_path.glob('.predict-restore-*'))


def test_missing_remote_restore_reports_status_and_cleans_up(fake_store, tmp_path):
    storage, _ = fake_store
    destination = tmp_path / 'restored.dump'
    with pytest.raises(R2StorageError, match='GET returned HTTP 404'):
        storage.get_verified('missing.dump', destination, '0' * 64)
    assert not destination.exists()
    assert not list(tmp_path.glob('.predict-restore-*'))


def test_head_returns_exact_size_and_authoritative_missing(fake_store, monkeypatch):
    storage, bucket = fake_store
    (bucket / 'snapshot.dump').write_bytes(b'archive')
    assert storage.object_size('snapshot.dump') == 7
    assert storage.object_size('missing.dump') is None

    monkeypatch.setenv('FAKE_R2_HEAD_HEADERS',
                       'HTTP/1.1 103 Early Hints\r\nContent-Length: 50\r\n\r\n'
                       'HTTP/2 200 \r\ncOnTeNt-LeNgTh:\t7\r\n\r\n')
    assert storage.object_size('snapshot.dump') == 7


@pytest.mark.parametrize('headers', [
    '',
    'HTTP/2 200 \r\nContent-Length: 7\r\n',
    'HTTP/2 200 \r\n\r\n',
    'HTTP/2 200 \r\nContent-Length: invalid\r\n\r\n',
    'HTTP/2 200 \r\nContent-Length: -7\r\n\r\n',
    'HTTP/2 200 \r\nContent-Length: 7, 7\r\n\r\n',
    'HTTP/2 200 \r\nContent-Length: 7\r\nContent-Length: 7\r\n\r\n',
    'HTTP/2 200 \r\nContent-Length: 7\r\n Content-Length: 8\r\n\r\n',
    'HTTP/2 404 \r\nContent-Length: 7\r\n\r\n',
])
def test_head_rejects_ambiguous_length_or_status(fake_store, monkeypatch, headers):
    storage, _ = fake_store
    monkeypatch.setenv('FAKE_R2_HEAD_STATUS', '200')
    monkeypatch.setenv('FAKE_R2_HEAD_HEADERS', headers)
    with pytest.raises(R2StorageError, match='R2 HEAD'):
        storage.object_size('snapshot.dump')


def test_head_refuses_403_or_failed_404(fake_store, monkeypatch):
    storage, _ = fake_store
    monkeypatch.setenv('FAKE_R2_HEAD_STATUS', '403')
    with pytest.raises(R2StorageError, match='HEAD returned HTTP 403'):
        storage.object_size('snapshot.dump')

    monkeypatch.setenv('FAKE_R2_HEAD_STATUS', '404')
    monkeypatch.setenv('FAKE_R2_CONTROL_EXIT', '28')
    with pytest.raises(R2StorageError, match='HEAD transfer failed'):
        storage.object_size('snapshot.dump')


def test_delete_accepts_204_and_404(fake_store, monkeypatch):
    storage, bucket = fake_store
    remote = bucket / 'snapshot.dump'
    remote.write_bytes(b'archive')
    assert storage.delete(remote.name) is None
    assert not remote.exists()
    monkeypatch.setenv('FAKE_R2_DELETE_STATUS', '404')
    assert storage.delete(remote.name) is None


def test_delete_refuses_403_unexpected_success_or_failed_404(fake_store, monkeypatch):
    storage, bucket = fake_store
    remote = bucket / 'snapshot.dump'
    remote.write_bytes(b'archive')
    for code in ('403', '200'):
        monkeypatch.setenv('FAKE_R2_DELETE_STATUS', code)
        with pytest.raises(R2StorageError, match=f'DELETE returned HTTP {code}'):
            storage.delete(remote.name)
    assert remote.read_bytes() == b'archive'

    monkeypatch.setenv('FAKE_R2_DELETE_STATUS', '404')
    monkeypatch.setenv('FAKE_R2_CONTROL_EXIT', '28')
    with pytest.raises(R2StorageError, match='DELETE transfer failed'):
        storage.delete(remote.name)


@pytest.mark.parametrize('key', ['/absolute', '../outside', 'dir//file', 'dir/%2e%2e/file', 'a?query', 'file\nnext'])
def test_rejects_noncanonical_keys_before_curl(fake_store, tmp_path, key):
    storage, bucket = fake_store
    with pytest.raises(R2StorageError, match='canonical relative path'):
        storage.put_verified(tmp_path / 'unused', key)
    assert not (bucket / '.requests').exists()


def test_rejects_credentials_for_a_different_endpoint(tmp_path):
    settings = Path(tmp_path) / 'settings.json'
    settings.write_text(json.dumps({
        'bucket': 'predict', 'endpoint': 'https://other.example',
        'access_key_id': 'fake-key', 'secret_access_key': 'fake-secret',
    }))
    with pytest.raises(R2StorageError, match='could not be read or validated') as error:
        R2Storage(settings)
    assert 'fake-secret' not in str(error.value)


def test_bucket_inventory_preserves_all_pages_and_rejects_truncation(fake_store, monkeypatch):
    from types import SimpleNamespace
    from deploy.offsite import r2_storage

    storage, _ = fake_store
    pages = iter([
        b"<ListBucketResult><IsTruncated>true</IsTruncated><NextContinuationToken>x+y=</NextContinuationToken>"
        b"<KeyCount>1</KeyCount><Contents><Key>one</Key><ETag>&quot;opaque&quot;</ETag><Size>30</Size></Contents></ListBucketResult>",
        b"<ListBucketResult><IsTruncated>false</IsTruncated><KeyCount>1</KeyCount>"
        b"<Contents><Key>two</Key><Size>24</Size></Contents></ListBucketResult>",
        b"<ListBucketResult><IsTruncated>true</IsTruncated><KeyCount>0</KeyCount></ListBucketResult>",
    ])
    calls = []

    def listing(command, **kwargs):
        assert kwargs["input"] == storage._config and "--fail" in command
        calls.append(command[-1])
        return SimpleNamespace(stdout=next(pages), returncode=0)

    monkeypatch.setattr(r2_storage.subprocess, "run", listing)
    assert storage.inventory() == {"one": 30, "two": 24}
    assert storage.inventory_etags == {"one": '"opaque"'}
    assert calls[1].endswith("list-type=2&continuation-token=x%2By%3D")
    with pytest.raises(R2StorageError, match="incomplete"):
        storage.inventory()


def test_reference_get_binds_etag_to_requested_bytes(fake_store, monkeypatch):
    storage, bucket = fake_store
    (bucket / "snapshot").write_bytes(b"proof")
    expected = hashlib.sha256(b"proof").hexdigest()
    original = storage._curl
    commands = []
    def capture(*args, **kwargs):
        command = original(*args, **kwargs)
        commands.append(command)
        return command
    monkeypatch.setattr(storage, "_curl", capture)
    storage.verify_object("snapshot", expected, 5, etag='"opaque"')
    assert commands[0][-2:] == ["--header", 'If-Match: "opaque"']
    with pytest.raises(R2StorageError, match="Invalid reference"):
        storage.verify_object("snapshot", expected, 5, etag='"opaque"\r\nx: y')


def test_segmented_backup_checks_every_byte_and_peak_including_retries(fake_store, tmp_path, monkeypatch):
    from deploy.offsite import checkpoint, database, r2_storage

    storage, bucket = fake_store
    monkeypatch.setattr(r2_storage, 'MAX_OBJECT_BYTES', 200)
    key = 'databases/daily/2027-01-01.joint.dump.cms'
    source = tmp_path / 'sealed'
    data = bytes(range(251)) * 2
    source.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    receipt = dict(key=key, sha256=sha, bytes=len(data))
    limit = len(data) + len(database.checksum_payload(key, sha, len(data)))
    for inventory in ({}, {key: 200}, {key: 200, key + '.part-0001': 200}):
        with pytest.raises(checkpoint.CapacityError):
            checkpoint.check_budget(tmp_path, storage, key, len(data), objects=inventory, limit=limit - 1)
        checkpoint.check_budget(tmp_path, storage, key, len(data), objects=inventory, limit=limit)
    assert storage.put_verified(source, key) == receipt
    storage.delete(key + '.part-0002')
    with pytest.raises(R2StorageError):
        storage.get_verified(key, tmp_path / 'missing', sha)
    assert not (tmp_path / 'missing').exists()
    assert storage.put_verified(source, key) == receipt
    storage.verify_object(key, sha, len(data))
    assert storage.get_verified(key, tmp_path / 'restored', sha) == receipt
    assert (tmp_path / 'restored').read_bytes() == data
    (bucket / (key + '.part-0001')).write_bytes(b'x' * 200)
    with pytest.raises(R2StorageError):
        storage.verify_object(key, sha, len(data))
    with pytest.raises(R2StorageError):
        storage.get_verified(key, tmp_path / 'damaged', sha)
    assert not (tmp_path / 'damaged').exists()
