"""
customer_result.py — 내부 엔진 결과 → 고객용 결과 `lavcca.result/v2`(공통 데이터 계약 r3.4 §3·§4·§5, D1~D12 + ai#49 비노출).

API 가 요청 시점에 부른다(PM A1·R5, 2026-12-20: 계약 §10 순서 2→3 변경, 필드·값 불변). 순수 함수·표준 라이브러리만.
  build(job, report, job_result)   ok·partial 작업 — report = _internal/report.json, job_result = _internal/job_result.json
  build_failed(job, error)         failed 작업(분석 결과 없음, §6-4)
  build_internal(...)              판정 규칙(§3)을 적용한 안쪽 모양(항목·라벨 코드, 점수, 엔진 버전 포함). 고객에게 내보내지 않는다 —
                                   나가는 문은 _public 하나(ai#49, PM 2026-12-23): 내부 코드·점수·버전을 빼고 불투명 식별자로 바꾼다
  job_error(status, error_text)    failed·retry_later 의 주 오류 객체(§5). jobs.error 앞머리로 정한다(DB 변경 없음)
  risk_model(report)               report 의 risk-labels 버전 문자열(없으면 None)

원칙: 허용 목록(D10) 밖 값은 내보내지 않는다. 계약 규칙에 없는 입력은 ConversionError — SAFE·완전 분석으로 추정하지 않는다.
예외 메시지에는 항목 코드·키 이름만 넣는다(영상 내용·원문 없음 — 로그에 남겨도 된다).
"""
import math
import os
import re
import unicodedata
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

SCHEMA = "lavcca.result/v2"   # v2(ai#49): 내부 항목·라벨·장르 코드, 점수, 엔진 버전이 없다. v1 을 읽는 웹은 schema 불일치로 거부한다
SUGGESTION_RULES = "suggestion-rules/v1"
MIN_VERSION = (2, 3, 9)   # PM 2026-12-21(4차): 공식 지원 하한 = 검증 상한 = v2.3.9
# 엔진 main 에서 hits[].reason 이 고객 문장이 된 것은 v2.3.9(ai ebbec4d)부터다. 그 전 main 판(v2.3.8 = ae0711e 포함)의 reason 은
# 내부 판정 근거(S·P·계수)다. 하한과 별개로(이중 확인) 히트마다 score_note 칸(근거를 따로 적는 새 형식의 표식)이 있을 때만 변환한다
# E-1(PM 6차·7차): 지원 = 검증한 두 판뿐(연속 범위 아님). 사이·위의 판(v2.4.0·v2.4.1·v2.4.3 …)은 새 신호를 더했을 수 있어 변환 거부.
# v2.4.2 = ai main 8798c8a(PR #37 병합, PM 8차 — 7차 잠정 기준 49b56a9 와 트리 동일). 합성 입력으로만 검증 — 실제 엔진 출력 검증은 미완료
# v2.5.0(PM12000 6절): 결과 형식은 v2.4.2 와 같고 판정 규칙만 다르다 → 같은 규칙으로 읽는다. 이 이름을 모르는 API 는 결과를 거절하므로 API 가 엔진보다 먼저 나가야 한다
SUPPORTED_VERSIONS = ((2, 3, 9), (2, 4, 2), (2, 5, 0))
SCREEN_VERSIONS = ("risk-labels/v2.4.2", "risk-labels/v2.5.0")
VISUAL_VERSION = (2, 4, 2)   # 화면 분석(location frame·visual·visual_unchecked)이 있는 판
VISUAL_STATUS = ("ok", "no_frames", "no_labels", "failed", "budget_exceeded")   # 엔진 visual.status 전부(#37)
VISUAL_FAILED = ("no_frames", "failed", "budget_exceeded")   # 화면 라벨을 보지 못한 상태 — 영향 항목에 visual_unchecked 가 붙는다
VERSION_RE = re.compile(r"risk-labels/v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
GENRE_RE = re.compile(r"G(0[1-9]|1\d|20)\Z")

ITEMS = {   # 계약 §3-2 항목 15개(코드 → 축·이름). 순서 = 출력 순서
    "A01": ("A", "정치 이념 리스크"), "A02": ("A", "특정 인물·집단 낙인 리스크"), "A03": ("A", "사생활 윤리 리스크"),
    "A04": ("A", "이미지 역반전 리스크"), "A05": ("A", "갈등 증폭 리스크"), "A06": ("A", "밈화·조롱 소비 리스크"),
    "A07": ("A", "감정 선동 리스크"), "A08": ("A", "기존 논란 결합 리스크"),
    "B01": ("B", "괴롭힘·혐오 차별 표현 리스크"), "B02": ("B", "폭력·위협·불법행위 리스크"), "B03": ("B", "저작권 리스크"),
    "B04": ("B", "성적 표현 및 성적 대상화 리스크"), "B05": ("B", "광고친화성 정책 리스크"),
    "C01": ("C", "맥락 절단·클립화 리스크"), "C02": ("C", "광고주 비친화성 리스크"),
}
# 고객용 항목 식별자(ai#49): 계약 항목 순서의 번호. 축·내부 번호 정보가 없다. **번호는 바꾸지 않는다** — item-11 = 저작권 항목(웹이 대조에 쓴다)
ITEM_ID = {code: f"item-{n:02d}" for n, code in enumerate(ITEMS, 1)}
AXIS_NAME = {"A": "커뮤니티", "B": "플랫폼"}
LEVELS = ("SAFE", "CARE", "ALERT", "DANGER")
RISKY = LEVELS[1:]
CR_LEVEL = {"HIGH": "DANGER", "MEDIUM": "ALERT", "LOW": "CARE", "SAFE": "SAFE"}   # mvp_ver_1_9_3._CR_LEVEL_TO_NATAM
INCOMPLETE = ("undetermined", "pending_review", "failed")   # A·B 의 partial 사유(§3-2)
EXCLUDED = ("not_requested", "unsupported")                 # 검사 범위 밖(D3)
NOT_CHECKED_RULE = {   # §3-6 ①~④-2. 이 밖의 사유는 변환 오류
    "evaluation_failed": ("failed", "evaluation_failed"),
    "budget_exceeded": ("failed", "limit_reached"),   # R1(PM 2026-12-21): 한도 도달로 못 본 항목 — 등급 없음
    "copyright_not_requested": ("not_requested", "copyright_not_requested"),
    "copyright_failed": ("failed", "copyright_failed"),
    "no_checkable_media": ("unsupported", "media_not_supported"),
}

# §4 suggestion-rules/v1: 대상 → (action, (DANGER, ALERT, CARE) 문구)
_DEFAULT_SUGGESTION = ("rephrase", ("해당 발언을 삭제하거나 표현을 바꾸세요", "표현 수정을 권장합니다", "맥락상 오해 소지가 없는지 검토하세요"))
SUGGESTION = {
    "B02": ("remove", ("해당 발언 구간 삭제를 강력히 권고합니다", "삭제 또는 재편집을 권장합니다", "맥락 설명 추가를 검토하세요")),
    "B05": ("add_disclosure", ("광고·협찬 고지를 화면과 설명란에 추가하세요", "고지 추가를 권장합니다", "고지 필요 여부를 검토하세요")),
    "A03": ("rephrase", ("개인을 식별할 수 있는 언급을 삭제하세요", "식별 정보 언급 삭제를 권장합니다", "당사자 동의 여부를 확인하세요")),
    "B04": ("rephrase", ("해당 발언을 삭제하거나 표현을 바꾸세요", "표현 수정을 권장합니다", "표현 수위를 검토하세요")),
    "C01": ("add_context", ("앞뒤 맥락을 같은 구간에 넣으세요", "앞뒤 맥락 보강을 권장합니다", "잘려도 오해가 없는지 검토하세요")),
}
COPYRIGHT_SUGGESTION = ("mute_or_replace", ("해당 음원·영상을 삭제하거나 사용 권한이 있는 소재로 바꾸세요",
                                            "사용 권한을 확인하고, 없으면 교체를 권장합니다", "출처 표기와 사용 범위를 확인하세요"))
# E-5(PM 6차): 화면 히트(location frame)의 제안 — "발언"을 쓰지 않는다. 문구는 PM 12차 승인. 동작(action) 값은 같다
_DEFAULT_FRAME_SUGGESTION = ("rephrase", ("해당 장면을 삭제하거나 가림·편집 처리하세요", "해당 장면의 편집을 권장합니다",
                                          "장면이 오해를 부르지 않는지 검토하세요"))
FRAME_SUGGESTION = {
    "B02": ("remove", ("해당 장면 구간 삭제를 강력히 권고합니다", "삭제 또는 재편집을 권장합니다", "맥락 설명 추가를 검토하세요")),
    "B05": SUGGESTION["B05"],
    "A03": ("rephrase", ("개인을 식별할 수 있는 화면 정보를 가리거나 삭제하세요", "식별 정보 가림 처리를 권장합니다", "당사자 동의 여부를 확인하세요")),
    "B04": ("rephrase", ("해당 장면을 삭제하거나 가림 처리하세요", "해당 장면의 편집을 권장합니다", "노출 수위를 검토하세요")),
    "C01": SUGGESTION["C01"],
}
_TEXT_INDEX = {"DANGER": 0, "ALERT": 1, "CARE": 2}

# §5 오류 코드 → (retryable, fault). 고객 문구는 PD-04 승인(PM 6차 기본 방향·12차 최종).
ERROR_POLICY = {
    "VIDEO_TOO_LONG": (False, "customer"), "VIDEO_UNREADABLE": (False, "customer"), "TIMEOUT": (False, "system"),
    "ANALYSIS_FAILED": (False, "system"), "REPORT_MISSING": (True, "system"), "UPLOAD_FAILED": (True, "system"),
    "QUEUE_TIMEOUT": (False, "system"), "INTERNAL": (True, "system"), "UPSTREAM_TRANSIENT": (False, "system"),
    "INTERRUPTED": (False, "system"), "ANALYSIS_INCOMPLETE": (False, "system"),
    "COPYRIGHT_FAILED": (False, "system"),   # PM 2026-12-21(4차): 부분 분석은 한도를 쓴다 — 유료 재요청을 권하지 않는다
    # r3.5 후보(PM 2026-12-21 R2·R3). 모두 재요청을 권하지 않는다
    "NO_AUDIO": (False, "customer"), "NO_SPEECH": (False, "customer"), "ANALYSIS_LIMIT_REACHED": (False, "system"),
    "RESULT_UNCONFIRMED": (False, "system"), "REFERENCE_INCOMPLETE": (False, "system"),
}
WORDING_APPROVED = True    # PD-04: PM 12차(2026-12-22) 문구 6개·화면 편집 제안 최종 승인, 6차 기본 방향 승인 — 문구 값은 그대로
MESSAGES = {   # r3.5 후보본 §D 문구(PM 승인 — WORDING_APPROVED)
    "VIDEO_TOO_LONG": "영상이 지원 길이를 넘습니다. 길이를 줄여 다시 요청해 주세요.",
    "VIDEO_UNREADABLE": "영상을 읽을 수 없습니다. 다른 파일로 다시 요청해 주세요.",
    "TIMEOUT": "처리 시간이 초과되어 분석을 마치지 못했습니다.",
    "ANALYSIS_FAILED": "분석을 완료하지 못했습니다.",
    "REPORT_MISSING": "결과를 만들지 못했습니다. 잠시 후 다시 요청해 주세요.",
    "UPLOAD_FAILED": "결과를 저장하지 못했습니다. 잠시 후 다시 요청해 주세요.",
    "QUEUE_TIMEOUT": "대기 시간이 초과되었습니다.",
    "INTERNAL": "분석 중 오류가 발생했습니다. 잠시 후 다시 요청해 주세요.",
    # retry_later(M2, PM 2026-12-21 4차): 고객 작업은 자동 재투입하지 않는다(dispatcher 4c) — 최종 실패로 안내하고 재요청을 권하지 않는다
    "UPSTREAM_TRANSIENT": "일시적인 문제로 분석을 마치지 못했습니다. 자동으로 다시 실행되지 않습니다.",
    "INTERRUPTED": "분석이 중단되어 마치지 못했습니다. 자동으로 다시 실행되지 않습니다.",
    "ANALYSIS_INCOMPLETE": "일부 항목을 검사하지 못했습니다. 검사한 범위의 결과만 표시합니다. 검사하지 못한 항목은 안전하다는 뜻이 아닙니다.",
    "COPYRIGHT_FAILED": "요청한 저작권 검사를 마치지 못했습니다. 검사한 범위의 결과만 표시합니다. 검사하지 못한 항목은 안전하다는 뜻이 아닙니다.",
    "NO_AUDIO": "영상에 오디오 트랙이 없어 현재 음성 기반 분석을 수행할 수 없습니다. 음성이 없다는 이유로 분석하지 못한 것이며, 영상에 시각적 위험이 없다는 뜻은 아닙니다.",
    "NO_SPEECH": "영상에서 분석 가능한 음성을 확인하지 못했습니다. 음성 또는 대화가 포함된 영상을 다시 제출해 주세요. 음성이 없다는 이유로 분석하지 못한 것이며, 영상에 시각적 위험이 없다는 뜻은 아닙니다.",
    "ANALYSIS_LIMIT_REACHED": "서비스 사정으로 지금은 분석을 진행하지 못했습니다. 자동으로 다시 실행되지 않습니다. 문의해 주세요.",
    "RESULT_UNCONFIRMED": "분석 응답을 확인하지 못해 분석을 마치지 못했습니다. 자동으로 다시 실행되지 않습니다.",   # 면제 대상이 아니다 — 재요청을 안내하지 않는다
    "REFERENCE_INCOMPLETE": "참고 기록 항목 일부를 검사하지 못했습니다. 검사하지 못한 항목은 안전하다는 뜻이 아닙니다.",
}
# R3(PM 2026-12-21): jobs.error 앞머리 → 고객 코드. 긴 앞머리가 먼저(BUDGET_EXCEEDED < BUDGET_)
FAILURE_CODE = (("NoSpeechError", "NO_SPEECH"), ("NoAudioError", "NO_AUDIO"), ("LLM_BUDGET_EXCEEDED", "ANALYSIS_LIMIT_REACHED"),
                ("BUDGET_EXCEEDED", "ANALYSIS_LIMIT_REACHED"), ("LLM_RESULT_UNKNOWN", "RESULT_UNCONFIRMED"),
                # S-10(PM 2026-12-21): 보류·확인 장애·긴급 중단은 한도 도달 코드로 묶지 않는다
                ("BUDGET_", "ANALYSIS_FAILED"), ("HALTED", "ANALYSIS_FAILED"),
                ("VIDEO_TOO_LONG", "VIDEO_TOO_LONG"), ("VIDEO_UNREADABLE", "VIDEO_UNREADABLE"), ("판정 누락", "ANALYSIS_FAILED"),
                ("리포트 3종 중 누락", "REPORT_MISSING"), ("S3 업로드 실패", "UPLOAD_FAILED"),
                ("태스크 중지 요청", "INTERRUPTED"))   # 워커 SIGTERM: retry_later 에서 failed 로 바뀐 뒤에도 안내는 그대로

# PM 2026-12-21(N-2): 교정·Tier2 단계 소진으로 등급이 유지되는 부분 분석 — 코드는 ANALYSIS_INCOMPLETE 그대로, 문구만 따로
GRADES_KEPT_MSG = "일부 분석 과정이 완료되지 않았습니다. 확인된 위험 등급은 유지됩니다."
# S-11(PM 2026-12-21): 한도 도달과 별개인 영구 실패(워커 quality_issues 문구)가 함께 적힌 failed 는 한도 도달로 덮어쓰지 않는다
INDEPENDENT_FAILURE_MARKS = ("Tier2 판정 보류",)

# G-05(PM 58차): 위험 판정은 끝났고 Tier2 보류만 남은 partial 의 워커 기록 앞머리(worker.py 문구와 같아야 한다)
TIER2_HELD = "Tier2 판정 보류: "

# S-6(PM 2026-12-21 4차): 일일 한도에서 면제하는 실패 = 서버 기록(jobs.error 앞머리)이 서버 쪽 원인을 적은 것만. 목록에 없는
# 실패(원인 불명 예외, error 없음, 고객 귀책)는 면제하지 않는다. 실행 중 한도 도달(LLM_BUDGET_EXCEEDED)로
# 전체가 실패한 작업도 필수 판정을 하나도 주지 못했으므로 면제 후보다(PM12200 2.3절, L-2·L-3 의 차감 대체). 공급자 응답 유실(LLM_RESULT_UNKNOWN)은 전체 실패(PM 72차, 60차 결정 대체)도 부분 분석(71차, system_partial)도 면제 후보다.
# 하루 상한(DAILY_FAULT_EXEMPT_MAX)은 다른 서버 귀책과 함께 쓴다. 한도 도달이 섞이면 워커가 LLM_BUDGET_EXCEEDED 로 적는다. "BUDGET_"·"HALTED" 는 dispatcher 가 실행 전에 거부한 것(분석 안 함)
# 필수 분석이 일시 장애로 전부 실패: 전에는 partial(변환 불가)로 면제 후보였다 → failed 로 바뀐 뒤에도 자격만 잇는다(PM 2026-12-23).
# 워커 문구와 글자가 같아야 한다. 그 밖의 LLM_* 실패는 전처럼 차감
KEPT_EXEMPT_PREFIXES = ("LLM_BUDGET_EXCEEDED: ", "LLM_RESULT_UNKNOWN: ")
SERVER_CONFIG = "서버 설정 오류"   # PM12100 4.4절: 워커가 분석을 시작하기 전에 허용되지 않은 서버 설정값으로 멈춤. worker.SERVER_CONFIG 와 글자가 같아야 한다
SYSTEM_FAULT_PREFIXES = KEPT_EXEMPT_PREFIXES + (SERVER_CONFIG, "리포트 3종 중 누락", "S3 업로드 실패", "판정 누락", "BUDGET_", "HALTED", "워커 시작 실패", "재투입 실패",
                         "대기열에서 처리되지 않음", "대기열 지연 한도 초과", "실행 시간 초과", "디스패치 중단", "제한 시간",
                         "태스크 중지 요청", "Gemini 일시 장애",
                         "JOB_NOT_FOUND: 예산 확인",   # L-1(PM 6차): 실행 전 거부의 나머지 코드(dispatcher "<코드>: 예산 확인에서 실행 거부")
                         "태스크 기동 실패")   # L-1(PM 7차): dispatcher 가 ECS 기동 실패 증명(TaskFailedToStart·종료 코드 없음·시작 기록 없음)일 때만 쓴다
# retry_later 는 문구와 무관하게 면제한다(0019): 워커·dispatcher 가 일시 장애·중지·대기 한도에만 쓰는 상태라 상태 자체가 서버 기록이다 —
# 같은 장애가 예외 경로("TransientAPIError: …")로 적혀도 다르게 차감되지 않는다(PM 5차)

# PM 70차 3절: 저작권 검사만 시스템 원인으로 못 끝낸 부분 분석은 서버 귀책 실패와 같은 하루 상한 안에서 일일 한도를 쓰지 않는다(92차부터 유효한 A·B 판정이 없을 때만).
# 값은 엔진 CopyrightRunner.fail_reason → job_result.json 의 copyright_fail_reason. 횟수 상한(limit), 입력 문제(input), 모르는 값은 전처럼 차감한다
SYSTEM_COPYRIGHT_REASONS = ("timeout", "process", "provider", "disabled")
COPYRIGHT_TIMEOUT_MSG = "제한 시간 안에 저작권 검사를 마치지 못했습니다. 검사한 범위의 결과만 표시합니다. 검사하지 못한 항목은 안전하다는 뜻이 아닙니다."

# PM 71차 2절: 화면을 어디까지 봤는지. 값은 엔진 meta.screen_coverage(모델이 실제로 답한 화면만 센 것) — 없거나 믿을 수 없으면 칸을 내지 않는다
SCREEN_FULL_MSG = "영상 전체 시간 범위에서 화면을 최대 약 {}초 간격으로 확인했습니다. 검사 간격보다 짧게 나타난 장면은 확인하지 못했을 수 있습니다."
SCREEN_PARTIAL_MSG = "화면 검사는 영상의 일부 구간에서만 진행되었습니다. 마지막으로 검사한 시각은 {:02d}분 {:02d}초입니다."
SCREEN_NONE_MSG = "화면을 확인하지 못했습니다. 화면에 포함된 위험 요소는 평가 결과에 반영되지 않았을 수 있습니다."
# 원래 화면이 없는 파일(PM 87차 5절 확정 문장). 화면 추출 실패·일부 실패·영상 손상에는 쓰지 않는다
SCREEN_ABSENT_MSG = "이 파일에는 화면이 없어 말소리만 확인했습니다. 화면에 관한 검사는 결과에 포함되지 않습니다."
# 화면이 없는 파일에서 저작권을 확인하지 못했을 때(PM 89차 4절 확정 문장). 음악 검사를 안 한 것과 하다가 못 끝낸 것을 가른다
MUSIC_ABSENT_MSG = "이 파일에는 화면이 없고 음악 검사도 수행하지 않아 저작권 위험 여부를 확인하지 못했습니다. 저작권 문제가 없다는 뜻은 아닙니다."
MUSIC_FAILED_MSG = "이 파일에는 화면이 없으며 음악 검사를 완료하지 못했습니다. 저작권 문제가 없다는 뜻은 아닙니다."
# PM 83차 확정 문구. 서버가 기록으로 가른 상태에만 붙인다(프론트는 추측하지 않는다). 뒤에 공통 보조 문구가 붙는다
KEYWORD_CAUTION = " 검사하지 못한 항목이 안전하다는 뜻은 아닙니다."
KEYWORD_MSG = {k: v + KEYWORD_CAUTION for k, v in {
    "screen_unread": "화면의 글자를 확인하지 못해 관련 키워드 검사를 수행하지 못했습니다.",
    "failed": "키워드 검사를 완료하지 못했습니다.",
    "partial": "일부 키워드를 확인하지 못했습니다.",
    "language": "영상 속 발화의 언어 특성으로 인해 한국어 기준 키워드 검사를 완료하지 못했습니다.",   # PM 101차 2절 7항. 엔진 KEYWORD_KO 와 같다
    "unknown": "키워드 검사 여부를 확인할 수 없습니다."}.items()}
# 화면 글자를 일부만 읽었을 때(PM 84차). 엔진 PDF·MD 의 문장과 글자까지 같아야 한다 — 보조 문구가 이미 들어 있어 덧붙이지 않는다
KEYWORD_MSG["screen_partial"] = "화면 글자는 일부 장면에서만 확인했습니다. 확인하지 못한 화면 글자가 안전하다는 뜻은 아닙니다."
OPTIONAL_TOP_KEYS = {"screen_coverage", "low_notes", "check_notes", "undecided_notes", "check_summary", "keyword_check", "input_notes"}
# PM 74차 3절: 등급은 SAFE 그대로 두고 따로 알리는 낮은 위험. confirmed = 직접 근거, check = 간접 근거·사람 확인(확정 위험이라고 쓰지 않는다). 문장은 PM 75차 확정
LOW_NOTE_MSG = {"confirmed": "위험 등급에는 해당하지 않지만, 확인해 볼 만한 표현이나 장면이 있습니다. 표시된 구간을 확인해 주세요.",
                "check": "근거가 충분하지 않아 위험으로 판단하지 않았습니다. 필요하면 표시된 구간을 직접 확인해 주세요."}
# 일부 미판정 안내(PM 77차 5절). 문장은 PM 76차 확정, 엔진 PDF·MD 의 UNREAD_SIGNAL_KO 와 글자까지 같다
UNREAD_REASON = "판정 결과 일부를 읽지 못함"   # 엔진 risk_labels.UNREAD_KO
UNDECIDED_MSG = {"speech_failed": "영상 속 말을 판정하지 못했습니다. 확인하지 못한 말이 안전하다는 뜻은 아닙니다.",   # 말 판정이 모두 실패한 결과에만(PM 89차 2절)
                 "speech": "일부 발화를 판정하지 못했습니다. 판정하지 못한 발화가 안전하다는 뜻은 아닙니다.",
                 "screen": "일부 화면을 판정하지 못했습니다. 판정하지 못한 화면이 안전하다는 뜻은 아닙니다."}
# 파일 때문에 알릴 것(PM11900 7·8절 확정 문장). 엔진 risk_labels.INPUT_NOTES, 웹과 글자까지 같다
INPUT_NOTE_MSG = {"damage_check": "파일의 일부 검사 상태를 확인하지 못했습니다. 검사하지 못한 구간이 안전하다는 뜻은 아닙니다.",
                  "audio_tracks": "여러 음성 트랙 중 한 개의 트랙을 분석했습니다. 나머지 음성 트랙은 검사 결과에 포함되지 않습니다."}
# 히트에 덧붙는 안내(PM 80차 확정 문장). 엔진 PDF·MD 의 COUNT_NOTE_KO·TIME_NOTE_KO 와 글자까지 같다
CHECK_NOTE_MSG = {"count_unknown": "위험 표현의 발생 횟수를 정확히 확인하지 못했습니다. 해당 내용을 직접 확인해 주세요.",
                  "time_unknown": "정확한 발생 시각을 확인하지 못했습니다.",
                  "evidence_missing": "확인된 위험이 있으나 일부 판정 근거를 확인하지 못했습니다. 추가 검토가 필요합니다."}   # PM 89차 2절
MISSING_FLAGS = {"evidence_missing", "reason_missing", "score_note_missing"}   # 엔진 risk_labels.MISSING_FLAGS 와 같다
MUSIC_OFF_MSG = "음악 저작권 검사는 현재 제공되지 않습니다. 배경음악·삽입곡의 저작권 위험은 이 결과에 포함되지 않습니다."
GENRE_EXCLUDED_MSG = "이번 영상의 장르에 적용하지 않는 검사는 제외했습니다."   # PM 110차 확정 문구. 프론트와 글자까지 같아야 한다
REQUESTED_DONE_MSG = "요청하신 검사를 완료했습니다. 제공되지 않거나 요청하지 않은 검사 항목은 결과에 포함되지 않습니다."
# 모든 장르에서 물어야 하는 공통 라벨(PM 12-23 11개 + PM 80차 A03L07·A03L08). 엔진 목록과 같아야 한다
REQUIRED_LABELS = ("A02L02", "A02L07", "A03L01", "A03L06", "A03L07", "A03L08", "B01L02", "B01L03", "B01L05", "B02L01", "B02L03", "B02L05", "B04L04")
SCREEN_LABELS = frozenset("""A01L08 A02L08 A03L07 A03L08 A06L02 A06L05 A06L06 A06L07 B01L06 B01L08 B02L07 B02L08 B04L07 B05L05 C02L06
G01L01 G01L02 G02L05 G05L04 G08L02 G11L01 G11L03 G12L02
G16L04 G18L02 G18L05 G18L06 G19L02 G19L03 G19L04 G20L02 G20L04""".split())   # 어느 장르든 실제로 묻는, 화면으로만 보는 라벨 전부. 엔진 risk_labels.visual_only 와 같아야 한다
REQUIRED_SCREEN_LABELS = {"A03L07", "A03L08"}   # 그중 화면(M03)만 보는 것. 화면이 없는 파일에는 적용되지 않는다

COVERAGE_KEYS = {"status", "incomplete_items", "reference_incomplete_items", "excluded_items"}
TOP_KEYS = {"schema", "job_id", "status", "generated_at", "engine", "video", "genre", "coverage", "axes",
            "reference_c", "items", "hits", "copyright", "error", "error_details"}
AXIS_KEYS = {"name", "level", "check_status", "incomplete_items", "excluded_items", "driving_items"}
ITEM_KEYS = {"code", "name", "axis", "level", "check_status", "check_reason", "needs_review", "hit_count"}
HIT_KEYS = {"hit_id", "label_code", "label_name", "item_code", "axis", "hit_score", "hit_level", "occurrences",
            "evidence", "suggestion", "needs_review"}
# 고객에게 나가는 모양(lavcca.result/v2) — 위 네 집합은 안쪽 모양(build_internal)
PUBLIC_TOP_KEYS = TOP_KEYS - {"engine"}
PUBLIC_ITEM_KEYS = (ITEM_KEYS - {"code"}) | {"item_id"}
PUBLIC_HIT_KEYS = (HIT_KEYS - {"label_code", "item_code", "hit_score"}) | {"item_id"}
# 근거 문장(모델이 쓴 글)에 내부 정보가 섞였는지. 걸리면 그 문장만 고정 안내로 바꾼다(원문은 _internal/report.json 에 그대로 남는다).
# 인용부호 안은 영상 속 글·말이라 보지 않는다. 잘못 걸려도 문장 하나가 안내로 바뀔 뿐이다(안전한 쪽)
# 기준(전각 문자는 NFKC 로 반각으로 바꾼 뒤 본다). 정규식으로 모든 내부 표기를 막을 수는 없다 — 독립 검수(2026-12-23)가 찾은 꼴까지다.
#  ① 인용부호 안팎 모두: 라벨 코드(A05L01), 엔진·규칙 버전, 모델 이름 — 영상 속 말일 가능성이 거의 없다
#  ② 인용부호 밖만: 항목 코드(계약 15개, A-05·a05 포함), 장르 코드(뒤에 장르·라벨·기준 등이 붙을 때만 — "G20 정상회의"는 둔다),
#     계수(S=0.8, S는 0.8, 심각도 0.8), 숫자가 붙은 점수·위험도(점수 73, 총점 73, 73/100), 판정 문장 꼴의 "N점"(73점입니다·73점으로·73점 수준),
#     내부 용어(가중치·계수·임계값), 내부 칸 이름(snake_case)
#  ③ PM 52차: 한글로 쓴 수(점수 칠십삼, 칠십삼 점, 일흔세 점), 숫자가 든 인용 뒤의 판정 말("점수 73"으로 판정),
#     구분자가 낀 코드(A_05, A.05, A05_L01), 보이지 않는 문자(폭 없는 공백)를 끼운 코드
#  알려진 한계: "B02 비타민"처럼 항목 코드와 같은 꼴은 영상 내용이어도 가려진다(안전한 쪽).
#     "2점을 넣은", "별점 1점을", "수능 100점으로 놀립니다", "3점 슛", "10점 만점", "이 점을", 숫자 없는 "점수"는 그대로 둔다
#     영상이 AI 모델(GPT·Claude 등)이나 프롬프트를 다루면 그 근거 문장도 가려진다(안전한 쪽).
#     막지 못하는 꼴: 한 글자 한글 수("점수 칠"), 풀어 쓴 설명("열 중 일곱 정도"), 판정 말이 붙지 않은 인용 안의 점수
#  ④ PM 53차: 오류 원문(HTTP·Traceback·파싱 실패·모델 응답), 에두른 점수(점수는 대략 73, 73점대, 73점짜리, 점수(73), 높음(0.82), 확신도 82%),
#     산식(심각도×확산도·곱해·합산), 한글로 쓴 모델 이름, 영문 식별자(camelCase), 키릴·그리스 문자, 띄어 쓴 코드(A 05), 척도·레벨·지시문
#     영문 낱말 전체를 가리면 YouTube·iPhone 같은 흔한 이름이 가려진다(독립 검수) → 모델·오류 이름과 camelCase·snake_case 만 막는다.
#     막지 못하는 꼴(독립 검수 4차 세트): "수치상 85", "0.9를 넘어 경고로", "에이공오 항목", "A항목 5번", "운영 규정 3조", "점수 seventy three"
#     정규식은 처음 보는 꼴을 전부 막지 못한다. 이 검사는 비노출의 증명이 아니다
_KNUM = (r"(?:[일이삼사오육칠팔구]?\s?[십백]\s?[일이삼사오육칠팔구십]*"
         r"|(?:열|스물|서른|마흔|쉰|예순|일흔|여든|아흔)\s?(?:한|두|세|네|다섯|여섯|일곱|여덟|아홉)?)")
_VERDICT = r"(?:계산|산정|판정|평가|분류|부여|매겼|매긴|봤|보았)"
_METRIC = r"(?:심각도|위험도|신뢰도|확신도|유사도|빈도|확산도|파급력|confidence|severity|probability)"
_INTERNAL_ANYWHERE_RE = re.compile(r"(?<![A-Za-z0-9])[A-CG][-_.]?[0-9]{2}[-_. ]?L[-_.]?[0-9]{2}(?![0-9])"
                                   r"|[0-9][^'\"’”」』]{0,20}['\"’”」』]\s*(?:로|으로)\s*(?:계산|산정|판정|평가)"
                                   r"|risk-?labels|suggestion-?rules|(?<![A-Za-z0-9.])v[0-9]+\.[0-9]+(?:\.[0-9]+)?(?![0-9])"
                                   r"|버전\s*[0-9]+\.[0-9]+|H\s*-?\s*(?:지수|index)|프롬프트"
                                   r"|[\u0370-\u03ff\u0400-\u04ff]"   # 라틴 글자처럼 보이는 키릴·그리스 문자(А05)
                                   r"|제미나이|클로드|챗?지피티|위스퍼|오픈에이아이|앤트로픽|소넷|오퍼스"
                                   r"|(?<![A-Za-z])(?:http|json|traceback|api|null|none)(?![A-Za-z])|파싱|기본값|타임아웃"
                                   r"|(?:AI|언어|분석)\s*모델|모델\s*(?:응답|출력|호출|판단)|응답이\s*비어"
                                   # 영문 식별자는 소문자로 시작하는 camelCase(natamScore)만 — YouTube·iPhone 같은 이름은 둔다
                                   r"|(?-i:(?<![A-Za-z])[a-z]{2,}[A-Z][A-Za-z]*)"
                                   r"|(?<![A-Za-z])(?:whisper|err|error|exception|timeout)(?![A-Za-z])|exhausted"
                                   r"|척도|(?:리스크|위험)\s*레벨|산출\s*값|합산|가중\s*합|곱셈|곱해|시스템\s*지시|지시문"
                                   r"|토큰\s*한도|시간이?\s*초과|호출에?\s*실패|(?<![A-Za-z0-9])[SFPMH]\s*값|확률\S{0,2}\s*\S{1,6}\s*퍼센트"
                                   r"|(?<![A-Za-z])(?:gpt|claude|sonnet|opus|haiku|gemini|openai|anthropic|llm)(?![A-Za-z])", re.IGNORECASE)
_ITEM_CODE = "|".join(sorted({c[0] + "[-_. ]?" + c[1:] for c in ITEMS}))
_INTERNAL_WORD_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:" + _ITEM_CODE + r"|CM[0-9])(?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9])G(?:0[1-9]|1[0-9]|20)(?![A-Za-z0-9])\s*(?:장르|라벨|항목|기준|코드|세트|규칙)"
    r"|라벨\s*L[0-9]{2}|(?<![A-Za-z0-9])L[0-9]{2}\s*라벨"
    r"|(?<![A-Za-z0-9])[SFPMH]\s*(?:는|은|가|이)?\s*[=:×]\s*[0-9]|(?<![A-Za-z0-9])[SFPMH]\s*(?:는|은|가|이)?\s*[0-9]*\.[0-9]"
    r"|" + _METRIC + r"(?:\s*\([A-Za-z]\))?(?:는|가|은|이)?\s*[:=]?\s*(?:약\s*)?[0-9]"
    r"|" + _METRIC + r"[^0-9.]{0,8}\(\s*[0-9]|[0-9]\s*%?\s*의\s*" + _METRIC + r""      # 위험도: 높음(0.82), 0.82의 확신도
    r"|" + _METRIC + r"[^0-9.]{0,6}[0-9]*\.[0-9]"                                   # 위험도 상위 0.8
    r"|" + _METRIC + r"\s*[×*+]|[×*+]\s*" + _METRIC + r""                                 # 산식
    r"|확률(?:는|가|은|이)?\s*[:=]?\s*[0-9]*\.[0-9]"
    r"|[0-9]*\.[0-9]+\s*(?:로|으로)\s*(?:계산|산정|판정|평가)"
    r"|점수(?:는|가|은|이)?\s*[:=(]?\s*(?:(?:약|대략|거의)\s*)?(?:[0-9一二三四五六七八九十百]|" + _KNUM + r")|총점|[0-9]+\s*/\s*100(?![0-9])"
    # 영상 내용의 점수("2점을 넣은", "100점으로 놀립니다")와 가르려고 조사 뒤에 판정 말이 올 때만 본다
    r"|(?:[0-9]+(?:\.[0-9]+)?|" + _KNUM + r")\s*점(?=\s*(?:대|짜리|입니다|이다|이며|이고|이라|이므로|임|수준|이상|이하|미만|초과|[.,)]|$"
    r"|(?:으로|을|를)\s*" + _VERDICT + r"|의\s*(?:위험|리스크|점수|수준|등급)))"
    r"|가중\s*치|계수(?!기)|임계\s*(?:값|치|점수)|산정\s*(?:식|공식)"
    r"|[A-Za-z]+_[A-Za-z_]+"
    r"|(?<![A-Za-z])(?:score|weight|threshold|tier\s*[0-9]|stage\s*[0-9])(?![A-Za-z])", re.IGNORECASE)
REASON_HIDDEN_MSG = "위험 판단은 표시된 구간과 편집 제안을 참고해 주세요."   # PM 55차 문구(ai#49). 53차 문구는 오류처럼 읽혔다


class ConversionError(Exception):
    """계약 규칙으로 고객 결과를 만들 수 없음 → API 500 INTERNAL(SAFE 로 내보내지 않는다)."""


class NoJudgment(ConversionError):
    """partial 로 저장됐지만 필수 분석을 하나도 판정하지 못한 작업 → API 가 조회 때만 failed 로 읽는다(DB·S3 는 그대로)."""


class LegacyResult(Exception):
    """이전 결과 형식(지원 하한 미만, 위험 라벨 이전 리포트, reason 이 내부 근거인 판) → API 409 LEGACY_RESULT(D6·N-1)."""


def risk_model(report) -> str | None:
    scoring = report.get("risk_scoring") if isinstance(report, dict) else None
    v = scoring.get("version") if isinstance(scoring, dict) else None
    return v if isinstance(v, str) else None


def _check_version(report) -> str:
    # 위험 라벨 이전 엔진의 리포트: risk_scoring 이 없고 그 시절 판정(natam_risk)이 있다. 둘 다 없으면 빈·잘린 리포트(N-3)
    if isinstance(report, dict) and "risk_scoring" not in report and isinstance(report.get("natam_risk"), dict):
        raise LegacyResult()
    v = risk_model(report)
    m = VERSION_RE.match(v) if v and len(v) < 40 else None
    if not m:   # PM 2026-12-21(N-3): 버전이 없거나 형식이 깨진 결과는 구버전 정상 결과가 아니라 변환 실패
        raise ConversionError("엔진 버전 형식")
    num = tuple(int(x) for x in m.groups())   # 문자열 비교 금지
    if num < MIN_VERSION:
        raise LegacyResult()
    if num not in SUPPORTED_VERSIONS:   # 미검증 새 엔진은 이전 결과 형식이 아니다 — 아래 형식 확인보다 먼저
        raise ConversionError(f"검증 안 된 엔진 버전 {v}")
    hits = report["risk_scoring"].get("hits")
    if hits is not None and (not isinstance(hits, list) or not all(isinstance(h, dict) for h in hits)):
        raise ConversionError("hits 형식")   # 손상된 결과(N-3) — 히트 없음·이전 형식으로 읽지 않는다
    if any("score_note" not in h for h in hits or []):
        raise LegacyResult()   # reason 이 내부 근거인 판 — 고객에게 내지 않는다
    return v


def has_internal_info(text) -> bool:
    """모델이 쓴 문장에 내부 코드·점수·칸 이름 표기가 있는가(인용부호 안 제외). 문자열이 아니면 내보낼 수 없는 것으로 본다."""
    if not isinstance(text, str):
        return True
    text = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")   # 폭 없는 문자를 끼운 코드
    return bool(_INTERNAL_ANYWHERE_RE.search(text) or _INTERNAL_WORD_RE.search(_QUOTED_RE.sub("", text)))


def error_obj(code: str) -> dict:
    retryable, fault = ERROR_POLICY[code]
    return {"code": code, "message": MESSAGES[code], "retryable": retryable, "fault": fault}


def fault_exempt_max() -> int:
    """DAILY_FAULT_EXEMPT_MAX(0019 적용 뒤에만 설정): 1~3 이면 그 값, 비었거나 잘못된 값이면 0(면제 없음)."""
    v = os.getenv("DAILY_FAULT_EXEMPT_MAX", "")
    return int(v) if len(v) <= 2 and v.isascii() and v.isdigit() and 1 <= int(v) <= 3 else 0


def _limit_note(exempt_eligible: bool) -> str:
    """L-4(PM 6차): 재요청을 권하는 문구에 실제 차감 조건을 붙인다 — 상한을 넘어도 면제되는 것처럼 안내하지 않는다."""
    n = fault_exempt_max()
    if exempt_eligible and n:
        return f" 서버 문제로 실패한 분석은 하루 {n}건까지 일일 분석 한도에서 빠지며, 그보다 많으면 한도에 포함됩니다."
    return " 이번 분석은 일일 분석 한도에 포함됩니다."


def job_error(status: str, error: str | None) -> dict | None:
    """failed·retry_later 의 주 오류(§5). 원본 jobs.error 문장은 내보내지 않는다 — 앞머리로 코드만 고른다."""
    e = error or ""
    if status == "retry_later":
        if e.startswith("대기열 지연 한도 초과"):   # 분석을 시작하지 못하고 대기 한도가 끝났다(PM13200)
            return error_obj("QUEUE_TIMEOUT")
        return error_obj("UPSTREAM_TRANSIENT" if ("Gemini" in e or "429" in e) else "INTERRUPTED")
    if status != "failed":
        return None
    code = next((c for prefix, c in FAILURE_CODE if e.startswith(prefix)), None)
    if code == "ANALYSIS_LIMIT_REACHED" and e.startswith("LLM_BUDGET_EXCEEDED"):
        # 워커 문구 "(단계 refine·tier2, …)": 소진 단계가 교정·Tier2 뿐이면 판정 실패는 한도 때문이 아니다
        stage = re.search(r"\(단계 ([^,)]+)", e)
        if any(m in e for m in INDEPENDENT_FAILURE_MARKS) or (stage and set(stage.group(1).split("·")) <= {"refine", "tier2"}):
            code = "ANALYSIS_FAILED"
    if code is None:
        if "대기열" in e:               # dispatcher: 대기열에서 처리되지 않음(시간 초과)
            code = "QUEUE_TIMEOUT"
        elif e.startswith("제한 시간") or "실행 시간 초과" in e:   # 워커 SIGALRM · reconcile
            code = "TIMEOUT"
        else:   # S-13(PM 2026-12-21): 분류 못 한 실패에 재요청을 권하지 않는다(INTERNAL 은 retryable=true)
            code = "ANALYSIS_FAILED"
    out = error_obj(code)
    if out["retryable"]:
        out["message"] += _limit_note(e.startswith(SYSTEM_FAULT_PREFIXES))
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _num(v) -> bool:
    # inf·NaN 은 JSON 이 아니다. 정수는 isfinite 에 넣지 않는다(10**400 → OverflowError)
    return (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and math.isfinite(v))


def _music_gap(cr) -> str | None:
    """음악 검사를 마치지 못했나: "off" 꺼 둠·설정 없음, "failed" 켰는데 끝내지 못함, "unknown" 기록 없음(옛 엔진), None 마쳤거나 검사할 소리가 없음."""
    if not isinstance(cr, dict):
        return "unknown"
    mc = cr.get("music_check")
    if cr.get("music_enabled") is False or isinstance(mc, dict) and mc.get("status") in ("disabled", "not_configured"):
        return "off"
    if "music_check" not in cr:
        return "unknown"
    done = isinstance(mc, dict) and mc.get("status") in ("found", "not_found", "not_applicable") and mc.get("incomplete") is False
    return None if done else "failed"


def _music_scope(cr, status) -> str:
    """고객 응답 copyright.music_check.scope: done·no_audio·off·failed·unknown. done 은 엔진이 끝냈다고 적은 때만이고 "음악이 안전하다"는 뜻이 아니다."""
    gap = _music_gap(cr)
    if gap is None and status != "ok":
        return "unknown"   # 저작권 검사 전체가 실패한 결과에서 음악만 끝냈다고 알리지 않는다
    return gap or ("no_audio" if cr["music_check"]["status"] == "not_applicable" else "done")


def _copyright(job, report, job_result) -> dict:
    """§3-5 ①~③ 순서."""
    requested = job.get("include_copyright")
    if not isinstance(requested, bool):
        raise ConversionError("include_copyright 형식")
    if "copyright_requested" in job_result and job_result["copyright_requested"] is not requested:
        raise ConversionError("저작권 요청 여부 불일치(jobs ↔ job_result)")
    cr = report.get("copyright")
    raw = str(((cr.get("summary") or {}) if isinstance(cr, dict) else {}).get("overall_risk_level") or "").upper()
    level = CR_LEVEL.get(raw)
    b03 = ((report.get("risk_scoring") or {}).get("items") or {}).get("B03")
    # 이미지 검색을 끝내지 못했고 찾은 것도 없으면 엔진은 요약에 SAFE 를 남긴 채 B03 만 실패로 적는다(PM 65차 6절) → 검사 실패로 읽는다
    unfinished = level == "SAFE" and isinstance(b03, dict) and b03.get("status") == "NOT_CHECKED" and b03.get("status_reason") == "copyright_failed"
    if not requested:
        status = "not_requested"
    elif job_result.get("copyright_ok") is True and level in LEVELS and not unfinished:
        status = "ok"
    else:
        status = "failed"
    mc = cr.get("music_check") if isinstance(cr, dict) else None
    off = isinstance(cr, dict) and (cr.get("music_enabled") is False or isinstance(mc, dict) and mc.get("status") in ("disabled", "not_configured"))
    unheard = _sound_only(report) and (off or not isinstance(mc, dict) or mc.get("status") not in ("found", "not_found") or mc.get("incomplete") is not False)
    if status == "ok" and level == "SAFE" and (unheard or _music_gap(cr) == "failed"):
        # 화면이 없으면 저작권은 음악으로만 본다 — 음악 검사를 끝냈다는 기록이 없으면 SAFE 의 근거가 없다(PM 87차 4절).
        # 화면이 있어도 음악 검사가 실패했으면 종합 SAFE 를 내지 않는다(PM 96차 3절). 꺼 둔 것은 check_summary 가 "음악 미검사"로 알린다
        status = "failed"
    level = level if status == "ok" else None
    out = {"requested": requested, "status": status, "level": level,
           "suggestion": _suggest(COPYRIGHT_SUGGESTION, level, None, False) if level in RISKY else None}
    if status == "failed" and unheard:
        out["message"] = MUSIC_ABSENT_MSG if off else MUSIC_FAILED_MSG   # 기록이 없으면 했는지 모른다 → 끝내지 못한 것으로 알린다
    # B18 분리(PM 62차): 음악 검사를 끈 채 나온 결과를 음악까지 안전하다고 읽지 않게 한다. false 만 싣는다 —
    # 엔진의 music_enabled=true 는 설정값이라 검사가 끝났다는 증거가 아니다(음악 분석기가 실패해도 true). 칸이 없으면 모름
    # PM 70차 6절: 새 엔진은 검사 상태(music_check.status)를 적는다 — 켰어도 끝까지 검사한 것(found·not_found)이 아니면 검사하지 않은 것이다.
    # not_applicable(eng92) = 소리가 없어 검사할 음악이 없음 → 못 한 검사가 아니다. 화면도 없는 파일은 위 unheard 가 따로 막는다
    if status == "ok" and _music_gap(cr) in ("off", "failed"):
        out["music_checked"] = False
    if requested:
        out["music_check"] = {"scope": _music_scope(cr, status)}
    return out


def _suggest(rule, level, location, needs_review) -> dict:
    action, texts = rule
    text = texts[_TEXT_INDEX[level]]
    if location in ("title", "description"):
        text = text.replace("발언", "제목·설명 문구")
    return {"action": action, "text": ("사람 확인 후 " + text) if needs_review else text}


def _item_status(code, v, copyright_status, gaps=False, visual=False) -> tuple:
    """§3-6 ①~⑨, 처음 맞는 규칙 하나. gaps = 말을 다 듣지 못함(R4, _unheard). visual = 이 항목의 화면 라벨을 보지 못함(E-3·E-4)."""
    st, why = v.get("status"), v.get("status_reason")
    if st == "NOT_CHECKED":
        if why not in NOT_CHECKED_RULE:
            raise ConversionError(f"{code}: NOT_CHECKED 사유가 계약 규칙 밖")
        if why == "no_checkable_media" and visual:   # 화면 라벨만 있는 항목: 화면 검사가 실패해 엔진이 '검사할 매체 없음'으로 적었다(E-3)
            return "undetermined", "visual_incomplete"
        return NOT_CHECKED_RULE[why]
    if st == "UNCERTAIN":
        return "undetermined", "undetermined"
    if st != "CHECKED":
        raise ConversionError(f"{code}: 모르는 항목 상태")
    hold = v.get("hold_count") or 0
    if not isinstance(hold, int) or isinstance(hold, bool):
        raise ConversionError(f"{code}: hold_count 형식")
    cut = gaps and v.get("level") == "UNKNOWN" and v.get("judged_level") == "SAFE"   # 전사 누락 때문에 엔진이 SAFE 를 거둔 항목(PM 105차 4항). 옛 엔진은 level 을 SAFE 로 둔다
    if v.get("level") == "UNKNOWN" and hold > 0 and not cut:
        return "pending_review", "pending_review"
    if v.get("level") not in LEVELS and not cut and not (visual and v.get("level") == "UNKNOWN"):   # 화면을 못 봐 엔진이 SAFE 를 거둔 항목(PM 103차)은 아래에서 미완료로 낸다. 검사했다면서 등급이 없음 — SAFE·완전 분석으로 추정하지 않는다
        raise ConversionError(f"{code}: CHECKED 인데 등급 {v.get('level')!r}")
    if code == "B03" and why == "copyright_detector":
        if copyright_status != "ok":   # ⑦ 예외: 데이터 불일치 — 정상 검사·SAFE 로 내보내지 않는다
            raise ConversionError("B03: copyright_detector 인데 저작권 status 가 ok 아님")
        if v.get("search_incomplete") is True:   # PM 65차 6절: 이미지 검색을 다 못 했다 — 찾은 등급은 남기고 이 항목만 미완료
            return "undetermined", "undetermined"
        return "checked", None
    if gaps:   # ⑦-2(R4): 자막 근거가 빠졌다 — 검사했다고도 SAFE 라고도 하지 않는다(CARE 이상 등급은 build 가 남긴다)
        return "undetermined", "transcript_incomplete"
    if visual:   # E-3·E-4(PM 6차): 화면 판정 실패·한도·프레임 없음 — 미지원 매체(media_not_supported)가 아니다. SAFE 를 내지 않는다
        return "undetermined", "visual_incomplete"
    if v.get("unchecked_labels"):
        return "partially_checked", "media_not_supported"
    return "checked", None


# "[52] 칸에 …", "[52]~[53] 칸에서 …", "[52]번 칸에는 …" — 번호 뒤에 "칸" + 위치 조사가 붙은 꼴만
SHEET_REF_RE = re.compile(r"\[([1-9][0-9]{0,5}|0)\](?:\s*[~\-–]\s*\[([1-9][0-9]{0,5}|0)\])?"
                          r"\s*(?:번\s*)?칸(?:에서는|에서|에는|에)\s+(?=\S)")
_NUM_MARK_RE = re.compile(r"[\[［【]\s*\d+\s*[\]］】]")
# 괄호 없는 칸·프레임·시트 번호("3번 칸", "프레임 12") — 엔진 strip_frame_refs 는 [n] 만 지운다
_FRAME_WORD_RE = re.compile(r"\d+\s*번?\s*째?\s*(?:칸|프레임|시트)|(?:칸|프레임|시트)\s*\d+"
                            r"|[\[［【]\s*\d+(?:\s*[-~–,]\s*\d+)*\s*[\]］】]"   # [3-5]·[3, 4] — 엔진은 [n] 하나만 확실히 지운다
                            r"|(?:frame|sheet|panel)\s*#?\s*\d+|\d+\s*(?:frame|sheet|panel)", re.IGNORECASE)
_QUOTED_RE = re.compile(r"""'[^']*'|"[^"]*"|‘[^’]*’|“[^”]*”|「[^」]*」|『[^』]*』""")   # 엔진 risk_labels._QUOTED 와 같다


def screen_quote(text, first, last) -> tuple:
    """구버전 호환용(PM 2026-12-21: 우선안은 엔진이 번호를 근거 문장에 쓰지 않고 frame_idx 로만 넘기는 것). 변환기에 연결하지 않는다.
    → (문장, 검토 필요). 문장 **맨 앞**의 번호 표기 하나가 "칸에/칸에서/칸에는"으로 이어지고, 그 히트 자신의
    프레임 범위(first~last)와 맞고, 떼고 난 문장에 번호 표기가 없을 때만 뗀다. 그 밖에는 원문을 한 글자도 바꾸지 않고
    검토 필요(True) — "[52] 번 버스", "[52]:00 시계"처럼 번호가 화면에 실제로 있는 글자일 수 있다.
    shortcut: "[3] 칸에 주차하라는 표지판"처럼 화면 글자가 같은 꼴이면 구분하지 못한다, 연결하려면 엔진의 구조적 분리(frame_idx)가 먼저다."""
    if not isinstance(text, str):
        return text, True
    text = text.strip()
    if not _NUM_MARK_RE.search(text):
        return text, not text          # 번호 없음: 그대로. 빈 근거는 검토 필요
    m = SHEET_REF_RE.match(text)
    nums = [int(n) for n in m.groups() if n is not None] if m else []
    rest = text[m.end():] if m else ""
    ok = (type(first) is int and type(last) is int and nums and nums == sorted(nums) and all(first <= n <= last for n in nums)
          and not _NUM_MARK_RE.search(rest))
    return (rest, False) if ok else (text, True)


def _spot_ok(start, end, loc, frames) -> bool:
    return (loc in (None, "title", "description") + (("frame",) if frames else ())
            and all(x is None or _num(x) for x in (start, end))
            and not (loc in ("title", "description") and (start is not None or end is not None))   # D9: 제목·설명 히트는 시간 없음
            and not (loc == "frame" and not (_num(start) and _num(end) and 0 <= start <= end)))    # E-2: 화면 히트는 시간 필수


def _hits(job_id, scoring, frames=False) -> list:
    """D4: status=hit·counted·level CARE 이상만, 라벨별로 묶음. hit_score·hit_level·evidence = 최고 점수 히트.
    frames = 화면 히트(location frame)를 받는 판(E-2)."""
    by_label = {}
    for h in scoring.get("hits") or []:
        if not isinstance(h, dict) or h.get("status") != "hit" or h.get("counted") is not True or h.get("level") not in RISKY:
            continue
        label, item = h.get("label"), h.get("item")
        if not isinstance(label, str) or item not in ITEMS or not _num(h.get("score")) or not 0 <= h["score"] <= 100:
            raise ConversionError("히트 형식(label·item·score)")
        start, end, loc = h.get("start_sec"), h.get("end_sec"), h.get("location")
        if not _spot_ok(start, end, loc, frames):
            raise ConversionError(f"{label}: 히트 위치 형식")
        if not all(isinstance(h.get(k), str) for k in ("label_name", "evidence", "reason")):
            raise ConversionError(f"{label}: 히트 문자열 형식")
        # v2.3.9 는 판정 근거를 score_note 에 먼저 쓰게 한다. 비어 있으면 모델이 옛 형식으로 답한 것 — reason 이 내부 근거일 수 있다
        # J-06(PM 65차): 그 이유 문장만 버리고 등급·인용은 남긴다. 빈 이유는 아래에서 사람 확인(needs_review)이 되고, 고객에게는 고정 안내가 나간다
        if not (isinstance(h.get("score_note"), str) and h["score_note"].strip()):
            h = dict(h, reason="")
        # E-2: 칸·시트 번호는 엔진이 지운다(strip_frame_refs). 인용부호 밖에 번호 표기가 남았으면 내부 번호일 수 있다 — 내보내지 않는다
        bare = _QUOTED_RE.sub("", h["evidence"] + "\n" + h["reason"]) if loc == "frame" else ""
        if bare and (_NUM_MARK_RE.search(bare) or _FRAME_WORD_RE.search(bare)):
            raise ConversionError(f"{label}: 화면 히트 근거에 번호 표기")
        by_label.setdefault(label, []).append(h)
    out = []
    for label, hs in by_label.items():
        best = max(hs, key=lambda h: h["score"])   # 같은 점수면 먼저 나온 것
        if len({h["item"] for h in hs}) != 1:
            raise ConversionError(f"{label}: 라벨 하나가 여러 항목")
        # 인물 추정(identity_guess)은 엔진이 이름을 지우고 사람 확인으로 돌린다 — 표식만 있어도 사람 확인
        review = any(h.get("manual_review") is True or not h["evidence"].strip() or not h["reason"].strip() or (isinstance(h.get("flags"), list) and "identity_guess" in h["flags"])
                     for h in hs)
        frame = any(h.get("location") == "frame" for h in hs)
        occ = sorted(({"start_sec": h.get("start_sec"), "end_sec": h.get("end_sec"), "location": h.get("location")} for h in hs),
                     key=lambda o: (o["start_sec"] is None, o["start_sec"] or 0))
        item = best["item"]
        out.append({
            "hit_id": f"{job_id}-{label}", "label_code": label, "label_name": best["label_name"],
            "item_code": item, "axis": ITEMS[item][0],
            "hit_score": float(Decimal(str(best["score"])).quantize(Decimal("0.1"), ROUND_HALF_UP)),   # D1(round 금지)
            "hit_level": best["level"], "occurrences": occ,
            # quote_checked = 비어 있지 않은 발화 인용이고(N-013: 빈 근거는 빈칸 대신 고정 안내), 엔진이 전사문과 대조해 어긋남 표식(evidence_not_in_transcript)을 남기지 않았다.
            # 제목·설명 인용은 엔진이 대조하지 않는다(구간 번호가 있을 때만 대조) → 확인된 인용이 아니다
            "evidence": {"quote": best["evidence"], "reason": best["reason"],
                         "quote_checked": bool(best["evidence"].strip()) and best.get("location") is None and isinstance(best.get("flags", []), list)
                                          and "evidence_not_in_transcript" not in best.get("flags", [])},
            "suggestion": (_suggest(FRAME_SUGGESTION.get(item, _DEFAULT_FRAME_SUGGESTION), best["level"], None, review) if frame
                           else _suggest(SUGGESTION.get(item, _DEFAULT_SUGGESTION), best["level"], best.get("location"), review)),
            "needs_review": review,
        })
    return out


def _screen_off(scoring) -> set:
    """화면 판정을 끈 작업에서 화면 라벨을 못 본 항목(PM11600 4절). 이때 엔진은 visual 칸을 만들지 않고, 볼 수 없었던 SAFE 를 등급 없음(UNKNOWN)으로 바꾼다.
    그렇게 거둔 항목이 하나도 없으면(옛 엔진) 빈 집합 — 전과 같다. 못 본 화면 라벨이 적혀 있지 않은 UNKNOWN 은 여전히 변환을 거부한다."""
    scan, items = scoring.get("scan_scope"), scoring["items"]
    frames = scan.get("frames") if isinstance(scan, dict) else None
    if scoring.get("visual") is not None or not (isinstance(frames, dict) and frames.get("status") == "not_checked"):
        return set()
    unseen = {c for c, v in items.items() if isinstance(v, dict) and v.get("status") == "CHECKED" and isinstance(v.get("unchecked_labels"), list)
              and any(isinstance(x, str) and x in SCREEN_LABELS for x in v["unchecked_labels"])}
    return unseen if any(items[c].get("level") == "UNKNOWN" and not items[c].get("hold_count") for c in unseen) else set()


def _visual(scoring, version) -> tuple:
    """화면 분석 기록(v2.4.2) → (visual.status 또는 None, 화면 라벨을 못 본 항목 코드 집합, 영향 범위 모름). 기록끼리 어긋나면 추정하지 않는다.
    visual.status=ok 라도 화면 모델이 판정 불가로 적은 항목(visual.uncertain — 엔진은 항목 판정에 넣지 않는다)은 화면 라벨을 못 본 것이다.
    항목 코드가 계약 15개 밖이면 어느 항목인지 모른다 → 영향 범위 모름(E-4 보수 판정)."""
    visual = scoring.get("visual")
    status = visual.get("status") if isinstance(visual, dict) else None
    if visual is not None and (version not in SCREEN_VERSIONS or status not in VISUAL_STATUS):
        raise ConversionError("visual 형식")
    expect = {"failed": "evaluation_failed", "budget_exceeded": "budget_exceeded", "no_frames": "no_frames", "ok": "screen_not_read"}.get(status)
    items = set()
    for code, v in scoring["items"].items():
        vu = v.get("visual_unchecked") if isinstance(v, dict) else None
        if vu is None:
            continue
        if not (expect and isinstance(vu, dict) and vu.get("reason") == expect and isinstance(vu.get("labels"), list) and vu["labels"]
                and all(isinstance(x, str) for x in vu["labels"])):
            raise ConversionError(f"{code}: visual_unchecked 가 화면 분석 상태와 맞지 않음")
        items.add(code)
    items |= _screen_off(scoring) if version in SCREEN_VERSIONS else set()
    if status != "ok" and any(isinstance(h, dict) and h.get("location") == "frame" for h in scoring.get("hits") or []):
        raise ConversionError("화면 분석이 끝나지 않았는데 화면 히트가 있음")
    unscoped = status in VISUAL_FAILED and not items
    unsure = visual.get("uncertain") if status == "ok" else None
    if unsure is not None and not (isinstance(unsure, list) and all(isinstance(u, dict) for u in unsure)):
        raise ConversionError("visual.uncertain 형식")
    if len(unsure or []) >= 20:   # 엔진이 앞 20개만 남긴다(mvp [:20]) — 잘렸을 수 있다
        unscoped = True
    for u in unsure or []:
        if isinstance(u.get("item"), str) and u["item"] in ITEMS:
            items.add(u["item"])
        else:
            unscoped = True
    return status, items, unscoped


def _half_seen(report) -> set:
    """화면을 판정했지만 일부 구간은 보지 못한 결과에서, 화면으로만 보는 라벨이 있는 항목(PM 103차 2절). 나머지 항목은 그대로 둔다.
    엔진의 항목 표시(visual_unchecked)가 없는 옛 결과도 범위 기록과 물어본 라벨로 찾는다."""
    scoring, meta = report["risk_scoring"], report.get("meta")
    vis, scan, cov = scoring.get("visual"), scoring.get("scan_scope"), meta.get("screen_coverage") if isinstance(meta, dict) else None
    if not isinstance(vis, dict) or vis.get("status") != "ok":
        return set()
    frames, items = scan.get("frames") if isinstance(scan, dict) else None, scoring["items"]
    marked = {c for c, v in items.items() if isinstance(v, dict) and v.get("visual_unchecked")}
    cut, gap = isinstance(cov, dict) and cov.get("scope") == "partial", isinstance(frames, dict) and frames.get("status") == "partial"
    asked = {c: v.get("checked_labels") for c, v in items.items() if isinstance(v, dict) and (cut or gap and _media_scope(scan, "frames", c[0]) == "partial")}
    return marked | {c for c, x in asked.items() if (any(isinstance(y, str) and y in SCREEN_LABELS for y in x) if isinstance(x, list)
                                                     else c in {y[:3] for y in SCREEN_LABELS})}   # 물어본 기록이 없으면 물었다고 본다


def _axis(axis, items, unexplained=False) -> dict:
    """unexplained = 사유 항목 없이 partial(§3-4 ③) — 어느 항목이 빠졌는지 모르므로 축을 완전·SAFE 로 두지 않는다."""
    mine = [i for i in items if i["axis"] == axis]
    incomplete = [i["code"] for i in mine if i["check_status"] in INCOMPLETE]
    risky = [i["level"] for i in mine if i["level"] in RISKY]
    top = max(risky, key=LEVELS.index) if risky else None
    if top is None:
        # 확인된 위험 없음: 완전하면 SAFE. 단, 실제로 검사한 항목이 하나도 없으면 SAFE 로 쓰지 않는다(SAFE 금지 원칙)
        checked = any(i["check_status"] in ("checked", "partially_checked") for i in mine)
        top = "SAFE" if not incomplete and checked and not unexplained else None
    return {"name": AXIS_NAME[axis], "level": top, "check_status": "incomplete" if incomplete or unexplained else "complete",
            "incomplete_items": incomplete, "excluded_items": [i["code"] for i in mine if i["check_status"] in EXCLUDED],
            "driving_items": [i["code"] for i in mine if top in RISKY and i["level"] == top]}


LENGTH_MISMATCH_SEC = 2   # worker.py 와 같은 값


def _video(job, report, job_result) -> dict:
    d = (report.get("meta") or {}).get("duration_sec") if isinstance(report.get("meta"), dict) else None
    if not _num(d) or job_result.get("length_mismatch"):   # 엔진이 길이를 잘못 읽었다(N-002) — 워커가 잰 값을 보인다
        d = job_result.get("duration_sec")
    else:   # 파일에 적힌 길이가 실제보다 짧다 — 엔진이 그 뒤에서 못 들은 소리를 찾았으면 소리가 끝나는 곳까지다(N-002, PM11800 8절)
        ends = [g["end"] for g in report["risk_scoring"].get("transcript_gaps") or [] if isinstance(g, dict) and _num(g.get("end"))]
        d = max([d, *(e for e in ends if e > d + LENGTH_MISMATCH_SEC)])
    return {"input_name": job.get("input_name"), "duration_sec": d if _num(d) else None, "source_id": None}


def _genre(scoring):
    g = scoring.get("genre")
    if g is None:
        return None   # D8: 기본 라벨 세트 → "장르 미지정"
    if not isinstance(g, dict) or not isinstance(g.get("code"), str) or not GENRE_RE.match(g["code"]) \
            or not isinstance(g.get("name"), str):
        raise ConversionError("genre 형식")
    # 이름은 엔진의 고정 장르 표에서 오지만 변환기는 그 표를 모른다 → 내부 표기가 보이면 장르를 내지 않는다
    return None if len(g["name"]) > 40 or has_internal_info(g["name"]) else {"code": g["code"], "name": g["name"]}


OPTIONAL_PURPOSES = ("case_summary", "case_search")   # ai #51: 필수 판정 밖의 기능. worker.py 와 같아야 한다


def split_optional(meta: dict, key: str) -> tuple[list, list]:
    """meta.similar_index[key](PM 142차) → (선택 기능 실패, 필수로 되돌릴 기록). 허용한 용도이고 단계가 other 인 기록만 선택으로 믿는다 —
    엔진이 필수 실패를 잘못 넣어도 정상으로 보이지 않게, 나머지는 영향 범위를 모르는 필수 실패(other)로 읽는다."""
    idx = meta.get("similar_index")
    raw = idx.get(key) if isinstance(idx, dict) else idx   # 칸 자체가 깨졌으면 아래에서 필수 실패로 읽는다
    if not raw:
        return [], []
    good = [e for e in raw if isinstance(e, dict) and e.get("purpose") in OPTIONAL_PURPOSES
            and e.get("stage") == "other"] if isinstance(raw, list) else []
    return good, [] if isinstance(raw, list) and len(good) == len(raw) else [{"stage": "other"}]


def tier2_held_entry(a) -> bool:
    """판정이 끝나지 않은 Tier2 문장인가. worker.tier2_held_entry 와 같아야 한다."""
    return isinstance(a, dict) and (a.get("adjudication") == "unverified" or (
        a.get("adjudication") == "label_rejected" and a.get("severity") not in ("WARNING", "CAUTION", "NONE")))


def _tier2_unsure(report) -> tuple:
    """판정이 끝나지 않은 Tier2 문장이 있나 → (있음, 영향받은 항목 코드 집합). 집합이 None 이면 어느 항목인지 모른다 —
    Tier2 라벨(L01~L12)과 위험 항목을 잇는 표가 없어, 엔진이 risk_scoring.tier2_hold.items 로 적어 준 것만 믿는다(PM 95차 C45)."""
    two, rec = report.get("two_tier"), report["risk_scoring"].get("tier2_hold")
    rows = two.get("adjudicated") if isinstance(two, dict) else None
    rec = rec if isinstance(rec, dict) else {}
    held = any(tier2_held_entry(a) for a in rows) if isinstance(rows, list) else False
    codes = rec.get("items")
    known = isinstance(codes, list) and codes and all(isinstance(c, str) and c in ITEMS for c in codes)
    return held or bool(rec.get("count")), set(codes) if known else None


# 고객 결과와 위험 등급에 쓰지 않는 호출(N-016, PM 59차): 사건 개요와 사실 주장 추출. 엔진이 단계와 용도를 함께 적은 이 짝만 믿는다 —
# 단계 이름만으로는 다른 호출(논란 유형 분류 등)과 구분되지 않는다. OPTIONAL_PURPOSES(similar_index 의 사례 검색)와 달리 상태는 partial 로 남긴다
SIDE_CALLS = {("other", "incident_summary"), ("stage1", "claims")}


def _proven_stages(report, key, risk_marked, own_records=True, screen=False):
    """미완료 단계 기록(meta[key] = [{stage, …}])의 단계 집합. 영향 범위를 아는 단계(교정 refine·Tier2·항목 판정 risk)뿐이고
    단계마다 자체 기록이 있을 때만 돌려준다 — refine: meta.refine_failed_budget > 0, tier2: hold_reason=budget_exceeded
    (응답 불명확은 보류된 문장. PM 61차: Tier2 응답이 불명확해도 확정된 위험 등급은 보존한다),
    risk: 그 사유가 붙은 항목(risk_marked), visual: 화면 라벨을 못 본 항목의 기록(screen, EV-4). 기록이 없거나 하나라도 어긋나면 None(영향 범위 모름).
    SIDE_CALLS 기록은 등급에 영향이 없어 뺀다 — 그것뿐이면 빈 집합."""
    meta = report.get("meta")
    events = meta.get(key) if isinstance(meta, dict) else None
    if not isinstance(events, list) or not events or not all(isinstance(e, dict) for e in events):
        return None
    if not all(isinstance(e.get(k, ""), str) for e in events for k in ("stage", "purpose")):
        return None
    stages = [e.get("stage") for e in events if (e.get("stage"), e.get("purpose")) not in SIDE_CALLS]
    if not all(isinstance(x, str) for x in stages) or not set(stages) <= {"refine", "tier2", "risk", "visual"}:
        return None
    stages = set(stages)
    n = meta.get("refine_failed_segments" if key == "llm_quota_exhausted" else "refine_failed_budget")   # 한도 거부는 원인별 구간 수가 따로 없다
    two_tier = report.get("two_tier")
    held = (two_tier.get("adjudicated") if isinstance(two_tier, dict) else None) or []
    proof = {"refine": (own_records or key == "llm_quota_exhausted") and type(n) is int and n > 0, "risk": risk_marked, "visual": screen,
             "tier2": isinstance(held, list) and any(
                 isinstance(a, dict) and a.get("hold_reason") == "budget_exceeded" if own_records else tier2_held_entry(a) for a in held)}
    return stages if all(proof[s] for s in stages) else None


def _public(out: dict) -> dict:
    """안쪽 모양 → 고객 결과(lavcca.result/v2). 고객에게 나가는 값은 전부 여기서 정한다(ai#49):
    engine(엔진·규칙 버전)·genre.code·label_code·hit_score 삭제, 항목 코드 → item_id, hit_id → 결과 안 순번(라벨 정보 없음),
    모델이 쓴 문장(판정 근거, 화면 히트의 인용)은 내용과 무관하게 고정 안내로 바꾼다(PM 54차). 엔진 고정 표에서 오는
    라벨 이름·장르 이름은 내부 표기가 보일 때만 항목 이름·null 로 바꾼다."""
    def ids(codes):
        return [ITEM_ID[c] for c in codes]

    def refs(rows):
        return [{"item_id": ITEM_ID[r["code"]], "check_status": r["check_status"]} for r in rows]

    hits = []
    for n, h in enumerate(out["hits"], 1):
        frame = any(o["location"] == "frame" for o in h["occurrences"])   # 화면 히트의 인용은 모델이 쓴 장면 설명이다
        quote = h["evidence"]["quote"]
        hits.append({
            "hit_id": f"hit-{n}", "item_id": ITEM_ID[h["item_code"]], "axis": h["axis"], "hit_level": h["hit_level"],
            "label_name": ITEMS[h["item_code"]][1] if has_internal_info(h["label_name"]) else h["label_name"],
            "occurrences": h["occurrences"],
            # PM 54차 §4: 모델이 쓴 글(판정 근거, 화면 묘사)은 고객에게 보내지 않는다 — 문장 검사로는 비노출을 보장할 수 없다.
            # 인용은 엔진이 전사문과 대조한 고객 영상의 말만 남긴다(화면 묘사, 제목·설명 인용, 대조 실패·표식 형식 이상은 고정 안내)
            "evidence": {"quote": quote if not frame and h["evidence"]["quote_checked"] else REASON_HIDDEN_MSG,
                         "reason": REASON_HIDDEN_MSG},
            "suggestion": h["suggestion"], "needs_review": h["needs_review"]})
    cov = out["coverage"]
    pub = {k: v for k, v in out.items() if k in PUBLIC_TOP_KEYS | OPTIONAL_TOP_KEYS}
    if "low_notes" in out:
        pub["low_notes"] = [{"item_id": ITEM_ID[n["item_code"]], "kind": n["kind"], "message": LOW_NOTE_MSG[n["kind"]],
                             "occurrences": n["occurrences"]} for n in out["low_notes"]]
    if "check_notes" in out:
        pub["check_notes"] = [{"item_id": ITEM_ID[n["item_code"]], "kind": n["kind"], "message": CHECK_NOTE_MSG[n["kind"]],
                               "occurrences": n["occurrences"]} for n in out["check_notes"]]
    pub.update(
        genre=None if out["genre"] is None else {"name": out["genre"]["name"]},
        coverage={"status": cov["status"], **{k: refs(cov[k]) for k in ("incomplete_items", "reference_incomplete_items", "excluded_items")}},   # 순서 고정(집합 순회 금지)
        axes=None if out["axes"] is None else {
            a: dict(v, **{k: ids(v[k]) for k in ("incomplete_items", "excluded_items", "driving_items")}) for a, v in out["axes"].items()},
        reference_c=None if out["reference_c"] is None else dict(out["reference_c"], items=ids(out["reference_c"]["items"])),
        items=[dict({k: v for k, v in i.items() if k != "code"}, item_id=ITEM_ID[i["code"]]) for i in out["items"]],
        hits=hits,
        error_details=[{"code": d["code"], "items": ids(d["items"])} for d in out["error_details"]])
    if set(pub) - OPTIONAL_TOP_KEYS != PUBLIC_TOP_KEYS or any(set(i) != PUBLIC_ITEM_KEYS for i in pub["items"]) \
            or any(set(h) != PUBLIC_HIT_KEYS for h in pub["hits"]) or (pub["genre"] is not None and set(pub["genre"]) != {"name"}):
        raise ConversionError("고객 결과 키가 허용 목록과 다름")
    return pub


def build(job: dict, report: dict, job_result: dict) -> dict:
    """ok·partial 작업 → 고객 결과 lavcca.result/v2. LegacyResult(D6)·ConversionError 를 낸다."""
    return _public(build_internal(job, report, job_result))


def _unheard(scoring: dict):
    """말을 다 들었다고 할 수 없는 까닭: 전사 누락, 또는 끝내지 못한 손상 검사·듣지 않은 음성 트랙(엔진 speech_unverified, PM11900 7·8절).
    뒤의 둘은 확인된 누락이 아니다 — SAFE 는 거두되 한도는 그 까닭이 없을 때와 같게 둔다(_suspected 와 같은 원칙)."""
    return scoring.get("transcript_gaps") or scoring.get("speech_unverified")


def _suspected(gap) -> bool:
    """확인되지 않은 전사 누락인가: 소리는 있는데 받은 말이 오래 없음(transcript_skipped), 또는 이웃 조각의 전사만 근거인 누락(neighbor_heard).
    이웃 조각만으로는 면제하지 않는다(PM 101차 2절 4항). 엔진 5fa9d61 은 이것을 transcript_truncated 로 적으므로 cause 도 본다.
    파일이 끊겨 그 뒤에 말이 있었는지 모르는 것(file_cut)도 같다 — 파일 손상만으로는 면제하지 않는다(PM 105차 5항). 빠진 길이를 아는 누락에는 엔진이 이 표시를 붙이지 않는다."""
    return isinstance(gap, dict) and (gap.get("reason") == "transcript_skipped" or gap.get("cause") in ("neighbor_heard", "file_cut"))


def _lone_signal(scoring: dict) -> set:
    """검사는 마쳤고 보조 신호 없는 간접 신호만 남아 SAFE 표시를 거둔 항목(PM 113차 3절). 엔진이 judged_level 을 SAFE 로 남긴다 — 모델이 보류한 항목에는 없다.
    화면 모델이 판정 불가로 답한 항목은 그 까닭만으로도 미완료라서 뺀다(PM 114차)."""
    unsure = [u.get("item") for u in (scoring.get("visual") or {}).get("uncertain") or [] if isinstance(u, dict)]
    return {c for c, v in (scoring.get("items") or {}).items() if c not in unsure and isinstance(v, dict) and v.get("status") == "CHECKED" and v.get("level") == "UNKNOWN"
            and v.get("judged_level") == "SAFE" and v.get("hold_count")}


def _withheld_for_c(out: dict, report: dict) -> set:
    """소리만 있는 파일에서 기록용 C 축의 답만 잃어 등급을 거둔 A·B 항목(item_id). 말은 다 판정했지만 고객은 그 A·B 결과를 받지 못했다 → 면제한다(PM12200 2.5절).
    영향 범위를 몰라 거둔 결과(undecided)에는 쓰지 않는다."""
    scoring = report["risk_scoring"]
    scan, items = scoring.get("scan_scope"), scoring["items"]
    speech = scan.get("speech") if isinstance(scan, dict) else None
    if not (_sound_only(report) and isinstance(speech, dict) and speech.get("status") == "partial" and speech.get("failed_axes") == ["C"]):
        return set()
    mine = {ITEM_ID[c]: c for c, v in items.items() if c[0] in AXIS_NAME and c != "B03" and v.get("status") == "CHECKED" and not v.get("hold_count")}
    if any(s["scope"] == "undecided" and s["item_id"] in mine for s in out["check_summary"]["item_scopes"]):
        return set()
    heard, unasked = {**scan, "speech": {"status": "checked"}}, _required_missing(scoring, True)
    return {i["item_id"] for i in out["items"] if i["item_id"] in mine and i["check_reason"] == "undetermined"
            and _item_scope({**i, "code": mine[i["item_id"]], "check_status": "checked"}, items[mine[i["item_id"]]], unasked, heard, "no_screen", "full") == "full"}


def _for_quota(out: dict, report: dict) -> dict:
    """한도를 판단할 때만 쓰는 결과: 아래 까닭만으로 못 끝낸 것으로 둔 항목을 그 까닭이 없을 때의 상태로 되돌린다. 고객에게 보이는 결과는 바꾸지 않는다.
    - 누락 의심(_suspected): 확인된 사실이 아니라서 차감도 면제도 바꾸지 않는다(PM 100차 1절). 확인된 누락이 하나라도 섞였으면 그대로다.
    - 화면 일부 미검사(_half_seen): 등급 표시만 바꾼 것이라 한도는 전과 같다(PM 103차).
    - 단독 미확정 간접 신호(_lone_signal), 화면 판정을 끈 작업(_screen_off): 같은 까닭이다(PM 113차, PM11600 4절)."""
    scoring = report.get("risk_scoring") or {}
    gaps, code = scoring.get("transcript_gaps") or [], {v: k for k, v in ITEM_ID.items()}
    unsure = {u["item"] for u in (scoring.get("visual") or {}).get("uncertain") or [] if isinstance(u.get("item"), str)}
    half = (_half_seen(report) | _screen_off(scoring)) - unsure   # 모델이 판정 불가로 답한 항목은 화면을 다 봤어도 미완료다
    # 말을 다 들었다고 못 하는 까닭과 화면 실패가 겹친 항목은 앞의 까닭만 적힌다 → 화면 실패는 그대로 미완료다
    blind = set() if gaps or not scoring.get("speech_unverified") or _sound_only(report) else _visual(scoring, _check_version(report))[1] - half
    back = {i["item_id"] for i in out["items"] if i["check_reason"] == "transcript_incomplete" and all(map(_suspected, gaps)) and code[i["item_id"]] not in blind
            or i["check_reason"] == "visual_incomplete" and code[i["item_id"]] in half
            or i["check_reason"] == "pending_review" and code[i["item_id"]] in _lone_signal(scoring)}
    if not back:
        return out
    cov = {k: [r for r in v if r["item_id"] not in back] if isinstance(v, list) else v for k, v in out["coverage"].items()}

    def was(c):
        lv = scoring["items"][c].get("level")
        return lv if lv in LEVELS else "SAFE" if c in half or scoring["items"][c].get("judged_level") == "SAFE" else None
    return {**out, "coverage": cov, "items": [
        {**i, "check_status": "checked", "level": was(code[i["item_id"]])} if i["item_id"] in back else i for i in out["items"]]}


def _lost_only_c(report: dict) -> bool:
    """잃은 응답이 기록용 C축의 판정(또는 거기에 Tier2 까지)뿐이라고 엔진이 적었나(PM 108차). 하나라도 축을 모르거나 다른 단계면 False.
    Tier2 까지 잃었는지는 부르는 쪽이 _tier2_down 으로 따로 본다."""
    meta = report["meta"] if isinstance(report.get("meta"), dict) else {}
    events = meta.get("llm_result_unknown")
    if not isinstance(events, list) or not all(isinstance(e, dict) for e in events):
        return False
    rest = [e for e in events if (e.get("stage"), e.get("axis")) != ("risk", "C")]
    return len(rest) < len(events) and (not rest or _proven_stages(
        {**report, "meta": {**meta, "llm_result_unknown": rest}}, "llm_result_unknown", False, False) == {"tier2"})


def _failed_answers(report: dict) -> tuple:
    """엔진이 적은 못 받은 답(meta.llm_result_unknown)과 받았지만 깨지거나 잘려 읽지 못한 답(meta.llm_answer_unusable) → (잃은 것, 못 읽은 것) 목록.
    칸이 없거나(옛 엔진) 모르는 모양이면 뺀다 — 이유 문장으로 짐작하지 않는다."""
    meta = report["meta"] if isinstance(report.get("meta"), dict) else {}
    lost, bad = ([e for e in v if isinstance(e, dict)] if isinstance(v := meta.get(k), list) else [] for k in ("llm_result_unknown", "llm_answer_unusable"))
    return lost, [e for e in bad if e.get("cause") in ("cut", "damaged")]


TIER2_CAUSES = {"request_invalid", "auth", "provider", "budget", "lost", "cut", "damaged", "not_sent", "input", "undecided"}   # 엔진 two_tier.adjudicated[].fail_cause(PM12300 4절). 그 밖은 unknown


def _tier2_required(report: dict) -> bool | None:
    """끝내지 못한 Tier2 가 필수였나. 엔진이 적은 값(risk_scoring.tier2_hold.required)을 그대로 믿는다. None = 적지 않던 엔진."""
    hold = report["risk_scoring"].get("tier2_hold")
    return hold["required"] if isinstance(hold, dict) and type(hold.get("required")) is bool else None


def _tier2_causes(report: dict) -> set:
    """판정하지 못한 Tier2 문장의 까닭. 없으면 빈 집합. undecided = 답은 왔는데 모델이 판정하지 못했다고 한 것(PM12400 4절: 이것도 필수 검사 미완료다).
    엔진이 fail_cause 를 적지 않던 결과는 예산 거절·응답 기록으로 찾고, 호출 실패라는 것만 알면 unknown 이다. HTTP 코드로 고객 책임(input)을 짐작하지 않는다."""
    two = report.get("two_tier")
    rows = two.get("adjudicated") if isinstance(two, dict) else None
    rows = [a for a in rows if tier2_held_entry(a)] if isinstance(rows, list) else []
    told = {a["fail_cause"] if isinstance(a["fail_cause"], str) and a["fail_cause"] in TIER2_CAUSES else "unknown" for a in rows if a.get("fail_cause") is not None}
    if told or type(_tier2_required(report)) is bool:   # 까닭을 적는 엔진이다
        return told
    found = {"budget"} if any(a.get("hold_reason") == "budget_exceeded" for a in rows) else set()
    if _tier2_unsure(report)[0]:
        lost, bad = _failed_answers(report)
        found |= {"lost" for e in lost if e.get("stage") == "tier2"} | {e["cause"] for e in bad if e.get("stage") == "tier2"}
    # 옛 엔진의 _tier2_hold 는 실패한 줄마다 이 고정 문구로 시작하는 글을 적는다
    return found or ({"unknown"} if any(str(a.get("rationale")).startswith("Tier2 호출 실패") for a in rows) else {"undecided"} if rows else set())


def _tier2_down(report: dict, risky: bool) -> bool:
    """필수 Tier2 판정을 끝내지 못했나. 고객 입력 탓이라는 근거(input)만 있으면 아니다. 까닭을 모르는 것은 차감하지 않는다(PM12300 4절).
    옛 엔진은 필수였는지 적지 않는다. 그때는 확인한 A·B 위험이 없을 때만 필수로 본다(PM12200 2.2절): 그 엔진은 유효한 A·B 히트가 0건일 때만 Tier2 답으로 SAFE 를 거두고
    (risk_labels.withhold_unmatched_tier2), 하나라도 있으면 A·B 판정에 쓰지 않는다. 상한을 넘어 묻지 못한 문장은 줄이 없으므로 엔진의 표시로만 안다."""
    need, causes = _tier2_required(report), _tier2_causes(report)
    return causes != {"input"} and (need if need is not None else bool(causes) and not risky)


def quota_unclear(report: dict) -> bool:
    """Tier2 가 이유를 모르는 실패로 끝났나 — 차감하지 않고 서버 기록에만 남겨 사람이 확인한다(PM12300 4절)."""
    return isinstance(report, dict) and isinstance(report.get("risk_scoring"), dict) and "unknown" in _tier2_causes(report)


def _withhold_lost_tier2(report: dict) -> dict:
    """필수 Tier2 판정을 끝내지 못했으면 말로 본 A·B 항목의 SAFE 를 거둔 사본을 낸다(PM12300 6절, PM12400 4절). 새 엔진은 스스로 거둔다 — 거두지 않던 엔진의 결과를 같은 모양으로 읽는다.
    저장된 리포트, 위험 등급, 화면만 본 항목, 저작권(B03)은 그대로다. 말을 다 못 들은 결과는 그 까닭으로 이미 SAFE 를 거뒀다. 모양이 다른 리포트는 뒤의 형식 검사에 맡긴다."""
    scoring = report.get("risk_scoring")
    items, hits = (scoring.get("items"), scoring.get("hits")) if isinstance(scoring, dict) else (None, None)
    if not isinstance(items, dict) or not isinstance(hits, list) or _unheard(scoring):
        return report
    need = _tier2_required(report)
    if need is None:   # 엔진이 적지 않았으면 유효한 A·B 히트가 없을 때만 필수다
        need = bool(_tier2_causes(report)) and not any(
            isinstance(h, dict) and h.get("counted") is True and str(h.get("item"))[:1] in AXIS_NAME for h in hits) and not any(
            c[:1] in AXIS_NAME and c != "B03" and isinstance(v, dict) and v.get("level") in RISKY for c, v in items.items())
    if not need:
        return report

    def spoken(v):
        seen = v.get("checked_labels")
        return not isinstance(seen, list) or any(x not in SCREEN_LABELS for x in seen)   # 본 기록이 없으면 말로 봤다고 본다
    only = _tier2_unsure(report)[1]   # 엔진이 어느 항목인지 적었으면 그것만
    held = {c for c, v in items.items() if c[:1] in AXIS_NAME and c != "B03" and (only is None or c in only) and isinstance(v, dict) and v.get("status") == "CHECKED"
            and v.get("level") == "SAFE" and spoken(v)}
    gone = {c: dict(v, status="UNCERTAIN", level="UNKNOWN", judged_level="SAFE") if c in held else v for c, v in items.items()}
    return {**report, "risk_scoring": {**scoring, "items": gone}} if held else report


def _required_down(out: dict, report: dict) -> bool:
    """필수 A·B 판정(말의 A·B 축, 그 항목들의 화면 판정)을 서버 쪽 실패로 끝내지 못했나(PM12100 4.2·4.3절, PM12200 2.1·2.3·2.6절).
    판정 호출이 실패했거나 예산이 거절했다고 엔진이 항목에 적었으면 그것으로 안다. 답을 잃었거나 못 읽어 판정 불가로 남은 항목은 답의 기록도 있어야 한다 —
    답 일부가 깨졌어도 항목을 다 판정했으면 False. 전사 누락·사람 확인 대기·모델의 판정 불가, 기록용 C, 저작권(B03)은 세지 않는다."""
    eng, code = report["risk_scoring"]["items"], {v: k for k, v in ITEM_ID.items()}
    if any(i["axis"] in AXIS_NAME and i["item_id"] != ITEM_ID["B03"] and i["check_status"] in INCOMPLETE
           and _system_undecided(code[i["item_id"]], eng[code[i["item_id"]]], report["risk_scoring"], False) for i in out["items"]):
        return True
    left = {i["axis"] for i in out["items"] if i["axis"] in AXIS_NAME and i["item_id"] != ITEM_ID["B03"] and i["check_reason"] in ("evaluation_failed", "undetermined")}
    unseen = any(ITEMS[c][0] in AXIS_NAME and c != "B03" for c in _visual(report.get("risk_scoring") or {}, _check_version(report))[1])
    lost, bad = _failed_answers(report)
    axes = [e.get("axis") for e in lost + bad if e.get("stage") == "risk"]
    # 깨진 줄이 다른 축의 항목을 가리킬 수 있다 → 엔진이 '읽지 못함'으로 적은 A·B 항목은 어느 축의 답이었는지 묻지 않는다
    unread = any(e.get("stage") == "risk" for e in bad) and any(ITEMS[c][0] in AXIS_NAME and v.get("status") == "UNCERTAIN" and v.get("status_reason") == UNREAD_REASON
                                                                 for c, v in report["risk_scoring"]["items"].items() if c in ITEMS)
    return unread or any(a == "visual" and bool(left or unseen) or a in ("A", "B") and a in left for a in axes)


def _speech_lost(report: dict) -> bool:
    """필수 검사인 말을 시스템 쪽 실패(전사 호출 실패·잘림·미전송)로 못 들은 구간이 있나(PM12300 5절). 시간 오차는 엔진이 누락으로 적지 않는다.
    누락 의심(_suspected)과 파일 쪽 문제(audio_unreadable)는 아니다."""
    gaps = report["risk_scoring"].get("transcript_gaps") or []   # build 가 목록임을 확인했다
    return any(isinstance(g, dict) and g.get("reason") == "transcript_truncated" and not _suspected(g) for g in gaps)


def system_partial(job: dict, out: dict, job_result: dict, report: dict) -> bool:
    """build 가 낸 부분 분석(out)이 시스템 원인으로 미완료인가 — 공급자 응답 유실, 깨지거나 잘린 필수 답, 또는 저작권 검사만 시스템 원인으로 못 끝냄.
    필수 A·B 판정을 못 끝냈으면 다른 축에서 위험을 찾았어도 True, 기록용 C 만 못 끝냈으면 위험이 없어도 False(PM12100 4.1·4.2절).
    저작권만 못 끝냈을 때는 유효한 A·B 판정이 하나라도 있으면 False(PM 92차). 응답 유실 예외는 그대로다(87차).
    필수인 말을 시스템 실패로 못 들은 구간이 있으면 위험을 찾았어도 True(PM12300 5절).
    필수 판정을 못 끝낸 것이 먼저다: 예산 한도 도달이나 선택 검사 실패가 겹쳐도 면제한다(PM12200 2.3·2.7절). 입력 문제가 섞였거나, 못 끝낸 까닭을 모르거나,
    필수 판정은 끝났고 선택 호출만 예산으로 멈췄으면 False(보통의 부분 분석 — 차감)."""
    if out["status"] != "partial":
        return False
    if _speech_lost(report) or _withheld_for_c(out, report):
        return True
    out = _for_quota(out, report)
    err, meta, why = str(job.get("error") or ""), report.get("meta") or {}, job_result.get("copyright_fail_reason")
    budget = err.startswith("LLM_BUDGET_EXCEEDED") or bool(meta.get("llm_budget_exceeded"))
    # PM12100 4.2절: 필수 판정을 못 끝냈으면 화면 위험이나 저작권 미완료가 함께 있어도 면제한다
    risky = any(i["axis"] in AXIS_NAME and i["item_id"] != ITEM_ID["B03"] and i["level"] in RISKY for i in out["items"])
    if _required_down(out, report) or _tier2_down(report, risky):
        return True
    cov = out["coverage"]
    # 음악 검사를 못 해 저작권 SAFE 를 거둔 것은 면제 까닭이 아니다(응답 유실 면제는 그대로)
    withdrawn = job_result.get("copyright_ok") is True and (_sound_only(report) or _music_gap(report.get("copyright")) == "failed")
    missing = [i["item_id"] for i in cov["incomplete_items"] if not (withdrawn and i["item_id"] == ITEM_ID["B03"])]
    if ITEM_ID["B03"] in missing and why not in SYSTEM_COPYRIGHT_REASONS:
        return False
    # PM 71차 3절: 필수 호출의 응답 유실은 워커 문구에 늘 남지는 않는다("NATAM 일부 미검사"로 끝나기도 한다) → 엔진의 단계 기록도 본다
    # PM 96차 6절: Tier2 응답만 잃었고, 필수 A·B 판정을 마쳐 확인한 위험을 준 결과는 차감한다. SAFE 만 있으면 면제 그대로.
    # 기록용 C 항목의 미완료만 겹친 것도 차감한다(PM 106차 3항). 엔진이 A·B 축을 모두 마쳤다고 적었을 때만 — 화면 일부 미검사, 저작권 실패, 기록 없음은 전처럼 면제
    scoring = report.get("risk_scoring") or {}
    axes = scoring.get("axes") if isinstance(scoring.get("axes"), dict) else {}
    gaps = scoring.get("transcript_gaps")
    failed, lone = scoring.get("failed_axes") or [], set() if gaps else _lone_signal(scoring) | _screen_off(scoring)
    # speech_unverified 만으로 미완료인 축은 엔진이 항목을 적지 않는다(incomplete_items 가 빔) — 한도에서는 마친 축이다
    noted = not gaps and bool(scoring.get("speech_unverified"))
    # 표시만 거둔 항목(_lone_signal·_screen_off)뿐인 축은 마친 것으로 본다. 전사 누락이 있으면 축은 그것만으로도 미완료다
    ab_done = all(isinstance(axes.get(a), dict) and (axes[a].get("incomplete") is False or a not in failed and (bool(axes[a].get("incomplete_items")) or noted)
                                                      and lone.issuperset(axes[a].get("incomplete_items") or ())) for a in AXIS_NAME)
    c_only = bool(cov["reference_incomplete_items"]) and not missing and not _half_seen(report) and ab_done
    only_lone = bool(lone) and ab_done and not failed and not missing and not cov["reference_incomplete_items"] and not _half_seen(report)
    more = scoring.get("evaluation_status") != "ok" and not _unheard(scoring) and not c_only and not only_lone
    # 잃은 응답이 기록용 C축뿐이면 위험이 없어도 차감한다(PM 108차, PM12100 4.1절) — 엔진이 어느 축인지 적었을 때만. 축 기록이 없으면(옛 엔진) 면제 그대로.
    lost_c = c_only and _lost_only_c(report)
    if not more and not set(missing) - {ITEM_ID["B03"]} and (
            lost_c or risky and _proven_stages(report, "llm_result_unknown", False, False) == {"tier2"}):
        return False
    if err.startswith("LLM_RESULT_UNKNOWN") or meta.get("llm_result_unknown"):
        return not budget
    return (missing == [ITEM_ID["B03"]] and not cov["reference_incomplete_items"] and not _valid_ab(out, report)
            # 항목에 드러나지 않는 미완료(예산·Tier2 보류)는 워커 문구에만 있다. B03 하나가 판정 불가일 때의 문구만 받는다
            and (not err or err.startswith("NATAM 일부 미검사")) and TIER2_HELD not in err)


def _system_undecided(code: str, v: dict, scoring: dict, cut: bool) -> bool:
    """이 항목을 판정하지 못한 까닭이 시스템 실패라고 엔진이 적어 두었나(PM 86차). 모델이 판정 불가로 답함, 화면을 뽑지 못함(no_frames), 기록 없음은 False.
    장르 실패와 모델의 판정 불가가 한 항목에 겹치면 True 다: 장르 실패만으로도 그 항목은 유효하지 않다."""
    genre, axes = scoring.get("genre_status"), scoring.get("failed_axes")
    missing = genre.get("unchecked_labels") if isinstance(genre, dict) and genre.get("status") == "failed" else None
    down = ("evaluation_failed", "budget_exceeded")   # 엔진 risk_labels.FAILED_REASONS: 판정 호출이 실패했을 때만 쓴다
    return (v.get("status_reason") in down or v.get("status") != "UNCERTAIN" and (v.get("visual_unchecked") or {}).get("reason") in down
            or isinstance(axes, list) and code[0] in axes or isinstance(missing, dict) and code in missing
            or cut and v.get("status") == "CHECKED")   # 엔진은 나머지를 다 봤고, 전사 응답이 잘린 구간 때문에 등급을 거뒀다


def _valid_ab(out: dict, report: dict) -> bool:
    """고객 결과에 유효한 A·B 판정이 하나라도 있나: CARE 이상 등급, 또는 실제로 본 SAFE. 저작권(B03)은 세지 않는다(PM 84차).
    본 라벨이 0개이거나 말도 화면도 못 봤다고 적힌 SAFE 는 근거가 없다. 본 기록이 아예 없던 옛 엔진의 SAFE 는 유효로 센다."""
    scoring, code = report["risk_scoring"], {v: k for k, v in ITEM_ID.items()}
    eng, scan = scoring["items"], scoring.get("scan_scope")
    seen = [m.get("status") in ("checked", "partial") for k in ("speech", "frames") if isinstance(scan, dict) and isinstance(m := scan.get(k), dict)]
    unseen = len(seen) == 2 and not any(seen)   # 말도 화면도 보지 못했다고 적혀 있다
    return any(i["level"] in RISKY or i["level"] is not None and not unseen and eng[code[i["item_id"]]].get("checked_labels") != []
               for i in out["items"] if i["axis"] in AXIS_NAME and i["item_id"] != ITEM_ID["B03"])


def no_valid_judgment(job: dict, out: dict, report: dict) -> bool:
    """build 가 낸 부분 분석(out)이 시스템 원인으로 유효한 A·B 위험 판정을 하나도 주지 못했나 — 일일 한도 면제 후보(PM 83·86차).
    판정하지 못한 항목 모두에 시스템 실패 기록이 있어야 한다. 입력 문제(전사 응답 잘림이 아닌 빈 구간)·모델의 판정 불가·
    원인 기록 없음이 섞이면 전처럼 차감한다. 예산 한도 도달이 겹친 것은 막지 않는다(PM12200 2.3절). 공급자 응답 유실은 system_partial 이 다룬다.
    저작권 등급만 나온 결과도 면제 후보다(PM 84차, 86차의 '기존 정책 유지' 대체)."""
    out = _for_quota(out, report)
    if out["status"] != "partial" or _valid_ab(out, report):
        return False
    scoring, code = report["risk_scoring"], {v: k for k, v in ITEM_ID.items()}
    eng, mine = scoring["items"], [(code[i["item_id"]], i) for i in out["items"] if i["axis"] in AXIS_NAME]
    undecided = [c for c, i in mine if c != "B03" and (i["check_status"] in INCOMPLETE or i["level"] is not None)]
    gaps = [g for g in scoring.get("transcript_gaps") or [] if not _suspected(g)]   # build 가 목록임을 확인했다
    if not all(isinstance(g, dict) and g.get("reason") == "transcript_truncated" for g in gaps):
        return False
    return bool(undecided) and all(_system_undecided(c, eng[c], scoring, bool(gaps)) for c in undecided)


def nothing_judged(job: dict, report: dict, job_result: dict) -> bool:
    """과거 partial 작업의 필수 분석이 전부 미판정이었나. 리포트 상태·항목 15개·워커 기록이 모두 그렇게 말할 때만 True —
    하나라도 없거나 어긋나면 False(기존 동작 그대로). 저작권 결과는 따로 본다: 유효하면 B03 만 저작권 등급으로 채워져 있어야 한다."""
    try:
        _check_version(report)
        scoring, items = report["risk_scoring"], report["risk_scoring"]["items"]
        required, cr, b03 = dict(items), _copyright(job, report, job_result), items["B03"]
        if cr["status"] == "ok":
            if (b03["status"], b03["status_reason"], b03["level"]) != ("CHECKED", "copyright_detector", cr["level"]):
                return False
            del required["B03"]
        return (job["status"] == job_result["status"] == "partial" and job_result["job_id"] == job["id"]
                and scoring["evaluation_status"] == report["meta"]["natam_evaluation_status"]
                == job_result["quality"]["natam_evaluation_status"] == "failed"
                and job_result["copyright_ok"] in (None, False, True)
                and scoring["hits"] == [] and set(items) == set(ITEMS)
                and all(v["status"] == "NOT_CHECKED" and v["level"] not in LEVELS for v in required.values()))
    except (KeyError, TypeError, ConversionError, LegacyResult):
        return False


# 근거를 글에서 확인하지 못했다는 엔진 표식(risk_labels.UNVERIFIED_FLAGS 와 같아야 한다)
UNVERIFIED_FLAGS = {"evidence_missing", "evidence_not_in_transcript", "evidence_not_in_meta"}


def _unverifiable(h) -> bool:
    """판정 근거 칸(score_note)도 비고 인용도 확인되지 않은 히트 — 위험이 맞는지 알 수 없다(PM 12/27 4차 6절)."""
    if not isinstance(h, dict) or h.get("status") != "hit" or not isinstance(h.get("evidence"), str):
        return False
    note, flags = h.get("score_note"), h.get("flags")
    return not (isinstance(note, str) and note.strip()) and (
        not h["evidence"].strip() or isinstance(flags, list) and any(isinstance(f, str) and f in UNVERIFIED_FLAGS for f in flags))


def _hold_unverified(report: dict) -> dict:
    """옛 엔진이 확정으로 낸 _unverifiable 히트를 지금 엔진처럼 보류로 읽는다. 저장된 리포트는 바꾸지 않고 사본을 낸다.
    항목에 확인된 위험이 남으면 등급은 엔진 값 그대로 둔다(다시 계산하지 않음 — 낮추지 않는다). 남지 않으면 '위험 없음'이 아니라 판정 불가다.
    모양이 다른 리포트는 그대로 두고 뒤의 형식 검사에 맡긴다."""
    scoring = report.get("risk_scoring")
    hits, items = (scoring.get("hits"), scoring.get("items")) if isinstance(scoring, dict) else (None, None)
    if not isinstance(hits, list) or not isinstance(items, dict) or not any(map(_unverifiable, hits)):
        return report
    hits = [dict(h, status="hold", counted=False) if _unverifiable(h) else h for h in hits]
    items = dict(items)
    for code in {h.get("item") for h, was in zip(hits, scoring["hits"]) if h is not was and isinstance(h.get("item"), str)}:
        v = items.get(code)
        if code == "B03" or not isinstance(v, dict) or v.get("status") == "NOT_CHECKED" or type(v.get("hold_count") or 0) is not int:
            continue
        n = sum(1 for h, was in zip(hits, scoring["hits"]) if h is not was and h.get("item") == code)
        left = any(isinstance(h, dict) and h.get("item") == code and h.get("status") == "hit" and h.get("counted") is True
                   and h.get("level") in RISKY for h in hits)
        items[code] = dict(v, hold_count=(v.get("hold_count") or 0) + n, **({} if left else {"level": "UNKNOWN", "judged_level": None}))
    return {**report, "risk_scoring": {**scoring, "hits": hits, "items": items}}


def build_internal(job: dict, report: dict, job_result: dict) -> dict:
    """판정 규칙을 적용한 안쪽 모양(내부 코드·점수·버전 포함). 고객 응답으로 쓰지 않는다 — build 를 쓴다."""
    if job.get("status") not in ("ok", "partial"):
        raise ConversionError("ok·partial 작업만 변환")
    if not isinstance(report, dict) or not isinstance(job_result, dict):
        raise ConversionError("입력 형식")
    version = _check_version(report)
    if isinstance(report.get("meta"), dict):   # 믿을 수 없는 선택 기록은 필수 기록으로 되돌린다(워커와 같은 규칙)
        m = report["meta"]
        back = {k: [*(m.get(k) or []), *bad] for k in ("llm_budget_exceeded", "llm_result_unknown") if (bad := split_optional(m, k)[1])}
        report = {**report, "meta": {**m, **back}}
    report = _withhold_lost_tier2(_hold_unverified(report))
    scoring = report["risk_scoring"]
    b03 = (scoring.get("items") or {}).get("B03")
    if isinstance(b03, dict) and b03.get("level") == "SAFE" and (_sound_only(report) or _music_gap(report.get("copyright")) == "failed") and _copyright(job, report, job_result)["status"] == "failed":
        scoring = {**scoring, "items": {**scoring["items"], "B03": {**b03, "status": "NOT_CHECKED", "status_reason": "copyright_failed", "level": None}}}
        report = {**report, "risk_scoring": scoring}   # 저작권 결과와 항목이 같은 말을 하게 한다
    if nothing_judged(job, report, job_result):
        raise NoJudgment("필수 분석 전 항목 미판정")
    if scoring.get("evaluation_status") not in ("ok", "partial"):
        raise ConversionError("엔진 evaluation_status 가 ok·partial 아님")
    gaps = scoring.get("transcript_gaps", [])   # R4(v2.3.8). v2.3.7 이하에는 이 키가 없다
    flags = [a.get("transcript_gaps") for a in (scoring.get("axes") or {}).values() if isinstance(a, dict)]
    # 목록·축 표시의 형식이 다르거나 서로 어긋나면 추정하지 않는다
    if not isinstance(gaps, list) or any(f is not None and type(f) is not bool for f in flags) or any(f is True for f in flags) != bool(gaps):
        raise ConversionError("transcript_gaps 형식")
    unheard = bool(_unheard(scoring))
    eng = scoring.get("items")
    if not isinstance(eng, dict) or set(eng) != set(ITEMS):
        raise ConversionError("항목 집합이 계약 15개와 다름")
    copyright_ = _copyright(job, report, job_result)
    # E-4: 화면을 못 봤다는 기록은 있는데 어느 항목인지 모른다 — 영향 범위를 모르면 전 축 보수 판정(hidden)
    vis_status, vis_items, visual_unscoped = _visual(scoring, version)
    late = _half_seen(report) - vis_items   # 엔진이 미완료로 적지 않은 옛 결과의 화면 일부 미검사 — 아래에서 다른 미완료의 까닭으로 치지 않는다
    vis_items |= late
    sound_only = _sound_only(report)
    if sound_only:
        vis_items, visual_unscoped = set(), False   # 원래 화면이 없는 파일이다 — 화면을 못 본 실패가 아니다(PM 84차 2절). 기록이 없으면 실패로 둔다
    hits = _hits(job["id"], scoring, version in SCREEN_VERSIONS)

    items = []
    for code, (axis, name) in ITEMS.items():
        v = eng[code]
        if not isinstance(v, dict):
            raise ConversionError(f"{code}: 항목 형식")
        cs, reason = _item_status(code, v, copyright_["status"], unheard, code in vis_items)
        lv = v.get("level") if v.get("level") in LEVELS else None   # UNKNOWN·null·N/A → null
        if cs in ("unsupported", "not_requested", "failed", "pending_review") or (cs == "undetermined" and lv not in RISKY):   # SAFE → null
            lv = None
        mine = [h for h in hits if h["item_code"] == code]
        items.append({"code": code, "name": name, "axis": axis, "level": lv, "check_status": cs, "check_reason": reason,
                      "needs_review": cs in ("undetermined", "pending_review") or (v.get("hold_count") or 0) > 0
                                      or any(h["needs_review"] for h in mine),
                      "hit_count": len(mine)})
    withheld = {}
    if sound_only:   # PM 87차 4절: 말로 볼 필수 검사를 다 했고 판정 불가가 없을 때만 SAFE. 찾은 위험 등급은 남긴다
        unasked = _required_missing(scoring, True)
        for i in items:
            if i["axis"] not in AXIS_NAME or i["code"] == "B03" or i["check_status"] not in ("checked", "partially_checked", "unsupported"):
                continue
            scope = ("required_missing" if unasked and i["code"] in unasked
                     else _item_scope(i, eng[i["code"]], unasked, scoring.get("scan_scope"), "no_screen", "full"))
            if scope not in ("full", "none"):
                withheld[i["code"]] = scope   # 등급을 거둬도 까닭(일부·필수 누락·모름)은 그대로 알린다
                i.update(check_status="undetermined", check_reason="undetermined", needs_review=True, level=i["level"] if i["level"] in RISKY else None)

    b03 = next(i for i in items if i["code"] == "B03")   # D12: B03 = 저작권 결과
    expect = {"not_requested": "not_requested", "failed": "failed", "ok": "checked"}[copyright_["status"]]
    part = expect == "checked" and eng["B03"].get("search_incomplete") is True   # 등급은 저작권 결과와 같아야 한다(미완료인데 SAFE 면 거부)
    if b03["check_status"] != ("undetermined" if part else expect) or (expect == "checked" and b03["level"] != copyright_["level"]):
        raise ConversionError("B03 ↔ 저작권 결과 불일치")

    final = [i for i in items if i["axis"] in AXIS_NAME]

    def lists():
        return ([{"code": i["code"], "check_status": i["check_status"]} for i in group if i["check_status"] in kinds]
                for group, kinds in ((final, INCOMPLETE), ([i for i in items if i["axis"] == "C"], INCOMPLETE), (final, EXCLUDED)))
    incomplete, reference, excluded = lists()
    # §3-4(R2·R4, PM 2026-12-21): A·B 미완료, C 미완료, 작업 partial, 전사 누락 — 하나라도 있으면 partial. ok 로 올리지 않는다
    # C 만 미완료라고 말하려면 워커 기록도 그래야 한다. 아니면 사유를 모르는 partial — 축을 완전·SAFE 로 두지 않는다
    err = str(job.get("error") or "") if job["status"] == "partial" else ""
    why = {i["check_reason"] for i in items}
    meta = report.get("meta") if isinstance(report.get("meta"), dict) else {}
    # 워커 기록: 기록용 항목만 판정 불가(PARTIAL_RECORD_ONLY), 또는 C 축 판정만 실패(엔진 meta.natam_failed_axes == ["C"]).
    # C 항목의 보류는 엔진·워커가 ok 로 끝내 문구가 없다 — 둘 다 A·B 를 마쳤다고 적은 것이다(PM 104차 1항)
    c_only_record = job["status"] == scoring["evaluation_status"] == "ok" or err.startswith("PARTIAL_RECORD_ONLY") or (err.startswith("NATAM 일부 미검사") and meta.get("natam_failed_axes") == ["C"])
    late = {i["code"] for i in items if i["code"] in late and i["check_reason"] == "visual_incomplete"}
    known, known_c = ([i for i in rows if i["code"] not in late] for rows in (incomplete, reference))
    reference_only = bool(known_c) and not known and not unheard and c_only_record
    # 워커는 한도·응답 불명확으로 partial 이라는데 그 사유가 붙은 항목이 없다(보류·보정 단계) — 다른 사유 항목이 있어도 남은 축을 믿지 않는다
    # PM 2026-12-21: 교정·Tier2 단계의 예산 소진은 위험 항목 판정에 영향이 없다 → 등급·항목 보존, 상태는 partial.
    # 소진 단계는 추론하지 않고 리포트의 명시 기록으로만 정한다 — 확인이 안 되면 아래 hidden(불완전 분석) 그대로
    # PM 2026-12-21(4차): 미완료 단계가 축 평가에 영향을 줄 수 있으면 SAFE 를 내지 않는다. 영향 범위는 명시 기록으로만 정한다 —
    # 항목 판정(risk) 단계는 사유가 붙은 항목까지만, 그 밖의 단계(전사·장르·stage1·other)나 기록 없음은 전 축에 영향(hidden)
    # 워커 기록(jobs.error 앞머리)만 믿지 않는다: 워커는 판정 누락이 없는 응답 불명확(예: 장르 분류)을 ok 로 끝낸다.
    # 리포트의 단계 기록이나 항목 사유가 있으면 같은 규칙을 적용한다
    side_call = False   # 고객 결과에 쓰지 않는 호출만 멈춘 종류가 있음(SIDE_CALLS)
    checks = {}   # 종류 → (단계 기록과 항목 사유가 서로 맞음, 사유가 붙은 항목 있음)
    for kind, prefix, key, reason, own in (("budget", "LLM_BUDGET_EXCEEDED", "llm_budget_exceeded", "limit_reached", True),
                                           ("unknown", "LLM_RESULT_UNKNOWN", "llm_result_unknown", "evaluation_failed", False),
                                           # 월 지출·일일 한도 거부. 워커 문구는 없고 리포트의 단계 기록만 있다. 엔진은 못 본 항목을 evaluation_failed 로 적는다
                                           ("quota", None, "llm_quota_exhausted", "evaluation_failed", False)):
        marked = reason in why
        if (prefix and err.startswith(prefix)) or meta.get(key) or (marked and kind == "budget"):
            # EV-4: 화면 단계는 화면 라벨을 못 본 항목(visual_unchecked)까지만 영향을 준다 — 그 항목은 _item_status 가 판정 불가로 둔다
            screen = vis_status == ("budget_exceeded" if kind == "budget" else "failed") and bool(vis_items) and not visual_unscoped
            st = _proven_stages(report, key, marked, own, screen)
            if st == set() and not marked:
                side_call = True
                continue
            checks[kind] = (st is not None and ("risk" in st) == marked, marked or "visual" in (st or ()))
    # 엔진이 partial 이라 해도 A·B 축을 마쳤거나(PM 104차 1항), 못 마친 까닭이 이미 판정 불가로 둔 항목뿐이면(PM 105차 3항) 나머지 판정은 끝난 것이다.
    # 엔진의 축 기록으로만 정한다 — 기록이 없거나 다른 항목을 가리키면 까닭 모르는 미완료(hidden) 그대로
    axes, settled = scoring.get("axes") if isinstance(scoring.get("axes"), dict) else {}, {i["code"] for i in known}

    def explained(x):
        rows = x.get("incomplete_items") if isinstance(x, dict) else None
        return isinstance(x, dict) and (x.get("incomplete") is False or x.get("incomplete") is True and isinstance(rows, list)
                                        and bool(rows or unheard) and settled.issuperset(c for c in rows if isinstance(c, str)))
    ab_done = scoring["evaluation_status"] == "ok" or bool(known or known_c) and all(explained(axes.get(a)) for a in AXIS_NAME)
    # 응답 유실은 다른 단계뿐인데 판정 실패 사유가 붙은 항목이 있다: 엔진이 통째로 실패했다고 적은 축(natam_failed_axes)의 항목뿐이면
    # 그 축만 못 끝낸 것이다 — 마친 축의 판정은 남긴다(PM 106차 1항. 유실 뒤 새 유료 호출을 멈춰 남은 축을 못 부른 결과가 이 모양이다)
    down = meta.get("natam_failed_axes")
    if checks.get("unknown") == (False, True) and isinstance(down, list) and ab_done \
            and _proven_stages(report, "llm_result_unknown", False, False) == {"tier2"} \
            and all(i["axis"] in down for i in items if i["check_reason"] == "evaluation_failed"):
        checks["unknown"] = (True, False)
    # 교정·Tier2 단계에서만 멈춘 것이 기록으로 확인됨(예산 소진 또는 응답 불명확)
    side_only = (bool(checks) or side_call) and all(c == (True, False) for c in checks.values()) and ab_done
    # G-05(PM 58차): Tier2 보류도 예산 소진과 같이 위험 항목 판정에 영향이 없다 → 등급 보존. 워커 기록과 리포트의 보류 기록이 둘 다 있을 때만
    tier2_unsure = _tier2_unsure(report)[0]
    held_only = err.startswith(TIER2_HELD) and not checks and scoring["evaluation_status"] == "ok" and tier2_unsure
    hidden = (not side_only and any(c != (True, True) for c in checks.values())) or visual_unscoped
    scoped = bool(checks) and not hidden and not side_only   # 미완료가 사유 붙은 항목까지만 — 그 항목이 C 뿐이어도 A·B 는 그대로
    cut = bool(known or known_c or unheard or job["status"] == "partial"
               or scoring["evaluation_status"] == "partial" or checks or side_call or visual_unscoped)
    status = "partial" if cut or late else "ok"
    unexplained = cut and (hidden or (not known and not reference_only and not side_only and not held_only and not scoped))
    if unexplained:
        # PM 2026-12-21(5차): 영향 범위를 모르면 축뿐 아니라 항목도 SAFE·검사 완료로 내지 않는다. 탐지된 위험 등급과 히트는 남긴다.
        # B03 은 저작권 탐지기 결과(위에서 저작권 status=ok 와 맞춰 봄) — 판정 단계와 별개로 끝난 것이 확인된 항목이라 그대로
        for i in items:
            if i["check_status"] in ("checked", "partially_checked") and not (
                    i["code"] == "B03" and eng["B03"].get("status_reason") == "copyright_detector"):
                i.update(check_status="undetermined", check_reason="undetermined", needs_review=True,
                         level=i["level"] if i["level"] in RISKY else None)
        incomplete, reference, excluded = lists()

    reasons = {}
    for i in incomplete:
        code = "COPYRIGHT_FAILED" if i["code"] == "B03" and b03["check_reason"] == "copyright_failed" else "ANALYSIS_INCOMPLETE"
        reasons.setdefault(code, []).append(i["code"])
    if reference:
        reasons["REFERENCE_INCOMPLETE"] = [i["code"] for i in reference]
    order = ("ANALYSIS_INCOMPLETE", "COPYRIGHT_FAILED", "REFERENCE_INCOMPLETE")
    # 한도·응답 불명확으로 끝난 partial 은 사유 항목이 어디에 있든 재요청을 권하는 코드(COPYRIGHT_FAILED)를 주 오류로 두지 않는다
    limited = bool(checks) or side_call
    primary = ("ANALYSIS_INCOMPLETE" if unexplained or limited
               else next((c for c in order if c in reasons), "ANALYSIS_INCOMPLETE" if held_only else None))

    out = {
        "schema": SCHEMA, "job_id": job["id"], "status": status,
        "generated_at": job.get("finished_at") or _now(),
        "engine": {"risk_model": version, "suggestion_rules": SUGGESTION_RULES},
        "video": _video(job, report, job_result),
        "genre": _genre(scoring),
        "coverage": {"status": "partial" if status == "partial" else "complete", "incomplete_items": incomplete,
                     "reference_incomplete_items": reference, "excluded_items": excluded},
        "axes": {a: _axis(a, items, unexplained) for a in AXIS_NAME},
        "reference_c": {"name": "참고 기록", "items": ["C01", "C02"]},
        "items": items, "hits": hits, "copyright": copyright_,
        # 검사하지 못한 항목이 없는데 있다고 안내하지 않는다(N-2)
        "error": (dict(error_obj(primary), message=GRADES_KEPT_MSG) if (side_only or held_only) and not reasons
                  else error_obj(primary) if primary else None),
        "error_details": [{"code": c, "items": reasons[c]} for c in order if c in reasons and c != primary],
    }
    if reasons.get(primary) == ["B03"] and job_result.get("copyright_fail_reason") == "timeout":
        out["error"]["message"] = COPYRIGHT_TIMEOUT_MSG
    if screen := _screen_coverage(report, vis_status, out["video"]["duration_sec"]):
        out["screen_coverage"] = screen
    if notes := _low_notes(scoring, version in SCREEN_VERSIONS):
        out["low_notes"] = notes
    if notes := _check_notes(scoring, version in SCREEN_VERSIONS):
        out["check_notes"] = notes
    if undecided := _undecided_notes(scoring, vis_status, tier2_unsure):
        out["undecided_notes"] = undecided
    if sent := [{"kind": k, "message": m} for k, m in INPUT_NOTE_MSG.items() if k in (scoring.get("input_notes") or [])]:
        out["input_notes"] = sent
    if keyword := _keyword_check(report):
        out["keyword_check"] = keyword
    out["check_summary"] = _check_summary(out, report, unexplained, withheld)
    _check_shape(out)
    return out


def copyright_checked(job: dict, report: dict, job_result: dict) -> bool | None:
    """저장된 원본 기준으로 저작권 검사가 유효하게 끝났나. 요청하지 않았거나 기록을 읽을 수 없으면 None(단정하지 않는다).
    다른 작업의 원본, 지원하지 않는 판, 끝났는지 적은 칸(copyright_ok)이 없는 원본도 None 이다(PM 100차 C13·C14)."""
    try:
        _check_version(report)
        if job_result["job_id"] != job["id"] or type(job_result["copyright_ok"]) is not bool:
            return None
        cr = _copyright(job, report, job_result)
    except (KeyError, TypeError, AttributeError, ConversionError, LegacyResult):
        return None
    return None if cr["status"] == "not_requested" else cr["status"] == "ok"


def build_failed(job: dict, error: dict, checked: bool | None = None) -> dict:
    """failed 작업(§6-4): 분석 결과 없음, 주 오류만.
    engine.risk_model: 계약 §3-6 출처는 report 의 risk_scoring.version 뿐인데 failed 작업은 고객 결과 폴더(report_prefix)가 없다 →
    null. jobs.model_version·엔진 ref 등 다른 값으로 만들어 내지 않는다(I2). §3-1·contract.ts 는 string — R35-2 계약 결정 전 배포 차단."""
    requested = job.get("include_copyright")
    if not isinstance(requested, bool) or not isinstance(error, dict):
        raise ConversionError("입력 형식")
    out = {
        "schema": SCHEMA, "job_id": job["id"], "status": "failed", "generated_at": job.get("finished_at") or _now(),
        "engine": {"risk_model": None, "suggestion_rules": SUGGESTION_RULES},
        "video": {"input_name": job.get("input_name"), "duration_sec": None, "source_id": None},
        "genre": None, "coverage": {"status": "none", "incomplete_items": [], "reference_incomplete_items": [],
                                    "excluded_items": []},
        "axes": None, "reference_c": None, "items": [], "hits": [],
        "copyright": {"requested": requested, "status": "failed" if requested else "not_requested", "level": None,
                      "suggestion": None},
        "error": error, "error_details": [],
    }
    # PM 57차 결정: 실패 결과에만 싣는 선택 칸. status 의 허용 값은 그대로다(구 프론트는 모르는 칸을 무시한다).
    # 등급·제안은 주지 않는다 — 저작권 결과만 따로 제공하지 않는다는 정책은 그대로
    if requested and checked is not None:
        out["copyright"]["check_status"] = "checked" if checked else "failed"
    _check_shape(out)
    return _public(out)


def _sound_only(report) -> bool:
    """원래 화면이 없는 파일인가. 엔진이 파일 정보로 확인해 적은 no_screen 만 믿는다(PM 87차 4·5절).
    화면을 봤다거나 보다가 실패했다는 기록과 함께 있으면 어긋난 기록이다 — 소리 전용으로 보지 않는다."""
    cov, scoring, rule = (report.get("meta") or {}).get("screen_coverage"), report.get("risk_scoring") or {}, report.get("rule_scan")
    read, scan = rule.get("screen_read") if isinstance(rule, dict) else None, scoring.get("scan_scope")
    frames = scan.get("frames") if isinstance(scan, dict) else None
    looked = isinstance(read, dict) and read.get("checked") or isinstance(frames, dict) and frames.get("status") in ("checked", "partial")
    return (isinstance(cov, dict) and cov.get("scope") == "no_screen" and not looked
            and isinstance(scoring.get("visual") or {}, dict) and (scoring.get("visual") or {}).get("status") in (None, "no_frames", "no_labels"))


def _screen_coverage(report, visual_status, duration) -> dict | None:
    """{"scope": full·partial·none·no_screen, "message": 고객 문구}. 기록 없음, 형식 이상, 화면 분석 상태와 어긋남 → None."""
    if _sound_only(report):
        return {"scope": "no_screen", "message": SCREEN_ABSENT_MSG}
    c = (report.get("meta") or {}).get("screen_coverage")
    if not isinstance(c, dict):
        return None
    scope = c.get("scope")
    sec = c.get("max_gap_sec" if scope == "full" else "last_checked_sec")
    known = type(sec) in (int, float) and 0 <= sec <= (duration or 86400)   # NaN·무한대·영상보다 긴 값은 여기서 걸린다
    if scope == "full" and visual_status == "ok" and known and sec:
        return {"scope": scope, "message": SCREEN_FULL_MSG.format(math.ceil(sec))}
    if scope == "partial" and visual_status == "ok" and known:
        return {"scope": scope, "message": SCREEN_PARTIAL_MSG.format(*divmod(int(sec), 60))}
    if scope == "none" and (visual_status in VISUAL_FAILED or _screen_off(report["risk_scoring"])):
        return {"scope": scope, "message": SCREEN_NONE_MSG}
    return None


def _keyword_check(report) -> dict | None:
    """키워드 확인(말·화면 글자)을 다 했다고 말할 수 없을 때만 {"scope", "message"}(PM 83차), 외국어와 화면 글자 누락이 겹치면 + "also"(PM 102차). 등급·히트는 바꾸지 않는다.
    장면 수로 짐작하지 않고 엔진이 적은 rule_scan.unchecked 만 본다. failed = 키워드 규칙이 없어 검사하지 못함, language = 외국어 말, screen_unread = 화면 글자를
    한 장면도 읽지 못함, screen_partial = 화면 글자를 일부 장면에서만 읽음(조건은 엔진 keyword_signal 과 같다. 말도 일부 못 들은 것은
    undecided_notes 가 따로 알린다), partial = 그 밖에 말이나 화면 글자의 일부를 못 봄, unknown = 기록이 없는 옛 결과이거나 형식이 틀림.
    화면이 없는 파일은 읽을 화면 글자가 없다(엔진은 못 읽음으로 적는다)."""
    rule = report.get("rule_scan")
    missed = rule.get("unchecked") if isinstance(rule, dict) else None
    if not isinstance(missed, list) or not all(isinstance(m, str) for m in missed):
        scope = "unknown"
    else:
        if _sound_only(report):
            missed = [m for m in missed if m not in ("screen_text", "screen_text_limit")]
        read = rule.get("screen_read")
        if not missed:
            return None
        n = read.get("checked") if isinstance(read, dict) and type(read.get("checked")) is int else None   # 읽은 장면 수. 기록이 없으면 단정하지 않는다
        text = set(missed) & {"screen_text", "screen_text_limit"}
        if "rules" in missed:
            scope = "failed"
        elif "language" in missed:   # 말이 대부분 한국어가 아니라고 엔진이 적었을 때만
            out = {"scope": "language", "message": KEYWORD_MSG["language"]}
            if text:   # 화면 글자도 못 봤으면 두 사유를 다 남긴다(PM 102차 3절 21항). 같은 주의 문장은 되풀이하지 않는다
                also = "partial" if n is None else "screen_partial" if n > 0 else "screen_unread"
                out["also"] = [{"scope": also, "message": KEYWORD_MSG[also].removesuffix(KEYWORD_CAUTION)}]
            return out
        elif text and n is not None and n > 0:
            scope = "screen_partial"
        else:   # 말도 일부 못 들었으면 화면만의 문제가 아니다
            scope = "screen_unread" if n == 0 and text == set(missed) else "partial"
    return {"scope": scope, "message": KEYWORD_MSG[scope]}


def _low_notes(scoring, frames) -> list:
    """엔진 risk_scoring.low_notes → [{item_code, kind, occurrences}]. 칸이 없으면(v2.4.2) 빈 목록.
    형식이 틀리면 칸만 빼지 않고 거부한다 — 확인된 위험이 아무 표시 없이 사라지지 않게(hits 와 같은 원칙)."""
    notes, seen = scoring.get("low_notes", []), set()
    if not isinstance(notes, list):
        raise ConversionError("low_notes 형식")
    for n in notes:
        if not isinstance(n, dict) or set(n) != {"item", "kind", "occurrences"} or not isinstance(n["item"], str) or n["item"] not in ITEMS \
                or not isinstance(n["kind"], str) or n["kind"] not in LOW_NOTE_MSG or (n["item"], n["kind"]) in seen \
                or not isinstance(n["occurrences"], list) or not n["occurrences"]:
            raise ConversionError("low_notes 형식")
        seen.add((n["item"], n["kind"]))
        for o in n["occurrences"]:
            if not isinstance(o, dict) or set(o) != {"start_sec", "end_sec", "location"} or not (o["location"] is None or isinstance(o["location"], str)) \
                    or not _spot_ok(o["start_sec"], o["end_sec"], o["location"], frames):
                raise ConversionError("low_notes 위치 형식")
    return [{"item_code": n["item"], "kind": n["kind"], "occurrences": n["occurrences"]} for n in notes]


def _required_missing(scoring, sound_only=False) -> set | None:
    """공통 필수 라벨을 묻지 않은 항목 코드(PM 80차 11절). 엔진이 항목마다 남기는 checked_labels·unchecked_labels 어디에도 없으면 묻지 않은 것이다 —
    자동 장르가 항목의 기본 라벨을 장르 라벨로 바꾸면 이렇게 된다. unchecked_labels 에 있으면 볼 매체가 없거나 못 본 것이라 원래 규칙이 다룬다.
    CHECKED 항목에 그 기록이 없으면 None(다 물었는지 모름). 요약 칸만 바꾼다 — 이미 나간 결과의 등급·상태는 그대로 둔다.
    sound_only = 화면이 없는 파일: 화면만 보는 필수 라벨은 적용되지 않는다. 장르 라벨이 화면뿐이라 통째로 보지 못한 항목도 말로 볼 필수 라벨을 묻지 않은 것이다."""
    out, need = set(), [c for c in REQUIRED_LABELS if not (sound_only and c in REQUIRED_SCREEN_LABELS)]
    for code in {c[:3] for c in need}:
        v = scoring["items"][code]
        if v.get("status") != "CHECKED":
            if sound_only and v.get("status_reason") == "no_checkable_media":
                out.add(code)
            continue
        if not isinstance(v.get("checked_labels"), list) or not isinstance(v.get("unchecked_labels"), list):
            return None
        if any(c[:3] == code and c not in v["checked_labels"] + v["unchecked_labels"] for c in need):
            out.add(code)
    return out


ITEM_SCOPE_MSG = {   # PM 82차 확정 문구, full·partial 은 PM 84차. 엔진 PDF·MD, 프론트와 글자까지 같아야 한다
    "full": "현재 지원되는 검사 항목을 모두 확인했습니다. 지원하지 않는 검사 항목은 결과에 포함되지 않습니다.",
    "partial": "제공되는 검사 항목 중 일부를 확인하지 못했습니다. 확인하지 못한 항목이 안전하다는 뜻은 아닙니다.",
    "required_missing": "일부 필수 검사 항목을 확인하지 못했습니다. 안전하다는 의미는 아닙니다.",
    "undecided": "검사 결과를 바탕으로 위험 여부를 판단하지 못했습니다.",
    "none": "해당 항목은 검사하지 못했습니다.",
    "unknown": "검사 범위를 확인할 수 있는 기록이 없습니다.",
}


def _only_unoffered(v, scan, no_screen) -> bool:
    """남은 라벨이 서비스가 보지 않는 매체(소리·썸네일)나 받지 않은 제목·설명 때문만인가(PM 83차 3절). 엔진이 매체별로 남긴 scan_scope 로
    말과 화면을 실제로 본 것이 확인될 때만 참이다 — 화면 판정을 껐거나 기록이 없으면 못 본 것이다. 화면이 없는 파일은 볼 화면이 없다.
    남은 필수 라벨은 화면이 없는 파일의 화면 라벨만 인정한다 — 제목·설명 등을 받지 못해 못 본 필수 라벨은 일부 검사다(PM 84차 2절)."""
    left = {c for c in v["unchecked_labels"] if c in REQUIRED_LABELS}
    seen = lambda m: isinstance(scan, dict) and isinstance(scan.get(m), dict) and scan[m].get("status") == "checked"
    return seen("speech") and (left <= REQUIRED_SCREEN_LABELS if no_screen else seen("frames") and not left)


def _media_scope(scan, medium, axis) -> str:
    """엔진이 매체별로 남긴 scan_scope 로 그 축이 말(speech)·화면(frames)을 다 봤는가 → full·partial·unknown(기록이 없거나 깨짐)."""
    rec = scan.get(medium) if isinstance(scan, dict) else None
    if not isinstance(rec, dict) or rec.get("status") not in ("checked", "partial", "failed", "not_checked"):
        return "unknown"
    failed = rec.get("failed_axes")   # 일부 축의 판정만 실패했으면 나머지 축은 말을 다 읽었다
    others = rec["status"] == "partial" and isinstance(failed, list) and failed and set(map(str, failed)) <= set("ABC") and axis not in failed
    return "full" if rec["status"] == "checked" or others else "partial"


def _item_scope(item, v, unasked, scan, screen, music) -> str:
    """항목을 어디까지 봤는가(PM 81·83차). level 이 SAFE 여도 full 일 때만 '검사했고 위험이 없었다'는 뜻이다. 등급·check_status 는 바꾸지 않는다.
    full 제공하는 검사를 다 봄(제공하지 않는 매체의 라벨은 남을 수 있다) / partial 보지 못한 것이 있음 / required_missing 꼭 물어야 할 라벨을 묻지 않음 /
    unknown 어디까지 봤는지 기록 없음 / undecided 봤지만 판정하지 못함 / none 보지 않음(요청 안 함·실패·미지원).
    screen·music = 결과 전체의 화면·음악 검사 범위(full·partial·unknown, 화면 없는 파일은 no_screen)."""
    status = item["check_status"]
    if item["code"] == "B03" and v.get("search_incomplete") is True and status == "undetermined":   # 저작권 검색을 다 못 했다 = 판정 불가가 아니라 못 본 것(엔진과 같게)
        return "partial"
    if status in ("undetermined", "pending_review") or status in ("checked", "partially_checked") and v.get("hold_count"):
        return "undecided"
    if status not in ("checked", "partially_checked"):
        return "none"
    if item["code"] == "B03":   # 라벨이 아니라 저작권 탐지기로 본다
        return music
    if any(c[:3] == item["code"] for c in REQUIRED_LABELS):
        if unasked is None:
            return "unknown"
        if item["code"] in unasked:
            return "required_missing"
    if not isinstance(v.get("checked_labels"), list) or not v["checked_labels"]:   # 공통 필수 라벨이 없는 항목도 본 기록이 있어야 한다
        return "unknown"
    if v.get("unchecked_labels") and not _only_unoffered(v, scan, screen == "no_screen"):
        return "partial"
    seen = {_media_scope(scan, "speech", item["axis"])} | (set() if screen == "no_screen" else {screen, _media_scope(scan, "frames", item["axis"])})
    return next((s for s in ("partial", "unknown") if s in seen), "full")   # 못 본 라벨이 없다고 적혀 있어도 말·화면을 본 기록이 있어야 한다


def _check_notes(scoring, frames) -> list:
    """점수에 든 히트의 횟수·시각을 모를 때의 안내 → [{item_code, kind, occurrences}]. 등급·히트는 바꾸지 않는다.
    조건은 엔진 PDF·MD(risk_labels.low_note_rows)와 같다 — 한쪽만 바꾸면 리포트와 웹이 어긋난다. 저점수 히트도 든다."""
    out = {}
    for h in scoring.get("hits") or []:
        if not isinstance(h, dict) or h.get("counted") is not True or not isinstance(h.get("item"), str) or h["item"] not in ITEMS:
            continue
        spot = {k: h.get(k) for k in ("start_sec", "end_sec", "location")}
        if not _spot_ok(*spot.values(), frames):   # 위험 히트면 _hits 가 이미 거부했다. 저점수 히트 때문에 결과 전체를 막지 않는다
            continue
        flags = h["flags"] if isinstance(h.get("flags"), list) else []
        kinds = {"count_unknown": "count_missing" in flags or "count_invalid" in flags,
                 "time_unknown": spot["location"] is None and spot["start_sec"] is None,
                 "evidence_missing": h.get("level") in RISKY and any(f in flags for f in MISSING_FLAGS)}
        for kind in (k for k in CHECK_NOTE_MSG if kinds[k]):
            row = out.setdefault((h["item"], kind), {"item_code": h["item"], "kind": kind, "occurrences": []})
            if spot not in row["occurrences"]:
                row["occurrences"].append(spot)
    return [out[k] for k in sorted(out)]


def _check_summary(out, report, unexplained=False, withheld=None) -> dict:
    """웹 맨 위 문장용(PM 79차 2절) → {"scope", "all_checked", "risk_found", "not_covered"}. 다른 칸은 바꾸지 않는다.
    scope: complete = 요청된 검사를 마침, partial = 보지 못한 곳이 있음(무엇을 못 봤는지 모를 때도), undecided = 보기는 했지만 일부를 판정하지 못함,
    unknown = 옛 결과라 어디까지 봤는지 기록이 없음. all_checked 만이 "모두 검사했다"는 말의 근거다."""
    undecided = {"undetermined", "pending_review"}   # check_reason 이 이것이면 판정 불가, 그 밖의 미완료는 보지 못한 것
    if ((report["risk_scoring"].get("visual") or {}).get("status")) == "ok":
        undecided.add("visual_incomplete")   # 화면은 봤고 모델이 그 항목을 판정 불가로 적었다
    todo = [i for i in out["items"] if i["check_status"] in INCOMPLETE]   # B03 의 미완료는 늘 저작권 검사를 다 못 한 것이다
    screen = (out.get("screen_coverage") or {}).get("scope")
    copyright_, raw = out["copyright"], report.get("copyright") or {}
    gap = _music_gap(raw) if copyright_["status"] == "ok" else None
    music_off, music_unknown = gap == "off", gap == "unknown"
    music_left = gap in ("off", "failed")   # 꺼 둔 음악 검사도 못 본 것이다 — 완료로 요약하지 않는다(PM 96차 3절·110차 U-1c, 80차의 "요청하신 검사 완료" 대체)
    no_screen = screen == "no_screen"
    unasked, eng = _required_missing(report["risk_scoring"], no_screen), report["risk_scoring"]["items"]
    scopes = {i["code"]: _item_scope(i, eng[i["code"]], unasked, report["risk_scoring"].get("scan_scope"),
                                     "no_screen" if no_screen else "partial" if screen in ("partial", "none") else screen or "unknown",
                                     "partial" if music_left else "unknown" if music_unknown else "full") for i in out["items"]}
    half = _half_seen(report)
    scopes.update({i["code"]: "partial" for i in out["items"] if i["code"] in half and i["check_reason"] == "visual_incomplete"})   # 판단을 못 한 것이 아니라 일부를 못 본 것이다
    scopes.update(withheld or {})
    offered = dict(scopes)
    held, touched = _tier2_unsure(report)
    if held:   # "모두 확인했습니다"만 거둔다. 등급·축은 그대로다. 어느 항목인지 모르면 일부를 못 봤다고 단정하지 않고 범위를 모른다고 한다(PM 95차 C45)
        scopes.update({c: "unknown" if touched is None else "partial" for c, s in scopes.items() if s == "full" and c != "B03" and (touched is None or c in touched)})
    left, keyword = set(scopes.values()), (out.get("keyword_check") or {}).get("scope")
    if unexplained or screen in ("partial", "none") or music_left or keyword not in (None, "unknown") or left & {"partial", "required_missing"} \
            or any(i["code"] == "B03" or i["check_reason"] not in undecided for i in todo) or (out["status"] == "partial" and not todo):
        scope = "partial"
    elif todo or out.get("undecided_notes") or "undecided" in left:
        scope = "undecided"
    elif unasked is None or keyword == "unknown" or "unknown" in left or music_unknown or not (screen == "full" or no_screen):
        scope = "unknown"
    else:
        scope = "complete"
    gone = [("copyright", "not_requested")] if copyright_["status"] == "not_requested" else [("music", "not_provided")] if music_off else []
    if any(i["check_status"] == "unsupported" for i in out["items"]):
        gone.append(("items", "not_provided"))
    if any(s == "full" and c != "B03" and eng[c].get("unchecked_labels") for c, s in offered.items()):   # 항목은 다 봤지만 보지 않는 매체가 있다(PM 83차)
        gone.append(("media", "not_provided"))
    # 장르가 뺀 검사(PM 110차 U-7): 엔진이 항목마다 적은 out_of_set_labels 만 근거로 쓴다. 못 본 것이 아니므로 scope 를 내리지 않는다
    excluded = {c for c in scopes if c != "B03" and isinstance(eng[c].get("out_of_set_labels"), list)
                and any(isinstance(x, str) and x not in REQUIRED_LABELS for x in eng[c]["out_of_set_labels"])}   # 공통 필수 라벨의 누락은 제외가 아니다
    if excluded:
        gone.append(("genre", "not_applicable"))
    notes = {"music": MUSIC_OFF_MSG, "genre": GENRE_EXCLUDED_MSG}
    return {"scope": scope, "all_checked": scope == "complete" and not gone,
            "not_covered": [{"check": c, "reason": r, **({"message": notes[c]} if c in notes else {})} for c, r in gone],
            "risk_found": any(i["axis"] != "C" and i["level"] in RISKY for i in out["items"]),
            "item_scopes": [{"item_id": ITEM_ID[c], "scope": "partial", "not_applicable_only": True, "message": GENRE_EXCLUDED_MSG} if s == "full" and c in excluded else
                            {"item_id": ITEM_ID[c], "scope": s, "message": ITEM_SCOPE_MSG[s]} for c, s in scopes.items()],
            **({"message": GENRE_EXCLUDED_MSG if excluded else REQUESTED_DONE_MSG} if scope == "complete" and gone else {})}   # 요청된 검사를 실제로 마친 기록이 있을 때만(PM 80차)


def _speech_failed(scoring) -> bool:
    """말 판정이 모두 실패했나. 엔진의 매체별 기록(scan_scope)만 믿는다 — 기록이 없는 옛 결과는 False."""
    scan = scoring.get("scan_scope")
    speech = scan.get("speech") if isinstance(scan, dict) else None
    return isinstance(speech, dict) and speech.get("status") == "failed"


def _undecided_notes(scoring, visual_status, tier2_held=False) -> list:
    """일부 미판정 안내 → [{kind, message}]. 등급·검사 상태는 바꾸지 않는다. 해당이 없으면 빈 목록(칸을 내지 않는다).
    조건은 엔진 PDF·MD 의 신호 줄(risk_labels.speech_signal·visual_signal)과 같다 — 한쪽만 바꾸면 리포트와 웹이 어긋난다.
    tier2_held = 판정이 끝나지 않은 Tier2 문장이 있다(PM 95차 — 등급은 그대로 두고 알린다).
    tier2_unmatched = Tier2 는 위험이라 했는데 유효한 위험 라벨이 없어 엔진이 SAFE 를 거뒀다(N-003, PM11800 4절).
    화면을 통째로 못 본 경우는 '일부'가 아니다 — 항목의 visual_incomplete 와 screen_coverage 가 알린다."""
    vis, items = scoring.get("visual") or {}, scoring.get("items") or {}
    held = [h.get("location") == "frame" for h in scoring.get("hits") or [] if isinstance(h, dict) and h.get("status") == "hold"]
    # 형식이 깨져 버린 답도 판정하지 못한 것이다(보조 신호가 없어 일부러 뺀 히트는 bad_ 가 아니다)
    held += ["frame" in (r.get("raw") or ()) for r in scoring.get("rejected_hits") or []
             if isinstance(r, dict) and str(r.get("reason")).startswith("bad_")]
    # 보조 신호 없는 간접 신호만 남아 SAFE 표시를 거둔 것(PM 113차 3절). 엔진이 그 신호에만 unsettled 를 적는다
    held += [r.get("screen") is True for r in scoring.get("rejected_hits") or [] if isinstance(r, dict) and r.get("unsettled") is True]
    # 어느 항목인지 모르는 화면 답 때문에만 보류된 항목은 screen 쪽이 알린다
    screen_unread = any(isinstance(u, dict) and u.get("item") is None for u in vis.get("uncertain") or [])
    unsure = any(isinstance(v, dict) and v.get("status") == "UNCERTAIN" and not (screen_unread and v.get("status_reason") == UNREAD_REASON)
                 for v in items.values())
    lost = _speech_failed(scoring)
    kinds = {"speech_failed": lost,   # 전부 못 한 것을 '일부'라고 하지 않는다
             "speech": not lost and bool(tier2_held or scoring.get("tier2_unmatched") or scoring.get("failed_axes") or _unheard(scoring) or unsure or False in held),
             "screen": visual_status == "ok" and bool(True in held or vis.get("uncertain") or vis.get("held"))}
    return [{"kind": k, "message": UNDECIDED_MSG[k]} for k in UNDECIDED_MSG if kinds[k]]


def _check_shape(out: dict) -> None:
    """D10: 출력 키 = 계약 표. assert 가 아니라 예외(-O 에서도 동작)."""
    bad = set(out) - OPTIONAL_TOP_KEYS != TOP_KEYS or set(out["coverage"]) != COVERAGE_KEYS or any(set(i) != ITEM_KEYS for i in out["items"]) \
        or any(set(h) != HIT_KEYS for h in out["hits"]) \
        or (out["axes"] is not None and any(set(a) != AXIS_KEYS for a in out["axes"].values()))
    if bad:
        raise ConversionError("출력 키가 허용 목록과 다름")
    levels = [i["level"] for i in out["items"]] + [a["level"] for a in (out["axes"] or {}).values()]
    if any(lv not in (None,) + LEVELS for lv in levels):
        raise ConversionError("등급 값이 계약 밖")
