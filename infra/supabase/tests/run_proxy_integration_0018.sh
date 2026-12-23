#!/usr/bin/env bash
# run_proxy_integration_0018.sh — 실제 llm_proxy.handler ↔ 격리 PostgreSQL(…0016 + 0018) 통합. AWS·유료 모델 호출 없음(가짜 ECS·Gemini).
#   Proxy 역할 로그인 암호는 이 일회용 컨테이너 안에서만 정한다.   bash infra/supabase/tests/run_proxy_integration_0018.sh
HERE0="$(cd "$(dirname "$0")" && pwd)"
eval "$(sed -n '/^set -uo pipefail/,/^echo "이미지/p' "$HERE0/run_isolated_0012.sh" | sed '$d' | sed 's/lavcca-sb0012-/lavcca-sbi18-/')"
PORT="$(docker port "$A" 5432/tcp | head -1 | sed 's/.*://')"
PW_PUB="pub-$$-$RANDOM"; PW_SBX="sbx-$$-$RANDOM"; PW_ADM="test-$$"
base >/dev/null && for m in 0012_sandbox_llm_meter 0013_jobs_risk_genre 0014_llm_budget_busy 0015_sandbox_risk_budget 0016_jobs_canceled; do
  mig "migrations/$m.sql" >/dev/null || { echo "준비 실패 $m"; exit 2; }; done
sql postgres -1 < "$SB/migrations/0018_public_llm_meter.sql" >/dev/null || { echo "0018 적용 실패"; exit 2; }
sql supabase_admin -c "alter role lavcca_llm_proxy_public login password '$PW_PUB'" -c "alter role lavcca_llm_proxy login password '$PW_SBX'" \
  -c "alter role supabase_admin password '$PW_ADM'" >/dev/null
svc "select public.lavcca_create_internal_job('i18_p1', 'minkyu', 'uploads/i18_p1/a.mp4', 'a.mp4', false)" >/dev/null
svc "select public.lavcca_budget_submit('i18_p1', 'minkyu', null, 1)" >/dev/null
svc "select public.lavcca_create_sandbox_job('i18_s1', 'jihu', 'internal/jihu/i18_s1/a.mp4', 'a.mp4')" >/dev/null
svc "select public.lavcca_budget_submit('i18_s1', 'jihu', null, 1)" >/dev/null
sql postgres -c "update public.jobs set status = 'running', attempt_id = 'cccccccc-0000-4000-8000-000000000101', started_at = now() where id = 'i18_p1'" \
  -c "update public.jobs set status = 'running', attempt_id = 'dddddddd-0000-4000-8000-000000000101', started_at = now() where id = 'i18_s1'" >/dev/null
same "$(svc "select public.lavcca_budget_bind('i18_p1', 'cccccccc-0000-4000-8000-000000000101')->>'code'")" BOUND &&
same "$(svc "select public.lavcca_budget_bind('i18_s1', 'dddddddd-0000-4000-8000-000000000101')->>'code'")" BOUND || { echo "시드 실패"; exit 2; }
cd "$SB/../.." && uv run -q --python 3.11 --with-requirements requirements-dev.txt python "$HERE0/proxy_integration_0018.py" "$PORT" "$PW_PUB" "$PW_SBX" "$PW_ADM"
