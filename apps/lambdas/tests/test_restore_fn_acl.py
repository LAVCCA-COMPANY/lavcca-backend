"""복원 뒤 함수 실행 권한 허용 목록이 마이그레이션과 어긋나지 않는지(정적 검사 — DB 없음).

새 마이그레이션이 public 함수를 만들면 post_restore.sql 과 tests/fn_acl_verify.sql 의 목록에 넣어야 한다.
빠지면 복원 뒤 그 함수가 닫힌 채로 남고(서비스 장애) 복원 판정이 실패한다 — 여기서 먼저 잡는다.
"""
import re
from pathlib import Path

SB = Path(__file__).resolve().parents[3] / "infra/supabase"


def _verify_list():
    sql = (SB / "tests/fn_acl_verify.sql").read_text(encoding="utf-8")
    body = sql.split("as (values", 1)[1].split("), act as", 1)[0]
    return dict(re.findall(r"\('([a-z_0-9]+\([^']*\))', '([a-z_]*)'\)", body))


def _post_restore_list(name):
    sql = (SB / "rollback/post_restore.sql").read_text(encoding="utf-8")
    body = sql.split(f"{name} constant text[] := array[", 1)[1].split("];", 1)[0]
    return set(re.findall(r"'([^']+)'", body))


def test_post_restore_and_verify_lists_match():
    want = _verify_list()
    assert set(want.values()) == {"", "service_role", "lavcca_llm_proxy", "lavcca_llm_proxy_public"}
    assert _post_restore_list("sr") == {s for s, r in want.items() if r == "service_role"}
    assert _post_restore_list("px") == {s for s, r in want.items() if r == "lavcca_llm_proxy"}
    assert _post_restore_list("pp") == {s for s, r in want.items() if r == "lavcca_llm_proxy_public"}


def test_every_migration_function_is_listed():
    listed = {s.split("(", 1)[0] for s in _verify_list()}
    created = set()
    for f in sorted((SB / "migrations").glob("*.sql")):
        created |= set(re.findall(r"create\s+(?:or\s+replace\s+)?function\s+public\.([a-z_0-9]+)", f.read_text(encoding="utf-8"), re.I))
    assert created, "마이그레이션에서 함수를 찾지 못함(정규식 확인)"
    assert created - listed == set(), f"허용 목록에 없는 함수: {sorted(created - listed)}"


_TYPES = {"timestamptz": "timestamp with time zone", "int": "integer", "int4": "integer", "int2": "smallint",
          "int8": "bigint", "bool": "boolean"}


def _norm(name, args):
    return name + "(" + ", ".join(_TYPES.get(a.strip().lower(), a.strip().lower()) for a in args.split(",") if a.strip()) + ")"


def test_migration_grants_match_allowlist():
    """마이그레이션의 `grant execute on function … to 역할` (시그니처, 역할) 집합 = 허용 목록. 인자·역할이 바뀌어도 잡는다."""
    granted = set()
    for f in sorted((SB / "migrations").glob("*.sql")):
        sql = re.sub(r"--[^\n]*", "", f.read_text(encoding="utf-8"))
        for fns, roles in re.findall(r"grant\s+execute\s+on\s+function\s+(.*?)\s+to\s+([a-z_, ]+?)\s*;", sql, re.I | re.S):
            for name, args in re.findall(r"public\.([a-z_0-9]+)\s*\(([^)]*)\)", fns, re.I):
                granted |= {(_norm(name, args), r.strip()) for r in roles.split(",")}
    want = {(s, r) for s, r in _verify_list().items() if r}
    assert granted == want, f"마이그레이션에만: {sorted(granted - want)} / 목록에만: {sorted(want - granted)}"


def test_every_table_is_in_post_restore():
    """N-058: 새 표를 post_restore 에 넣지 않으면 복원 뒤 기본 권한(anon 전체)이 남는다."""
    import re
    from pathlib import Path
    sb = Path(__file__).resolve().parents[3] / "infra/supabase"
    text = "".join(re.sub(r"--.*", "", f.read_text(encoding="utf-8")) for f in sorted((sb / "migrations").glob("*.sql")))
    tables = set(re.findall(r"create table (?:if not exists )?public\.(\w+)", text, re.I))
    restore = re.sub(r"--.*", "", (sb / "rollback/post_restore.sql").read_text(encoding="utf-8"))
    assert len(tables) > 20 and not {t for t in tables if not re.search(rf"(public\.|'){t}\b", restore)}
