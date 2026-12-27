"""예산 거부·판정 실패로 빠진 검사가 '제공하지 않는 매체'로 읽혀 검사 완료(full)가 되지 않는다(PM 81차 A-4, 합성 입력 — 모델 호출 없음).
범위 판정은 엔진이 매체별로 남긴 scan_scope 의 status·failed_axes 만 본다. 엔진이 거부를 checked 로 잘못 적으면 여기서는 알 수 없다."""
import pytest

import customer_result as c

OK = {"status": "checked"}
REFUSED = {"status": "failed", "reason": "budget_exceeded"}
A_FAILED = {"status": "partial", "failed_axes": ["A"]}


def scope(axis, code, left, scan):
    return c._item_scope({"check_status": "checked", "code": code, "axis": axis},
                         {"checked_labels": [code + "L01"], "unchecked_labels": left}, set(), scan, "full", "full")


@pytest.mark.parametrize("axis, code, left, scan, want", [
    ("A", "A01", ["A01L09"], {"speech": OK, "frames": REFUSED}, "partial"),      # 화면 판정 예산 거부 + 남은 라벨
    ("A", "A01", [], {"speech": OK, "frames": REFUSED}, "partial"),              # 남은 라벨이 없다고 적혀도
    ("A", "A01", ["A01L09"], {"speech": REFUSED, "frames": OK}, "partial"),      # 말 판정 전체 실패
    ("A", "A01", [], {"speech": REFUSED, "frames": OK}, "partial"),
    ("A", "A01", [], {"speech": A_FAILED, "frames": OK}, "partial"),             # 그 축의 판정만 실패
    ("A", "A01", ["A01L09"], {"speech": A_FAILED, "frames": OK}, "partial"),
    ("B", "B05", ["B05L09"], {"speech": A_FAILED, "frames": OK}, "partial"),     # 다른 축만 실패했어도 남은 라벨이 있으면 완료가 아니다
    ("A", "A01", [], {"speech": {"status": "partial"}, "frames": OK}, "partial"),
    ("A", "A01", [], None, "unknown"),                                           # 기록 없음
    ("A", "A01", ["A01L09"], {"speech": OK, "frames": OK}, "full"),              # 말·화면을 다 본 기록 + 보지 않는 매체의 라벨만
    ("B", "B05", [], {"speech": A_FAILED, "frames": OK}, "full"),                # 다른 축만 실패, 이 항목은 다 봄
])
def test_refused_or_failed_judgments_are_never_fully_checked(axis, code, left, scan, want):
    assert scope(axis, code, left, scan) == want
