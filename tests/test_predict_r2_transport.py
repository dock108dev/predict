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
else:
    assert args[args.index("--write-out") + 1] == "%{stderr}%{http_code}"
    verb = "GET"
    if target.is_file():
        sys.stdout.buffer.write(target.read_bytes())
        sys.stderr.write("200")
    else:
        sys.stderr.write("404")
with (bucket / ".requests").open("a") as log:
    log.write(json.dumps({"verb": verb, "key": key, "already_exists": conflict}) + "\\n")
raise SystemExit(22 if verb == "GET" and not target.is_file() else 0)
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
