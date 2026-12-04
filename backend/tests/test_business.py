#跨模块测试-租约调度网关
import pytest
from app.store import store
from app.services import SERVICES

class TestCrossModule:
    def test_seed_loaded(self):
        assert len(store.module_names()) >= 18

    def test_create_confirm(self):
        svc = list(SERVICES.values())[0]
        values = dict(zip(svc.LIST_FIELDS, svc.LIST_FIELDS))
        entry, missing = svc.create_entry(values)
        assert entry is not None, missing
        assert entry["status"] == svc.STATUS_ORDER[0]

    def test_all_listable(self):
        for name in store.module_names():
            svc = SERVICES.get(name)
            if svc:
                items, total = svc.list_entries(page=1, size=5)
                assert total >= 0

    def test_invalid_action(self):
        svc = list(SERVICES.values())[0]
        result, msg = svc.run_action(99999, "fake")
        assert result is None

    def test_missing_required(self):
        svc = SERVICES["lease"]
        entry, missing = svc.create_entry({})
        assert entry is None
        assert all(field in svc.REQUIRED_FIELDS for field in missing)

    def test_snapshot(self):
        for svc in SERVICES.values():
            snap = svc.domain_snapshot()
            assert snap["module"] == svc.MODULE
            assert "count" in snap

    def test_negative_action(self):
        for svc in SERVICES.values():
            if svc.NEGATIVE_ACTIONS:
                items, _ = svc.list_entries(page=1, size=5)
                if items:
                    entry = svc.get_entry(items[0]["id"])
                    if entry:
                        result, _ = svc.run_action(entry["id"], svc.NEGATIVE_ACTIONS[0])
                        if result:
                            assert result.get("abnormal")
                            break

    def test_overview(self):
        ov = store.overview()
        assert "cards" in ov

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
