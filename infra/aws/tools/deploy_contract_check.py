"""
deploy_contract_check.py — 승인된 배포 계약(JSON)과 실제 값을 비교한다. 읽기 전용이며 아무것도 배포하지 않는다.

  python infra/aws/tools/deploy_contract_check.py <계약.json> <후보 이름> template <템플릿 폴더>
  python infra/aws/tools/deploy_contract_check.py <계약.json> <후보 이름> changeset <스택> <변경 세트>   # 실행하기 전
  python infra/aws/tools/deploy_contract_check.py <계약.json> <후보 이름> deployed                       # 배포한 뒤
  python infra/aws/tools/deploy_contract_check.py <계약.json> <후보 이름> db-sql                          # PM 이 돌릴 조회문만 출력
  python infra/aws/tools/deploy_contract_check.py <계약.json> <후보 이름> web <lavcca-build.json> <호스팅 입력값.json>   # 계정 확인 말고는 AWS 조회 없음

하나라도 다르면 종료 코드 1. 계약에 승인 기록이 없거나, 후보 이름·AWS 계정이 계약과 다르면 조회 전에 멈춘다.
기대값: 문자열 = 그 값, null = 없어야 함, "<set>" = 비어 있지 않아야 함(값은 출력하지 않음).
계약 예시는 deploy_contract.example.json (승인 기록이 비어 있어 그대로는 거부된다).
계약에 없는 입력값 이름이 스택에 있으면 실패한다. 일부러 비교하지 않을 이름은 스택의 "unchecked" 목록에 적는다(변경 세트에서는 지금 값 그대로여야 한다).
한계: 비밀값 입력(NoEcho)은 **** 로만 와서 바뀌어도 알 수 없다. 엔진 커밋은 이미지에 표시가 없어 digest 일치와 빌드 기록으로 확인한다.
AWS_PROFILE 은 부르는 쪽이 정한다. DB 에는 접속하지 않는다 — db-sql 의 결과는 사람이 확인한다.
"""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

SET = "<set>"
READ_ONLY = ("describe-", "get-", "list-")
HIDE = re.compile(r"secret|token|password|arn|api_key", re.I)
IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")


class Check:
    def __init__(self, contract: dict, run=subprocess.run, out=print):
        self.c, self.run, self.out, self.bad = contract, run, out, 0

    def aws(self, *a):
        if not a[1].startswith(READ_ONLY):   # 이 도구로는 배포·변경 명령을 보낼 수 없다
            raise SystemExit(f"중단: 읽기 전용이 아닌 명령 {a[0]} {a[1]}")
        r = self.run(["aws", *a, "--region", self.c["environment"]["region"], "--output", "json"], capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(f"중단: 조회 실패 {a[0]} {a[1]}")   # stderr 에는 계정 번호가 섞일 수 있어 출력하지 않는다
        return json.loads(r.stdout or "null")

    def ok(self, name, got, want):
        good = bool(got) if want == SET else got == want
        self.bad += not good
        hide = want == SET or HIDE.search(name) or re.search(r"\d{12}|\*{4}", f"{got}{want}")
        self.out(("PASS " if good else "FAIL ") + name + ("" if good or hide else f": 실제 {got!r}, 기대 {want!r}"))

    def guard(self, candidate):
        if not str(self.c.get("approval") or "").strip():
            raise SystemExit("중단: 계약에 승인 기록(approval)이 없다")
        if candidate != self.c.get("candidate"):
            raise SystemExit("중단: 후보 이름이 계약과 다르다")
        if not all(self.c.get(k) for k in ("stacks", "lambda_env", "task_definitions", "db")):   # 비교 0건이 "전부 일치"가 되지 않게
            raise SystemExit("중단: 계약에 stacks·lambda_env·task_definitions·db 가운데 빠지거나 빈 항목이 있다")
        commits = self.c.get("commits") or {}
        if not all(re.fullmatch(r"[0-9a-f]{40}", str(commits.get(k) or "")) for k in ("api", "worker", "engine", "proxy")):
            raise SystemExit("중단: 계약의 commits(api·worker·engine·proxy)는 40자 커밋이어야 한다")
        named = re.findall(r"[0-9a-f]{40}", json.dumps([s.get("parameters") for s in self.c["stacks"].values()]))
        if set(named) - set(commits.values()):   # 코드 키에 든 커밋은 commits 에 적힌 것이어야 한다
            raise SystemExit("중단: 입력값에 든 커밋이 계약의 commits 에 없다")
        worker = self.c["stacks"].get("lavcca-worker-dev")
        if worker is not None and worker["parameters"].get("PublicLlmProxy") != "true":   # 새 워커는 Proxy 없이는 분석 전에 멈춘다(PM 99차 C16)
            raise SystemExit("중단: 워커 스택은 PublicLlmProxy=true 인 계약으로만 배포한다")
        account = self.aws("sts", "get-caller-identity")["Account"]
        if hashlib.sha256(account.encode()).hexdigest() != self.c["environment"]["account_sha256"]:
            raise SystemExit("중단: 지금 AWS 계정이 계약의 환경과 다르다")

    def stack(self, name):
        if name not in self.c["stacks"]:
            raise SystemExit(f"중단: 계약에 없는 스택 {name}")
        return self.c["stacks"][name]

    def template_hash(self, name, body):   # CloudFormation 은 ASCII 가 아닌 글자를 ? 로 바꿔 보관한다 → 같은 규칙으로 맞춰 비교
        text = body if isinstance(body, str) else json.dumps(body, sort_keys=True)
        self.ok(f"{name} 템플릿", hashlib.sha256(re.sub(r"[^\x00-\x7f]", "?", text).encode()).hexdigest(), self.stack(name)["template_sha256"])

    def params(self, name, got):
        spec = self.stack(name)
        for k, want in spec["parameters"].items():
            self.ok(f"{name} {k}", got.get(k), want)
        self.ok(f"{name} 계약에 없는 입력값 이름", sorted(set(got) - set(spec["parameters"]) - set(spec.get("unchecked", []))), [])

    def template(self, folder):
        for name in self.c["stacks"]:
            self.template_hash(name, (Path(folder) / f"{name}.yaml").read_text(encoding="utf-8"))

    def changeset(self, name, change_set):
        spec, target = self.stack(name), ("--stack-name", name, "--change-set-name", change_set)
        c = self.aws("cloudformation", "describe-change-set", *target)
        self.ok("실행 대기 상태", c.get("ExecutionStatus"), "AVAILABLE")
        self.ok("변경 목록을 끝까지 받음", c.get("NextToken"), None)
        self.template_hash(name, self.aws("cloudformation", "get-template", *target, "--template-stage", "Original")["TemplateBody"])
        new = {p["ParameterKey"]: p.get("ParameterValue") for p in c.get("Parameters", [])}
        self.params(name, new)
        now = {p["ParameterKey"]: p.get("ParameterValue")
               for p in self.aws("cloudformation", "describe-stacks", "--stack-name", name)["Stacks"][0].get("Parameters", [])}
        self.ok("비교하지 않는 입력값은 지금 값 그대로", sorted(k for k in new if k not in spec["parameters"] and (k not in now or new[k] != now[k])), [])
        rows = [x["ResourceChange"] for x in c.get("Changes", [])]
        self.ok("삭제·교체는 계약에 적힌 것만", sorted(r["LogicalResourceId"] for r in rows if (r["Action"] == "Remove" or r.get("Replacement") in ("True", "Conditional"))
                                            and r["LogicalResourceId"] not in spec.get("may_replace", [])), [])
        for r in rows:
            self.out(f"      {r['Action']} {r['LogicalResourceId']} {r['ResourceType']} {r.get('Replacement', '')}")

    def deployed(self):
        for name in self.c["stacks"]:
            s = self.aws("cloudformation", "describe-stacks", "--stack-name", name)["Stacks"][0]
            self.ok(f"{name} 상태", s["StackStatus"] in ("CREATE_COMPLETE", "UPDATE_COMPLETE"), True)
            self.params(name, {p["ParameterKey"]: p.get("ParameterValue") for p in s.get("Parameters", [])})
            self.template_hash(name, self.aws("cloudformation", "get-template", "--stack-name", name, "--template-stage", "Original")["TemplateBody"])
        for ref, want in self.c.get("lambda_env", {}).items():   # "스택/논리 이름"
            stack, logical = ref.split("/")
            fn = self.aws("cloudformation", "describe-stack-resource", "--stack-name", stack, "--logical-resource-id", logical)["StackResourceDetail"]["PhysicalResourceId"]
            env = (self.aws("lambda", "get-function-configuration", "--function-name", fn).get("Environment") or {}).get("Variables") or {}
            for k, v in want.items():
                self.ok(f"{ref} {k}", env.get(k), v)
        for family, want in self.c.get("task_definitions", {}).items():
            td = self.aws("ecs", "describe-task-definition", "--task-definition", family)["taskDefinition"]
            box = next(x for x in td["containerDefinitions"] if x["name"] == want["container"])
            self.ok(f"{family} 이미지 digest", box["image"].rpartition("@")[2], want["image_digest"])
            env = {x["name"]: x["value"] for x in box.get("environment", [])}
            for k, v in want["environment"].items():
                self.ok(f"{family} {k}", env.get(k), v)

    def db_sql(self):
        rows = []
        for migration, probe in sorted(self.c.get("db", {}).items()):
            kind, _, name = probe.partition(":")
            table, _, column = name.partition(".")
            if not all(IDENT.match(x) for x in (table, column or "x")) or kind not in ("function", "table", "column"):
                raise SystemExit(f"중단: 계약의 DB 확인 항목 형식 오류 {migration}")
            test = {"function": f"exists(select 1 from pg_proc p join pg_namespace n on n.oid = p.pronamespace where n.nspname = 'public' and p.proname = '{table}')",
                    "table": f"to_regclass('public.{table}') is not null",
                    "column": f"exists(select 1 from information_schema.columns where table_schema = 'public' and table_name = '{table}' and column_name = '{column}')"}[kind]
            rows.append(f"select '{int(migration):04d}' as migration, {test} as present")
        self.out("-- 읽기 전용. 모든 행의 present 가 t 여야 한다. f 가 하나라도 있으면 배포하지 않는다.")
        self.out("\nunion all\n".join(rows) + "\norder by 1;")


    def web(self, manifest, params):
        """프론트 빌드에 박힌 주소와 호스팅 스택(lavcca-web-hosting) 입력값. 다르면 응답 헤더 CSP 가 화면의 접속을 막는다."""
        m = json.loads(Path(manifest).read_text(encoding="utf-8"))
        p = {x["ParameterKey"]: x.get("ParameterValue") for x in json.loads(Path(params).read_text(encoding="utf-8"))}
        for key, name in (("api_origin", "ApiOrigin"), ("auth_origin", "AuthOrigin"), ("upload_origin", "UploadOrigin")):
            self.ok(f"web {name} = 빌드 {key}", p.get(name), m.get(key) or object())   # 빌드에 값이 없으면 실패
        if p.get("DomainName"):   # 사용자 도메인이면 화면 주소를 미리 안다. 기본 주소는 스택을 만든 뒤 사람이 대조한다
            self.ok("web 빌드 app_origin = https://DomainName", m.get("app_origin"), "https://" + p["DomainName"])
        else:
            self.out("사람이 확인: 빌드 app_origin 과 스택 출력 WebOrigin(DomainName 입력 없음)")
        self.ok("web 빌드 dirty", m.get("dirty"), False)
        self.ok("web 빌드 commit = 계약 commits.frontend", m.get("commit"), self.c["commits"].get("frontend") or object())


def main(argv, run=subprocess.run, out=print) -> int:
    if len(argv) < 3 or argv[2] not in ("template", "changeset", "deployed", "db-sql", "web"):
        out(__doc__)
        return 2
    check = Check(json.loads(Path(argv[0]).read_text(encoding="utf-8")), run, out)
    check.guard(argv[1])
    {"template": check.template, "changeset": check.changeset, "deployed": check.deployed, "db-sql": check.db_sql, "web": check.web}[argv[2]](*argv[3:])
    out("사람이 확인: 이미지 digest 와 worker·engine 커밋의 연결(빌드 기록), 비밀값 입력(****)")
    out("전부 일치" if not check.bad else f"중단: {check.bad}개 다름")
    return int(bool(check.bad))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
