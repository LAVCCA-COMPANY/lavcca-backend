"""이미지 스모크의 엔진 호출 검사(N-079): 인자 이름이 바뀐 엔진을 이미지 빌드에서 막는다."""
import ast
import inspect
import operator
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SMOKE = ast.parse((ROOT / ".github/scripts/worker_smoke.py").read_text(encoding="utf-8"))
ns = {"inspect": inspect, "operator": operator}
# 스모크 전체는 이미지 안에서만 돈다 → 호출 표와 검사 함수만 꺼내 쓴다
exec(compile(ast.Module([n for n in SMOKE.body if getattr(n, "name", "") == "check_engine_calls" or (
    isinstance(n, ast.Assign) and n.targets[0].id == "ENGINE_CALLS")], []), "worker_smoke", "exec"), ns)


class Runner:
    def __init__(self, force=False, job_id=None): pass
    def start(self, video_path): pass
    def result(self): return None


def engine(**changed):
    parts = dict(
        CrisisConsultantSystem=lambda db_path="", report_dir="reports": None,
        CostTracker=lambda: types.SimpleNamespace(summary=lambda: {"est_usd": 0.0}),
        CopyrightRunner=Runner,
        analyze_only=lambda system, video_input, download_dir=None, on_video_ready=None, transcript_dir="", genre=None: None,
        finalize_reports=lambda report, json_path, copyright_results, include_copyright=True, report_dir="": None)
    parts.update(changed)
    mvp = types.SimpleNamespace(**{k: parts.pop(k) for k in ("CrisisConsultantSystem", "CostTracker")})
    return types.SimpleNamespace(mvp=mvp, **parts)


def test_matching_engine_passes():
    ns["check_engine_calls"](engine())


@pytest.mark.parametrize("name,changed", [
    ("CrisisConsultantSystem", lambda out_dir="": None),
    ("CopyrightRunner", lambda force=False, job=None: Runner()),
    ("analyze_only", lambda system, video_input, on_video_ready=None, transcript_dir="": None),              # genre 없음
    ("analyze_only", lambda system, video_input, on_ready=None, transcript_dir="", genre=None: None),
    ("analyze_only", lambda system, video_input, genre, on_video_ready=None, transcript_dir="": None),       # 장르를 고르지 않은 작업이 실패한다
    ("finalize_reports", lambda report, json_path, include_copyright=True, report_dir="": None),             # 위치 인자 부족
    ("finalize_reports", lambda report, json_path, copyright_results, with_copyright=True, report_dir="": None),
    ("finalize_reports", lambda report, json_path, cr, include_copyright, report_dir, extra: None)])         # 새 필수 인자
def test_changed_engine_fails(name, changed):
    with pytest.raises(AssertionError, match=name):
        ns["check_engine_calls"](engine(**{name: changed}))


def test_smoke_checks_the_calls_worker_really_makes():
    """worker.py 의 호출이 바뀌면 스모크 표도 같이 고쳐야 한다"""
    found = {}
    for call in ast.walk(ast.parse((ROOT / "apps/worker/worker.py").read_text(encoding="utf-8"))):
        if not isinstance(call, ast.Call):
            continue
        # 직접 부르거나 steps.run("이름", 함수, 인자…) 로 부른다
        fn, args = (call.args[1], call.args[2:]) if ast.unparse(call.func) == "steps.run" else (call.func, call.args)
        name = ast.unparse(fn).removeprefix("v193.")
        if name in ns["ENGINE_CALLS"]:
            kw = {k.arg for k in call.keywords if k.arg}
            for k in call.keywords:                       # **({"genre": …} if … else {})
                if k.arg is None:
                    kw |= {key.value for d in ast.walk(k.value) if isinstance(d, ast.Dict) for key in d.keys}
            found[name] = (len(args), kw)
    assert found == {k: (n, set(kw)) for k, (n, kw) in ns["ENGINE_CALLS"].items()}
