# 비용 통제 운영 절차 (Phase 5, 0011 원장)

설계: `PHASE5_COST_CONTROL_DESIGN.md` v2(PM 승인 2026-12-07). 코드: `infra/supabase/migrations/0011_cost_ledger.sql`, `apps/lambdas/api.py`·`dispatcher.py`,
`apps/worker/worker.py`(영상 길이), CLI `tools/lavcca_cli`(`budget`). **0011 이 적용되기 전에는 이 문서의 SQL 을 쓰지 않는다.**

모든 SQL 은 PM 이 Supabase SQL Editor 에서 직접 실행한다. service_role(Lambda)은 한도·플래그·파라미터를 바꿀 수 없다(읽기와 RPC 만).

## 0. 한눈에

| 항목 | 값 |
|---|---|
| 월 예산 | $75 = 분석 변동비 $60 + 인프라 고정비 $15(원장 밖) |
| 버킷(KST 달력 월, 매월 1일 자동 초기화) | PM `pm` $10 · AI 개발 `ai_dev` $25 · 데이터 `data` $20 · 예비 `reserve` $5(직접 예약 불가) · 고객 `customer_beta` $0 |
| 프로그램 상한 | $60(내부 풀 + 고객 풀, `counts_toward_program`) |
| 1건 예약 | $1.40(저작권 포함) · $1.30(없음) = ⌈2 × LLM(30분) + Fargate 4800초 + Vision 0.10⌉₀.₀₅ |
| 정산 | Fargate 실측 초(pullStartedAt→stoppedAt, 최소 60초) × $0.27054/h + 엔진 LLM 추정(`jobs.llm_cost_usd`, 없으면 예약의 LLM 몫 $0.894) + Vision $0.10 |
| 영상 길이 | 30분(1800초) + 기술적 허용 1초(인코더 패딩) 초과·읽기 불가 → 워커가 엔진 전에 failed(`VIDEO_TOO_LONG`·`VIDEO_UNREADABLE`), LLM 0 |
| 실행 시간 상한 | 워커 3600초(+300 강제 종료), reconcile `RUNNING_MAX_SEC` 4200초에서 StopTask — 예약의 Fargate 4800초 안 |
| 자동 보류 | 정산 > 예약 × 1.2 → 그 버킷 `hold:bucket:<b>` / 한 달 전액 정산(정산 누락) 3건 → `hold:program` |
| 거부 응답 | 402 `BUDGET_EXCEEDED` · 423 `BUDGET_HOLD` · 503 `HALTED` · 503 `BUDGET_UNAVAILABLE`(예산 확인 불가 → 큐에 넣지 않음) |

## 1. LLM Proxy 이전의 한계 — $75 는 실제 청구의 절대 상한이 아니다

원장은 **분석을 시작하기 전에** 예약으로 막는다. 그러나 정산 금액 중 일부는 측정값이 아니라 추정이다.
- **Gemini:** 정산의 LLM 금액은 엔진이 토큰 수와 단가로 계산한 추정치다. Google 청구서가 아니다. 단가가 바뀌거나 엔진의 계산이 빠지면 실제 청구와 차이가 난다.
- **저작권 감지기의 외부 API 비용**은 `llm_cost`에 들어 있지 않다(엔진 주석). Vision은 1건당 $0.10 고정 추정이다. 실제 최대는 $0.725다(로고 350회 × $0.0015 + 역검색 40회 × $0.005. 역검색 1회는 웹 검색과 글자 인식 두 기능이라 두 번 과금된다).
  0024(미적용)의 `vision_policy`를 켜면 새 예약부터 이 상한으로 예약한다(저작권 포함 1건 $1.40 → $2.00). 버전 1은 상한 전액으로 정산하고, 버전 2(Vision이 공용 Proxy로만 나갈 때만)는 `vision_calls`의 호출 기록으로 정산한다. 켜고 끄는 것은 PM이 SQL Editor에서 한다: `update public.vision_policy set active = (version = 1);` / 끄기 `update public.vision_policy set active = false where active;`
- **파이프라인 밖의 사용:** 같은 Gemini·Google 키로 개발자가 직접 호출한 비용은 원장이 보지 못한다.
- **인프라 $15**는 가정이다. 실제 고정비는 AWS Budgets $30 경보와 주간 대조로만 본다.
- **청구 시차:** AWS·Google 청구는 하루 이상 늦게 반영된다. 주간 대조는 지난 결과를 확인할 뿐, 실시간 차단이 아니다.
- **예약 차단은 버킷 단위**다. 동시에 진행 중인 분석의 실제 비용이 예약을 넘으면, 넘는 부분은 정산된 뒤에야 보인다. 이 경우 1.2배 초과 보류가 다음 제출을 막는다.

실제 청구를 하드캡으로 막으려면 LLM Proxy(키를 Proxy만 갖고 호출마다 차감)가 필요하다. Proxy는 PM 결정에 따라 보류 중이다.

## 2. 매일 (선택, 1분)
```
python tools/lavcca_cli/lavcca.py --profile <PM 프로필> budget --all
```
⚠️ 80% 이상인 버킷, ⛔ 보류·긴급 중단 표시를 본다.

## 3. 매주 대조 (금요일, 콘솔 $0)

1. AWS Cost Explorer: 이번 달, 서비스별(ECS·Lambda·S3 등)과 합계를 본다. 합계는 `total`, ECS는 `ecs`로 적는다.
2. Google Cloud Billing: 이번 달 Gemini API와 Vision API 금액을 본다.
3. 스냅숏을 남긴다(추가 전용이라 고칠 수 없다. 틀리면 새 행으로 다시 적는다):
```sql
insert into public.cost_external_snapshots (month, source, scope, amount_usd, is_final, note) values
  ('2026-12-01', 'aws', 'total', 0.00, false, 'Cost Explorer 주간'),
  ('2026-12-01', 'aws', 'ecs', 0.00, false, 'Cost Explorer 주간'),
  ('2026-12-01', 'google', 'gemini', 0.00, false, 'Billing 주간'),
  ('2026-12-01', 'google', 'vision', 0.00, false, 'Billing 주간');
```
4. 원장과 비교한다(읽기 전용):
```sql
with m as (select date_trunc('month', now() at time zone 'Asia/Seoul')::date as month),
led as (select sum(case kind when 'release' then -amount_usd when 'bind' then 0 else amount_usd end) as ledger_used,
               sum(case when kind = 'settle' then (detail->>'fargate_usd')::numeric else 0 end) as ledger_fargate,
               sum(case when kind = 'settle' then (detail->>'llm_usd')::numeric + (detail->>'vision_usd')::numeric else 0 end) as ledger_llm_vision
        from public.cost_ledger, m where cost_ledger.month = m.month),
ext as (select distinct on (source, scope) source, scope, amount_usd, taken_at
        from public.cost_external_snapshots, m where cost_external_snapshots.month = m.month order by source, scope, taken_at desc)
select led.*, (select jsonb_object_agg(source || ':' || scope, amount_usd) from ext) as external from led;
```
5. 판정:
   - Google(gemini + vision) > 원장의 LLM·Vision 정산 × 1.2 → 추정이 실제보다 낮다. 원인을 찾는 동안 `halt`를 켜고(§5), `estimate_params`(§8)의 k 또는 Vision 값을 올린다.
   - AWS total − ECS > $15 → 인프라 고정비 가정을 넘었다. PM이 버킷 한도 조정(§8)을 검토한다.
   - AWS total이 $30에 가까우면 기존 AWS Budgets 경보와 같이 본다.

## 4. 정산 실패·누락 복구

- **자동 복구:**
  - task-stopped의 정산 RPC가 실패하면 Lambda 비동기 재시도(2회)가 다시 부른다.
  - 끝내 정산이 없으면, reconcile이 묶인 지 5700초 지난 예약을 **예약액 전액으로 정산**한다(`unsettled_fullcharge`).
  - 한 번도 실행되지 않은 예약(잡히기 전에 실패한 작업)은 해제된다.
- **확인**(열린 예약, 오래된 순):
```sql
select r.job_id, r.seq, r.bucket, r.amount_usd, r.created_at, b.attempt_id as bound_attempt, b.created_at as bound_at, j.status, j.attempt_id
from public.cost_ledger r
left join public.cost_ledger b on b.job_id = r.job_id and b.seq = r.seq and b.kind = 'bind'
left join public.jobs j on j.id = r.job_id
where r.kind = 'reserve'
  and not exists (select 1 from public.cost_ledger x where x.job_id = r.job_id and x.seq = r.seq and x.kind = 'release')
order by r.created_at;
```
- **전액 정산을 실측으로 고치려면**(선택): CloudWatch `lavcca-dev-task-stopped` 로그나 ECS 이벤트에서 실제 실행 시간을 확인한다. 차액을 음수 adjust로 넣는다. adjust 행에는 job_id를 넣을 수 없으므로 detail에 적는다.
```sql
insert into public.cost_ledger (month, pool, bucket, kind, amount_usd, basis, detail) values
  ('2026-12-01', 'internal', 'ai_dev', 'adjust', -0.50, 'variance', '{"job_id": "<작업ID>", "why": "전액 정산 → 실측 0.90"}');
```

## 5. 긴급 중단 (halt)
켜면 새 제출이 503 `HALTED`가 된다. dispatcher도 RunTask 직전에 확인하므로, 이미 큐에 들어간 작업도 실행하지 않고 failed로 끝내며 예약을 해제한다. 이미 실행 중인 태스크는 멈추지 않는다. 멈추려면 ECS 콘솔에서 StopTask를 하며, 그 태스크의 비용은 정산된다.
```sql
update public.control_flags set active = true,  reason = '<사유>', set_by = 'pm', set_at = now() where key = 'halt';
update public.control_flags set active = false, reason = '해제: <사유>', set_by = 'pm', set_at = now() where key = 'halt';
```

## 6. 보류 해제
보류가 걸린 원인을 먼저 확인한다.
- `hold:bucket:<b>`: 정산이 예약의 1.2배를 넘은 작업을 찾는다. 원장의 settle 행 detail에 fargate_sec과 llm_usd가 있다. 대개 엔진 LLM 사용량이 늘었거나 실행 시간이 길었다. 필요하면 §8로 파라미터를 올린다.
- `hold:program`: 이번 달 전액 정산이 3건 이상이다. task-stopped 로그에서 정산 실패 원인(권한, RPC 오류, 이벤트 누락)을 고친 뒤 해제한다.
  0032 를 적용한 뒤에는 해제한 시각 다음에 생긴 전액 정산만 다시 센다. `set_at = now()`를 빠뜨리면 다음 정리 때 다시 걸린다.
  해제 순서: ① 아래 조회가 0건인지 본다. 0건이 아니면 정리 함수가 닫을 때까지(약 105분: 유예 95분 + 정리 주기 10분) 기다렸다 다시 본다. 먼저 풀면 옛 사고분이 "해제 뒤"로 세어져 다시 걸릴 수 있다. 방금 끝난 작업은 정산되는 동안 잠깐 나올 수 있다.
```sql
select r.job_id, r.created_at, j.status from public.cost_ledger r left join public.jobs j on j.id = r.job_id
where r.kind = 'reserve'
  and not exists (select 1 from public.cost_ledger x where x.job_id = r.job_id and x.seq = r.seq and x.kind = 'release')
  and (coalesce(j.status, '') not in ('queued', 'running')
       or exists (select 1 from public.cost_ledger b where b.job_id = r.job_id and b.seq = r.seq and b.kind = 'bind' and b.attempt_id::text is distinct from j.attempt_id::text));
```
  ② 0건을 확인한 뒤에만 해제한다. `and active`가 있어 다시 실행해도 기준 시각이 밀리지 않는다.
```sql
update public.control_flags set active = false, reason = '해제: <원인·조치>', set_by = 'pm', set_at = now() where key = 'hold:program' and active;
```
  그 밖의 보류:
```sql
select * from public.control_flags where active;
update public.control_flags set active = false, reason = '해제: <원인·조치>', set_by = 'pm', set_at = now() where key = 'hold:bucket:ai_dev';
```

## 7. 예비비 이체 (reserve $5 → 버킷)
예비비는 직접 예약할 수 없다. PM이 이체하면 받는 버킷의 사용액이 줄고 예비 버킷의 사용액이 는다. 풀과 프로그램 합계는 그대로다. 예비 버킷의 이번 달 사용액이 $5를 넘지 않게 한다.
```sql
begin;
insert into public.cost_ledger (month, pool, bucket, kind, amount_usd, basis, detail) values
  ('2026-12-01', 'internal', 'reserve', 'adjust',  2.00, 'reserve_transfer', '{"to": "ai_dev", "by": "pm"}'),
  ('2026-12-01', 'internal', 'ai_dev',  'adjust', -2.00, 'reserve_transfer', '{"from": "reserve", "by": "pm"}');
select bucket, sum(case kind when 'release' then -amount_usd when 'bind' then 0 else amount_usd end) from public.cost_ledger
 where month = '2026-12-01' and bucket in ('reserve', 'ai_dev') group by bucket;   -- reserve ≤ 5 확인 후
commit;
```

## 8. 한도·추정 파라미터 변경 (PM 결정)
- 한도: `update public.budget_buckets set default_limit_usd = <값> where bucket = '<b>';` (다음 제출부터 적용)
- 팀원 배정: `update public.principal_budget set bucket = '<b>' where principal_id = '<id>';`
- 추정 파라미터는 새 버전으로 바꾼다. 이미 만든 예약은 만들 때의 값(요율·LLM 상한·Vision)으로 정산된다.
```sql
begin;
update public.estimate_params set active = false where active;
insert into public.estimate_params (version, active, params)
  select max(version) + 1, true, (select params from public.estimate_params where version = (select max(version) from public.estimate_params))
         || '{"k": 2.5, "source": "<근거>"}'::jsonb
  from public.estimate_params;
commit;
```
- Fargate 요율은 AWS Price List(서울, x86 4 vCPU·16 GB·임시 저장 40 GiB)로 다시 확인한다. 2026-11-01 기준 $0.27054/h.

## 9. 월 마감 (다음 달 3~5일)
1. 지난달의 열린 예약이 없는지 확인한다(§4 쿼리). 남아 있으면 sweep을 기다리거나 원인을 조사한다.
2. AWS와 Google 청구가 확정되면 `is_final = true` 스냅숏을 남긴다(§3, month = 지난달).
3. 차이를 기록한다(§3 비교 쿼리의 m을 지난달로 바꾼다). 필요하면 지난달 month로 `variance` adjust를 넣는다. 이번 달 한도에는 영향이 없다.
4. 원장 보관(선택): `\copy (select * from public.cost_ledger where month = '2026-12-01' order by id) to 'cost_ledger-2026-12.csv' csv header`

## 10. 거절 알림 메일
고객 요청이 비용 보호로 거절되면 운영 알림 메일이 온다. 메일에는 알람 이름과 건수만 있고 고객·작업·파일 정보는 없다. 어떤 작업인지는 `lavcca-dev-api` 로그의 `제출 거부:` 줄에서 본다.
| 알람 | 원인 | 같은 메일이 다시 오는 때 |
|---|---|---|
| `lavcca-customer-budget-exceeded` | 고객 예산 소진(402) | 마지막 거절 뒤 약 24시간 조용했다가 다시 거절될 때 |
| `lavcca-submit-blocked` | 보류·긴급 중단·예산 확인 불가(423·503) | 마지막 거절 뒤 약 1시간 조용했다가 다시 거절될 때 |
| `lavcca-budget-denied` | 접수 뒤 실행 직전 또는 분석 중 거부 | 5분 단위(억제 없음) |

알림은 로그를 나중에 세는 것이라 실패해도 거절은 그대로다. 예산을 늘려도 켜진 알람은 바로 꺼지지 않으며, 그동안 새 거절은 메일로 오지 않는다.

**알려진 한계(PM13200 수용):** 예산을 늘린 뒤 24시간 안에 다시 바닥나면 메일이 오지 않을 수 있다. 예산을 늘린 날에는 `제출 거부:` 로그나 남은 예산을 직접 확인한다.

## 11. 장애 시 동작 요약
| 상황 | 결과 |
|---|---|
| Supabase 장애·RPC 오류(제출) | 503 `BUDGET_UNAVAILABLE`, 큐에 넣지 않음 |
| Supabase 장애(디스패치) | RunTask 없이 메시지 재시도. 마지막 수신이면 failed로 바꾸고 예약 해제 |
| SQS 전송 실패 | queued→uploading 되돌림이 이 요청에서 일어났을 때만 해제한다(이미 실행 중이면 해제하지 않음) |
| RunTask 응답 유실 | 예약을 묶고 해제하지 않는다. 정산되거나, 끝내 정산이 없으면 전액 정산 |
| 동시 제출 | 한 건만 예약·queued. 진 쪽은 409이고 아무것도 해제하지 않는다 |
| 0011 미적용 상태에서 새 Lambda 배포 | 제출 503, 디스패치 실행 거부(안전한 쪽) |
