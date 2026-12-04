"""
유사 사례 인덱스(CASEDB_S3_URI) 설치 테스트 — S3 는 가짜, 실제 AWS·엔진 없음.

S9 E2E(2026-12-03)에서 이미지에 casedb/ 가 없어 "유사 사례 DB 0건"으로 분석됐다(ai 저장소가 casedb/ 를 gitignore).
워커가 분석 전에 S3 의 버전 고정 접두사에서 받아 엔진 옆 casedb/ 에 두는지, 해시가 다르면 하나도 두지 않는지,
실패해도 작업은 계속되는지 본다.
"""
import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import worker  # noqa: E402
from test_worker import _fake_engine, _report, _run  # noqa: E402

FILES = {"casedb_manifest.json": b'{"count": 2}', "casedb_embeddings.npy": b"\x93NUMPY fake", "casedb_meta.jsonl": b"{}\n{}\n"}
URI = "s3://lavcca-dev-artifacts/casedb/v1/"


def _sums(files, override=None):
    lines = [f"{(override or {}).get(n) or hashlib.sha256(b).hexdigest()}  {n}" for n, b in files.items()]
    return ("\n".join(lines) + "\n").encode()


class CaseS3:
    def __init__(self, objects):
        self.objects, self.gets = objects, []

    def download_file(self, bucket, key, path):
        self.gets.append((bucket, key))
        if key not in self.objects:
            raise FileNotFoundError(key)
        Path(path).write_bytes(self.objects[key])


def _objects(sums=None, files=FILES):
    obj = {f"casedb/v1/{n}": b for n, b in files.items()}
    obj["casedb/v1/SHA256SUMS"] = sums if sums is not None else _sums(files)
    return obj


def _leftovers(parent):
    return [p.name for p in parent.iterdir() if p.name.startswith(".casedb_")]


def test_install_ok(tmp_path):
    dest = tmp_path / "app" / "casedb"
    s3 = CaseS3(_objects())
    assert worker.install_casedb(URI, dest, s3=s3) == "ok"
    assert {p.name: p.read_bytes() for p in dest.iterdir()} == FILES
    assert ("lavcca-dev-artifacts", "casedb/v1/SHA256SUMS") in s3.gets
    assert _leftovers(dest.parent) == []


def test_install_accepts_uri_without_trailing_slash_and_binary_marker(tmp_path):
    sums = b"".join(f"{hashlib.sha256(b).hexdigest()}  *{n}\n".encode() for n, b in FILES.items())
    assert worker.install_casedb(URI.rstrip("/"), tmp_path / "casedb", s3=CaseS3(_objects(sums))) == "ok"


def test_hash_mismatch_installs_nothing(tmp_path):
    dest = tmp_path / "casedb"
    bad = _sums(FILES, {"casedb_embeddings.npy": "0" * 64})
    assert worker.install_casedb(URI, dest, s3=CaseS3(_objects(bad))) == "casedb_embeddings.npy 해시 불일치"
    assert not dest.exists() and _leftovers(tmp_path) == []


def test_file_missing_from_sums_installs_nothing(tmp_path):
    dest = tmp_path / "casedb"
    sums = _sums({k: v for k, v in FILES.items() if k != "casedb_meta.jsonl"})
    assert worker.install_casedb(URI, dest, s3=CaseS3(_objects(sums))) == "SHA256SUMS 에 casedb_meta.jsonl 없음"
    assert not dest.exists()


def test_s3_error_propagates_without_leftovers(tmp_path):
    with pytest.raises(FileNotFoundError):
        worker.install_casedb(URI, tmp_path / "casedb", s3=CaseS3({}))
    assert _leftovers(tmp_path) == []


def test_existing_index_kept_when_new_one_is_bad(tmp_path):
    dest = tmp_path / "casedb"
    dest.mkdir()
    (dest / "casedb_manifest.json").write_bytes(b"old")
    worker.install_casedb(URI, dest, s3=CaseS3(_objects(_sums(FILES, {"casedb_meta.jsonl": "f" * 64}))))
    assert (dest / "casedb_manifest.json").read_bytes() == b"old"


# ── run_job 연결 ──
def _ok_engine(monkeypatch):
    _fake_engine(monkeypatch, lambda out: _report(out, adjudicated=[{"is_controversy": False}]))


def test_run_without_env_does_not_touch_s3(tmp_path, monkeypatch):
    _ok_engine(monkeypatch)
    monkeypatch.delenv("CASEDB_S3_URI", raising=False)
    monkeypatch.setattr(worker, "install_casedb", lambda *a, **k: pytest.fail("호출되면 안 됨"))
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], res["similar_cases_index"]) == (0, "ok", "not configured")


def test_run_installs_next_to_worker(tmp_path, monkeypatch):
    _ok_engine(monkeypatch)
    monkeypatch.setenv("CASEDB_S3_URI", f" {URI} ")
    seen = []
    monkeypatch.setattr(worker, "install_casedb", lambda uri, dest: seen.append((uri, dest)) or "ok")
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"], res["similar_cases_index"]) == (0, "ok", "ok")
    assert seen == [(URI, Path(worker.__file__).resolve().parent / "casedb")]
    assert any(s["name"] == "casedb" for s in res["steps"])


@pytest.mark.parametrize("outcome", ["casedb_meta.jsonl 해시 불일치", PermissionError("AccessDenied s3://x")])
def test_run_continues_when_index_unavailable(tmp_path, monkeypatch, outcome):
    _ok_engine(monkeypatch)
    monkeypatch.setenv("CASEDB_S3_URI", URI)

    def fake(uri, dest):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(worker, "install_casedb", fake)
    code, res = _run(tmp_path, monkeypatch)
    assert (code, res["status"]) == (0, "ok")
    expected = outcome if isinstance(outcome, str) else "error: PermissionError"   # 예외 메시지(경로 등)는 남기지 않는다
    assert res["similar_cases_index"] == expected
