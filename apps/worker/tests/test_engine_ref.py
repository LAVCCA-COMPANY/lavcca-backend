"""L-03: 결과만 보고 엔진 커밋을 알 수 있다. N-073: 이미지 빌드의 외부 액션은 커밋으로 고정한다."""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import worker   # noqa: E402
from test_attempt_isolation import A, lab   # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[3]


def test_job_result_records_the_engine_commit(lab):
    ref = (ROOT / "apps/worker/ai-engine.ref").read_text(encoding="utf-8")
    home = Path(worker.__file__).with_name("ai-engine.ref")   # conftest 가 워커 위치를 임시 폴더로 바꾼다
    home.parent.mkdir(parents=True, exist_ok=True)
    home.write_text(ref, encoding="utf-8")
    assert lab.run(A, b"A") == 0
    got = json.loads(lab.s3.objects[f"ai-output/j1/attempts/{A}/_internal/job_result.json"])["engine_ref"]
    assert got == ref.strip() and re.fullmatch(r"[0-9a-f]{40}", got)
    ignored = (ROOT / "apps/worker/.dockerignore").read_text(encoding="utf-8").splitlines()
    assert "ai-engine.ref" not in ignored   # 이미지에 들어가야 워커가 읽는다


def test_missing_ref_file_is_unknown_not_a_crash(monkeypatch):
    monkeypatch.setattr(worker, "__file__", "/nonexistent/worker.py")
    assert worker.engine_ref() is None


def test_image_build_actions_are_pinned_to_commits():
    for f in (".github/workflows/worker-image.yml", ".github/actions/build-worker/action.yml"):
        uses = re.findall(r"uses: ([^./\s]\S+)", (ROOT / f).read_text(encoding="utf-8"))
        assert uses and not [u for u in uses if not re.search(r"@[0-9a-f]{40}$", u)]
