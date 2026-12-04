"""租约分配-配额台账-扣额回执跨模块用例。

覆盖需求中的关键链路：余额落账、超额拒绝、重复提交只扣一次、
撤回不重复发放、未开工回执归还、旧请求取回原凭条。
"""
from __future__ import annotations

import pytest

from app.services import SERVICES
from app.store import store


Q3 = "季度配额Q3"
Q4 = "季度配额Q4"


@pytest.fixture()
def isolated():
    """给每个用例换一份独有的配额与租约数据，避免相互影响。"""
    names = (Q3, Q4)
    with store.edit("quota", "lease", "deadletter"):
        quota_rows = store.rows("quota")
        quota_rows[:] = [row for row in quota_rows if row.get("配额名称") not in names]
        quota_rows.extend([
            {"id": 100, "配额名称": Q3, "周期类型": "季度", "最大调用": "10",
             "剩余额度": "1", "已扣减": "9", "已归还": "0", "已占用": "9",
             "当前周期": "Q3", "status": "已确认", "pending": False, "abnormal": False},
            {"id": 101, "配额名称": Q4, "周期类型": "季度", "最大调用": "10",
             "剩余额度": "10", "已扣减": "0", "已归还": "0", "已占用": "0",
             "当前周期": "Q4", "status": "已确认", "pending": False, "abnormal": False},
        ])

        lease_rows = store.rows("lease")
        lease_rows[:] = [row for row in lease_rows
                         if str(row.get("任务类型", "")).startswith("租约分配样例")]
        deadletter_rows = store.rows("deadletter")
        deadletter_rows[:] = [
            row for row in deadletter_rows
            if str(row.get("死信编号", "")).startswith("DEAD-")
        ]
    yield


def quota_row(name):
    return next(row for row in store.rows("quota") if row.get("配额名称") == name)


def lease(name):
    return next(row for row in store.rows("lease") if row.get("租约编号") == name)


def register(number, task_type, worker="WORK-1"):
    service = SERVICES["lease"]
    return service.create_entry({
        "租约编号": number,
        "任务类型": task_type,
        "分配时间": "2026-12-04",
        "过期时间": "2026-12-04 23:59",
        "负责人": worker,
        "附注": "",
    })


def add_callback(number, lease_number, state):
    service = SERVICES["callback"]
    entry, missing = service.create_entry({
        "回执编号": number,
        "关联租约": lease_number,
        "回执状态": state,
        "回执时间": "2026-12-04 10:00",
        "负责人": "WORK-1",
        "附注": "",
    })
    assert entry is not None, missing
    return entry


def test_first_registration_lands_balance_and_second_is_rejected(isolated):
    first, missing = register("LEAS-Q3-1", Q3)
    assert first is not None and not missing
    assert first["扣额回执"]
    assert quota_row(Q3)["剩余额度"] == "0"
    assert quota_row(Q3)["已扣减"] == "10"
    assert quota_row(Q3)["已占用"] == "10"

    second, errors = register("LEAS-Q3-2", Q3)
    # 额度用完时新的登记不能发出成功凭据，也不会多出可确认的草稿。
    assert second is None
    assert errors and "额度已用完" in errors[0]
    assert not any(row.get("租约编号") == "LEAS-Q3-2"
                   for row in store.rows("lease"))
    assert quota_row(Q3)["剩余额度"] == "0"


def test_duplicate_submit_deducts_once_across_periods(isolated):
    first, _ = register("LEAS-Q3-1", Q3)
    assert quota_row(Q3)["已扣减"] == "10"

    replay, missing = register("LEAS-Q3-1", Q3)
    assert replay is not None and not missing
    assert replay["id"] == first["id"]
    assert replay["扣额回执"] == first["扣额回执"]
    assert replay.get("重复提交") is True
    assert quota_row(Q3)["已扣减"] == "10"  # 未再扣一次

    # 额度耗尽后，原登记请求重试仍能找回原扣额回执。
    retry, errors = register("LEAS-Q3-1", Q3)
    assert retry is not None and not errors
    assert retry["扣额回执"] == first["扣额回执"]
    assert quota_row(Q3)["剩余额度"] == "0"


def test_withdraw_does_not_reissue_or_touch_ledger(isolated):
    first, _ = register("LEAS-Q3-1", Q3)
    lease_service = SERVICES["lease"]

    # 第一份执行器开工后断线：值班员立即撤回。
    result, _ = lease_service.run_action(first["id"], "撤回记录")
    assert result["status"] == "已撤回"
    assert quota_row(Q3)["剩余额度"] == "0"
    assert quota_row(Q3)["已占用"] == "10"

    # 撤回后同一份额度不能发给第二份登记。
    second, errors = register("LEAS-Q3-2", Q3)
    assert second is None and errors

    # 另一个配额周期的独立额度仍可发放。
    other, errors = register("LEAS-Q4-1", Q4)
    assert other is not None and not errors
    assert other["扣额回执"]
    assert quota_row(Q4)["剩余额度"] == "9"


def test_not_started_callback_returns_occupancy_once(isolated):
    first, _ = register("LEAS-Q3-1", Q3)
    callback = add_callback("CALL-Q3-1", "LEAS-Q3-1", "执行器未开工")
    assert callback["配额归还"] == first["扣额回执"]
    assert quota_row(Q3)["剩余额度"] == "1"
    assert quota_row(Q3)["已占用"] == "9"
    assert quota_row(Q3)["已归还"] == "1"
    assert lease("LEAS-Q3-1")["配额状态"] == "已归还"

    # 另一轮重复补送同一张回执，占用只归还一次。
    callback2 = add_callback("CALL-Q3-2", "LEAS-Q3-1", "执行器未开工")
    assert "配额归还" not in callback2
    assert quota_row(Q3)["剩余额度"] == "1"
    assert quota_row(Q3)["已占用"] == "9"

    # 归还之后，额度可以真正发给新的登记；旧请求重送仍取原凭条、不再扣额。
    fresh, errors = register("LEAS-Q3-2", Q3)
    assert fresh is not None and not errors
    assert fresh["扣额回执"] != first["扣额回执"]
    assert quota_row(Q3)["剩余额度"] == "0"
    retry, errors = register("LEAS-Q3-1", Q3)
    assert retry is not None and not errors
    assert retry["扣额回执"] == first["扣额回执"]
    assert quota_row(Q3)["已扣减"] == "11"  # 首次 + 新登记，重试未扣


def test_quota_detail_exposes_balance(isolated):
    register("LEAS-Q3-1", Q3)
    items, total = SERVICES["quota"].list_entries(page=1, size=200)
    row = next(item for item in items if item.get("配额名称") == Q3)
    assert row["剩余额度"] == "0"
    assert total >= 2


def test_callback_action_kind_does_not_double_return(isolated):
    first, _ = register("LEAS-Q3-1", Q3)
    add_callback("CALL-Q3-1", "LEAS-Q3-1", "未开工")
    callback_service = SERVICES["callback"]
    callbacks, _ = callback_service.list_entries(page=1, size=200)
    call = next(row for row in callbacks if row.get("回执编号") == "CALL-Q3-1")
    callback_service.run_action(call["id"], "回执确认")
    callback_service.run_action(call["id"], "撤回记录")
    assert quota_row(Q3)["剩余额度"] == "1"
    assert quota_row(Q3)["已占用"] == "9"
