"""回执核验领域服务：执行器回执落账，凭未开工回执归还配额占用。

租约登记时已经扣减额度并留下「扣额回执」。执行器后续补送回执：
- 未开工（未启动/未开始）的回执到场时，凭原扣额回执归还该次占用，
  并把租约上的「配额状态」回写为已归还；
- 开工回执表示额度已经实际消费，占用保持不变；此时执行器断线或
  值班员撤回都只是租约状态变化，不会把额度退回去；
- 同一租约只归还一次，重复补送回执不会把额度加回去两次。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.quota import release


NOT_STARTED_MARKERS = ("未开工", "未启动", "未开始")


class CallbackService(BaseModuleService):
    def after_create(self, entry):
        self._settle_quota(entry)

    def after_action(self, entry, action, before=None):
        # 三个动作都会走到这里；靠租约上的占用状态保证同一占用只归还一次。
        self._settle_quota(entry)

    def _settle_quota(self, entry):
        from app.store import store

        state = str(entry.get("回执状态", "") or "")
        if not any(marker in state for marker in NOT_STARTED_MARKERS):
            # 开工回执代表额度已实际消费，不归还；
            # 未开工回执（含另一轮补送的那张）才归还占用。
            return
        requested = str(entry.get("关联租约", "") or "").strip()
        if not requested:
            return
        lease = next(
            (row for row in store.rows("lease")
             if str(row.get("租约编号", "")).strip() == requested),
            None,
        )
        if lease is None or lease.get("配额状态") != "占用中":
            return
        receipt = str(lease.get("扣额回执") or lease.get("扣额凭条") or "")
        quota_name = str(lease.get("配额名称") or lease.get("任务类型") or "").strip()
        if not receipt or not quota_name:
            # 没有扣额回执的租约不受配额约束，也没有可归还的占用。
            return
        if release(quota_name, receipt):
            lease["配额状态"] = "已归还"
            lease["归还回执"] = receipt
            entry["配额归还"] = receipt

    MODULE = "callback"
    ENTITY = "回执"
    OPERATION_TERM = "回执确认"
    ACTION_HOLD = None
    LINKED_MODULES = ("quota", "lease")
    LIST_FIELDS = ["回执编号", "关联租约", "回执状态", "回执时间", "负责人", "附注"]
    REQUIRED_FIELDS = ["回执编号", "关联租约", "回执状态"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"回执确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
