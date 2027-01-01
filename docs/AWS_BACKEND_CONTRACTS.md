# AWS 백엔드 계약 — 노란색 7개 (Backend Master Checklist 2026-11-22, AWS '에이전트 투입 전')

기계 검증: `apps/lambdas/tests/test_contracts.py`(항목별 절) + `test_lambdas.py`. 이 문서와 코드가 다르면 테스트가 기준이고 이 문서를 고친다.
기술 결정(PM, 2026-12-01): 진입점 **API Gateway HTTP API(payload 2.0)**, CORS 는 확정된 웹 도메인만(전체 허용 금지),
datalake 버전 관리 현상 유지, ECS 이미지는 digest 고정, Supabase 0003/0004 재실행 금지.

## 1. API 요청·응답·오류 코드

인증: 모든 요청 `Authorization: Bearer <Supabase access token>`. 응답 `Content-Type: application/json; charset=utf-8`.

| 요청 | 성공 | 본문 |
|---|---|---|
| `POST /jobs` `{"file_name": str, "size_bytes": int, "include_copyright"?: bool(기본 false)}` | 201 | `{"job_id", "upload": {"url", "fields"}, "expires_in": 900}` |
| `POST /jobs` + 헤더 `Idempotency-Key`(선택, 초안 — 0020 적용 + `CREATE_IDEMPOTENCY_ENABLED=true` 전에는 헤더를 보지 않는다) | 201 / 200 | 첫 요청은 위와 같다(201). 같은 사용자·같은 키·같은 내용(정규화한 파일명·크기·저작권 여부) 재요청은 한도를 쓰지 않고 처음 작업으로 200: uploading 이면 `{"job_id", "upload", "expires_in", "replayed": true}`(같은 입력 경로의 새 양식), 제출 뒤면 `{"job_id", "display_status", "replayed": true}` — `upload`·`expires_in` 키 자체가 없다(입력을 덮어쓰지 않는다). 취소된 작업의 키도 같은 꼴(`display_status: "canceled"`) — 새 작업을 만들지 않는다, 다시 분석하려면 새 키. **배포 순서**(PM 8차 3항): ① API 스택 CORS `AllowHeaders` 에 `idempotency-key` 추가(이 템플릿) → ② 0020 적용 → ③ `CREATE_IDEMPOTENCY_ENABLED=true` + Dev 시험 → ④ 그 뒤에만 프론트 헤더 전송·실제 요청 경로 활성화. 스위치 꺼짐 = 중복 차감 방지 아님. ① 전에 브라우저가 헤더를 보내면 사전 요청 실패로 POST /jobs 전부 실패. 0020 은 `jobs` 에 고유 색인을 동시성 없이 만들고(적용 중 쓰기 잠금, 지금 크기에서는 짧음), 적용 뒤 PostgREST 스키마 캐시 갱신을 확인한 다음 ③(안 하면 RPC 오류 → 503). 알려진 한계: 업로드 중 replay 는 새 15분 업로드 양식을 주므로, 같은 시각 submit 과 겹치면 검사 뒤 입력을 덮어쓸 여지가 있다(첫 201 양식과 같은 창 — 나중에 submit 이 객체 버전을 고정). 키 보존 기한 없음, 다른 사용자의 같은 키는 무관. 제출 멱등(409 `ALREADY_SUBMITTED`)은 그대로 |
| `POST /jobs/{id}/submit` `{"genre"?: "auto"\|"G01"~"G20"}` | 202 | `{"job_id", "status": "queued"}` — `genre` = 사용자가 고른 리스크 라벨 장르(없으면 엔진 기본값 auto). `jobs.risk_genre`(0013, PM 승인 대기)에도 기록 — 예약·queued 를 이긴 요청만, 메시지 전송 전에(진·거부된 요청은 안 씀, 기록 실패 시 되돌림). 내부·sandbox submit 도 같은 본문 |
| `POST /jobs/{id}/cancel` (초안, r3.5 — 대상 DB 에 0016 이 적용돼 있어야 한다. 켜기 전에 DB 에서 확인) | 200 | **게이트웨이 경로는 API 스택 매개변수 `CustomerCancelEnabled=true` 일 때만 생긴다(기본 `false` = 경로 없음, 별도 PM 승인 뒤에만 켠다).** 고객 경로에서 취소할 수 있는 상태는 uploading·queued·running(retry_later 는 고객에게 최종 실패). `{"job_id", "status": "canceled", "was": "<이전 상태>"}` — 내부 경로는 uploading·queued·retry_later·running. 본인 작업만(남의 작업 = 404). queued·retry_later 는 열린 예약 해제, running 은 reconcile 이 다음 주기(최대 10분)에 태스크 중지, 정산은 실제 실행분. 이용권 환불 없음(PM 결정 사항) |
| `GET /jobs/{id}/files` | 200 | `{"job_id", "status", "files": [], "expires_in": 600}` — 2026-12-20 P0-01(PM A2)부터 고객 파일 없음(엔진 원본 report.pdf·md 미제공). 내부 경로는 그대로 |
| `GET /me` | 200 | 마이페이지(PM 58차): `{"beta_allowed": bool, "usage": null \| {"daily_limit", "used_today", "remaining", "resets_at"}}`. 베타 승인 전 사용자도 200(`beta_allowed: false`, `usage: null`) — 다른 고객 경로는 그대로 403. 사용자는 토큰으로만 정한다(쿼리·본문 무시). `used_today` = KST 오늘 만든 작업 수(미제출·취소·실패·부분 완료 포함, 작업 생성 한도와 같은 기준. `DAILY_FAULT_EXEMPT_MAX` 가 켜져 있으면 서버 귀책 실패를 그 수까지 뺀다), `remaining` = `max(0, daily_limit - used_today)`, `resets_at` = 다음 KST 자정(`+09:00`). 읽기만 하며 잠금이 없어 동시 요청에서는 `POST /jobs` 의 429 가 최종 판정. 조회 실패는 500(0 이나 한도 값으로 답하지 않는다). 이메일·비용·예산·내부 작업은 내지 않는다. DB 변경 없음 |
| `GET /jobs?limit=1~50(기본 20)&cursor=` | 200 | 본인 작업 목록, 최신순: `{"jobs": [{"job_id", "display_status", "input_name", "include_copyright", "created_at", "submitted_at", "finished_at", "size_bytes"}], "next_cursor": str \| null}`. `display_status` 는 `waiting_upload`·`queued`·`analyzing`·`finished`(ok·partial 모두)·`failed`·`canceled`. 다음 쪽은 `next_cursor` 를 `cursor` 로 그대로 보낸다(null 이면 끝) |
| `GET /jobs/{id}` | 200 | 고객 계약 r3.4 §2-1 작업 객체(`job_id status display_status input_name source_id include_copyright created_at submitted_at started_at finished_at size_bytes duration_sec risk_model error`). `size_bytes`(바이트, 정수)는 제출 때 서버가 잰 크기, `duration_sec`(초, 소수 가능)는 완료·부분 완료 결과의 영상 길이. 확인되지 않았거나 비정상이면 null이고 추정하지 않는다(제출 전 크기, 완료 전·옛 형식 결과의 길이는 null). `error` 는 §5 주 오류 객체(원문 아님), `source_id` 항상 null. 취소된 작업은 200 + `status`·`display_status` = `canceled`. `display_status` 값: `waiting_upload`·`queued`·`analyzing`·`done`·`done_partial`·`failed`(`retry_later` 포함)·`canceled`. `risk_model` 은 **항상 null**(ai#49: 엔진·라벨 버전은 고객에게 내보내지 않는다 — 웹 검증 때문에 키만 남긴다. 운영 기록은 `_internal/report.json`) |
| `GET /jobs/{id}/result` | 200 | `lavcca.result/v2`(r3.4 §3 의 판정 규칙 + ai#49 비노출: `engine`·`genre.code`·`hits[].label_code`·`hits[].hit_score` 없음, 항목 코드 대신 `item_id`(`item-01`~`item-15`, 번호 고정, `item-11` = 저작권 항목), `hit_id` = `hit-1`…, `hits[].evidence.reason` 은 항상 고정 안내("위험 판단은 표시된 구간과 편집 제안을 참고해 주세요.") — 모델이 쓴 판정 근거는 내보내지 않는다(PM 54차). `evidence.quote` 는 엔진이 전사문과 대조한 고객 영상의 말 인용만 내보내고, 화면 히트의 장면 묘사, 제목·설명 히트의 인용, 엔진이 전사문에서 찾지 못한 인용은 같은 고정 안내(위치 표시 `location` 은 그대로). `apps/lambdas/customer_result.py` 가 요청 시점 변환). v1 만 읽는 웹은 schema 불일치로 결과를 거부한다 — **웹(v1·v2 수용판)을 먼저 배포**. ok·partial·failed·retry_later 에서(retry_later 고객 작업은 자동 재투입이 없어 최종 실패로 보인다 — 상태 조회도 `status=failed`, r3.5 후보 M2). uploading·queued·running 은 409 `RESULT_NOT_READY`, 취소된 작업은 409 `JOB_CANCELED`, D6 미만 409 `LEGACY_RESULT`, 계약 규칙 없는 엔진 출력(R1 budget_exceeded·R4 transcript_gaps 등)은 500 `INTERNAL` |

**필수 분석이 전부 미판정인 작업과 저작권 결과(PM 54차 §3·56차 §4).** 전체 분석 실패와 저작권 검사의 성패는 별개다.

- 필수 위험 분석(A·B 축)이 전부 미판정이면 저작권 검사가 성공했더라도 작업은 **전체 분석 실패**로 답한다: `GET /jobs/{id}`·`/result` 는 `status: "failed"`, `GET /jobs` 는 `display_status: "failed"`, `/files` 는 409. 저작권 결과만 따로 제공하거나 내려받게 하지 않는다.
- 실패 결과(`status: "failed"`)의 `copyright.status` 는 **이 응답에 저작권 결과를 제공하지 않는다는 뜻이며 검사 실패를 단정하지 않는다.** 요청한 작업이면 `"failed"`, 요청하지 않았으면 `"not_requested"` 이고 `level`·`suggestion` 은 항상 null. 이 값으로 "저작권 검사 실패"를 안내하지 않는다(실패 화면은 `error` 만 쓴다).
- 실제 저작권 검사 결과와 원본 리포트는 `_internal/` 에 그대로 남는다(DB 상태·S3·정산 변경 없음). 운영 확인은 내부 원본으로 한다.
- 과거 작업은 DB 상태가 `partial` 인 채로 조회 때만 실패로 읽는다. 목록은 `partial` 행의 원본을 읽어 판단하며 확인 전체 시간 상한은 3초다 — 저장소가 느려 확인하지 못한 행은 `finished` 로 보일 수 있다(상세는 항상 `failed`). S-8 "목록은 S3 를 읽지 않는다"의 임시 예외(PM 56차 §3).
- **선택 칸 `copyright.check_status`(PM 57차 결정):** 실패 결과에만, 저작권을 요청했고 저장된 원본으로 검사 성패를 아는 경우에만 실린다. 값은 `"checked"`(검사는 유효하게 끝났고 결과는 제공하지 않음)·`"failed"`(검사 실패). 지금은 과거 `partial` 작업을 조회 때 실패로 읽는 경우에만 실리고, DB 상태가 `failed` 인 작업은 원본을 읽지 않으므로 칸이 없다. `status`·`level`·`suggestion` 과 그 허용 값은 그대로이며 이 칸을 모르는 클라이언트는 무시하면 된다.
- **선택 칸 `copyright.music_checked`(PM 62차 결정):** 저작권 검사가 끝난 결과(`status: "ok"`)에서 엔진이 음악 분석을 끈 채 검사했다고 기록한 경우에만 `false` 로 실린다. 뜻은 "영상 속 음악은 검사하지 않았다"이며, 이때 `level: "SAFE"` 를 음악까지 안전하다는 뜻으로 표시하면 안 된다. **`true` 는 보내지 않는다** — 엔진의 `music_enabled: true` 는 설정값이고 음악 분석기가 실패해도 true 라서 검사 완료의 증거가 아니다. 칸이 없으면 "모름"이다(기록이 없는 과거 결과 포함). `status`·`level`·`suggestion` 은 그대로이며 이 칸을 모르는 클라이언트는 무시하면 된다.
- **선택 칸 `copyright.music_check`(PM 110차 U-5 채택, 미배포):** `{"scope": "done"|"no_audio"|"off"|"failed"|"unknown"}`. 저작권을 요청한 결과에만 실린다. `done` 은 엔진이 음악 검사를 끝냈다고 적었고 저작권 검사도 유효할 때만이며 "음악이 안전하다"는 뜻이 아니다. `no_audio` 는 검사할 소리가 없음, `off` 는 꺼 둠·설정 없음, `failed` 는 켰지만 끝내지 못함, `unknown` 은 기록 없음(옛 엔진)이거나 저작권 검사 전체가 실패함. 칸이 없거나 모르는 값이면 화면은 `unknown` 으로 읽는다. `music_checked` 는 그대로 두며, 둘이 어긋나면 완료로 읽지 않는다.
  - 음악 검사가 `off`·`failed` 이면 저작권 항목의 `item_scopes` 와 `check_summary.scope` 는 `partial` 이고 완료 문장을 싣지 않는다(PM 110차 U-1c). 저작권 등급과 위험 구간은 그대로다.
- **음악 검사와 종합 저작권(PM 96차 3절, 후보 — 미배포):** 음악을 검사하지 못한 결과의 `level: "SAFE"` 는 화면만 본 등급이다. 종합 저작권 SAFE 나 검사 완료의 근거로 쓰지 않는다.
  - 꺼 둠·설정 없음(`music_enabled: false`, `music_check.status: disabled·not_configured`): `level` 은 호환용으로 남고 `music_checked: false`, `check_summary.scope: "partial"`, `not_covered` 에 음악 줄과 문장이 실린다. 80차의 "요청하신 검사를 완료했습니다"는 이 경우 쓰지 않는다.
  - 켰는데 마치지 못함(그 밖의 상태, `incomplete: true`): `SAFE` 대신 `copyright.status: "failed"`, `level: null`. 찾은 위험 등급은 그대로 준다.
  - 검사할 소리가 없음(`not_applicable`): 못 한 검사가 아니다. 화면이 있는 파일이면 그대로 둔다.
  - 음악 기록이 아예 없는 옛 결과: 등급은 그대로, `check_summary.scope` 는 `unknown`.
- **기록용 C 항목이 미완료인 결과(PM 104차, 후보 — 미배포):** C01·C02 의 보류나 판정 불가는 A·B 항목과 축의 등급·상태를 바꾸지 않는다. C 항목은 `level: null`, 작업 상태는 `partial`, 다른 미완료가 없으면 오류는 `REFERENCE_INCOMPLETE` 다. Tier2·교정 단계가 함께 멈춰도 엔진이 A·B 축을 마쳤다고 적었으면(`risk_scoring.axes.*.incomplete` = false) 같다. 까닭을 모르는 partial 은 전처럼 모든 SAFE 를 거둔다. 한도 차감·면제는 바뀌지 않는다. 저장된 옛 결과도 다시 열면 이 규칙으로 보인다(원본은 그대로).
- **A·B 항목 하나가 판정 불가이고 Tier2 응답도 유실된 결과(PM 105차, 후보 — 미배포):** 그 항목만 `level: null` 로 두고, 검사를 마친 다른 항목과 축은 Tier2 유실이 없는 결과와 같게 준다. 엔진의 축 기록(`risk_scoring.axes.*.incomplete_items`)이 고객 결과에서 판정 불가로 둔 항목만 가리킬 때만이다. 기록이 없거나 다른 항목을 가리키면 전처럼 모든 SAFE 를 거둔다. 작업 상태는 `partial`, 한도 차감·면제는 바뀌지 않는다.
- **마친 축과 한도(PM 106차, 후보 — 미배포):** Tier2 응답이 유실되고 축 하나가 통째로 실패한 결과(`meta.natam_failed_axes`)도 엔진이 마쳤다고 적은 축의 판정은 그대로 준다. 실패한 축은 전처럼 미완료다. 한도: Tier2 응답만 유실되고 확인된 A·B 위험을 준 결과에 기록용 C 의 미완료만 겹치면 **차감**이다(104·105차까지는 면제). 화면 일부 미검사, 확인된 전사 누락, 저작권 검사 실패, 필수 항목 미완료, 엔진 축 기록 없음이 하나라도 있으면 전처럼 면제한다. 저장된 결과와 원장은 바꾸지 않는다. 면제 여부는 작업을 만들 때마다 그날 끝난 작업으로 다시 세므로, 면제를 켠 환경에서는 한국 날짜가 바뀌는 때에 배포한다(이미 면제된 작업을 뒤늦게 세지 않게).
- **하루 한도의 판단 순서(PM12200 2.7절, 후보 — 미배포):** ① 이미 승인된 면제 조건(서버 귀책 전체 실패, 응답 유실) → ② 약속한 필수 검사(A·B 축과 그 항목의 화면·장르 판정)를 끝냈나 → ③ 유효한 A·B 결과를 고객이 받았나 → ④ 기록용(C)·선택 검사(교정, 사건 개요, 유효한 A·B 히트가 있을 때의 Tier2)만 실패했나 → ⑤ 차감 또는 면제. ②·③의 실패는 ④와 예산 한도 도달이 덮어쓰지 못한다. 면제는 그날 작업 수에서 한 번 빼고 세는 것이라 까닭이 여럿이어도 한 번이고, 하루 상한 `DAILY_FAULT_EXEMPT_MAX` 안에서만 뺀다. 공급자 비용·예약·정산 원장은 이 판단과 따로이며 바꾸지 않는다. **Tier2 가 필수인 때:** 유효한 A·B 히트가 0건일 때만 엔진(`risk_labels.withhold_unmatched_tier2`)이 Tier2 답으로 SAFE 를 거둘지 정한다. 1건이라도 있으면 쓰지 않는다. 까닭 기록 없이 보류된 Tier2 문장(예: 요청 형식 오류 400)은 필수 실패인지 알 수 없어 면제하지 않는다.
- **필수 Tier2 실패와 필수 전사 누락(PM12300 4~6절, PM12400 4~7절, 후보 — 미배포. 위 규칙과 다르면 이 줄이 앞선다):**
  - 엔진 선택 칸(없으면 옛 엔진): `two_tier.adjudicated[].fail_cause` = `request_invalid`·`auth`·`provider`·`budget`·`lost`·`cut`·`damaged`·`not_sent`·`input`·`undecided`(답은 왔지만 모델이 판정하지 못함)·`unknown`(모르는 값은 `unknown`으로 읽음). `risk_scoring.tier2_hold.required` = 끝내지 못한 필수 문장이 있음(위 까닭이 있는 문장, 문장 상한을 넘어 묻지 못한 고심각도 문장). 위험을 찾았다는 것만으로 거짓이 되지 않는다(PM12400 7절). 무엇이 필수인지는 엔진이 정하고 API 는 이 값을 그대로 믿는다. 문장 번호(`required_segments`)는 고객에게 내보내지 않는다. 옛 엔진 결과는 `hold_reason`·`llm_result_unknown`·`llm_answer_unusable`·고정 실패 문구로 읽고, 판정하지 못한 문장만 남았으면 `undecided`로 읽는다. 옛 결과에서 문장 상한을 넘은 문장이 필수였는지는 알 수 없어 지금처럼 안내만 붙인다.
  - 등급: 필수 Tier2 를 끝내지 못하면 말로 본 A·B 항목의 SAFE 를 거둔다(`level: null`, `undetermined`, 웹 문구 "판정 불가"). 엔진이 거두지 않은 결과는 API 가 읽을 때 같은 모양으로 거둔다(저장 원본은 그대로). 찾은 위험, 화면만 본 항목, B03 은 바꾸지 않는다. `required`가 거짓이면(상한을 넘은 가벼운 문장만 남음 등) 아무 등급도 바꾸지 않는다. 옛 엔진 결과는 A·B 위험이 하나라도 있으면 보강으로 읽는다.
  - 한도: 필수 Tier2 미완료는 위험을 찾았어도 면제(`required`가 참이면). 선택 Tier2 만 남았으면 차감. 근거 있는 `input` 만 차감한다(HTTP 코드로 고객 책임을 짐작하지 않는다). `unknown` 은 차감하지 않고 서버 로그 "한도 확인 필요"에 작업 번호만 남긴다. 전사 호출 실패·잘림·미전송(`transcript_truncated`, 의심 `neighbor_heard` 제외)은 위험을 찾았어도 면제. 누락 의심(`transcript_skipped`), 파일 손상(`audio_unreadable`), 교정 실패, 시간 오차는 전처럼 이것만으로 면제하지 않는다.
  - 실패 이유 코드와 원시 오류는 고객 응답에 넣지 않는다.
- **전사 누락 때 엔진이 SAFE 를 거둔 항목(PM 105차, 후보 — 미배포):** `status: CHECKED`, `level: UNKNOWN`, `judged_level: SAFE` 이고 `transcript_gaps` 가 있을 때만 받는다. 고객 결과는 옛 형식(`level: SAFE`)과 같은 `transcript_incomplete` 다. 워커도 이 항목을 유효 판정으로 센다. **배포 순서:** 이 형식을 모르는 API 는 결과를 거부하고, 모르는 워커는 유효 판정이 없다고 보아 작업을 실패로 끝낼 수 있다. API 와 워커가 엔진보다 먼저이거나 함께 나가야 한다. `cause: file_cut`(파일이 끊겨 뒤에 말이 있었는지 모름)은 고객 결과에서는 전사 누락과 같고, 한도 판단에서는 누락 의심처럼 차감·면제를 바꾸지 않는다.
- **선택 칸 `screen_coverage`(PM 71차 결정, 후보 — 미배포):** `{"scope": "full"|"partial"|"none"|"no_screen", "message": "<고객 문구>"}`. 화면을 어디까지 확인했는지 알린다. 엔진 기록(`meta.screen_coverage`)이 있고 화면 분석 상태와 맞을 때만 실린다.
- **화면을 일부만 본 결과(PM 103차, 후보 — 미배포):** 화면으로만 보는 라벨을 물은 항목만 `check_status: "undetermined"`, `check_reason: "visual_incomplete"` 이고 `level` 은 확인된 위험이면 그대로, 아니면 `null` 이다(SAFE 를 내지 않는다). 그 항목의 `check_summary.item_scopes` 는 `partial`. 그 항목이 있는 축은 `incomplete` 이고 확인된 위험이 없으면 `level: null`, 작업 상태는 `partial`. 말·자막으로 끝낸 다른 항목과 저작권은 그대로다. 일일 한도의 차감·면제는 화면을 다 본 결과와 같다.
  - 엔진 기록: `scan_scope.frames = {"status": "partial", "reason": "screen_not_read"}` 와 항목의 `visual_unchecked = {"reason": "screen_not_read", "labels": [...]}`(등급은 SAFE 대신 `UNKNOWN`). 이 표시가 없는 예전 결과는 `meta.screen_coverage.scope: "partial"` 과 물어본 라벨로 같은 규칙을 쓴다.
  - **배포 순서:** 이 표시를 모르는 백엔드는 결과를 거부한다. 백엔드가 엔진보다 먼저 나가야 한다.
  - **`no_screen`(PM 87차 4·5절, 후보 — 미배포)** = 원래 화면이 없는 파일. 엔진이 파일 정보로 확인해 적었을 때만이다. 문구: "이 파일에는 화면이 없어 말소리만 확인했습니다. 화면에 관한 검사는 결과에 포함되지 않습니다." 화면 추출 실패·일부 실패·영상 손상·기록 없음에는 쓰지 않는다. 말소리를 다 확인하지 못했으면 `undecided_notes` 등 기존 안내가 따로 붙는다.
  - 화면이 없는 파일의 저작권은 음악으로만 볼 수 있다. 등급이 `SAFE` 인데 음악 검사를 끝냈다는 엔진 기록(`music_check`)이 없으면 저작권 검사 실패로 답한다: `copyright.status: "failed"`, `level: null`, 저작권 항목 `failed`·`copyright_failed`. 찾은 위험 등급은 그대로 준다. 이 때문에 부분 분석이 된 작업은 일일 한도에서 차감한다.
  - **칸이 없으면 모른다는 뜻이다.** 옛 결과, 기록이 어긋난 결과에는 없다. 클라이언트는 문구를 지어내지 않고 아무것도 표시하지 않는다.
  - 클라이언트는 `message` 를 그대로 보여 준다. `scope` 는 표시 방식(안내·주의)을 고를 때만 쓴다. `full` 도 모든 장면을 봤다는 뜻이 아니다.
  - 등급·상태·`coverage`·`error` 와 독립이다. 이 칸 때문에 다른 값이 바뀌지 않는다. 저작권 검사의 화면 표본은 포함하지 않는다.
- **저작권 검사 정상 종료 + 저작권 항목 판정 불가(#195, PM 64·65차):** 엔진이 저작권 항목에 "이미지 검색을 끝내지 못했다"(`risk_scoring.items.B03.search_incomplete: true`)고 기록하면, 새 칸이나 새 값 없이 **기존 값의 다음 조합**으로 답한다.
  - `copyright` 는 그대로다: `status: "ok"`, `level` 은 찾은 등급(`CARE`·`ALERT`·`DANGER`), `suggestion` 포함.
  - `items[]` 의 저작권 항목만 `check_status: "undetermined"`, `check_reason: "undetermined"`, `needs_review: true` 이고, 그 항목의 `level` 은 `copyright.level` 과 **같다.**
  - 전체 결과는 부분 분석이다: `status: "partial"`, `error.code: "ANALYSIS_INCOMPLETE"`, `coverage.incomplete_items` 에 저작권 항목이 들어간다.
  - **`SAFE` 로는 내보내지 않는다.** 검색을 끝내지 못했는데 등급이 `SAFE` 이거나 두 등급이 다르면 서버가 변환을 거부하고(고객 결과로 만들지 않는다) `GET /jobs/{id}/result` 는 500 `INTERNAL` 로 답한다(고객에게는 결과 조회 실패). 검색을 못 끝낸 원인은 고객에게 알리지 않는다.
  - 검색을 끝내지 못했고 찾은 것도 없으면 엔진은 저작권 요약에 `SAFE` 를 남기고 B03 을 `NOT_CHECKED`·`copyright_failed` 로 적는다. 서버는 이것을 저작권 검사 실패로 답한다: `copyright.status: "failed"`, `level: null`, 저작권 항목 `failed`·`copyright_failed`. 위험 분석 결과는 그대로 준다.
  - 뜻은 "찾은 위험은 있으나 검색을 끝내지 못했다"이다. 클라이언트는 이 조합을 "저작권 검사 완료"로만 표시하면 안 되고, 표시 문구는 서버가 주지 않는다(고객 문구는 PM 승인 대상).
  - `copyright.music_checked` 와는 **서로 독립이다.** 음악 분석을 껐는지와 이미지 검색을 끝냈는지는 다른 사실이라, 이 조합에서도 `music_checked: false` 가 실리거나 칸이 없을 수 있다. 한쪽으로 다른 쪽을 추정하지 않는다.
  - 기존 API 경로·칸·허용값은 바뀌지 않는다. 다만 `copyright.status` 가 `"ok"` 이면 저작권 항목이 `"checked"` 여야 한다고 검증하는 클라이언트는 이 결과 전체를 거부한다(프론트 `57000b5`·`d4cc997` 이 그렇다).
  - **발생 조건과 배포 순서:** 엔진 v2.4.2 는 `search_incomplete` 를 기록하지 않아 이 조합이 나오지 않는다(12/28 E2E 후보에는 해당 없음). 이 값을 기록하는 엔진을 배포하기 전에 ① 이 조합을 받는 프론트 수정 ② 고객 문구 PM 승인 ③ 이 계약 문서 갱신 ④ 독립 검수 ⑤ 호환 프론트의 선행 배포가 끝나야 한다. 되돌릴 때는 엔진을 먼저, 프론트를 나중에 되돌린다.

**낮은 위험 안내 `low_notes`(PM 74차 3절, 문장 PM 75차 확정):** 등급이 SAFE 인 위험을 등급과 따로 알리는 선택 칸. `[{item_id, kind, message, occurrences}]`, `kind` = `confirmed`(직접 근거) · `check`(간접 근거 또는 사람 확인 필요 — 확정 위험이 아니다).
엔진 `risk_scoring.low_notes`(`item`, `kind`, `occurrences`)가 있을 때만 낸다. v2.4.2 결과는 그대로다. 점수·등급·검사 상태·`needs_review`는 바꾸지 않는다. 형식이 틀리면 칸만 빼지 않고 변환을 거부한다(위험이 말없이 사라지지 않게). 배포는 프론트 → 백엔드 → 엔진.

**교정 기록(N-004, PM12000 16절, 내부 전용, 후보 — 미배포):** 엔진 `meta` 의 칸이다. 고객 결과에 내보내지 않고 등급·한도에도 쓰지 않는다.
- `refine_failed_segments`(교정하지 못해 원문으로 분석한 구간 수)와 `refine_failed_budget` 의 뜻은 그대로다. 백엔드는 이 둘만 읽는다.
- `refine_failed_causes` = `{call_failed, unusable_reply, not_sent, unknown}` 의 구간 수. 합은 `refine_failed_segments` 와 같다. `unknown` 은 이 칸이 없던 때의 저장본이다.
- `refine_attempted_segments` = 이번 실행에서 교정 요청을 보낸 구간 수. `refine_unanswered_segments` = 답은 왔지만 그 구간만 빠진 수(실패 수에 넣지 않는다).
- `correction_rejected_segments` = 의미가 달라져 교정을 쓰지 않은 구간. 전사 누락은 `transcript_gaps` 다. `total_segments` 는 시도한 수가 아니므로 실패율의 분모로 쓰지 않는다. 경고 임계값은 미정이다.

**판정 규칙 버전 `risk-labels/v2.5.0`(PM12000 6절, 후보 — 미배포):** 결과 형식은 v2.4.2 와 같고 같은 규칙으로 읽는다. 저장된 v2.3.9·v2.4.2 결과는 그대로다. 이 이름을 모르는 API 는 결과를 거절하므로 API 가 엔진보다 먼저 나가야 한다.

**파일 때문에 알릴 것 `input_notes`(PM11900 7·8절 확정 문장, 후보 — 미배포):** 해당할 때만 내는 선택 칸. `[{kind, message}]`. `damage_check` = "파일의 일부 검사 상태를 확인하지 못했습니다. 검사하지 못한 구간이 안전하다는 뜻은 아닙니다." · `audio_tracks` = "여러 음성 트랙 중 한 개의 트랙을 분석했습니다. 나머지 음성 트랙은 검사 결과에 포함되지 않습니다." 엔진 `risk_scoring.input_notes` 에서 아는 값만 옮긴다. 다 들었다고 할 수 없으면(엔진 `speech_unverified`) SAFE 를 내지 않고 항목은 `undetermined`·`transcript_incomplete` 다. 찾은 위험은 그대로이고, 이 까닭만으로 하루 한도를 면제하지 않는다. 트랙 번호·개수·언어는 내보내지 않는다. 이 칸을 모르는 웹은 무시하면 된다.

**일부 미판정 안내 `undecided_notes`(PM 77차 5절, 문장 PM 76차 확정):** 말이나 화면의 일부를 판정하지 못했을 때만 내는 선택 칸. `[{kind, message}]`, `kind` = `speech_failed` · `speech` · `screen`, 종류마다 최대 1건. `speech_failed`(PM 89차 2절, 후보 — 미배포) = 말 판정이 모두 실패함. 이때 `speech` 는 오지 않는다. 화면에서 확인한 위험·등급은 `partial` 로 남고 하루 횟수는 차감한다.
`speech` = 판정 못 한 축, 판정 불가 항목, 보류하거나 형식이 깨져 버린 말·제목·설명 답, 전사 못 한 구간. `screen` = 보류하거나 형식이 깨져 버린 화면 답, 화면 모델이 판정 불가로 적은 항목. 조건은 엔진 PDF·MD의 신호 줄과 같다. 화면을 통째로 못 본 경우는 내지 않는다(항목의 `visual_incomplete`, `screen_coverage`). **`status` 가 `ok` 여도 올 수 있다.** 등급·검사 상태·히트는 바꾸지 않는다. 칸이 없다고 "모두 판정함"이라고 쓰지 않는다. 배포는 프론트 → 백엔드, 엔진 배포는 필요 없다.

**맨 위 문장용 요약 `check_summary`(PM 79차 2절 채택):** ok·partial 결과에 실린다. `{"scope", "all_checked", "not_covered", "risk_found"}`. 등급·상태·다른 칸은 바꾸지 않는다.

| 상태 | 읽는 법 |
|---|---|
| 요청된 검사 완료 | `scope: "complete"` |
| 일부 검사 완료 | `scope: "partial"` — 보지 못한 곳이 있음(화면 일부·없음, 전사 누락, 실패 항목, 저작권 이미지 검색·음악 검사 미완료, 무엇을 못 봤는지 모름) |
| 판정 불가 | `scope: "undecided"` — 보기는 했지만 일부를 판정하지 못함. 보지 못한 곳도 있으면 `partial` |
| 검사 실패 | `status: "failed"` (이 칸 없음) |
| 정책상 제공하지 않는 검사 | `not_covered` 의 `reason: "not_provided"` — `check` 는 `music`, `media`(소리·썸네일 등 보지 않는 매체, PM 83차), `items`(제외 항목은 `coverage.excluded_items`) |
| 고객이 요청하지 않은 검사 | `not_covered` 의 `{"check": "copyright", "reason": "not_requested"}` |
| 장르에 적용하지 않는 검사(PM 110차 U-7, 미배포) | `not_covered` 의 `{"check": "genre", "reason": "not_applicable", "message"}`. 다른 빈 곳이 있어도 함께 실린다. 그것 말고 빈 곳이 없는 항목의 `item_scopes` 줄은 `{"scope": "partial", "not_applicable_only": true}` 이고 화면은 SAFE 를 붙이지 않는다. 이 사유만으로 `scope` 를 내리지 않는다. 근거는 엔진의 `out_of_set_labels` 뿐이며 기록이 없는 옛 결과에는 없다. 공통 필수 라벨의 누락은 제외가 아니라 `required_missing` 이다 |
| 검사 범위를 알 수 없음 | `scope: "unknown"`, 또는 이 칸이 없음(옛 API) |

- **"모두 검사를 마쳤습니다"는 `all_checked: true` 일 때만 쓴다.** 음악 검사가 꺼진 결과, 저작권을 요청하지 않은 결과, 범위를 모르는 옛 결과는 모두 `false` 다.
- `risk_found` 는 A·B 항목에 주의 이상 등급이 있는지다. `false` 는 `scope` 와 함께 읽는다. 모르는 `scope` 값은 `unknown` 으로 본다.
- `message`(선택, PM 80차): 요청된 검사는 마쳤지만 제공하지 않거나 요청하지 않은 검사가 있을 때만 있다. 받은 글자 그대로 쓴다. 없으면 완료 문장을 만들지 않는다.
- `not_covered` 의 `music` 줄에는 음악 안내 문장 `message` 가 붙는다. 저작권 등급이 `SAFE` 이고 이 줄이 있으면 등급을 "화면 SAFE · 음악 미검사"로 적는다.

- 공통 필수 라벨 13개(PM 80차)를 물었는지는 엔진이 항목마다 남기는 `checked_labels`·`unchecked_labels` 로 확인한다(엔진에 새 칸을 요구하지 않는다). 묻지 않은 라벨이 있으면 `scope` 는 `partial`, 기록이 없으면 `unknown` 이다. 항목 등급과 결과 `status` 는 바꾸지 않는다(이미 나간 결과와의 호환). 라벨 코드는 고객에게 내지 않는다.

**항목을 어디까지 봤는지 `check_summary.item_scopes`(선택, PM 82차 채택, 미배포):** `[{"item_id", "scope", "message"}]`, 항목 15개. `message` 는 그 항목의 고정 문장(PM 82차, `full`·`partial` 은 84차 확정) — 클라이언트는 그대로 보여 준다. `SAFE` 를 안전으로 보여도 되는지는 아래 표를 따른다. `items[]` 의 모양과 등급·`check_status` 는 바꾸지 않는다. 줄이 없거나 모르는 값이면 `unknown` 으로 읽는다.

| `scope` | 뜻 | `level: "SAFE"` 를 "안전"으로 보여도 되는가 |
|---|---|---|
| `full` | 제공하는 필수 검사를 모두 봄. 제공하지 않는 매체의 라벨은 남을 수 있다(PM 83차) | 예. `not_covered` 의 `media` 를 함께 알린다 |
| `partial` | 제공하는 검사 중 보지 못한 것이 있음(화면 일부·없음, 음악 검사 미완료, 남은 라벨의 까닭을 확인할 수 없음) | 확인한 범위에서만 |
| `required_missing` | 꼭 물어야 할 라벨을 묻지 않음 | **아니오** |
| `undecided` | 봤지만 판정하지 못했거나 보류한 답이 있음 | 해당 없음(등급이 없거나 찾은 위험만 있음) |
| `none` | 보지 않음(요청 안 함·실패·미지원). 이유는 `check_reason` | 해당 없음 |
| `unknown` | 물었는지, 어디까지 봤는지 기록이 없음(옛 결과) | **아니오** |

- 항목의 `check_status: "partially_checked"`·`check_reason: "media_not_supported"` 는 그대로 온다. **항목이 끝났는지는 `item_scopes` 로 읽는다.** 남은 라벨이 제공하지 않는 매체 때문인지는 엔진의 매체별 기록(`scan_scope`)으로 말과 화면을 실제로 본 것이 확인될 때만 인정한다.
- 남은 라벨이 없는 항목도 `scan_scope` 의 말·화면 기록을 확인한다(화면 없는 파일은 말만): 기록이 없거나 깨졌으면 `unknown`, 일부·실패·미검사면 `partial`. 다른 축의 판정만 실패한 기록(`failed_axes`)은 그 축에만 적용한다. 맨 위 `scope` 도 같이 바뀐다.
- 화면이 없는 소리 파일(`screen_coverage.scope: "no_screen"`)은 화면만 보는 필수 라벨이 남아도 `full` 이 될 수 있다. 엔진이 이런 파일을 `visual.status: "no_frames"` 로 적어도 화면을 못 본 실패로 보지 않으므로 그 이유로 판정 불가가 되지 않는다(PM 85차). 화면 분석 실패·꺼짐·기록 없음은 해당하지 않는다. 제목·설명을 받지 못해 적용 가능한 필수 라벨을 못 봤으면 `partial` 이다(PM 84차).
- **소리 파일의 SAFE(PM 87차 4절, 후보 — 미배포).** 적용되는 필수 라벨 = 공통 필수 라벨 가운데 화면만 보는 것(지금 A03L07·A03L08)을 뺀 나머지. 개수를 고정하지 않고 두 목록에서 계산한다. 장르 라벨 세트가 묻지 않았거나, 물었지만 못 봤거나, 판정 불가·기록 없음이면 그 항목은 `level: null`·`check_status: "undetermined"` 이고 그 축도 SAFE 가 아니다(CARE 이상 등급과 히트는 남는다). 까닭은 `item_scopes` 에 `required_missing`·`partial`·`undecided`·`unknown` 으로 남는다. 화면이 있는 영상의 등급 규칙은 바뀌지 않는다.
- **소리 파일의 저작권 안내 `copyright.message`(선택, PM 89차 4절, 후보 — 미배포).** 저작권 검사를 요청했고 음악 검사를 끝냈다는 기록이 없어 `status: "failed"` 일 때만 온다. 음악을 검사하지 않았으면(꺼짐·키 없음) "이 파일에는 화면이 없고 음악 검사도 수행하지 않아 …", 하다가 못 끝냈거나 했는지 기록이 없으면 "이 파일에는 화면이 없으며 음악 검사를 완료하지 못했습니다. …". 받은 글자 그대로 저작권 칸에 한 번 쓰고, 같은 뜻의 일반 실패 문장은 함께 쓰지 않는다. 작업 상태는 `partial` 이고 하루 횟수 정책은 바뀌지 않는다.
- 그런 항목이 있으면 `not_covered` 에 `{"check": "media", "reason": "not_provided"}` 가 붙고 `all_checked` 는 `false` 다. 안내 문장은 `check_summary.message` 를 쓴다. `scope: "full"` 인데 `check_status` 가 `partially_checked` 인 항목의 상태 표시는 "검사 완료 (지원하지 않는 검사 제외)"(PM 84차)다.
- 맨 위 `scope` 가 `complete` 면 모든 항목은 `full` 이거나 `none`(요청하지 않음·제공하지 않음)이다.

**키워드 확인 범위 `keyword_check`(선택, PM 83·84차 문구, 미배포):** `{"scope", "message"}`. 다 확인한 기록이 있을 때만 칸이 없다. `message` 는 받은 글자 그대로 한 번 쓴다(보조 문구가 이미 들어 있다).

| `scope` | 뜻(엔진 기록 `rule_scan`) | `check_summary.scope` |
|---|---|---|
| `failed` | 키워드 규칙이 없어 검사하지 못함(`rules`) | `partial` |
| `language` | 말이 대부분 한국어가 아니라고 엔진이 적음(`language`)이고 `rules` 가 없을 때. 화면 글자도 못 봤으면 `also` 에 그 사유가 함께 온다(PM 102차 3절 21항). 말 일부 누락은 `undecided_notes` 가 알린다. 문장은 엔진 PDF·MD와 같다(PM 101차 2절 7항) | `partial` |
| `screen_unread` | 화면 글자를 한 장면도 읽지 못함(읽은 장면 수가 0으로 적혀 있을 때만) | `partial` |
| `screen_partial` | 화면 글자를 일부 장면에서만 읽음(읽은 장면이 1장 이상). 문장은 엔진 PDF·MD와 같다 | `partial` |
| `partial` | 그 밖에 말이나 화면 글자의 일부를 못 봄. 화면 글자를 못 읽었는데 읽은 장면 수 기록이 없는 경우 포함 | `partial` |
| `unknown` | 기록이 없는 옛 결과(v2.4.2 포함)이거나 형식이 틀림 | 다른 미완료가 없으면 `unknown`(`complete` 가 되지 않는다) |

**`also`(선택, PM 102차, 후보 — 미배포):** `[{"scope": "screen_unread"|"screen_partial"|"partial", "message"}]`. `scope` 가 `language` 이고 화면 글자도 못 봤을 때만 있다. 웹은 위 문장 다음에 이 `message` 를 이어 쓴다. 같은 주의 문장이 두 번 나오지 않도록 뺀 문장이다. 이 칸을 모르는 웹은 외국어 사유만 보여 준다.

장면 수로 짐작하지 않는다. 화면이 없는 소리 파일에는 화면 글자를 이유로 붙지 않는다. 등급·히트·`item_scopes` 는 바꾸지 않는다. **배포 순서: 이 칸과 여섯 값을 아는 웹 → API.** 모르는 `scope` 를 받은 웹은 다른 문장을 지어내지 말고 받은 `message` 를 쓴다. 칸이 아예 없는 응답은 새 서버의 "다 확인함"과 이 칸을 모르는 옛 서버를 가를 수 없으므로, 칸이 없다고 "모두 확인함"이라고 쓰지 않는다.

**횟수·시각·근거 안내 `check_notes`(선택, PM 80차. `evidence_missing` 은 PM 89차 2절, 후보 — 미배포: 등급은 그대로인데 판정 근거 칸 일부가 빔):** `[{"item_id", "kind": "count_unknown"|"time_unknown"|"evidence_missing", "message", "occurrences"}]`. 해당이 있을 때만 있고 등급·히트는 바꾸지 않는다. `message` 를 그대로 쓴다. 시각을 모르는 위치는 `start_sec`·`end_sec`·`location` 이 모두 `null` 이다.

오류 본문은 항상 `{"error": "<사람용 문장>", "code": "<코드>"}`. 웹은 `code` 로 분기한다(문장은 바뀔 수 있다).

| HTTP | code | 언제 | 재시도 |
|---|---|---|---|
| 400 | `INVALID_LIMIT` · `INVALID_CURSOR` | `GET /jobs`(고객 목록, r3.5 후보 S-8): limit 가 1~50 정수가 아님 · cursor 형식이 다름 |
| 400 | `INVALID_JSON` · `UNSUPPORTED_FILE` · `INVALID_SIZE` · `INVALID_OPTION` · `INVALID_GENRE` | 요청 형식(`INVALID_OPTION`: `include_copyright` 가 bool 아님 — `"false"`·`0`·`null` 도 거부, 또는 베타에서 고객이 `true` 를 보냄(만들기·제출 모두. `CUSTOMER_COPYRIGHT_ENABLED="true"` 일 때만 허용) / `INVALID_GENRE`: submit `genre` 가 `auto`·`G01`~`G20` 아님) | 고쳐서 |
| 400 | `INVALID_IDEMPOTENCY_KEY` | `POST /jobs`: `Idempotency-Key` 가 영문·숫자·`-`·`_` 8~64자가 아님(스위치 켠 뒤에만). 고객 문구 "요청을 확인할 수 없습니다. 접수 상태를 확인해 주세요."(PM 10차) | 고치지 않고 접수 상태 확인 — 새 키 자동 재요청 금지 |
| 400 | `UPLOAD_MISSING` · `UPLOAD_MISMATCH` | 업로드 없음 / 크기·Content-Type 이 요청과 다름 | 다시 업로드 |
| 400 | `VIDEO_TOO_LONG` | 제출: 업로드된 MP4·MOV·M4A 의 실제 길이(mvhd)가 lane 상한(공용 `MAX_VIDEO_SEC` 1800, Sandbox `SANDBOX_MAX_VIDEO_SEC` 900)+1초 초과(4g). 예약·큐 전이라 비용 0, 상태는 uploading 그대로. 다른 형식·읽기 실패는 막지 않고 워커가 엔진 전에 다시 잰다 | 잘라서 새 작업 |
| 401 | `UNAUTHENTICATED` | 토큰 없음·만료·위조 | 재로그인 |
| 403 | `BETA_NOT_ALLOWED` | 로그인은 됐지만 베타 승인 사용자가 아님 — Supabase Auth `app_metadata.lavcca_beta` 가 `true`(불리언)가 아님(P0-02, 2026-12-20 PM A4·R7). `app_metadata` 는 service_role 만 쓴다(부여·회수 PM). 요청마다 현재 값을 읽어 회수가 다음 호출부터 적용. 모든 고객 경로(`/internal/*` 제외), 경로 판정 전 | PM 승인 후 |
| 404 | `JOB_NOT_FOUND` · `ROUTE_NOT_FOUND` | 없는 작업 **또는 남의 작업**(존재를 알리지 않음) / 없는 경로 | 아니오 |
| 409 | `ALREADY_SUBMITTED` · `RESULT_NOT_READY` | 이미 제출(제출 응답을 못 받고 다시 보낸 경우도 이 답 — 접수된 것으로 보고 상태를 조회한다) / 아직 결과 없음(문구에 작업 상태값을 넣지 않는다. 실패한 작업의 `/files` 는 "결과 파일이 없습니다.") | 상태 확인 후 |
| 409 | `LEGACY_RESULT` | `GET /jobs/{id}/result`: 결과 생성 기준이 risk-labels v2.3.9 미만(정수 비교) 또는 위험 라벨 이전 리포트. 지원 버전은 v2.3.9·v2.4.2 두 판뿐(목록) — 그 밖의 판(v2.3.10·v2.4.0·v2.4.1·v2.4.3·v2.5.0 …)과 형식이 깨진 버전은 이 코드가 아니라 500(상태 조회는 `display_status=failed`·`ANALYSIS_FAILED`). v2.4.2 결과에는 화면 히트(`occurrences[].location="frame"`)와 화면 미검사 항목(`undetermined`/`visual_incomplete`, 문구는 프론트엔드)이 있다 — r3.5 후보 N-1·N-3 | 없음(재분석을 권하지 않는다. 보존 기간 확정 전에는 보존을 약속하지 않는다 — L-6) |
| 409 | `JOB_CANCELED` | `GET /jobs/{id}/result`·`/files`(고객): 취소된 작업 — 결과가 없고 다시 조회해도 생기지 않는다(r3.5 후보 M3, PM 2026-12-21). `RESULT_NOT_READY` 와 구분 |
| 409 | `IDEMPOTENCY_KEY_REUSED` | `POST /jobs`: 같은 키가 이 사용자의 다른 내용 요청에 이미 쓰였다(작업·한도 변화 없음). 고객 문구 "이전 요청과 내용이 달라 접수할 수 없습니다. 이전 요청의 상태를 확인해 주세요."(PM 10차) | 이전 요청 상태 확인 — 새 키 자동 재요청 금지(사용자가 다시 요청할 때만 새 키) |
| 409 | `NOT_CANCELABLE` · `STATE_CHANGED` | 취소: 이미 끝난 작업(ok·partial·failed·canceled) / 그 사이 상태가 바뀜(워커 완료·실행 시작) | 상태 확인 후 다시 |
| 429 | `DAILY_LIMIT` | 사용자당 하루 `DAILY_JOB_LIMIT`(기본 5, KST 자정 기준). `DAILY_FAULT_EXEMPT_MAX` 가 있으면(0019 적용 뒤) 서버 기록으로 확인되는 시스템 귀책 실패만 그 수까지 세지 않는다: `retry_later` 로 끝난 작업, 오류 앞머리 목록(`SYSTEM_FAULT_PREFIXES`, 허용되지 않은 서버 설정값으로 시작하지 못한 `서버 설정 오류`(PM12100 4.4절, 후보 — 미배포. 고객에게는 `ANALYSIS_FAILED` 문구만), 실행 전 거부 전부와 ECS 기록으로 증명된 분석 전 기동 실패 `태스크 기동 실패`, 실행 중 한도 도달로 전체가 실패한 `LLM_BUDGET_EXCEEDED: `(PM12200 2.3절, 후보 — 미배포) 포함 — `exit=None` 만으로는 아니다), 끝났지만 고객 결과로 변환할 수 없거나 결과 원본이 영구히 없는(NoSuchKey)·깨진 작업(한도에 걸렸을 때만 판정), 시스템 원인으로 생긴 부분 분석(판단 순서는 아래 "하루 한도의 판단 순서") — 저작권 검사만 시스템 원인으로 못 끝냄(PM 70차. 유효한 A·B 판정이 하나라도 있으면 센다 — PM 92차), 필수 A·B 판정(A·B 축, 그 항목의 화면·장르 판정)을 서버 쪽 실패로 못 끝낸 항목이 있음(PM12100 4.2·4.3절, PM12200 2절, 후보 — 미배포. 답을 못 받음, 깨짐·잘림, 호출 실패, 예산 거절. 다른 축에서 위험을 찾았어도 면제하고 그 위험의 등급·근거는 그대로 준다. 이름 없는·모르는 항목의 판정 불가로 필수 항목이 빠진 것 포함. 엔진이 항목에 적은 `evaluation_failed`·`budget_exceeded` 나 `meta.llm_result_unknown`·`meta.llm_answer_unusable` = `[{stage: tier2|risk, axis, cause: cut|damaged}]` 로만 안다. 답 일부가 깨졌어도 필수 항목을 다 판정했거나 기록이 없으면 이 까닭으로 면제하지 않는다. 예산 한도 도달이 겹쳐도 면제한다), Tier2 답을 잃었거나 깨졌거나 예산이 거절했고 유효한 A·B 위험도 없음(PM12000 8절, PM12200 2.2절), 소리 파일에서 기록용 C 의 답을 잃어 A·B 등급까지 거둠(PM12200 2.5절), 필수 분석의 공급자 응답 유실(PM 71차. 전체 실패는 PM 72차부터 오류 앞머리 목록에 들어간다. 한도 도달이나 저작권 입력·횟수 문제가 섞이면 센다. 필수 A·B 를 마쳤고 기록용 C 의 답만 잃거나 깨진 결과는 위험이 없어도 센다 — PM12100 4.1절. C 는 SAFE 로 표시하지 않는다. Tier2 응답만 잃었고 필수 A·B 판정을 마쳐 확인한 위험을 준 결과도 센다: 유효한 A·B 히트가 있으면 엔진이 Tier2 답을 A·B 판정에 쓰지 않기 때문이다 — PM 96차, PM12200 2.2절), 그리고 시스템 원인으로 유효한 A·B 위험 판정이 하나도 없는 부분 분석(PM 83·86차. 판정하지 못한 항목 모두에 시스템 실패 기록 — 항목의 판정 실패, 실패한 축, 장르 분류 실패, 화면 판정 실패, 전사 응답 잘림 — 이 있어야 한다. 입력 문제, 모델의 판정 불가, 원인 기록 없음이 하나라도 섞이면 센다. 유효 = CARE 이상 등급이나 실제로 본 SAFE. 저작권 등급만 나온 결과도 빼는 후보다(PM 84차)). 면제는 횟수만 뺀다 — 실제 비용·원장·작업 이력은 그대로이고 자동 재시도하지 않는다. 원인 불명·비정상 종료·고객 귀책·취소·그 밖의 부분 분석(필수 판정은 끝났고 선택 호출만 예산으로 멈춘 것 포함)·원본 일시 조회 실패(권한 오류 AccessDenied 포함 — Dev 에서 실제 응답 확인 필요)는 센다. 재요청을 권하는 실패 문구(`REPORT_MISSING`·`UPLOAD_FAILED`·`QUEUE_TIMEOUT`)는 이 조건을 그대로 적는다(L-4) | 내일 |
| 500 | `INTERNAL` | 예상 못 한 오류(본문에 내부 정보 없음, 로그에 예외 종류만) | 잠시 후 |
| 402 | `BUDGET_EXCEEDED` | 제출: 이번 달(KST) 버킷·풀·프로그램 예산 초과(0011). 고객은 베타 전 $0 이라 지금은 항상 402. 상태는 uploading 그대로 | 다음 달 또는 PM |
| 423 | `BUDGET_HOLD` | 제출: 정산 초과(예약 × 1.2)·정산 누락 반복으로 버킷·프로그램 보류(0011) | PM 확인 후 |
| 503 | `AUTH_UNAVAILABLE` · `UPSTREAM_UNAVAILABLE` | Supabase Auth 장애(401 과 구분) / Supabase 데이터 API 오류, Supabase Auth 요청 제한(429 — 401 로 답하지 않는다) / `GET /jobs/{id}`·`GET /jobs/{id}/result`에서 결과 원본을 잠시 읽지 못함(원본이 없거나 깨진 것은 지금처럼 상태 200 + `failed`, 결과 500) | 잠시 후 |
| 503 | `HALTED` · `BUDGET_UNAVAILABLE` | 제출: 긴급 중단(control_flags halt) / 예산 확인 불가(RPC 오류·0011 미적용·파라미터·버킷 대응 없음). 큐에 넣지 않음 | PM·잠시 후 |

### 1-1. 내부 팀원 API (`/internal/v1/*` — `me` 는 2026-12-07 배포, 나머지는 Phase 2 미배포)

인증: Supabase 토큰이 아니라 **AWS SigV4**(IAM Identity Center 임시 자격증명, 서비스 `execute-api`). API GW 라우트 `AuthorizationType: AWS_IAM`
(`GET /internal/v1/me` + `ANY /internal/v1/{proxy+}`). 신원은 서명자 ARN 에서만 정한다(`apps/lambdas/internal_auth.py`).
요청 헤더·본문·쿼리의 사용자명·owner 는 무시한다. **모든 경로**에서 신원 확인 뒤 소유권(`jobs.owner_principal` = 서명자)을 본다.
업로드 키는 고객과 같은 `uploads/{id}/video.{확장자}`(원래 이름은 `input_name` 에만, PM11900 12절 후보 — 미배포)(dispatcher·워커 검사 그대로), 작업 생성은 `lavcca_create_internal_job`(0010, 1인 하루 3건·KST).

| 요청 | 성공 | 본문 |
|---|---|---|
| `GET /internal/v1/me` | 200 | `{"principal_id", "sso_username", "permission_set", "role": "admin"\|"member"}` |
| `POST /internal/v1/jobs` (고객 `POST /jobs` 와 같은 본문) | 201 | `{"job_id", "upload": {"url", "fields"}, "expires_in": 900}` |
| `GET /internal/v1/jobs` · `?all=1`(관리자) | 200 | `{"jobs": [작업]}` 최근 50, 관리자 전체는 `owner_principal` 포함·고객 작업 제외 |
| `GET /internal/v1/jobs/{id}` | 200 | 작업 = `{"job_id", "status", "input_name", "include_copyright", "created_at", "submitted_at", "started_at", "finished_at", "error"}` |
| `POST /internal/v1/jobs/{id}/submit` | 202 | `{"job_id", "status": "queued"}` — **`QUEUE_MAPPING_ENABLED`·`INTERNAL_SUBMIT_ENABLED` 둘 다 `true` 일 때만** |
| `GET /internal/v1/jobs/{id}/files` | 200 | `{"job_id", "status", "files": [...], "expires_in": 600}` — `report.pdf`·`report.md`·`_internal/report.json` 중 실제로 있는 것만. PDF 생성만 실패하면 작업 상태는 그대로이고 `report.pdf`가 빠진다(`job_result.json`의 `pdf_ok=false`, 자동 재생성 없음) |
| `GET /internal/v1/budget` · `?all=1`(관리자) | 200 | 0011 `lavcca_budget_status` 그대로: `{"month", "halt", "program_hold", "program": {"cap_usd", "used_usd"}, "buckets": [{"bucket", "pool", "limit_usd", "used_usd", "open_reserved_usd", "hold"}]}` — 본인 버킷 1개, 관리자는 전체. 503 `BUDGET_UNAVAILABLE` |

| HTTP | code | 언제 |
|---|---|---|
| 403 | (API GW) | 서명 없음·틀림·`execute-api:Invoke` 권한 없음 — Lambda 까지 오지 않음 |
| 401 | `IAM_AUTH_REQUIRED` | Lambda 에 AWS_IAM 문맥 없음(설정 오류 방어) |
| 403 | `NOT_SSO_PRINCIPAL` · `WRONG_ACCOUNT` · `IDENTITY_MISMATCH` | SSO 역할이 아님(이름만 비슷한 역할·`/aws-reserved/sso.amazonaws.com/` 경로 밖·RoleId 불일치 포함) / 다른 계정 / ARN·userId 세션 불일치 |
| 403 | `PRINCIPAL_NOT_ALLOWED` | 미등록·비활성·허용 안 된 Permission Set(구분해 알려 주지 않음) |
| 403 | `SUBMIT_DISABLED` | 내부 제출 꺼짐(큐 매핑 Disabled 또는 PM 스위치 `InternalSubmitEnabled` false). DB·S3·큐를 건드리지 않는다 — Phase 5 전 승인 안 된 제출 차단 |
| 403 | `ADMIN_REQUIRED` | 관리자 아닌 팀원의 `?all=1` |
| 403 | `SANDBOX_NOT_ALLOWED` | `/internal/v1/sandbox/jobs` 생성 — `sandbox_principals`(0012)에 없거나 꺼진 팀원 |
| 400 · 409 · 429 | 고객 표와 같은 코드 | 형식·업로드·상태 / `DAILY_LIMIT` = 1인 하루 3건(PM 포함) |
| 402 · 423 · 503 | `BUDGET_EXCEEDED` · `BUDGET_HOLD` · `HALTED` · `BUDGET_UNAVAILABLE` | 제출 예산 거부(고객 표와 같음). 버킷: PM $10 · AI 개발 $25 · 데이터 $20(KST 월) |
| 404 | `JOB_NOT_FOUND` · `ROUTE_NOT_FOUND` | 없는 작업·**남의 작업·고객 작업** / 정의되지 않은 경로·메서드(인증 뒤. 인증 전에는 401·403) |
| 503 | `UPSTREAM_UNAVAILABLE` | Supabase 조회 오류(허용으로 넘어가지 않음) |
| 503 | `IAM_UNAVAILABLE` | SSO 역할 확인(`iam:GetRole`) 일시 오류(쓰로틀 등). 허용으로 넘어가지 않음 |

### 1-2. 실패 분류 (4d, 고객 계약 r3.5 개정안 초안 — PM 확정 전)

`GET /internal/v1/jobs/{id}` 의 `failure`(고객 결과 API 에도 같은 칸을 둘 안). `jobs.error` 문구를 읽을 때 나누므로 DB·기존 오류 형식은 그대로(호환). 끝나지 않았거나 ok 면 `null`.

| `failure.code` | category | 다시 시도 | 판정 근거(jobs) | 고객 문구 |
|---|---|---|---|---|
| `INVALID_INPUT` | user_input | 아니오 | failed + `VIDEO_UNREADABLE:`(길이가 안 적힌 정상 WebM 은 워커가 다시 싸서 검사한다, 후보 — 미배포) | 영상을 읽을 수 없습니다. 다른 파일로 다시 올려 주세요. |
| `VIDEO_TOO_LONG` | user_input | 아니오 | failed + `VIDEO_TOO_LONG:`(워커) — 제출 단계는 HTTP 400 같은 코드 | 영상이 지원 길이를 넘습니다. 잘라서 다시 올려 주세요. |
| `NO_SPEECH` | unanalyzable_input | 아니오 | failed + `NoSpeechError:`(엔진 ai #27: 전사 0구간) — C-1 PM 승인 2026-12-18 | 영상에서 분석 가능한 음성을 확인하지 못했습니다. 음성 또는 대화가 포함된 영상을 다시 제출해 주세요. 음성이 없다는 이유로 분석하지 못한 것이며, 영상에 시각적 위험이 없다는 뜻은 아닙니다. |
| `NO_AUDIO` | unanalyzable_input | 아니오 | failed + `NoAudioError:`(엔진 ai #27: 오디오 트랙 없음, LLM 호출 전) — C-1 | 영상에 오디오 트랙이 없어 현재 음성 기반 분석을 수행할 수 없습니다. 음성이 없다는 이유로 분석하지 못한 것이며, 영상에 시각적 위험이 없다는 뜻은 아닙니다. |
| `INFRA_TRANSIENT` | infra_transient | 예 | retry_later(모델 외) 또는 failed + 워커 시작 실패·태스크 중지·태스크 없음·재투입 실패·대기열·S3 업로드 실패·실행 시간 초과 | 일시적인 서버 문제로 분석하지 못했습니다. 잠시 후 다시 시도해 주세요. |
| `MODEL_TRANSIENT` | model_transient | 예 | retry_later + Gemini·429 | AI 모델이 일시적으로 혼잡합니다. 잠시 후 다시 시도해 주세요. |
| `BUDGET` | budget | 아니오 | failed + `BUDGET_*`·`HALTED`(실행 전 거부). 제출 단계는 HTTP 402·423·503 | 분석 예산이 부족해 실행하지 않았습니다. 관리자에게 문의해 주세요. |
| `LLM_BUDGET_EXCEEDED` | budget | 아니오(자동 재실행 금지) | partial·failed + `LLM_BUDGET_EXCEEDED:`(워커, 엔진 v2.3.5 실행 중 Proxy 403). 유효 판정 있으면 partial, 필수 판정 전부 실패면 failed. 미판정 축 = NOT_CHECKED·사유 `budget_exceeded`(UNKNOWN, SAFE 아님), Tier2 = `hold_reason=budget_exceeded` | 분석 예산 한도에 도달해 판정하지 못한 항목이 있습니다. 판정되지 않은 항목은 안전으로 보지 마세요. 자동으로 다시 실행하지 않습니다. |
| `SYSTEM_FAILURE` | system_permanent | 아니오 | 그 밖의 failed(모르는 문구 포함 — 안전한 쪽) | 분석 중 오류가 발생했습니다. 고객센터로 문의해 주세요. |
| `PARTIAL_JUDGMENT` | partial | 아니오 | partial | 일부 항목을 판정하지 못했습니다. 판정되지 않은 항목은 안전으로 보지 마세요. |
| `PARTIAL_RECORD_ONLY` | partial | 아니오 | partial + `PARTIAL_RECORD_ONLY:`(워커 C-12: 빈 축이 모두 기록 전용, 축 판정 실패 없음, 저작권 실패 아님). 상태·등급은 그대로, 축별 완전성은 `job_result.quality.axis_completeness` | 최종 등급 항목은 모두 판정했습니다. 기록용 항목 일부는 판정하지 못했습니다. 판정되지 않은 항목은 안전으로 보지 마세요. |
| `LLM_RESULT_UNKNOWN` | system_transient_billed | 아니오(자동 재실행 없음 · 재제출은 새 분석) | failed + `LLM_RESULT_UNKNOWN:`(워커 R-4e, backend #144) — C-11. partial + 같은 앞머리는 `PARTIAL_JUDGMENT` 문구 끝에 "일부 항목은 AI 응답을 확인하지 못해 판정하지 않았습니다." | AI 분석 서버의 응답을 확인하지 못해 분석을 끝내지 못했습니다. 같은 영상을 다시 제출할 수 있으며, 이 경우 분석이 처음부터 다시 진행됩니다. |
| `CANCELED` | canceled | 아니오 | canceled(0016) | 취소한 작업입니다. |

C-11·C-12(PM 승인 2026-12-18 11차): DB·이용권·등급 계산 변경 없음. `quality.axis_completeness = {축: {complete, record_only, incomplete_items}}` 는 엔진 결과(`risk_scoring.axes`, 옛 형식 `natam_risk.axes`)를 옮긴 것(엔진 변경 불필요), 축 정보 없는 옛 결과는 `{}` → 기존 partial 문구. `LLM_RESULT_UNKNOWN:` 앞머리는 #144 병합 뒤부터 생긴다.

NO_SPEECH·NO_AUDIO: 리포트를 만들지 않음(미검사를 SAFE 로 표시하지 않음). 정산은 다른 종료와 같음(Fargate 실측 + 그때까지의 LLM + Vision 고정, 내부 원장). 이용권 차감·환불은 새로 정하지 않음 — 아래 r3.5 미결 항목 그대로.

r3.5 에서 정할 것: 고객 결과 JSON 의 위치(`failure` 객체), D6 `LEGACY_RESULT` 와 분석 전 실패(R35-2), 이용권 차감·환불(취소·인프라 실패).

## 2. SQS 작업 메시지 v1 (`apps/lambdas/jobmsg.py`)

`{"v": 1, "job_id", "input_key": "<UPLOAD_PREFIX><job_id>/<파일명>", "include_copyright": bool, "defers"?: int≥0, "genre"?: "auto"|"G01"~"G20"}`
- 만드는 곳: api `submit`, dispatcher 지연 재전송·reconcile 재투입(`jobs.risk_genre`). 읽는 곳: dispatcher → 워커 `--genre`. 비밀·토큰·사용자 ID 없음.
- `genre` 는 선택 필드(없으면 워커가 `--genre` 를 안 넘기고 엔진 기본값). dispatcher 는 claim 한 행의 `risk_genre` 를 기준으로 워커에 넘긴다(메시지와 다르면 행 — reconcile 재투입과 같은 값). 옛 dispatcher 는 모르는 필드로 거부하므로 **배포 순서: 0013 마이그레이션 → 엔진(ai-engine.ref)·워커 이미지(공용·Sandbox) → Lambda 코드 묶음(공용 스택, Sandbox 스택) → 웹 UI**. Lambda 4개는 코드 묶음 하나라 dispatcher·api 가 함께 바뀐다 — 클라이언트가 genre 를 보내기 시작하는 웹 UI 를 맨 뒤에 둔다.
- `v` 는 **정수** 1 만(`true`·`1.0`·`"1"` 거부), `job_id` 는 `[A-Za-z0-9_-]{1,64}` 전체 일치(끝 줄바꿈 거부). `defers` 없는 v1 메시지도 읽는다.
- 다른 버전·모르는 필드·형식 오류 → 거부 → `batchItemFailures` → 재시도 후 **DLQ**(예전 코드는 JSON 아니면 조용히 버렸다).
- 버전 올리기: dispatcher 가 v1·v2 를 함께 읽게 먼저 배포 → api 를 v2 로 → v1 이 큐에서 사라진 뒤 v1 읽기 제거.

## 3. 중복 실행 방지·멱등성

| 상황 | 처리 |
|---|---|
| 제출 버튼 두 번 | `uploading→queued` 조건부 갱신 — 큐에는 한 번(두 번째 409) |
| 큐 전송 실패 | `queued→uploading` 으로 되돌림(500) — 아무도 안 가져가는 queued 작업이 남지 않음, 다시 제출 가능 |
| SQS 중복 전달·지연 재전송과 원본이 함께 | dispatcher 가 RunTask **전에** `queued→running`(started_at) 조건부 갱신으로 잡는다. 못 잡으면 태스크 없이 메시지만 지움 |
| 이미 실행·끝난 작업의 메시지 | 같은 규칙으로 무시(상태 그대로) |
| RunTask 가 확실히 실패(`failures` 응답, 4xx 거부) | `running→queued` 되돌림 후 재시도 |
| RunTask 결과를 모름(응답 시간 초과·5xx·연결 끊김) | **재시도하지 않는다** — `running` 유지, 메시지 삭제. 떴으면 그 워커 1개, 태스크가 없으면 reconcile 이 10분 뒤 `failed`(뜨지 않았음을 입증할 수 없다 — 자동 재투입 없음, PM 61차). (재시도 + RunTask 전 `startedBy` 확인은 ECS 조회 지연에 뚫려 이중 실행 — 2026-12-02 장애 주입으로 재현) |

고착 재조정(`dispatcher.reconcile`, 10분 일정, 장애 주입 테스트 `tests/test_fault_injection.py`):
- 잡은 뒤 RunTask 전에 Lambda 가 죽어 `running` 인데 **이 작업의 태스크(`startedBy=job-<id>`)가 없고** 10분이 지났으면 → 한 번 `queued` 로 되돌려 메시지를 다시 넣는다(`jobs.error` 에 표시). 또 그러면 `failed`(무한 반복 없음).
- dispatcher 는 RunTask 직전에 `jobs.error` 에 `디스패치: 태스크 시작 요청함`을 남긴다. 이 표시가 있는데 태스크가 없으면 이미 돌았을 수 있다 → 다시 넣지 않고 `failed`(`디스패치 중단(태스크 없음)`, PM 61차 3절). **배포할 때:** 표시 없이 실행 중이던 작업은 전처럼 1회 재투입될 수 있으므로 `running` 0건에서 배포한다.
- RunTask 가 태스크를 돌려주면 같은 칸을 `디스패치: 태스크 시작 요청함 <태스크 번호>`로 바꾼다. reconcile 은 시작 뒤 600초가 지난 작업의 그 태스크를 `DescribeTasks` 로 묻고, **지금 시도의 태스크가 STOPPED 라는 답일 때만** 종료 이벤트와 같은 처리(`task_stopped`)를 한다. 안 보임·조회 실패·권한 없음·다른 시도는 `CLAIM_GRACE_SEC` 규칙 그대로다. 쓰려면 reconcile 역할에 그 클러스터로 한정한 `ecs:DescribeTasks` 가 필요하다(템플릿에는 아직 없음, 별도 승인).
- 태스크가 살아 있는데 `running` 이 2시간을 넘으면(워커 제한 3600초 + 유예 300초보다 길게) → `StopTask` → task_stopped 가 `failed`. 워커가 SIGTERM 을 처리하면 `failed` 로 끝난다(엔진 시작 전이면 `retry_later`).
- 2시간을 넘었는데 태스크가 없으면(중지 이벤트 유실 등) → 재투입하지 않고 `failed`(시간 초과 작업을 다시 돌리지 않는다).
- `queued` 가 제출(`submitted_at`) 후 6시간을 넘으면(메시지 유실) → `failed`. 모든 갱신은 상태 + `started_at` 조건부라 dispatcher·워커와 겹쳐도 한쪽만 바뀐다.

## 4. ECS 동시 실행·자원 상한

- dispatcher 예약 동시성 **1** + SQS 배치 1 → 판단이 경쟁하지 않는다. 떠 있는 워커 수가 `MAX_RUNNING` 이상이면 `DEFER_SECONDS` 뒤로 미룸.
  떠 있는 수 = max(ECS `ListTasks` family·`desiredStatus=RUNNING`(PROVISIONING·PENDING·RUNNING 포함), `jobs.status=running` 행 수).
  ECS 조회는 최종 일관성이라 방금 띄운 태스크가 안 보일 수 있다 — RunTask 전에 잡는 DB 수가 그 틈을 막는다.
- `MAX_RUNNING` 은 **1~4** 만 허용(코드 상한 `MAX_RUNNING_CAP`), 벗어나면 배치 전체를 거부(fail closed, 아무것도 안 띄움).
- 태스크 자원(배포 템플릿): 4 vCPU / 16 GB / 임시 40 GiB, 워커 제한 시간 3600초(+ 300초 유예 후 강제 종료).
- 비용 상한(서울 온디맨드 약 $0.276/태스크·시간): 동시 4개 ≈ **$1.10/시간**, 작업 1건 최대 ≈ $0.30. Fargate vCPU 할당량 30(10/22) 안.
- 실환경 검증(승인 후): 메시지 3개를 `MAX_RUNNING=2` 로 넣어 동시에 2개만 RUNNING, 3번째는 지연 재전송되는지 CloudWatch 로 확인.

## 5. 상태 전이·재시도·DLQ

`jobs.status`: uploading → queued → running → ok | partial | failed | retry_later. 람다의 조건부 갱신(테스트 `ALLOWED` 와 같음):

| 주체 | 이전 → 다음 |
|---|---|
| api | uploading→queued(0011 `lavcca_budget_submit` 안에서 예약과 함께), queued→uploading(큐 실패 — 이 되돌림이 실제로 일어났을 때만 예약 해제) |
| dispatcher | queued→running(잡기, 새 `attempt_id` — 자리가 나면 메시지 작업이 아니라 **가장 오래 기다린 queued**(submitted_at 순, 선택 `MAX_RUNNING_PER_OWNER` 상한에 걸린 소유자는 건너뜀)), running→queued(RunTask 확실한 실패), running→failed(마지막 수신 실패) — 둘 다 자기가 잡은 시도일 때만, queued→retry_later(지연 한도 `MAX_DEFERS`, 기본 = `QUEUED_MAX_SEC`/2 ÷ `DEFER_SECONDS` = 90회 ≈ 3시간. 미룸 × DEFER ≥ QUEUED_MAX_SEC 이면 설정 오류로 배치 거부) |
| task_stopped | **현재 시도의** running→failed(이벤트 커맨드의 `--attempt-id` = `jobs.attempt_id` 일 때만, 없거나 형식이 틀리면 무시) |
| reconcile | running→queued(태스크 없음, 1회), running→failed(두 번째 또는 실행 시간 초과 후 태스크 없음), queued→failed(제출 후 6시간), **retry_later→queued**(끝난 지 `RETRY_LATER_DELAY_SEC` 600초 뒤, 태스크를 띄운 횟수 = cost_ledger bind 행 ≤ `RETRY_LATER_MAX` 1 일 때만. 새 실행은 prepare_run 이 새 예약 — 작업당 예약 5개 상한. submitted_at 은 처음 제출 그대로라 6시간 전체 한도 유지) — 태스크가 살아 있는 시간 초과는 StopTask 로 task_stopped 에 맡김 |
| 워커 | **현재 시도의** running→ok·partial·failed·retry_later(`id + status=running + attempt_id` 조건, 0행이면 소유권 잃음 → 공개 안 함·0 아닌 종료). 로컬 수동 실행(시도 없음)만 조건 없이 |

비용 원장(0011, 상세 `docs/COST_CONTROL_RUNBOOK.md`): 제출 = 예약(reserve) → dispatcher 가 RunTask 직전 `prepare_run`(중단·보류·한도 재확인) →
RunTask 성공·결과 불명이면 `bind`(이후 해제 불가) → task_stopped 가 모든 종료에서 `settle`(Fargate 실측 초 + LLM 추정 + Vision 고정) →
reconcile 이 10분마다 `sweep`(뜬 적 없는 예약 해제, 정산 누락은 예약액 전액 정산). 열린 예약은 사용액에 전액 들어가므로 정산이 늦거나 빠져도 한도를 넘지 못한다.

큐 설정(템플릿에 넣을 값): 본 큐 `VisibilityTimeout` = dispatcher 제한 시간(30초)의 6배 = **180초**, `RedrivePolicy maxReceiveCount` = **3**
(= `MAX_RECEIVES`), DLQ 보관 14일. 마지막 수신에서 실패하면 jobs=failed 로 남기고 DLQ 로 — 사용자는 "실패"를 본다.
RunTask 가 자리 부족·호출 제한으로 거부되면 시도로 세지 않고 `DEFER_SECONDS` 뒤로 미룬다(N-047). 끝은 미룸 한도(`MAX_DEFERS` → retry_later)와 `QUEUED_MAX_SEC` 이 정한다. 간격은 120초 고정이다(PM13200, 점점 늘리지 않는다). 한도가 끝난 고객에게는 `QUEUE_TIMEOUT` "대기 시간이 초과되었습니다."만 보이고 재요청을 권하지 않는다(`retryable: false`). 일일 한도 면제 규칙은 그대로다.
사용자 취소(0016 뒤): API 가 uploading·queued·retry_later·running → canceled(이전 상태 조건부, 본인 작업만). reconcile 이 최근(RUNNING_MAX_SEC 안) 취소된 작업의 살아 있는 태스크를 StopTask(사유 `lavcca: 사용자 취소`), task_stopped 가 실제 실행분을 정산하고 canceled 는 그대로 둔다. 워커는 최종 기록이 0행이면 같은 시도의 canceled 행에 `llm_cost_usd` 만 남긴다(결과 비공개).
관리자 재처리(`dispatcher.redrive`, 배포 형태는 PM 승인 후): failed → queued, 승인 기록 필수·기본 dry run·5건·작업당 실행 2회 미만, 이전 오류는 error 에 보존, submitted_at 새로, 새 실행은 새 예약(예산 경로 그대로). DLQ 메시지는 지우지 않는다.

배포 형태(2026-12-18 PR, 배포는 PM 승인 후): Lambda `lavcca-dev-redrive`(핸들러 `dispatcher.redrive`) — 트리거·리소스 정책 없음(`lambda:InvokeFunction` 권한 있는 관리자만 직접 호출), 역할 `LavccaRedriveLambdaRole` = 작업 큐 SendMessage·Supabase 비밀 읽기·자기 로그만(ECS·S3 없음), 감사 로그 90일, 예약 동시 실행 없음(계정 할당량 보존). **R-D4**: error 가 `LLM_RESULT_UNKNOWN`·`태스크 중지`·`디스패치 중단(태스크 없음)`·`실행 시간 초과`·`제한 시간` 으로 시작하는 작업(엔진이 돌았을 수 있음)은 `"allow_unknown_result": true`(불리언)를 함께 줘야만 재처리 — 재처리는 분석 전체를 새로 과금한다.
`retry_later` 재투입: reconcile 이 위 조건으로 1회(기본). **`RETRY_LATER_SINCE`(스택 파라미터 `RetryLaterSince`, 배포 시각) 뒤에 제출된 작업만** — 비면 꺼짐, 배포 전 작업은 재실행하지 않는다. 넘으면 retry_later 로 남고 알람(lavcca-retry-later)으로 사람이 본다.

## 6. S3 업로드 경로·소유권·접근

- 키: 고객 작업은 `uploads/{job_id}/video.{확장자}` — job_id 는 서버가 만드는 무작위 32자. 원래 파일 이름은 `input_name` 에만 있고 경로·로그에는 넣지 않는다(PM 148차, 후보 — 미배포). 내부 팀원·Sandbox 작업도 새로 만드는 것은 `video.{확장자}` 이다(PM11900 12절, 후보 — 미배포). 이미 있는 객체와 DB 기록은 옛 이름 그대로 두고 그대로 읽는다.
- presigned POST(15분): **키 고정**, `content-length-range 1..MAX_UPLOAD_MB`, **Content-Type 고정**(확장자별, 예 `.mov`→`video/quicktime`).
- 제출 때 `head_object` 로 크기·Content-Type 을 다시 확인(조건 없이 올라온 객체 거부). 내용 검사는 워커(ffprobe).
- 소유권: `jobs.user_id` 로만 판단. 남의 작업은 404. 결과 다운로드는 `ai-output/{job_id}/report.pdf|md` 만(`_internal/` 제외), 10분 링크.
- 버킷: 퍼블릭 차단 4종, 업로드 30일 삭제. CORS 는 웹 도메인 확정 뒤 그 도메인의 `POST` 만(지금은 없음).

## 7. Lambda·ECS·Supabase 인증 경계

| 주체 | AWS 권한(정책 파일) | Supabase |
|---|---|---|
| API Lambda | `uploads/*` 서명·확인, `ai-output/*` 읽기·목록, 큐 SendMessage — ECS·IAM 없음 | 사용자 토큰 검증(`/auth/v1/user`, publishable 키), 서버 쓰기는 secret 키 |
| dispatcher Lambda | `lavcca-worker:*` RunTask(클러스터 조건), ListTasks(조건), 워커 역할 2개 PassRole(ecs-tasks 만), 큐 — S3 없음 | secret 키로 jobs 조건부 갱신 |
| ECS 워커 | 태스크 역할(업로드 읽기·결과 쓰기·Transcribe), 실행 역할(시크릿 1개) | 시크릿 `lavcca/dev/worker` 의 secret 키(Secrets 로만, Environment 평문 금지) |
| 웹 | 없음 | publishable 키 + RLS(자기 jobs 만) |
| 내부 팀원(CLI) | 본인 SSO 세션 + Permission Set 의 `execute-api:Invoke`(`…/internal/v1/*`) 만 | 없음 — API Lambda 가 secret 키로 `internal_principals` 조회 |

secret 키는 서버(Lambda 환경·Secrets Manager)에만 둔다. 응답·SQS 메시지·로그에 넣지 않는다(테스트).

## 검증 기록 — API·SQS 실행 계약 안정화 (2026-12-02)

감사 범위: `api.py`·`dispatcher.py`·`jobmsg.py`(main `15d86fc`)와 기존 테스트. 기존 구현이 맞는 부분은 바꾸지 않았다.
테스트: `apps/lambdas/tests/test_api_sqs_stability.py`(신규) — 수정 전 12건 실패로 결함 재현, 수정 후 전부 통과.

| # | 결함(재현) | 영향 | 수정 |
|---|---|---|---|
| D1 | `JOB_ID_RE`·`JOB_PATH_RE` 가 `$` 라 끝 줄바꿈 통과(`"j1\n"`) | 형식이 틀린 job_id 가 메시지·`task_stopped`·경로 검증을 통과 | `\Z` 로 전체 일치 |
| D2 | 메시지 `v` 가 `true`·`1.0` 이어도 통과(`True == 1`) | 스키마 버전 판정이 형을 안 봄 | 정수 1 만 |
| D3 | `include_copyright: "false"` → `bool("false")` = **true** | 사용자가 끈 저작권 검사가 켜진 채 실행(비용·시간) | bool 아니면 400 `INVALID_OPTION`(새 코드) |
| D4 | RunTask 가 예외를 냈지만 ECS 는 태스크를 띄운 경우, 재시도가 **두 번째 워커**를 띄움(장애 주입으로 재현: started=2) | 같은 작업 이중 실행·이중 비용 | RunTask 전에 `startedBy=job-<id>` 태스크 확인(권한은 기존 ListTasks, IAM 변경 없음) |

추가로 기계 검증한 것(수정 없음 — 원래 맞음):
- 오류 코드 표 = `api.py` 의 `_err(...)` = 이 문서 §1 (서로 어긋나면 테스트 실패).
- 비정상 상태 거부: `uploading` 아닌 6개 상태에서 submit → 409(큐·상태 변경 없음), `ok·partial` 아닌 5개 상태에서 files → 409,
  `task_stopped` 는 `uploading`·끝난 상태 4개를 바꾸지 않음, 형식이 틀린 job_id 는 무시.
- v1 호환: `defers` 없는 메시지 읽기, 다른 버전·모르는 필드 거부(기존).

남은 위험(코드 밖·이번 범위 아님):
- 일일 한도는 count 후 insert 라 동시 요청이 함께 한도를 넘는다(격리 DB 동시 20건 → 20건 생성). → 0005 초안 `lavcca_create_job`(`docs/SUPABASE_DB_CONTRACT_0005.md`, dev 미적용).
- `queued` 6시간 초과 판정이 `created_at` 기준 — 만든 뒤 6시간 넘어 제출하면 곧바로 failed 될 수 있음. → 0005 초안 `jobs.submitted_at`(같은 문서).
- D4 의 확인은 ListTasks 의 최종 일관성에 기대므로, RunTask 직후 같은 메시지가 즉시 재전달되면(가시성 제한 180초 안) 이론상 남는다.

## 검증 기록 — ECS·SQS 실행 안전성 (2026-12-02, 기준 main `10b7c54`)

방법: 장애 주입 시뮬레이터(`tests/test_fault_injection.py` — SQS 가시성·수신 횟수·DLQ, ECS 조회 지연·PENDING, jobs)에
ECS API 문서의 규칙을 더하고(ListTasks `startedBy` 는 유일한 필터, `desiredStatus` 기본 RUNNING, 최종 일관성) 실제 dispatcher 코드를 돌렸다.
새 테스트 `tests/test_ecs_sqs_safety.py`. 수정 전 main 코드로 21건 실패(D1 이 대부분을 가림), D1 만 고친 상태에서 D2~D4 4건 실패 → 수정 후 전부 통과.

| # | 결함(재현) | 원인 | 수정 |
|---|---|---|---|
| D1 | 작업별 태스크 조회 `ListTasks(startedBy=…, desiredStatus=RUNNING)` — ECS 문서상 `startedBy` 는 **유일한 필터**여야 함 → InvalidParameterException. 문서 규칙을 지키는 가짜로 **기존 테스트 12건이 실패**: 모든 작업이 RunTask 직전에 실패(3회 뒤 failed), reconcile 은 매번 예외(실행 시간 초과 중지·고착 복구 모두 정지) | PR #50 의 RunTask 전 확인과 reconcile 이 같은 함수 사용. 기존 가짜가 필터 규칙을 몰라 통과 | `desiredStatus` 제거(기본값 RUNNING 이라 결과 동일) + 가짜 2종이 규칙 강제 |
| D2 | RunTask 응답 시간 초과(태스크는 뜸) + ECS 조회 지연 → SQS 재시도가 태스크를 못 보고 **같은 작업 워커 2개** | 결과를 모르는 실패도 `queued` 로 되돌려 재시도 | 결과 불명(HTTP 4xx 아닌 예외)은 `LaunchUnknown` → `running` 유지·재시도 없음, 안 떴으면 reconcile 이 10분 뒤 1회 재투입. 확실한 실패(`failures`, 4xx)는 기존대로 재시도·DLQ |
| D3 | 새 태스크가 ListTasks 에 30초 늦게 보이고 메시지가 1초 간격으로 오면 **동시 6개(상한 2)** | 상한 판단이 ECS 조회 하나에만 의존 | `running_count = max(ECS 수, jobs running 수)` — DB 는 RunTask 전에 잡으므로 즉시 반영. 권한 추가 없음(같은 Supabase 키) |
| D4 | 실행 시간 상한(2시간)으로 StopTask 한 작업의 중지 이벤트가 유실되면 다음 reconcile 이 **재투입해 다시 2시간 실행** | "태스크 없음 → 1회 재투입" 이 실행 시간을 안 봄 | 시간 상한을 넘은 `running` 에 태스크가 없으면 `failed`("실행 시간 초과(태스크 없음)") |

RunTask `clientToken`(멱등 토큰)은 쓰지 않았다: 같은 토큰 재시도는 원래 응답을 돌려주므로(ECS 문서, TTL 최대 24시간) 용량 부족 같은 일시 실패가 재시도마다 그대로 반복된다.

기존에 맞았고 이번에 테스트로 더 확인한 것: PENDING 태스크도 상한에 듦, `MAX_DEFERS` 초과 → `retry_later`(태스크·DLQ 없음), 미루기 재전송 실패 → 원본 DLQ(유실 아님) + 제출 후 6시간에 failed,
재투입 메시지와 원래 메시지 재전달이 겹쳐도 태스크 1개, 4xx 거부 → 재시도 후 failed + DLQ, **템플릿 환경변수만으로 dispatcher·reconciler·task_stopped 가 설정 오류 없이 동작**(템플릿 파싱 테스트).

### 검증 수준 구분

| 항목 | 코드·시뮬레이터 | 실제 AWS |
|---|---|---|
| ListTasks 필터 규칙(D1) | 문서 규칙을 가짜에 넣어 검증 | **미검증** — 실제로 거부되는지 dev 에서 `ListTasks` 1회(읽기 전용)로 확인 필요 |
| ECS 조회 지연(D2·D3) | 지연을 주입(30초·240초) | 실제 지연 크기 **미측정** |
| `desiredStatus=RUNNING` 이 PENDING 포함 | 문서 + 가짜 | **미검증** |
| SQS 가시성·수신 횟수·DLQ | 시뮬레이터(표준 큐 의미) | 큐 미배포 — **미검증** |
| IAM(ListTasks·RunTask·StopTask 조건) | 템플릿 텍스트 검사 | 정책 시뮬레이터·실호출 **미검증** |
| 비용 상한(MAX_RUNNING 1~4, 실행 2시간, 지연 30회) | 테스트 | 실태스크 **미검증** |

남은 위험:
- 중지 중인 태스크(`desiredStatus=STOPPED`, 최대 StopTimeout 30초)는 ECS 수에서 빠진다. reconcile 이 멈춘 작업은 DB 에서 `running` 이라 세지만, Spot 회수(워커가 `retry_later` 기록 후 종료)는 그 30초 동안 상한 +1 가능.
- `task_stopped` 가 아주 늦게 도착하면(Lambda 비동기 재시도) 재투입 뒤의 새 실행을 `failed` 로 바꿀 수 있다(태스크 생성 시각 대조 없음).
- 워커의 시작·종료 PATCH 는 상태 조건 없이 덮어쓴다(끝난 작업을 다시 `running` 으로 만들 수 있음) — 이중 실행이 없으면 생기지 않음, 워커 변경은 범위 밖.
- 결과 불명 RunTask 가 실제로 안 떴으면 작업이 10~20분 늦어진다(reconcile 주기 + 유예).
- 태스크 없이 `running` 으로 고착된 행도 상한에 든다(D3 의 DB 수) — 비용 쪽으로 안전하지만 reconcile 이 풀 때까지(최대 약 20분) 자리를 차지한다.

## 완료 판정

| # | 항목 | 코드·계약 테스트 | 실환경 검증(승인 후) | 상태 |
|---|---|---|---|---|
| 1 | API 계약 | PASS | API Gateway 배포 후 스모크 | 대기 |
| 2 | SQS v1 | PASS | 큐 배포 후 메시지 1건 | 대기 |
| 3 | 멱등성 | PASS | 같은 메시지 2회 전송 → 태스크 1개 | 대기 |
| 4 | 동시 실행·자원 상한 | PASS | MAX_RUNNING=2 에 3건 | 대기 |
| 5 | 상태 전이·DLQ | PASS(전이 표 전부 발생) | 큐·DLQ 템플릿 + 실패 1건이 DLQ·failed | 대기 |
| 6 | S3 업로드 규칙 | PASS | 실제 presigned POST(형식·크기 위반 거부) | 대기 |
| 7 | 인증 경계 | PASS(정책·템플릿·응답 검사) | IAM Access Analyzer·정책 시뮬레이션 | 대기 |

실환경 검증에 필요한 것: API·큐·Lambda 스택 템플릿(다음 PR) → change set 승인 → 이미지 승격·CS-1(`docs/AWS_P0_AUDIT.md` §4).

## 배포 계획

`docs/AWS_DEPLOY_PLAN.md`(스택 3개 순서, 예상 Change Set, 비용, rollback, 승인 범위).

## 실행 시도 소유권·결과 격리 (Issue #53, PR #54, 2026-12-02)

**상태: 코드·테스트 완료 / 0006 미적용 / 실환경 미검증.** 기준 main `e488692`.

### 설계
- 식별자: `jobs.attempt_id uuid`(마이그레이션 0006 초안). dispatcher 가 `queued→running` 으로 잡을 때마다 새 uuid4.
  `started_at` 은 시각으로만 쓴다 — 시계에 의존하고 다른 기록자가 바꿀 수 있으며(0006 전 워커 이미지는 시작 때 덮어씀) S3 키로 쓰기 어렵다.
- 같은 값이 흐르는 곳: dispatcher(DB 잡기) → ECS RunTask 커맨드 `--attempt-id` → 워커(모든 PATCH 조건) → Supabase(`jobs.attempt_id`)
  → EventBridge STOPPED 이벤트(같은 커맨드) → task_stopped(조건). SQS 메시지에는 넣지 않는다(재전달이 같은 시도가 되면 안 됨).
- 쓰기 조건: 워커 시작·업로드 전 확인·최종 기록, task_stopped, dispatcher 되돌림 모두 `id + status=eq.running + attempt_id=eq.<시도>`.
  0행 = 소유권 잃음(또는 끝남). 워커는 시작 전이면 분석 안 함, 업로드 전이면 업로드 안 함, 최종이면 공개 안 함 — 모두 종료 코드 1.
- S3: `ai-output/{job_id}/attempts/{attempt_id}/`(워커는 `--output-s3` 가 자기 작업·시도 폴더가 아니면 시작하지 않음).
  결과 공개 = 최종 기록에서 `report_prefix` 를 그 폴더로 쓰는 것(현재 시도만 성공). 늦게 도착한 이전 시도의 파일은 자기 폴더에만 남는다.
- 다운로드 API: `report_prefix` 폴더의 `report.pdf`·`report.md` 만. 이 작업의 폴더(`ai-output/{id}/`) 또는 그 아래 `attempts/<uuid>/` 가 아니면 500(링크 안 만듦).
  `report_prefix` 가 없거나 예전 폴더인 작업은 예전처럼 `ai-output/{id}/`. API 권한(`ai-output/*`)·워커 권한(`ai-output/*` PutObject) 변경 없음.
- 최종 기록 실패: 일시 오류(HTTP 오류·예외)는 3번까지(사이 2·4초) 시도. 끝내 못 쓰면 종료 코드 1 → task_stopped 가 같은 시도를 failed 로.
  업로드된 파일은 그 시도 폴더에 남지만 공개되지 않는다(`_internal/job_result.json` 의 `status_write_errors` 로 추적).

### 재현한 결함(PR #54 의 `started_at` 방식, 수정 전 실패 → 수정 후 통과)
| # | 상황 | 수정 전 결과 |
|---|---|---|
| R1 | 이전 시도 A 가 업로드 전 확인을 통과한 뒤 업로드가 늦어지는 사이 새 시도 B 가 잡고 끝내 `ok` 공개 → A 의 업로드가 같은 `ai-output/{id}/` 에 도착 | DB 는 B 의 `ok` 인데 고객이 받는 `report.pdf` 는 **A 의 것** |
| R2 | 업로드 뒤 최종 PATCH 가 503 한 번 | 다시 시도 없음 → 작업이 `running` 에 고착(reconcile 이 재투입해 다시 분석) |
| R3 | 최종 PATCH 가 계속 실패 | 워커가 **0(성공)** 으로 끝남 → task_stopped 가 손대지 않아 고착 |
| — | `--output-s3` 가 다른 작업·다른 시도 폴더 | 검사 없음(이제 시작 거부) |

검증했지만 결함이 아니었던 것: `started_at` 은 실제 흐름에서 같은 작업의 두 시도가 같은 값을 갖지 않는다(잡기 사이에 최소 재전달·재조정 간격).
마이크로초 ISO 문자열은 PostgREST 에서 값으로 비교돼 정밀도·`+` 인코딩 문제는 없었다. 그래도 S3 경로·시계 독립성 때문에 uuid 로 바꿨다.

### 테스트
- 워커 `apps/worker/tests/test_attempt_isolation.py`: 가짜 DB 가 PostgREST 필터를 실제로 적용, 가짜 S3 에 두 시도를 엇갈려 실행(늦은 업로드, 새 시도 정상 완료, 업로드 중 재시도, 오래된 시도의 최종 기록, 업로드 후 DB 실패 1회·계속).
- Lambda `test_worker_attempt_guard.py`(지연된 STOPPED 가 재투입 뒤 새 시도를 못 바꿈, 형식 틀린 시도 무시, 끝난 작업·중복 이벤트, 되돌림은 자기 시도만), `test_result_isolation.py`(다운로드 경로 검증·예전 구조 호환).
- DB `infra/supabase/tests/0006_verify.sql`·`0006_test.sql` + `run_isolated.sh`(적용·재실행 거부·데이터 보존·되돌리기·재적용·복원).

### 배포 전제·순서(승인 필요)
1. dev 백업 → 0006 적용 → `0006_verify`·`0006_test` → 회귀(0001·0005).
2. 새 코드로 띄운 태스크·0006 전 코드로 띄운 태스크가 섞이지 않게: 실행 중 태스크 0 확인 → dispatcher·task_stopped Lambda + 워커 이미지(같은 커밋) 배포.
   0006 전에 새 dispatcher 를 배포하면 잡기 PATCH 가 실패(없는 컬럼)한다. 이전 워커 이미지로 새 dispatcher 를 쓰면 `--attempt-id` 를 몰라 시작 실패.
3. 되돌리기: 코드 먼저, 그다음 `rollback/0006_jobs_attempt_id_down.sql`.

### 남은 위험
- `job_steps` INSERT 는 시도 조건이 없다(업로드 전 확인 뒤라 대부분 현재 시도지만, 그 사이 밀려나면 이전 시도의 단계 기록이 섞일 수 있음 — 사이징용 내부 데이터).
- 0006 전 워커 이미지·수동 실행은 조건 없이 쓴다 — 배포 순서로만 막는다(DB 트리거로 끝난 상태 변경을 막는 안은 운영 수정까지 막아 넣지 않음).
- 공개되지 않은 시도 폴더는 지워지지 않는다(수명 주기 규칙 없음 — 비용 작음, 정리 정책은 PM 결정).
- 실제 ECS 이벤트의 `overrides.containerOverrides[].command` 전달, PostgREST uuid 필터·Content-Range, S3 IAM 은 **실환경 미검증**.

## LLM 호출 결과 불명확·과금 분류 — R-4e 1단계 (2026-12-18, DB 변경 없음)

근거: 이지후 「R-4e 중복과금방지 답변」(12-18), PM 승인(1단계 최소안 개발만). 0016 은 backend #143(AI-04) 용 번호 — R-4e 2단계가 DB 를 바꾸면 그때 남은 번호를 새로 잡는다.

### 오류 코드별 과금 여부 (Sandbox: 엔진 → signer → Proxy → Gemini)

| 응답 | 어디서 | Gemini 호출 | 과금 | 원장(llm_calls) |
|---|---|---|---|---|
| 403 OWNERSHIP·LLM_DISABLED·HALTED 등 authorize 거부, 403/429 예산(BUSY·EXCEEDED·TOO_MANY_INFLIGHT), 409 DUPLICATE | Proxy, Gemini 전 | 없음 | 없음 | 행 없음 |
| 429 COUNT_TOKENS_RATE · 502 COUNT_TOKENS_FAILED · 503 UNAVAILABLE(DB) · 400 형식 오류 | Proxy, generateContent 전 | countTokens 만(무료) 또는 없음 | 없음 | 행 없음 |
| Google 이 HTTP 오류로 답함(4xx·5xx 원문, ErrorInfo 없음) | Gemini | 1회 | 없음(공급자 규칙, [가정]) | done, 0 |
| 200 + usageMetadata | Gemini | 1회 | 있음(실비) | done, 실비 |
| 200 인데 usage 없음·본문 이상 | Gemini | 1회 | 모름 | failed → 최악값 |
| **504 UPSTREAM_ERROR** | Proxy(Gemini 응답 못 받음) | 1회(결과 모름) | **모름** | failed → 최악값 · 로그 `billing=unknown` |
| **502 SIGNER_UPSTREAM** | signer(Proxy 응답 못 받음) | 0회 또는 1회 | **모름** | Proxy 에 닿았으면 그쪽 기록(done 실비 가능), 아니면 행 없음 |
| Lambda 함수 URL 자체 오류(스로틀 429·런타임 5xx, ErrorInfo 없음) | AWS | 모름 | 모름(관측 0건) | 진행 중이던 행은 pending → 최악값 |

**전송 전 예산 거부의 증거(PM 73차 2절, 로컬 후보):** `LLM_BUDGET_EXCEEDED` 403의 `ErrorInfo.metadata`에만 `provider_sent: "false"`(생성 요청을 보내지 않음, 무료 countTokens 는 있었을 수 있음)와 `reserved: "false"`(그 call_id 의 `llm_calls` 행 없음)를 넣는다.
엔진은 403 · `domain=lavcca-proxy` · `reason=LLM_BUDGET_EXCEEDED` · 두 값 모두 `"false"` 일 때만, 추가 화면을 뺀 기존 화면으로 **한 번** 더 요청한다(새 call_id, 같은 상한). 하나라도 없으면 재요청하지 않는다. BUSY·502·504·시간 초과·연결 끊김·공급자 오류에는 넣지 않는다 — 기존 자동 재전송 금지 그대로.
**배포 순서(필수): 이 Proxy 가 먼저, 화면을 채우는 엔진(fix72 이후)이 나중.** 옛 Proxy 에 새 엔진이면 상한 직전 영상에서 채운 요청이 거부되고 보호가 켜지지 않아 화면 판정을 모두 잃는다(fix71 은 같은 예산에서 정상). 되돌릴 때는 엔진을 먼저 되돌린다.

규칙: **결과 불명확은 과금 없음으로 처리하지 않는다.** 원장은 최악값(0012 `greatest(cost, max_usd)`)으로 세므로 작업 상한은 넘지 않는다.
"내부 이중 정산 방지"(같은 call_id 409, 최악값 정산)와 "공급자 중복 비용 방지"는 다르다 — 1단계는 후자를 막지 못한다(응답 유실 뒤 재시도 = 공급자 과금 2번, `test_response_lost_after_provider_charged_is_duplicate_cost_on_retry`).

### 식별자

| 이름 | 누가 만듦 | 범위 | 1단계 처리 |
|---|---|---|---|
| `x-lavcca-call-id` | signer, HTTP 요청마다 | 원장 행 1개 | 기존: DB 중복 409 |
| `x-lavcca-request-id` (uuid4 소문자) | 엔진, 논리 호출 1건(재시도 내내 같음) | 같은 질문의 시도 묶음 | signer 통과(서명 대상) · Proxy 형식 검사 뒤 `req` 로 로그만. 틀리면 무시(거부 안 함). DB 없음 |
| `x-lavcca-request-attempt` (1~16) | 엔진 | 논리 호출 안의 시도 번호 | 같음, `try` 로 로그 |
| 작업 시도(attempt_id) | dispatcher | 작업 1회 실행 | 기존: 재투입마다 새 시도·새 예약 |

### 재시도 중첩 (논리 호출 1건, 결과 불명확이 계속될 때 공급자 요청 최대 수)

| 층 | 지금(main) | 1단계 백엔드만 | + 엔진 변경(이지후) |
|---|---|---|---|
| SDK google-genai 1.72 | 0(retry_options 없으면 1번, 확인) | 0 | 0 |
| 엔진 `_patched` | 같은 모델 4 + (signer 502 는 Proxy 표시 없어) 대체 모델 4 = 8 | SIGNER_UPSTREAM 에 표시 → 대체 모델 안 감: 4 | 결과 불명확 2(모델 고정) |
| signer · Proxy · 함수 URL | 0 · 0 · 0 | 0 | 0 |
| 작업 재투입(retry_later, RETRY_LATER_MAX=1) | ×2 | ×1(아래 R-D4) | ×1 |
| **합계(작업 전체 기준)** | **16** | **4** | **2** |

### 결과 불명확 상한 소진 → 자동 재투입 제외 (PM R-D4 승인 2026-12-18)

| 엔진이 알리는 방법 | 워커 판정 | 상태 | jobs.error 앞머리 | 고객 코드(#143 현행 표) |
|---|---|---|---|---|
| 분석이 예외로 끝남 — 예외(또는 `__cause__`·`__context__` 5단계 안)의 메시지에 `lavcca-proxy: UPSTREAM_ERROR`·`lavcca-proxy: SIGNER_UPSTREAM` | `result_unknown(e)` | **failed**(retry_later 아님, 수동 재처리만) | `LLM_RESULT_UNKNOWN:` | SYSTEM_FAILURE |
| 리포트는 나옴 — `meta.llm_result_unknown`(엔진이 상한 소진 단계를 `{stage, reason, model}` 목록으로, ai 쪽 추가 필요) **그리고** 일시 장애 판정 누락이 있음 | `quality.llm_result_unknown` | 영구 누락 있으면 failed, 아니면 **partial** | `LLM_RESULT_UNKNOWN:` (… SAFE 로 읽지 말 것) | SYSTEM_FAILURE / PARTIAL_JUDGMENT |
| 예산 소진(`LLM_BUDGET_EXCEEDED`)이 같이 있음 | 예산 우선 | 기존 | `LLM_BUDGET_EXCEEDED:` | 기존 |
| 그 밖의 일시 장애(공급자 429·500·503, 리포트의 일시 장애 판정 누락) — PM 60차 | 미과금을 입증하지 못함 | failed(`LLM_RESULT_UNKNOWN:`). A·B 에 유효한 판정이 있으면 영구 누락과 같은 **partial**(등급 유지) | 왼쪽 또는 `Tier2 판정 보류:`·`NATAM 일부 미검사:` | 위와 같음 |
| 보내기 전 실패가 확실함(Proxy `LLM_BUDGET_BUSY`·`TOO_MANY_INFLIGHT`·`COUNT_TOKENS_*`, 연결 전 실패) · 엔진 시작 전 SIGTERM | `not_billed(e)` | retry_later 1회 | 기존 | MODEL_TRANSIENT 등 |

월 지출·일일 한도 거부(`meta.llm_quota_exhausted`, `{stage, reason, model}` 목록)는 고객 결과 변환에서 `llm_budget_exceeded` 와 같은 방식으로 읽는다: 영향 범위가 리포트 기록으로 확인되지 않으면 어느 항목도 `SAFE`·검사 완료로 내지 않는다. 새 상태·문장은 없다. 칸이 없거나 비어 있으면 전과 같고, 비어 있지 않은데 읽을 수 없는 모양이면 영향 범위를 모르는 것으로 본다. `llm_quota_exhausted` 를 쓰는 엔진보다 먼저 또는 함께 배포한다.

- **태스크 중지(PM 61차):** 엔진이 시작된 뒤의 SIGTERM 은 `failed`(`태스크 중지 요청(SIGTERM)`), 자동 재실행 없음. 고객 코드는 전과 같은 `INTERRUPTED`.
- **Tier2 보류(G-05, PM 58차):** A·B 축에 유효한 판정(SAFE, 또는 일부 구간을 못 봤어도 확정된 CARE 이상)이 하나라도 있으면 Tier2 보류가 있어도 `partial` 이고 자동 재실행하지 않는다(일시 장애가 섞여도). 유효한 판정이 0건이면(C 축 기록이나 저작권 결과만 있는 경우 포함) 전처럼 `failed`. 앞머리는 `Tier2 판정 보류:`, 축 미검사가 같이 있으면 기존 앞머리 뒤에 붙는다. 고객 등급은 유지한다. API 를 워커보다 먼저 배포한다.
- **라벨을 읽지 못해 기각된 문장(PM 60·61차):** 등급이 DANGER 이거나 등급도 읽지 못했으면 Tier2 보류와 똑같이 센다(건수는 `quality.tier2_rejected_held`). 확정 위험으로 표시하지 않는다. Tier2 가 '논란 아님'으로 판정한 문장은 세지 않는다.
- **Tier2 응답 불명확(PM 61차):** 불명확 기록이 `tier2` 단계뿐이고 보류된 문장이 리포트에 있으면 고객의 확정 등급을 유지한다(`partial`). 다른 단계가 섞이거나 보류 기록이 없으면 전처럼 가린다.
- DB 상태·스키마 변경 없음(`failed`·`partial` 기존 값). 정산은 기존 task-stopped 그대로(원장 최악값 포함).
- 옛 엔진(`meta.llm_result_unknown` 없음)도 예외 경로는 같은 문구로 잡힌다. 리포트 경로는 meta 가 없어도 다시 돌리지 않는다(PM 60차).
- 전용 고객 코드(예: `LLM_RESULT_UNKNOWN` — "일시적 문제로 분석을 끝내지 못했습니다. 다시 제출하면 비용이 다시 들 수 있습니다")는 **새 고객 계약 → 별도 PM 승인 후보**. 그 전에는 현행 SYSTEM_FAILURE("고객센터 문의")·PARTIAL_JUDGMENT 로 보인다.

### 감시

`lavcca-ops-alarms-dev.yaml`(코드만 — 배포는 PM 승인 뒤, 기존 알람 11개 그대로):

| 알람 | 지표 | 로그 그룹 · 문구 | 조건 |
|---|---|---|---|
| `lavcca-llm-proxy-upstream-error` | `LlmUpstreamError` | `/aws/lambda/lavcca-dev-llm-proxy`(Sandbox 전용 Proxy) · `"UPSTREAM_ERROR"` — 사건당 로그 1줄(`code=UPSTREAM_ERROR`) | 5분 합 > 0 |
| `lavcca-llm-signer-upstream` | `LlmSignerUpstream` | `/lavcca/dev/sandbox-worker` 의 signer 스트림 · `"signer upstream SIGNER_UPSTREAM"` — LLM 경로만(상태 기록 실패는 `signer upstream db`, 안 셈) | 5분 합 > 0 |
| `lavcca-llm-proxy-db-unavailable` | `DbUnavailable` | `/aws/lambda/lavcca-dev-llm-proxy`(Sandbox), `PublicLlmProxy=true`면 `lavcca-dev-public-llm-proxy`도 · `{ $.proxy.err = "db *" }` — DB 연결 실패·끊김·시간 초과 | 5분 합 > 0 |

#### DB 연결 실패 알람 운영 절차 (`lavcca-llm-proxy-db-unavailable`, PM 56차 D56-06 — 코드만, 적용은 별도 승인)

Proxy 는 DB 장애를 503 으로 정상 응답하므로 Lambda `Errors` 에는 보이지 않는다. 이 알람만 알려 준다.

1. 새 작업 제출을 멈춘다. 진행 중인 작업은 강제로 끝내지 않는다.
2. Proxy 로그에서 `proxy.err` 의 앞부분만 본다(값·주소·비밀값은 찍히지 않는다).

| `err` | 뜻 | 할 일 |
|---|---|---|
| `db 53300` | 연결 자리 부족(역할 상한 8) | Proxy 동시성이 8 이하인지, 배포 직후라 옛 연결이 남았는지 확인. 상한·동시성 변경은 PM 승인 |
| `db 57014` | 문장 제한 15초 초과(잠금 대기) | 오래 열린 트랜잭션 확인 |
| `db 28…` | 인증 실패 | 비밀번호 교체 여부 확인(`SANDBOX_PROXY_DB_TLS_RUNBOOK.md` 4·5절) |
| `db InterfaceError`·`db …Error` | 끊김·네트워크·TLS | DB 공급자 상태, CA 인증서 확인 |

3. `record: "FAILED"` 와 같이 찍혔으면 모델은 이미 응답했다. 그 호출은 최대액이 pending 으로 남으므로 **다시 보내지 않고** 정산에서 확인한다.
4. 5분 동안 새 기록이 없고 시험 작업 1건(비용이 들면 승인 뒤)이 통과하면 제출을 다시 연다.

세지 않는 것: 인자·권한 거절(`DB_REJECTED`), 예산 거부, 시크릿·ECS 조회 실패, 409 중복. 공용 Proxy 는 아직 세지 않는다(켤 때 같은 필터를 추가).
적용 전에 AWS `test-metric-filter` 로 위 문구가 맞는지 한 번 확인한다(자원을 바꾸지 않음). 되돌리기: 필터와 알람 두 자원만 지운다.
비용(목록가): 알람 $0.10 + 지표 $0.30 = 월 최대 $0.40.

중복 집계: 지표를 나눠 섞이지 않게 함. 한 호출이 두 지표에 다 찍히는 경우는 Proxy 가 Lambda 제한 20초 전에 504 로 답하므로 Lambda 자체가 멈출 때뿐(관측 0).
비용: 알람 13·지표 6. 증분 = 알람 2 × $0.10 + 지표 2 × (무료 범위 10개 안이면 $0, 넘으면 $0.30) = **월 $0.20~$0.80**. 로그 지표 필터 자체는 무료.
2단계(request_id DB 기록·gate 의 같은 req 진행 중 429 REQUEST_IN_FLIGHT·응답 재전송) 재검토 기준(**PM R-D2 채택**): 한 주 5건 이상 또는 전체 LLM 호출의 1% 이상, 중대한 비용 사고는 기준과 무관하게 즉시.

### 완료 단계 구분

| 단계 | 상태 |
|---|---|
| 백엔드 구현(signer 502 형식·헤더 통과·Proxy 로그·알람 템플릿) | 이 PR |
| 모의 장애 시험(로컬, SDK→signer→Proxy) | 이 PR |
| 엔진 변경(결과 불명확 2번·헤더 부착) | ai #32 `ae46d11`(Draft). 통합 시험(#32 래퍼 × 이 PR signer·Proxy) 5종 통과. **남은 엔진 수정**: 결과 불명확 1번 뒤 Gemini 자체 503 이 이어지면 마지막 오류만 보고 대체 모델로 넘어감 → 불명확이 한 번이라도 있었으면 모델 전환 금지. `meta.llm_result_unknown` 내보내기 |
| Sandbox 검증(이미지 배포 뒤) | 미착수(배포 금지 중) |
| PM 잔여 위험 수용(응답 유실 시 공급자 중복 1회 가능) | 미결 |

### 중복 비용 완화 ≠ 멱등성 보장 (2026-12-18 PM 지시 8)

| 장치 | 막는 것 | 못 막는 것 |
|---|---|---|
| 1단계(이 절): 결과 불명확 최대 2번·모델 고정·재투입 제외·알람 | 같은 질문의 반복 횟수(작업 전체 16 → 2) | 2번째 전송 자체의 공급자 과금(논리 호출당 최대 1회 중복) |
| 2단계 후보 ①: DB gate — 같은 `request_id` 진행 중이면 429 `REQUEST_IN_FLIGHT` | 동시·중첩 전송 | 결과 불명확 뒤의 재전송(진행 중이 아니라 끝났거나 모름) |
| 2단계 후보 ②: 응답 저장·재전송 — 같은 `request_id` 의 done 응답이 있으면 Proxy 가 저장본을 돌려줌 | **B: Proxy 는 응답을 받았고 signer·엔진 쪽에서 유실**된 경우의 재과금 | **A: 공급자가 처리했지만 Proxy 도 응답을 못 받은 경우**(UPSTREAM_ERROR) — 저장할 응답이 없다. 공급자 쪽 멱등 키가 없으면 재전송은 새 과금이다 |

판정: **응답 저장·재전송으로도 완전한 멱등성은 보장되지 않는다.** 공급자 측 결과 유실(A)의 중복 비용은 재시도를 하지 않는 것 말고는 0 으로 만들 수 없다(그 대가는 해당 단계 미판정). 공급자 멱등 키 지원 여부는 [미확인]. 따라서 R-4e 의 목표는 "멱등성 보장"이 아니라 "중복 비용 상한·가시화"이며, 잔여 위험 수용은 PM R-D5.

### 승인안(미적용) — C-11 결과 불명확 고객 안내 · C-12 축별 검사 완전성

**C-11** (새 고객 계약, r3.5 4d 표에 한 줄 추가 — PM 승인 전 코드 변경 없음)

| 코드 | category | retryable | 조건(백엔드) | 고객 문구(안) |
|---|---|---|---|---|
| `LLM_RESULT_UNKNOWN` | `system_transient_billed` | false(자동 재시도 없음 · 사용자 재제출은 가능) | status failed **and** error 가 `LLM_RESULT_UNKNOWN:` 로 시작 | "AI 분석 서버의 응답을 확인하지 못해 분석을 끝내지 못했습니다. 같은 영상을 다시 제출할 수 있으며, 이 경우 분석이 처음부터 다시 진행됩니다." |
| (partial 그대로) | `partial` | false | status partial **and** `LLM_RESULT_UNKNOWN:` | 기존 PARTIAL_JUDGMENT 문구 + "일부 항목은 AI 응답을 확인하지 못해 판정하지 않았습니다. 판정되지 않은 항목은 안전으로 보지 마세요." |

- 구현 범위(승인 뒤): #143 `classify_failure` 에 앞머리 분기 1줄 + FAILURE 표 1줄 + 시험. DB·워커 변경 없음(워커 앞머리는 #144 에 이미 있음).
- 이용권: 신규 차감·환불 규칙 없음(r3.5 미결 그대로). 재제출 시 새 작업 = 새 비용임을 문구로 알림.
- 대안: 승인 안 하면 지금처럼 SYSTEM_FAILURE("고객센터 문의")·PARTIAL_JUDGMENT 로 보인다(동작은 같고 안내만 덜 정확).

**C-12** (D-S1 C안 — 작업 상태 유지 + 축별 검사 완전성 별도 표현)

- 결과 스키마(엔진, 추가 필드): `natam_risk.completeness = {"A"|"B"|"C": {"complete": bool, "record_only": bool, "incomplete_items": [..], "uncertain_items": [..], "failed": bool}}` — 기존 `natam_risk.axes.<축>.incomplete·incomplete_items·record_only` 에서 계산(새 판정 없음). `evaluation_status`·`final`·jobs.status 계산은 **바꾸지 않음**.
- 워커(추가 필드): `job_result.quality.axis_completeness` 에 그대로 복사. 상태 분기 변경 없음.
- 고객 계약 r3.5(안): partial 의 고객 표기를 "최종 등급(A·B) 축 기준 완전 / 기록용(C) 항목 일부 판정 불가"로 나눠 보여 줌. **partial 을 ok 로 바꾸지 않는다.** 판정 불가 항목은 계속 SAFE 금지.
- 호환성: 백엔드 Lambda 는 결과 JSON 의 risk·axes·quality 를 읽지 않음(코드 검색 확인) → 추가 필드 무해. 옛 엔진 결과에는 필드가 없으니 화면은 "완전성 정보 없음"으로 처리해야 함. 영향 대상은 리포트·화면 소비자뿐.
- 구현 순서(승인 뒤): 엔진(이지후) 필드 추가 → 워커 복사 → 화면·리포트 표기.
