"""tests.yml 의 gitleaks 단계가 정하는 검사 범위. 실제 git 저장소에서 단계 스크립트를 돌리고 docker 만 가짜로 바꿔 넘긴 범위의 커밋을 본다."""
import os
import shutil
import subprocess
import sys

import pytest
from test_workflow_scan import ROOT

pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="bash 필요(CI: ubuntu)")
ZERO = "0" * 40


def script():
    lines = (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8").splitlines()
    i = next(k for k, x in enumerate(lines) if x.strip().startswith("- name: gitleaks"))
    i = next(k for k in range(i, len(lines)) if lines[k].strip() == "run: |") + 1
    end = next(k for k in range(i, len(lines)) if lines[k].strip() and not lines[k].startswith(" " * 10))
    return "\n".join(x[10:] for x in lines[i:end])


@pytest.fixture
def repo(tmp_path):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
           **{f"GIT_{who}_{k}": v for who in ("AUTHOR", "COMMITTER") for k, v in (("NAME", "t"), ("EMAIL", "t@example.invalid"))}}
    path = tmp_path / "r"
    path.mkdir()

    def git(*a, cwd=path):
        return subprocess.run(["git", *a], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()

    def commit(name):
        (path / name).write_text(name, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", name)
        return git("rev-parse", "HEAD")
    git("init", "-qb", "main")
    c = {n: commit(n) for n in ("m1", "m2", "m3")}
    git("update-ref", "refs/remotes/origin/main", c["m3"])
    git("checkout", "-qb", "work")
    c.update({n: commit(n) for n in ("w1", "w2", "w3")})
    return path, git, c, env


def scan(repo, base, head, cwd=None, code=0):
    """→ (종료 코드, 검사한 커밋 이름들, 출력)"""
    path, git, c, env = repo
    fake = 'docker() { echo "ARGS $*"; return ' + str(code) + "; }\n"
    p = subprocess.run(["bash", "-e", "-c", fake + script()], cwd=cwd or path, capture_output=True, text=True,
                       env={**env, "BASE": base, "HEAD": head, "MAIN": "origin/main"})
    line = next((x for x in p.stdout.splitlines() if x.startswith("ARGS ")), None)
    if line is None:
        return p.returncode, None, p.stdout
    for need in ("--network none", "--read-only", ":/repo:ro", "--redact", "@sha256:"):
        assert need in line
    opts = line.split("--log-opts=")[1].split()
    assert "-m" in opts   # 없으면 병합 커밋의 내용을 보지 않는다
    return p.returncode, git("log", "--format=%s", opts[-1]).split(), p.stdout


def test_a_push_and_a_pull_request_scan_every_new_commit(repo):
    c = repo[2]
    assert scan(repo, c["w1"], c["w3"])[:2] == (0, ["w3", "w2"])
    assert scan(repo, c["m3"], c["w3"])[:2] == (0, ["w3", "w2", "w1"])


@pytest.mark.parametrize("base", [ZERO, "", "d" * 40], ids=["첫 push", "수동 실행", "사라진 기준"])
def test_without_a_base_everything_after_main_is_scanned(repo, base):
    """전에는 마지막 커밋 하나만 봐서, 앞 커밋에서 넣었다 지운 값을 놓쳤다."""
    assert scan(repo, base, repo[2]["w3"])[:2] == (0, ["w3", "w2", "w1"])


def test_an_unknown_range_never_passes(repo, tmp_path):
    path, git, c, _ = repo
    for base in (ZERO, "", "d" * 40):   # main 자체: 어디부터 새것인지 모른다
        code, seen, out = scan(repo, base, c["m3"])
        assert code and seen is None and "::error::" in out
    assert scan(repo, c["m1"], c["m3"])[:2] == (0, ["m3", "m2"])   # 기준을 적으면 된다
    assert scan(repo, c["m3"], "d" * 40)[0]
    git("clone", "-q", "--depth", "1", path.as_uri(), str(tmp_path / "shallow"))
    assert scan(repo, c["w1"], c["w3"], cwd=tmp_path / "shallow")[0]
    git("checkout", "-q", "--orphan", "alone")
    git("commit", "-qm", "alone")
    assert scan(repo, "", git("rev-parse", "HEAD"))[0]


def test_a_failing_scanner_fails_the_step(repo):
    c = repo[2]
    assert scan(repo, c["w1"], c["w3"], code=1)[0] == 1
