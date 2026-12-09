"""
jobmsg.py — SQS 작업 메시지 계약 v1 (api.py 가 만들고 dispatcher.py 가 읽는다). 계약 문서: docs/AWS_BACKEND_CONTRACTS.md §2.

  {"v": 1, "job_id": "<[A-Za-z0-9_-]{1,64}>", "input_key": "<UPLOAD_PREFIX><job_id>/<파일명>",
   "include_copyright": true|false, "defers": <0 이상 정수, 선택>, "genre": "auto"|"G01"~"G20" (선택)}

genre = 리스크 라벨 장르 세트(사용자가 업로드 때 고른 것). 없으면 워커·엔진 기본값(RISK_LABEL_GENRE, 지금 auto).
새 선택 필드라 옛 dispatcher 는 "모르는 필드"로 거부한다 — 모든 lane 의 dispatcher·워커가 genre 를 알게 된 뒤에만 클라이언트(웹·CLI)가 genre 를 보낸다.
dispatcher 는 claim 한 행의 jobs.risk_genre(0013)를 기준으로 워커에 넘긴다(메시지 값은 0013 전 호환용).

모르는 필드·다른 버전은 거부한다(조용히 버리지 않고 dispatcher 가 실패로 돌려 DLQ 로 보낸다).
버전을 올리면 dispatcher 가 두 버전을 함께 읽게 먼저 배포하고, 그 뒤에 api 를 바꾼다.
"""
import json
import re

VERSION = 1
JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")   # \Z: $ 는 끝 줄바꿈("id\n")을 통과시킨다
# 실행 시도 식별자(jobs.attempt_id, 0006) — dispatcher 가 잡을 때마다 새 uuid4. 메시지에는 넣지 않는다(재전달이 같은 시도가 되지 않게)
ATTEMPT_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_FIELDS = {"v", "job_id", "input_key", "include_copyright", "defers", "genre"}
GENRE_RE = re.compile(r"^(auto|G(0[1-9]|1[0-9]|20))\Z")   # ai risk_labels.GENRES 의 G01~G20 + 자동 분류


class InvalidMessage(ValueError):
    pass


def build(job_id: str, input_key: str, include_copyright: bool, defers: int = 0, genre: str | None = None) -> str:
    msg = {"v": VERSION, "job_id": job_id, "input_key": input_key, "include_copyright": bool(include_copyright)}
    if defers:
        msg["defers"] = defers
    if genre is not None:
        msg["genre"] = genre
    return json.dumps(msg, ensure_ascii=False)


def parse(body: str, upload_prefix: str) -> dict:
    """검증된 메시지 dict. 어긋나면 InvalidMessage(메시지 본문은 오류에 넣지 않는다 — 파일명이 들어 있다)."""
    try:
        msg = json.loads(body)
    except (TypeError, ValueError):
        raise InvalidMessage("JSON 아님") from None
    if not isinstance(msg, dict):
        raise InvalidMessage("객체 아님")
    if type(msg.get("v")) is not int or msg["v"] != VERSION:   # True·1.0 도 == 1 이라 형까지 본다
        raise InvalidMessage(f"버전 {msg.get('v')!r} (지원: {VERSION})")
    extra = set(msg) - _FIELDS
    if extra:
        raise InvalidMessage(f"모르는 필드 {sorted(extra)}")
    job_id, key = msg.get("job_id"), msg.get("input_key")
    if not isinstance(job_id, str) or not JOB_ID_RE.match(job_id):
        raise InvalidMessage("job_id 형식")
    if not isinstance(key, str) or not key.startswith(f"{upload_prefix}{job_id}/") or len(key) <= len(upload_prefix) + len(job_id) + 1:
        raise InvalidMessage("input_key 가 업로드 경로/job_id 와 다름")
    if not isinstance(msg.get("include_copyright"), bool):
        raise InvalidMessage("include_copyright 는 bool")
    defers = msg.get("defers", 0)
    if not isinstance(defers, int) or isinstance(defers, bool) or defers < 0:
        raise InvalidMessage("defers 는 0 이상 정수")
    if "genre" in msg and not (isinstance(msg["genre"], str) and GENRE_RE.match(msg["genre"])):
        raise InvalidMessage("genre 는 auto 또는 G01~G20")
    return {**msg, "defers": defers}
