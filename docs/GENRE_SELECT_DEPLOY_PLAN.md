# 사용자 장르 선택(genre) — 배포·되돌리기 계획 (초안, 실행은 단계별 PM 승인)

> 대상: backend `iae/genre-review-20261209`, ai PR #15(`8a1f0a0`), DB 0013.
> 제품 정책:
> - 기본은 자동 분류(`auto`, 장르를 안 고르면 엔진 기본값)이다.
> - 사용자 지정은 선택 기능이며, 정확도 개선 기능으로 홍보하지 않는다.
> - 고객 대상 활성화(웹 UI)는 별도 PM 승인을 받는다.

## 0. 선행 조건
- P3-6 Sandbox E2E가 종료(E9 PM SQL까지)된 뒤에만 시작한다.
  - 0013은 `jobs` 컬럼·제약을 추가한다. 그래서 0012 스냅숏의 `jobs_columns_except_lane`·`jobs_constraints_except_0012` 해시가 바뀐다.
  - E9 비교는 0013 전에 끝내야 한다.
- 공용·Sandbox 큐가 비어 있고 `running` 작업이 0이어야 한다. 기존 대기 작업이 없는 상태에서 시작한다.

## 1. 적용 순서 (각 단계 = 별도 PM 승인, 앞 단계 검증 뒤 다음)

| # | 무엇 | 공용 lane | Sandbox lane | 검증 |
|---|---|---|---|---|
| 1 | DB 0013 | 같은 DB(한 번) | — | `run_isolated_0013.sh` 38/0 재확인, 적용 전후 스냅숏(새 컬럼·제약만 차이) |
| 2 | ai PR #15 병합 → 태그 → backend `ai-engine.ref` 갱신 PR | — | — | ai CI, backend CI |
| 3 | 워커 이미지 재빌드(엔진 새 ref + `--genre` 워커) | `lavcca-worker` 새 taskdef(digest 고정) | Sandbox 이미지(새 운영 이미지 + signer) 새 taskdef | 무료 스모크(`--help`에 `--genre`), 스캔 |
| 4 | Lambda 코드 묶음 | `lavcca-api-dev` CodeKey(api·dispatcher·reconciler·task-stopped 동시) | `lavcca-sandbox-dev` CodeKey(sandbox dispatcher·reconciler·task-stopped) | change set(코드 키만), G식 무료 프로브, 본문 없는 submit 계약 유지 |
| 5 | 웹 장르 선택 UI(기본 "AI 자동 선택") | 고객 활성화 = **별도 PM 승인** | 해당 없음(CLI `--genre`) | 웹 담당 |

**왜 이 순서인가:**
- Lambda 4개는 코드 묶음 하나다. dispatcher와 api를 따로 배포할 수 없다.
- 그래서 클라이언트가 genre를 보내기 시작하는 웹 UI를 맨 뒤에 둔다.
- 3이 4보다 앞서야 하는 이유: 새 dispatcher는 genre가 있으면 `--genre`를 넘긴다. 옛 워커는 이 인자를 모르므로 작업이 실패한다.
- 장르를 보내지 않으면 메시지와 명령이 옛것과 똑같다. 따라서 3·4 사이 기간에도 기존 작업에는 영향이 없다.

## 2. 구버전 메시지·기존 대기 작업 호환

| 상황 | 결과 |
|---|---|
| genre 없는 옛 메시지 → 새 dispatcher | 그대로 처리. 행 `risk_genre`가 null이므로 `--genre` 없음(엔진 기본값) |
| genre 있는 새 메시지 → 옛 dispatcher | 모르는 필드로 거부 → 재시도 → DLQ. **클라이언트가 genre를 보내기 전에 모든 lane의 dispatcher를 새것으로 바꾼다.** |
| 0013 전 새 Lambda | api submit 장르 기록이 실패해 되돌림(500)되고, reconcile select가 실패한다. **0013을 먼저 적용한다.** |
| 기존 queued·running 작업 | 0013 뒤 `risk_genre` null → 엔진 기본값. reconcile 재투입도 null |
| 지연 재전송(defer) | 메시지의 genre를 그대로 싣고, claim 때 행 값으로 확정 |

## 3. 실패 시 복구
- **2·3 실패(이미지·스모크):** 새 taskdef를 쓰지 않는다. 기존 digest·taskdef가 그대로이므로 영향이 없다.
- **4 실패(프로브 회귀):**
  - 이전 CodeKey로 change set을 만들어 되돌린다.
  - 그 전에 큐에 genre가 든 메시지가 없는지 확인한다(5 전이면 없음).
- **5 이후 문제:**
  1. 웹 UI에서 선택지를 숨긴다(장르를 보내지 않으면 옛 동작).
  2. 서버를 되돌려야 하면 역순으로 한다: 큐를 비움(genre 메시지 0) → Lambda 이전 코드 → 워커 이전 taskdef → (필요할 때만) `rollback/0013`.
- **`rollback/0013`:**
  - 반드시 Lambda를 되돌린 **뒤에** 적용한다.
  - 새 api는 컬럼이 없으면 모든 submit이 500(되돌림)이 되고, 새 reconciler는 재투입이 멈춘다.
  - 잃는 것: 작업별로 고른 장르 기록(리포트 JSON `risk_scoring.genre`에는 남음).

## 4. PM 결정 필요
1. 위 1~5 각 단계의 실행 승인. P3-6 E2E 종료 뒤에만 진행한다.
2. **API 단계(4)부터 고객이 API로 genre를 직접 보낼 수 있다.** 웹 UI가 없어도 마찬가지다.
   - 고객 활성화를 서버에서도 막으려면 4 전에 API 스위치를 추가하는 별도 PR이 필요하다(예: 기본 off인 env, 내부·Sandbox만 허용).
3. 리포트에 표시할 장르 출처(`source: fixed/auto`)는 웹 담당과 정한다.
