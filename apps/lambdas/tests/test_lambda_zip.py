"""infra/README.md 의 Lambda zip 명령(공용·Proxy)이 실제로 동작하는 zip 을 만드는지.

- 공용 zip: api·dispatcher·ip_ranges_updater 가 import 하는 로컬 모듈이 모두 목록에 있는지.
- 두 zip 을 README 목록 그대로 만들어 격리된 인터프리터(-I, 저장소 경로 없음)에서 import 한다
  (2026-12-08: 문서 목록에 jobmsg.py 가 빠진 Proxy zip 이 ModuleNotFoundError 로 멈추는 것을 C 단계에서 발견).
- 함수 안 import 까지 포함해, 로컬도 표준 라이브러리도 아닌 모듈은 선언된 의존성(Proxy: requirements-proxy.txt)이나
  Lambda 런타임 제공(boto3·botocore)이어야 한다.
- 템플릿 ProxyCodeKey 설명의 파일 목록이 README 와 같아야 한다.
"""
import ast
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
LAM = ROOT / "apps/lambdas"
README = (ROOT / "infra/README.md").read_text(encoding="utf-8")
LOCAL = {p.stem for p in LAM.glob("*.py")}
RUNTIME = {"boto3", "botocore"}                      # Lambda python3.12 런타임이 제공
DIST_TO_MODULE = {"python-dateutil": "dateutil"}     # 배포 이름 ≠ import 이름


def public_files():
    return re.search(r"zip \.\./lambdas\.zip ([^`]+)`", README).group(1).split()


def proxy_files():
    return re.search(r"cp ((?:\w+\.py )+)\.\./proxy-pkg/", README).group(1).split()


def proxy_requirements():
    names = re.findall(r"^([A-Za-z0-9_.-]+)==", (LAM / "requirements-proxy.txt").read_text(encoding="utf-8"), re.M)
    return {DIST_TO_MODULE.get(n.lower(), n.lower().replace("-", "_")) for n in names}


def imports(path):
    """파일 안 모든 import(함수 안 포함)의 최상위 모듈 이름. 상대 import 는 없다."""
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module.split(".")[0])
    return out


def test_readme_zip_has_every_local_import():
    """공용·sandbox Lambda 가 같은 zip 을 쓴다. 로컬 모듈 하나가 빠지면 공용 dispatcher 까지 import 실패."""
    need = set()
    for m in ("api", "dispatcher", "ip_ranges_updater"):
        need |= {m} | (set(re.findall(r"^(?:from|import) (\w+)", (LAM / f"{m}.py").read_text(encoding="utf-8"), re.M)) & LOCAL)
    assert need <= {f[:-3] for f in public_files()}, need - {f[:-3] for f in public_files()}


@pytest.mark.parametrize("files, allowed_extra", [(public_files, set), (proxy_files, proxy_requirements)],
                         ids=["public", "proxy"])
def test_packaged_imports_are_local_stdlib_or_declared(files, allowed_extra):
    """함수 안 import 까지: 로컬이면 zip 에 있어야 하고, 아니면 표준 라이브러리·런타임·선언된 의존성이어야 한다."""
    names = files()
    packaged = {f[:-3] for f in names}
    used = set().union(*(imports(LAM / f) for f in names))
    missing_local = (used & LOCAL) - packaged
    undeclared = used - LOCAL - set(sys.stdlib_module_names) - RUNTIME - allowed_extra()
    assert not missing_local, f"zip 목록에 없는 로컬 모듈: {missing_local}"
    assert not undeclared, f"선언되지 않은 외부 의존성: {undeclared}"


@pytest.mark.parametrize("files, entry", [(public_files, ["api", "dispatcher", "ip_ranges_updater"]), (proxy_files, ["llm_proxy"])],
                         ids=["public", "proxy"])
def test_zip_from_readme_imports_in_isolation(tmp_path, files, entry):
    """README 목록 그대로 zip 을 만들고, 저장소 경로 없이(-I, 다른 작업 폴더) zip 안에서만 import 되는지."""
    z = tmp_path / "pkg.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for f in files():
            zf.write(LAM / f, f)
    code = (f"import sys; sys.path.insert(0, {str(z)!r})\n"
            f"for m in {entry!r}:\n"
            f"    mod = __import__(m)\n"
            f"    assert mod.__file__.startswith({str(z)!r}), (m, mod.__file__)\n"
            f"print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr[-800:]


def test_template_proxy_description_matches_readme():
    desc = re.search(r"Proxy zip \(([\w. ]+?) \+ requirements-proxy\.txt",
                     (ROOT / "infra/aws/cloudformation/lavcca-sandbox-dev.yaml").read_text(encoding="utf-8")).group(1)
    assert desc.split() == proxy_files()
