"""Exercise the Cloud client without a network connection or real credentials."""

import base64
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

import pytest


CLIENT = Path(__file__).resolve().parents[1] / "scripts" / "predict-cloud"


@pytest.mark.parametrize(
    "args", [["preflight", "extra"], ["preflight "], ["id"], ["$(id)"]]
)
def test_rejects_before_authentication(monkeypatch, args):
    monkeypatch.setenv("DOCK108_CONTABO_STATUS_URL", "https://100.64.0.1")
    monkeypatch.delenv("PREDICT_CLOUD_SSH", raising=False)
    monkeypatch.setattr(sys, "argv", [str(CLIENT), *args])
    with pytest.raises(SystemExit, match="Usage"):
        runpy.run_path(str(CLIENT), run_name="__main__")


@pytest.mark.parametrize("op", ["preflight", "status", "observe"])
def test_pinned_cloud_operation(monkeypatch, tmp_path, op):
    monkeypatch.setenv("DOCK108_CONTABO_STATUS_URL", "https://100.64.0.1")
    binding = b"100.64.0.1\nssh-ed25519 test\nfixture"
    monkeypatch.setenv("PREDICT_CLOUD_SSH", base64.b64encode(binding).decode())
    monkeypatch.setattr(sys, "argv", [str(CLIENT), op])
    temp = tempfile.TemporaryDirectory
    monkeypatch.setattr(tempfile, "TemporaryDirectory", lambda **kw: temp(dir=tmp_path))

    def ssh(args, *, env, timeout):
        assert args[-2:] == ["predict-cloud@100.64.0.1", op]
        assert args[:6] == ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-n", "-i"]
        assert "PREDICT_CLOUD_SSH" not in env
        assert {
            "StrictHostKeyChecking=yes",
            "ForwardAgent=no",
            "IdentityAgent=none",
            "IdentitiesOnly=yes",
            "ClearAllForwardings=yes",
        } <= set(args)
        assert (
            Path(env["HOME"]) / "known_hosts"
        ).read_text() == "100.64.0.1 ssh-ed25519 test\n"
        assert timeout == (75 if op == "preflight" else None)
        return subprocess.CompletedProcess(args, 64)

    monkeypatch.setattr(subprocess, "run", ssh)
    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(CLIENT), run_name="__main__")
    assert error.value.code == 64
    assert not list(tmp_path.iterdir())
