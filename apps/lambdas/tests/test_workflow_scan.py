"""
worker-image.yml 의 'ECR scan result' 단계 스크립트를 가짜 aws CLI 로 실행한다(AWS 호출 없음).
푸시 직후 ScanNotFoundException·진행 중·일시 오류는 제한적으로 재시도, 인증·권한·알 수 없는 오류는 즉시 실패,
COMPLETE 가 아니면(시간 초과 포함) Summary 를 남기고 실패한다.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
DIGEST = "sha256:" + "a" * 64

pytestmark = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="bash 필요(CI: ubuntu)")

# 상태 조회마다 SEQ 를 하나씩 소비: notfound | denied | expired | throttle | conn | <상태>. 개수 조회는 COUNTS.
# 실제 CLI v2 처럼 --no-paginate 없이 IN_PROGRESS 를 받으면 페이지 병합이 죽는다(test_real_cli_* 가 근거).
FAKE_AWS = r"""#!/usr/bin/env bash
case "$*" in *findingSeverityCounts*) [ "$COUNTS" = fail ] && { echo "An error occurred (AccessDeniedException)" >&2; exit 254; }
                                      echo "$COUNTS"; exit 0 ;; esac
n=$(cat "$STATE" 2>/dev/null || echo 0); echo $((n + 1)) > "$STATE"
IFS=, read -ra seq <<< "$SEQ"; cur=${seq[$n]:-${seq[-1]}}
err() { echo "An error occurred ($1) when calling the DescribeImageScanFindings operation" >&2; exit 254; }
case "$cur" in
  notfound) err ScanNotFoundException ;;
  denied)   err AccessDeniedException ;;
  expired)  err ExpiredTokenException ;;
  throttle) err ThrottlingException ;;
  conn)     echo 'Could not connect to the endpoint URL: "https://api.ecr.ap-northeast-2.amazonaws.com/"' >&2; exit 255 ;;
  IN_PROGRESS) [[ " $* " == *" --no-paginate "* ]] || { echo "aws: [ERROR]: 'NoneType' object does not support item assignment" >&2; exit 255; }
               echo IN_PROGRESS ;;
  *) echo "$cur" ;;
esac
"""


def step_script(text=None):
    lines = (text or (ROOT / ".github/workflows/worker-image.yml").read_text(encoding="utf-8")).splitlines()
    i = lines.index("      - name: ECR scan result")
    i = next(k for k in range(i, len(lines)) if lines[k].strip() == "run: |") + 1
    body = []
    for line in lines[i:]:
        if line.strip() and not line.startswith(" " * 10):
            break
        body.append(line[10:])
    return "\n".join(body)


def run(tmp_path, seq, wait="600", counts='{"CRITICAL": 1, "HIGH": 19}', script=None):
    fake = tmp_path / "fake_aws.sh"
    fake.write_text(FAKE_AWS, encoding="utf-8")
    summary = tmp_path / "summary.md"
    # tmp_path may be on a noexec mount (the orchestrator's isolated test role): `aws` is an exported bash function
    # that runs the fake through bash, so no exec bit is needed, and it shadows any real aws CLI on PATH
    env = dict(os.environ, **{"BASH_FUNC_aws%%": f'() {{ bash "{fake}" "$@"; }}'}, SEQ=seq, STATE=str(tmp_path / "n"), COUNTS=counts,
               ECR_REPOSITORY="lavcca-worker-staging", TAG="t", DIGEST=DIGEST, GITHUB_STEP_SUMMARY=str(summary),
               GITHUB_SHA="t", GITHUB_REF="refs/heads/main", GITHUB_RUN_ID="1", SCAN_WAIT_SEC=wait, SCAN_POLL_SEC="0",
               SCAN_MAX_TRANSIENT="3")
    # GitHub 의 기본 셸과 같게: bash --noprofile --norc -eo pipefail
    p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script or step_script()],
                       cwd=tmp_path, env=env, capture_output=True, text=True)
    calls = int((tmp_path / "n").read_text())
    return p, (summary.read_text(encoding="utf-8") if summary.exists() else ""), calls


def test_without_no_paginate_reproduces_run_46828231621_failure(tmp_path):
    """--no-paginate 를 빼면(수정 전) 진행 중 응답에서 CLI 가 죽고 즉시 실패 — run 46828231621 과 같은 로그."""
    script = step_script()
    assert " --no-paginate " in script
    p, summary, calls = run(tmp_path, "notfound,IN_PROGRESS,COMPLETE", script=script.replace(" --no-paginate", ""))
    assert p.returncode == 1 and calls == 2 and summary == ""
    assert "'NoneType' object does not support item assignment" in p.stdout


def test_in_progress_is_polled_until_complete_and_results_shown(tmp_path):
    p, summary, calls = run(tmp_path, "notfound,notfound,IN_PROGRESS,IN_PROGRESS,COMPLETE")
    assert p.returncode == 0, p.stdout + p.stderr
    assert calls == 5 and "**COMPLETE**" in summary and '"HIGH": 19' in summary and DIGEST in summary
    assert 'ECR basic scan COMPLETE: {"CRITICAL": 1, "HIGH": 19}' in p.stdout     # 로그에도 결과를 숨기지 않는다
    assert "::warning::ECR scan CRITICAL" in p.stdout


def test_complete_without_critical_has_no_warning(tmp_path):
    p, summary, _ = run(tmp_path, "COMPLETE", counts='{"HIGH": 2}')
    assert p.returncode == 0 and "::warning::" not in p.stdout and '"HIGH": 2' in summary


@pytest.mark.parametrize("final", ["FAILED", "UNSUPPORTED_IMAGE"])
def test_terminal_non_complete_fails_after_summary(tmp_path, final):
    p, summary, calls = run(tmp_path, f"notfound,{final}")
    assert p.returncode == 1 and calls == 2
    assert f"**{final}** `-`" in summary and f"::error::ECR scan {final}" in p.stdout


def test_timeout_fails_clearly(tmp_path):
    p, summary, calls = run(tmp_path, "IN_PROGRESS", wait="0")
    assert p.returncode == 1 and calls == 1
    assert "**TIMEOUT**" in summary and "::error::ECR scan TIMEOUT" in p.stdout


@pytest.mark.parametrize("seq", ["throttle,throttle,COMPLETE", "conn,IN_PROGRESS,throttle,COMPLETE"])
def test_transient_errors_are_retried(tmp_path, seq):
    p, summary, _ = run(tmp_path, seq)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "**COMPLETE**" in summary and "일시 오류 재시도 1/3" in p.stdout


def test_transient_retries_are_limited(tmp_path):
    p, summary, calls = run(tmp_path, "throttle")
    assert p.returncode == 1 and calls == 3 and summary == ""
    assert "ThrottlingException" in p.stdout


@pytest.mark.parametrize("err", ["denied", "expired"])
def test_auth_and_permission_errors_fail_immediately(tmp_path, err):
    p, summary, calls = run(tmp_path, f"notfound,{err},COMPLETE")
    assert p.returncode != 0 and calls == 2 and summary == ""
    assert ("AccessDeniedException" if err == "denied" else "ExpiredTokenException") in p.stdout


def test_counts_query_failure_is_not_hidden(tmp_path):
    p, summary, _ = run(tmp_path, "COMPLETE", counts="fail")
    assert p.returncode != 0 and summary == ""


# ── 실제 aws CLI v2 로 근본 원인 확인: 로컬 가짜 ECR 엔드포인트(127.0.0.1, 가짜 자격 증명 — AWS 호출 없음) ──
class _FakeEcr(BaseHTTPRequestHandler):
    body = {}

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        out = json.dumps(self.body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-amz-json-1.1")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


@pytest.mark.skipif(not shutil.which("aws"), reason="aws CLI 없음")
@pytest.mark.parametrize("paginate,ok", [(True, False), (False, True)])
def test_real_cli_crashes_on_in_progress_only_when_paginating(tmp_path, paginate, ok):
    _FakeEcr.body = {"registryId": "123456789012", "repositoryName": "repo", "imageId": {"imageDigest": DIGEST},
                     "imageScanStatus": {"status": "IN_PROGRESS"}}
    srv = HTTPServer(("127.0.0.1", 0), _FakeEcr)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    env = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
    env.update(AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="y", AWS_CONFIG_FILE=str(tmp_path / "c"),
               AWS_SHARED_CREDENTIALS_FILE=str(tmp_path / "c"))
    try:
        p = subprocess.run(["aws", "--no-cli-pager", "--region", "ap-northeast-2", "--endpoint-url",
                            f"http://127.0.0.1:{srv.server_port}", "ecr", "describe-image-scan-findings",
                            "--repository-name", "repo", "--image-id", f"imageDigest={DIGEST}",
                            "--query", "imageScanStatus.status", "--output", "text"]
                           + ([] if paginate else ["--no-paginate"]), env=env, capture_output=True, text=True, timeout=60)
    finally:
        srv.shutdown()
    if ok:
        assert p.returncode == 0 and p.stdout.strip() == "IN_PROGRESS", p.stderr
    elif p.returncode == 0:
        pytest.skip("이 CLI 버전은 페이지 병합 버그가 없음 — --no-paginate 는 그대로 둔다")
    else:
        assert "NoneType" in p.stderr, p.stderr
