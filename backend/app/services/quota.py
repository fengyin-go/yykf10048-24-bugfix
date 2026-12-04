"""配额配置领域服务：额度台账的初始化、扣减与归还也集中在这里。

台账字段（除列表可见的「剩余额度」外）：
- 已扣减：本周期累计发出的扣额凭条数；
- 已归还：本周期凭未开工回执收回的额度数；
- 已占用：尚未归还的占用数，恒等于 已扣减 - 已归还；
- 当前周期：配额所属周期标识，登记时写在租约的「配额周期」上。

租约登记、回执核验都通过这里的函数改台账，保证三者一致。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class QuotaExhausted(Exception):
    """配额在当前周期已经没有可发放的额度。"""

    def __init__(self, quota_name: str):
        self.quota_name = quota_name
        super().__init__(quota_name)


def as_int(value: Any) -> int | None:
    """把台账里的数字读成整数；示例数据里的非数字文本返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def find_quota(quota_name: str) -> dict[str, Any] | None:
    from app.store import store

    for row in store.rows("quota"):
        if str(row.get("配额名称", "")).strip() == quota_name:
            return row
    return None


def period_label(row: dict[str, Any]) -> str:
    """当前周期标识；登记时原样写到租约，便于追溯额度属于哪个周期。"""
    current = str(row.get("当前周期", "") or "").strip()
    if current:
        return current
    kind = str(row.get("周期类型", "") or "").strip()
    return kind or "当前周期"


def remaining_of(row: dict[str, Any]) -> int | None:
    """可用余额；优先读「剩余额度」，其次按最大调用初始化。"""
    remaining = as_int(row.get("剩余额度"))
    if remaining is not None:
        return remaining
    return as_int(row.get("最大调用"))


def ledger_count(row: dict[str, Any], field: str) -> int:
    return as_int(row.get(field)) or 0


def allocate(quota_name: str, lease_id: int) -> tuple[str, str, str] | None:
    """占用一次额度并发放扣额凭条。

    返回 (凭条号, 周期标识, 附注)；配额未配置或台账不是数字时返回 None，
    表示该任务类型不受额度约束。余额不足抛出 QuotaExhausted。
    """
    row = find_quota(quota_name)
    if row is None:
        return None
    remaining = remaining_of(row)
    if remaining is None:
        return None
    if remaining <= 0:
        raise QuotaExhausted(quota_name)

    deducted = ledger_count(row, "已扣减") + 1
    occupied = ledger_count(row, "已占用") + 1
    row["剩余额度"] = str(remaining - 1)
    row["已扣减"] = str(deducted)
    row["已占用"] = str(occupied)
    row.setdefault("已归还", "0")
    period = period_label(row)
    receipt = f"QR-{row.get('id', 0)}-{deducted}"
    note = f"已扣减 1，扣额回执 {receipt}"
    return receipt, period, note


def release(quota_name: str, receipt: str = "") -> bool:
    """按未开工回执归还占用；同一占用只归还一次。

    返回是否真的发生了归还，调用方据此回写租约上的「配额状态」。
    """
    row = find_quota(quota_name)
    if row is None:
        return False
    occupied = ledger_count(row, "已占用")
    if occupied <= 0:
        return False
    # 判定并归还同一批已落账的占用：已归还数不能超过已扣减数，
    # 「已占用」恒等于 已扣减 - 已归还，余额回到 最大调用 - 已占用。
    deducted = ledger_count(row, "已扣减")
    returned = ledger_count(row, "已归还")
    if returned >= deducted:
        return False
    limit = as_int(row.get("最大调用")) or 0
    row["剩余额度"] = str(max(limit - occupied + 1, 0))
    row["已归还"] = str(returned + 1)
    row["已占用"] = str(occupied - 1)
    if receipt:
        row["最近归还凭据"] = receipt
    return True


class QuotaService(BaseModuleService):
    def after_create(self, entry):
        limit = as_int(entry.get("最大调用"))
        remaining = as_int(entry.get("剩余额度"))
        if remaining is None:
            remaining = limit
        if remaining is not None:
            entry["剩余额度"] = str(remaining)
        entry.setdefault("已扣减", "0")
        entry.setdefault("已归还", "0")
        entry.setdefault("已占用", "0")
        entry.setdefault("当前周期", str(entry.get("周期类型", "") or "当前周期"))

    MODULE = "quota"
    ENTITY = "配额"
    OPERATION_TERM = "配额确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["配额名称", "周期类型", "最大调用", "剩余额度", "负责人", "附注"]
    REQUIRED_FIELDS = ["配额名称", "周期类型", "最大调用"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"配额确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
