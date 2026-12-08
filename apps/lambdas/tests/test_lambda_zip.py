"""infra/README.md 의 Lambda zip 명령에 api·dispatcher·ip_ranges_updater 가 import 하는 로컬 모듈이 모두 있는지."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_readme_zip_has_every_local_import():
    """공용·sandbox Lambda 가 같은 zip 을 쓴다. 로컬 모듈 하나가 빠지면 공용 dispatcher 까지 import 실패."""
    lam = ROOT / "apps/lambdas"
    local = {p.stem for p in lam.glob("*.py")}
    need = set()
    for m in ("api", "dispatcher", "ip_ranges_updater"):
        need |= {m} | (set(re.findall(r"^(?:from|import) (\w+)", (lam / f"{m}.py").read_text(encoding="utf-8"), re.M)) & local)
    cmd = re.search(r"zip \.\./lambdas\.zip ([^`]+)`", (ROOT / "infra/README.md").read_text(encoding="utf-8")).group(1)
    assert need <= {f[:-3] for f in cmd.split()}, need - {f[:-3] for f in cmd.split()}
