"""P3-6 D5: Sandbox 태스크 정의 — signer 준비(health check) 뒤에 worker 시작. 템플릿 읽기는 test_sandbox_template 과 같다."""
import pytest

pytest.importorskip("yaml")
from test_sandbox_template import T  # noqa: E402


def test_worker_waits_for_healthy_signer():
    """P3-6 D5: signer health check(/healthz) + worker dependsOn HEALTHY."""
    c = {x["Name"]: x for x in T["TaskDefinition"]["Properties"]["ContainerDefinitions"]}
    hc = c["signer"]["HealthCheck"]
    assert "http://127.0.0.1:8787/healthz" in " ".join(hc["Command"]) and hc["Command"][0] == "CMD"
    assert c["worker"]["DependsOn"] == [{"ContainerName": "signer", "Condition": "HEALTHY"}]
    assert c["signer"]["Essential"] is False and c["worker"]["Essential"] is True
