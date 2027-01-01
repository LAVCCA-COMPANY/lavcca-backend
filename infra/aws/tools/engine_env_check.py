"""엔진이 읽는 환경변수의 기본값과, 배포했을 때 태스크가 실제로 받을 값을 대조한다(PM 99차 C39). AWS·외부 연결 없음, 파일만 읽는다.
사용: python3 infra/aws/tools/engine_env_check.py <엔진 폴더> [worker|sandbox]
실제 값의 순서: 워커가 코드로 덮어쓰는 값 > 작업 정의(CloudFormation, 공용은 Proxy·한 번 전송을 켠 모양) > 이미지 ENV > 엔진 기본값.
배포된 뒤의 값은 deploy_contract_check.py deployed 가 본다. 끝 코드: 0 = 맞음, 1 = 다름."""
import ast
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
LANES = {"worker": ("lavcca-worker-dev.yaml", {"ProxyOn", "VisionProxyOn", "SingleSend"}), "sandbox": ("lavcca-sandbox-dev.yaml", set())}
FORCED = {"TRANSCRIBE_FALLBACK": "off"}      # worker.run_job
OFF = {"", "0", "false", "off", "no", None}
LOCAL = "http://127.0.0.1:8787"
SWITCHES_OFF = ("TRANSCRIBE_FALLBACK", "USE_REKOGNITION", "MUSIC_ENABLED", "SPREAD_SIGNALS_ENABLED", "TREND_MODE", "YANDEX_PUBLIC_UPLOAD_ENABLED",
                "USE_LEARNED_DB", "LEARN_TO_DB", "WHISPER_FALLBACK")
NO_KEY = ("SERPAPI_KEY", "ACRCLOUD_ACCESS_KEY", "ACRCLOUD_ACCESS_SECRET", "AUDD_API_TOKEN", "CLOVA_SECRET_KEY", "NAVER_CLIENT_SECRET", "GOOGLE_GENAI_USE_VERTEXAI")
EXACT = {"worker": {"GEMINI_RETRIES": "1", "LLM_MAX_CONCURRENCY": "2", "GOOGLE_GEMINI_BASE_URL": LOCAL, "VISION_API_URL": LOCAL + "/v1/images:annotate"},
         "sandbox": {"GOOGLE_GEMINI_BASE_URL": LOCAL}}
# 엔진 소스가 밖으로 나가는 곳 → 그 길을 막는 것. 목록에 없는 새 연결점은 FAIL(PM 100차 C32). 값은 설명이다
REVIEWED_ROUTES = {
    "vision.googleapis.com": "VISION_API_URL(signer)", "genai.Client": "GOOGLE_GEMINI_BASE_URL(signer)", "boto3:rekognition": "USE_REKOGNITION 꺼짐",
    "api.audd.io": "MUSIC_ENABLED 꺼짐", "0x0.st": "YANDEX_PUBLIC_UPLOAD_ENABLED 꺼짐", "tmpfiles.org": "YANDEX_PUBLIC_UPLOAD_ENABLED 꺼짐",
    "openapi.naver.com": "SPREAD_SIGNALS_ENABLED 꺼짐", "news.google.com": "SPREAD_SIGNALS_ENABLED 꺼짐(무료)", "namu.wiki": "SPREAD_SIGNALS_ENABLED 꺼짐(무료)",
    "www.googleapis.com": "YouTube Data API(무료 할당량)", "api.anthropic.com": "부르는 곳 없음(키는 인자로만 받는다)",
    "boto3:s3": "저장소", "boto3:ecs": "worker.py 가 부르지 않는 옛 배포 도구"}
PLAIN_HOSTS = re.compile(r"(^|\.)(youtube\.com|youtu\.be|drive\.google\.com|schemas\.openxmlformats\.org|w3\.org)$|^127\.|^localhost$")      # 링크·이름공간
REVIEWED_ON = {"ENABLE_COST_METERING", "ENABLE_TIER2", "RISK_LABEL_VISUAL", "MVP_LOGGING", "YOUTUBE_ALIGNED_SCORING"}      # 켜져 있는 것이 맞다


# 환경변수를 읽는 부름. _env_* 는 새 엔진이 값을 검사하며 읽는 함수다(PM12000 L-06) — 빼면 그 설정이 대조에서 조용히 사라진다
READS = ("os.getenv", "getenv", "os.environ.get", "environ.get", "_env_switch", "_env_choice", "_env_price")


class _Cfn(yaml.SafeLoader):
    pass


_Cfn.add_multi_constructor("!", lambda ld, tag, n: {tag: ld.construct_scalar(n) if isinstance(n, yaml.ScalarNode)
                                                  else ld.construct_sequence(n, deep=True) if isinstance(n, yaml.SequenceNode) else ld.construct_mapping(n, deep=True)})


def _sources(root: Path):
    return [f for f in root.rglob("*.py") if not {"tests", ".git", ".venv"} & set(f.relative_to(root).parts) and not f.name.startswith("test_")]


def engine_defaults(root: Path) -> dict:
    """{이름: 기본값 집합}. 기본값이 상수가 아니면 '?', 기본값 없이 읽으면 None."""
    found = {}
    for f in _sources(root):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str) \
                    and ast.unparse(n.func) in READS:
                d = n.args[1] if len(n.args) > 1 else None
                found.setdefault(n.args[0].value, set()).add(None if d is None else str(d.value) if isinstance(d, ast.Constant) else "?")
    return found


def engine_routes(root: Path) -> set:
    """엔진 소스가 연결할 수 있는 곳: http(s) 주소의 호스트, boto3 서비스 이름, 주소를 바꾼 genai.Client. 문자열을 조립하면 잡지 못한다."""
    found = set()
    for f in _sources(root):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Constant) and isinstance(n.value, str):
                found |= {h for h in re.findall(r"https?://([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)", n.value) if not PLAIN_HOSTS.search(h)}
            elif isinstance(n, ast.Call):
                name = ast.unparse(n.func)
                if re.search(r"(boto3|[Ss]ession)(\(.*\))?\.(client|resource)$", name):
                    arg = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "service_name"), None)
                    found.add("boto3:" + (arg.value if isinstance(arg, ast.Constant) else "?"))
                elif name.endswith("genai.Client"):      # 키만 넘겨야 SDK 가 GOOGLE_GEMINI_BASE_URL 을 읽는다
                    found.add("genai.Client" if {k.arg for k in n.keywords} <= {"api_key"} and not n.args else "genai.Client(주소·인증을 직접 정함)")
    return found


def task_env(text: str, on: set) -> dict:
    """작업 정의의 worker 컨테이너가 받는 값. 비밀값은 '<secret>', 파라미터는 '<Ref 이름>'."""
    def pick(x):
        while isinstance(x, dict) and set(x) == {"If"}:
            cond, a, b = x["If"]
            x = a if cond in on else b
        return x
    out = {}
    for res in yaml.load(text, Loader=_Cfn)["Resources"].values():
        if res["Type"] != "AWS::ECS::TaskDefinition":
            continue
        for c in res["Properties"]["ContainerDefinitions"]:
            c = pick(c)
            if c.get("Name") != "worker":
                continue
            for e in map(pick, [*(pick(c.get("Environment")) or []), *(pick(c.get("Secrets")) or [])]):
                if "Name" in e:
                    v = pick(e.get("Value", "<secret>"))
                    out[e["Name"]] = v if isinstance(v, str) else f"<{v}>"
    return out


def image_env(text: str) -> dict:
    joined = re.sub(r"\\\n\s*", " ", text)
    return dict(p.split("=", 1) for line in re.findall(r"^ENV (.+)$", joined, re.M) for p in line.split() if "=" in p)


def check(engine: Path, lane: str) -> tuple:
    """(문제 목록, {이름: (엔진 기본값, 실제 값)})"""
    name, on = LANES[lane]
    defaults = engine_defaults(engine)
    given = {**image_env((ROOT / "apps/worker/Dockerfile").read_text(encoding="utf-8")),
             **task_env((ROOT / "infra/aws/cloudformation" / name).read_text(encoding="utf-8"), on), **FORCED}
    value = {k: given[k] if k in given else (next(iter(d)) if len(d) == 1 else "?") for k, d in defaults.items()}
    value.update(given)
    bad = [f"{k}: 꺼져 있어야 하는데 실제 값이 {value[k]!r}" for k in (*SWITCHES_OFF, *NO_KEY) if k in value and str(value[k] or "").lower() not in OFF]
    bad += [f"{k}: {want!r} 이어야 하는데 {value.get(k)!r}" for k, want in EXACT[lane].items() if value.get(k) != want]
    if lane == "worker" and value.get("GEN_MODEL_FALLBACK") != value.get("GEN_MODEL"):
        bad.append(f"GEN_MODEL_FALLBACK: 주 모델과 달라 다른 유료 모델로 다시 보낸다({value.get('GEN_MODEL_FALLBACK')!r})")
    bad += [f"{k}: 엔진 기본값이 켜짐인데 배포가 정하지 않는다 — 검토한 뒤 템플릿이나 REVIEWED_ON 에 넣는다" for k, d in sorted(defaults.items())
            if k not in given and k not in REVIEWED_ON and any(str(x).lower() in ("1", "true", "on", "yes") for x in d)]
    bad += [f"{r}: 검토하지 않은 외부 연결점 — Proxy 를 거치는지 확인한 뒤 REVIEWED_ROUTES 에 넣는다" for r in sorted(engine_routes(engine) - set(REVIEWED_ROUTES))]
    return bad, {k: (sorted(map(str, defaults.get(k, ["엔진이 읽지 않음"]))), value[k]) for k in sorted(value)}


def main(argv) -> int:
    if not argv or not Path(argv[0]).is_dir() or argv[1:] and argv[1] not in LANES:
        sys.exit(__doc__)
    code = 0
    for lane in argv[1:] or LANES:
        bad, table = check(Path(argv[0]), lane)
        print(f"[{lane}] 엔진 기본값과 실제 값이 다른 것")
        for k, (d, v) in table.items():
            if k in FORCED or d != ["엔진이 읽지 않음"] and d != [str(v)]:
                print(f"  {k}: {' / '.join(d)} → {v}")
        print(f"[{lane}] {'FAIL ' + str(len(bad)) if bad else 'PASS'}", *bad, sep="\n  ")
        code |= bool(bad)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
