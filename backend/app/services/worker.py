"""执行器状态领域服务：登记时检测心跳超时，把对应租约撤回并写死信。

执行器断线只是「未开工」，撤回租约不会归还配额占用；额度要等回执核验
收到未开工回执后才归还，保证断线期间同一份额度不会再发给第二笔。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services import lease as lease_module


class WorkerService(BaseModuleService):
    def after_create(self, entry):
        from datetime import datetime, timedelta
        from app.store import store
        try:
            last = datetime.strptime(entry.get("上次心跳", ""), "%Y-%m-%d %H:%M")
            if datetime.now() - last > timedelta(seconds=30):
                entry["abnormal"] = True
                for lease in store.rows("lease"):
                    if lease.get("负责人") == entry.get("执行器编号"):
                        lease_module.LeaseService().revoke(lease, reason="执行器断线未开工")
        except ValueError:
            pass
    MODULE = "worker"
    ENTITY = "执行器"
    OPERATION_TERM = "状态确认"
    ACTION_HOLD = None
    # 断线执行器对应的租约会被撤回，撤回会写死信队列。
    LINKED_MODULES = ("lease", "deadletter")
    LIST_FIELDS = ["执行器编号", "运行状态", "当前任务", "上次心跳", "负责人", "附注"]
    REQUIRED_FIELDS = ["执行器编号", "运行状态", "当前任务"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"状态确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
