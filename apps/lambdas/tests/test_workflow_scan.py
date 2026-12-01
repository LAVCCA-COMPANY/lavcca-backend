"""
worker-image.yml 의 'ECR scan result' 단계 스크립트를 가짜 aws CLI 로 실행한다(AWS 호출 없음).
푸시 직후 ScanNotFoundException·진행 중은 재시도, 끝 상태는 구분해 Summary 에 쓰고, 다른 오류는 숨기지 않는다.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
DIGEST = "sha256:" + "a" * 64

pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="bash 필요(CI: ubuntu)")

# 상태 조회마다 SEQ 를 하나씩 소비: notfound | denied | <상태>. 개수 조회는 고정 JSON.
FAKE_AWS = r"""#!/usr/bin/env bash
case "$*" in *findingSeverityCounts*) echo '{"CRITICAL": 1, "HIGH": 13}'; exit 0 ;; esac
n=$(cat "$STATE" 2>/dev/null || echo 0); echo $((n + 1)) > "$STATE"
IFS=, read -ra seq <<< "$SEQ"; cur=${seq[$n]:-${seq[-1]}}
case "$cur" in
  notfound) echo "An error occurred (ScanNotFoundException) when calling the DescribeImageScanFindings operation" >&2; exit 254 ;;
  denied)   echo "An error occurred (AccessDeniedException) when calling the DescribeImageScanFindings operation" >&2; exit 254 ;;
  *) echo "$cur" ;;
esac
"""


def step_script():
    lines = (ROOT / ".github/workflows/worker-image.yml").read_text(encoding="utf-8").splitlines()
    i = lines.index("      - name: ECR scan result")
    i = next(k for k in range(i, len(lines)) if lines[k].strip() == "run: |") + 1
    body = []
    for line in lines[i:]:
        if line.strip() and not line.startswith(" " * 10):
            break
        body.append(line[10:])
    return "\n".join(body)


def run(tmp_path, seq, wait="600"):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "aws").write_text(FAKE_AWS, encoding="utf-8")
    (bin_ / "aws").chmod(0o755)
    summary = tmp_path / "summary.md"
    env = dict(os.environ, PATH=f"{bin_}{os.pathsep}{os.environ['PATH']}", SEQ=seq, STATE=str(tmp_path / "n"),
               ECR_REPOSITORY="lavcca-worker-staging", TAG="t", DIGEST=DIGEST, GITHUB_STEP_SUMMARY=str(summary),
               GITHUB_SHA="t", GITHUB_REF="refs/heads/main", GITHUB_RUN_ID="1", SCAN_WAIT_SEC=wait, SCAN_POLL_SEC="0")
    p = subprocess.run(["bash", "-e", "-c", step_script()], cwd=tmp_path, env=env, capture_output=True, text=True)
    calls = int((tmp_path / "n").read_text())
    return p, (summary.read_text(encoding="utf-8") if summary.exists() else ""), calls


def test_retries_scan_not_found_and_in_progress_until_complete(tmp_path):
    p, summary, calls = run(tmp_path, "notfound,notfound,IN_PROGRESS,COMPLETE")
    assert p.returncode == 0, p.stdout + p.stderr
    assert calls == 4 and "**COMPLETE**" in summary and '"HIGH": 13' in summary and DIGEST in summary
    assert "::warning::" not in p.stdout


@pytest.mark.parametrize("final", ["FAILED", "UNSUPPORTED_IMAGE"])
def test_terminal_non_complete_is_reported_not_retried(tmp_path, final):
    p, summary, calls = run(tmp_path, f"notfound,{final}")
    assert p.returncode == 0 and calls == 2
    assert f"**{final}** `-`" in summary and f"::warning::ECR scan {final}" in p.stdout


def test_timeout_is_reported(tmp_path):
    p, summary, calls = run(tmp_path, "notfound", wait="0")
    assert p.returncode == 0 and calls == 1
    assert "**TIMEOUT**" in summary and "::warning::ECR scan TIMEOUT" in p.stdout


def test_other_aws_errors_fail_and_are_shown(tmp_path):
    p, summary, calls = run(tmp_path, "notfound,denied,COMPLETE")
    assert p.returncode != 0 and calls == 2
    assert "AccessDeniedException" in p.stdout and summary == ""
