"""租约分配领域服务：登记时校验并扣减配额台账，扣额凭条随租约保存。

额度链路：
1. 登记先按「任务类型」找到配额，按其当前周期的已落账余额校验；
2. 通过后在同一写事务里占用一次额度、生成扣额回执并写回配额台账；
3. 同一租约编号（同一任务类型）的重复提交直接返回原租约和原扣额回执，
   不再重复扣额，额度耗尽后重试也能取回原凭条；
4. 撤回本身不归还额度，只有执行器补送「未开工」回执后才由回执核验归还。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.quota import QuotaExhausted, allocate


class LeaseService(BaseModuleService):
    def _create_entry(self, values):
        from app.store import store

        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        lease_number = str(values.get("租约编号") or "").strip()
        task_type = str(values.get("任务类型") or "").strip()

        replay = self._find_replay(lease_number, task_type)
        if replay is not None:
            # 重复提交已受理租约：只扣对应配额周期的一次额度，找回原凭条。
            replay["重复提交"] = True
            return replay, []

        try:
            allocation = allocate(task_type, lease_number)
        except QuotaExhausted as exc:
            return None, [
                f"配额「{exc.quota_name}」当前周期额度已用完，无法登记租约"
            ]

        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        if allocation is not None:
            receipt, allocated_period, note = allocation
            entry["扣额回执"] = receipt
            entry["扣额凭条"] = receipt
            entry["配额名称"] = task_type
            entry["配额周期"] = allocated_period
            entry["配额状态"] = "占用中"
            entry["配额附注"] = note
        rows.append(entry)
        self.after_create(entry)
        return entry, []

    def _find_replay(self, lease_number, task_type):
        """找回同一登记请求的原租约（含原扣额回执）。

        租约编号是一次登记请求的标识：同一编号、同一任务类型无论重试多少次、
        跨不跨配额周期，都只对应一次扣额，重试取回原凭条即可。
        """
        from app.store import store

        for row in store.rows(self.MODULE):
            if str(row.get("租约编号", "")).strip() != lease_number:
                continue
            recorded_type = str(row.get("配额名称") or row.get("任务类型") or "").strip()
            if recorded_type == task_type:
                return row
        return None

    def after_action(self, entry, action, before=None):
        if action == "回收确认" or entry.get("status") == "已撤回":
            self.revoke(entry, before=before, forced=(action == "回收确认"))

    def revoke(self, entry, before=None, reason="租约超时未确认", forced=False):
        """在已开启的租约事务内把租约撤回并写一条死信；重复撤回不重复写。

        只改租约状态和死信记录，不归还配额占用：额度要等执行器补送
        「未开工」回执后才由回执核验归还。已撤回的租约再执行「回收确认」
        只补记死信，不再重复撤回。
        """
        from app.store import store

        current = before if before is not None else entry.get("status")
        if current == "已撤回":
            if not forced:
                return False
            entry["撤回原因"] = reason
        else:
            entry["status"] = "已撤回"
            entry["pending"] = False
            entry["abnormal"] = True
            entry.setdefault("撤回原因", reason)
        dr = store.rows("deadletter")
        did = max((int(r.get("id", 0)) for r in dr), default=0) + 1
        dr.append({"id": did, "死信编号": f"DL-{entry['id']}",
            "原始队列": entry.get("任务类型", ""), "失败原因": reason,
            "重投次数": 0, "负责人": entry.get("负责人", ""), "附注": "",
            "status": "草稿", "pending": True, "abnormal": True})
        return True
    MODULE = "lease"
    ENTITY = "租约"
    OPERATION_TERM = "租约确认"
    ACTION_HOLD = None
    # 撤回会写死信队列，登记会写配额台账，都必须同事务落盘。
    LINKED_MODULES = ("quota", "deadletter")
    LIST_FIELDS = ["租约编号", "任务类型", "分配时间", "过期时间", "负责人", "附注"]
    REQUIRED_FIELDS = ["租约编号", "任务类型", "分配时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"租约确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
