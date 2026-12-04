"""S14/S15 交接补录验收测试。

覆盖任务叙述中的全部硬性约定：
- 缺位置登记可按原标本号 / 来源样本查到，待补状态出不了回执；
- 三份交叠申请并发提交时，同一标本只有一个在用位置、同一位置不重分；
- 更正交接单对同标本旧 A 申请的取代与 S15（仅限 A）失败项从原单继续；
- 幂等键 / 业务指纹重试读取第一次处理结果，不重复分配；
- 交接页 / 样本页空态必须据原单说明 S15 当班能否办理；
- 回执快照当时实际接收地，交接后调位不改旧回执，未接收事项可继续。

测试使用唯一编码并在结束时清理，不污染共享仓库数据。
"""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.handover import (
    HANDOVER_TABLES,
    handover_service as h,
)
from app.services import SERVICES


@pytest.fixture()
def prefix():
    return "UT" + uuid.uuid4().hex[:8]


@pytest.fixture()
def cleanup(prefix):
    yield prefix
    # 清理本次测试写入的全部相关集合与标本 / 样本行。
    with h._tx() as db:
        tables = h._load_all(db)
        for table in HANDOVER_TABLES:
            tables[table] = [
                row for row in tables[table]
                if prefix not in json_dumps(row)
            ]
        tables["specimen"] = [
            row for row in tables["specimen"]
            if prefix not in str(row.get("标本编号", "")) and prefix not in str(row.get("来源样本", ""))
        ]
        tables["sample"] = [
            row for row in tables["sample"]
            if prefix not in str(row.get("样本编号", ""))
        ]
        h._save_all(db, tables)


def json_dumps(row) -> str:
    import json

    return json.dumps(row, ensure_ascii=False)


def make_pair(prefix: str):
    """构造 S14 型（A/B 均可）与 S15 型（仅限 A）两个待补标本及凭证。"""
    code14, sample14 = f"{prefix}14", f"S-{prefix}14"
    code15, sample15 = f"{prefix}15", f"S-{prefix}15"
    r14 = h.create_voucher({
        "标本编号": code14, "来源样本": sample14, "经办人": "原经办人",
        "备注": "保存位置缺失",
    })
    r15 = h.create_voucher({
        "原标本号": code15, "样本编号": sample15, "经办人": "S15当班",
        "位置限制": "A",
    })
    assert r14["ok"] and r15["ok"]
    return code14, sample14, code15, sample15


class TestMissingLocationRegistration:
    def test_voucher_keeps_original_code_and_source(self, cleanup):
        code14, sample14, _, _ = make_pair(cleanup)
        voucher = h.get_voucher(code14)
        assert voucher is not None
        assert voucher["原标本号"] == code14
        assert voucher["来源样本"] == sample14
        assert voucher["凭证状态"] == "待补位置"

        # 用样本号（来源样本）能在标本列表里找到标本，且显示待补位置。
        items, total = SERVICES["specimen"].list_entries(
            filters={"来源样本": sample14}, page=1, size=20)
        assert total == 1 and items[0]["标本编号"] == code14
        assert items[0]["保存位置"] == "待补"
        assert items[0].get("位置状态") == "待补"

        # 样本页面查看交接为空并说明原因。
        view = h.handover_by_sample(sample14)
        assert view["empty"] is True and view["can_receive"] is False
        assert "待补" in view["reason"] and "回执" in view["reason"]

        # 待补状态出不了交接回执。
        denied = h.receive_specimen(code14, {"交接员": "周"})
        assert denied["ok"] is False

    def test_create_voucher_requires_code_and_sample(self, cleanup):
        bad = h.create_voucher({"经办人": "x"})
        assert bad["ok"] is False and "原标本号" in bad["message"]
        bad2 = h.create_voucher({"标本编号": f"{cleanup}X"})
        assert bad2["ok"] is False and "来源样本" in bad2["message"]

    def test_voucher_registration_is_idempotent(self, cleanup):
        code14, sample14, _, _ = make_pair(cleanup)
        again = h.create_voucher({"标本编号": code14, "来源样本": sample14})
        assert again["ok"] is True and again.get("replayed") is True
        assert again["entry"]["id"] == h.get_voucher(code14)["id"]


class TestConcurrentOverlap:
    def test_three_overlapping_applications_invariants(self, cleanup):
        code14, _, code15, _ = make_pair(cleanup)
        barrier = threading.Barrier(3)
        outcomes: list[dict] = []
        lock = threading.Lock()

        def run(payload):
            barrier.wait()
            result = h.submit_request(payload)
            with lock:
                outcomes.append(result)

        payloads = [
            {"标本编号": code14, "申请位置": "A位", "经办人": "原经办人",
             "单据编号": f"{cleanup}-ORIG14", "单据类型": "原交接单",
             "幂等键": f"{cleanup}-k14a"},
            {"标本编号": code14, "申请位置": "B", "经办人": "接班人",
             "单据编号": f"{cleanup}-CORR14", "单据类型": "更正交接单",
             "是否更正": True, "幂等键": f"{cleanup}-k14b"},
            {"标本编号": code15, "申请位置": "A", "经办人": "S15当班",
             "单据编号": f"{cleanup}-ORIG15", "单据类型": "原交接单",
             "幂等键": f"{cleanup}-k15a"},
        ]
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(run, payloads))

        assert len(outcomes) == 3
        assert all(r.get("entry") is not None for r in outcomes)

        ov = h.overview()
        active = [p for p in ov["positions"] if p["状态"] == "在用"
                  and p.get("标本编号", "").startswith(cleanup)]
        by_location: dict[str, list[str]] = {}
        by_specimen: dict[str, list[str]] = {}
        for p in active:
            by_location.setdefault(p["位置"], []).append(p["标本编号"])
            by_specimen.setdefault(p["标本编号"], []).append(p["位置"])
        # 同一位置不能重分给另一件标本；同一标本同时只有一个在用位置。
        assert all(len(codes) == 1 for codes in by_location.values())
        assert all(len(locs) == 1 for locs in by_specimen.values())
        # 更正交接单最终使 S14 型标本落在 B 位（与线程调度顺序无关）。
        assert by_specimen.get(code14) == ["B"]

        # S15 型（仅限 A）若在并发中撞上 S14 的 A 占用，则为失败项；
        # 更正单释放 A 后，失败项从原单继续即可取得 A。
        s15_requests = h.list_requests(specimen=code15)["items"]
        failed = [r for r in s15_requests if r["申请状态"] == "冲突"]
        if failed:
            reason = h.handover_list(specimen=code15).get("empty_reason", "")
            assert code15 in reason and "A" in reason and "占用" in reason
            cont = h.continue_request(failed[-1]["id"])
            assert cont["ok"] is True, cont["message"]
        ov2 = h.overview()
        active2 = {
            p["位置"]: p["标本编号"] for p in ov2["positions"]
            if p["状态"] == "在用" and p.get("标本编号", "").startswith(cleanup)
        }
        assert active2.get("B") == code14
        assert active2.get("A") == code15

    def test_repeated_concurrent_duplicate_same_request(self, cleanup):
        code14, sample14, _, _ = make_pair(cleanup)
        payload = {"标本编号": code14, "来源样本": sample14, "申请位置": "A",
                   "经办人": "甲", "单据编号": f"{cleanup}-DUP", "幂等键": f"{cleanup}-dup"}
        barrier = threading.Barrier(4)
        results = []

        def run():
            barrier.wait()
            results.append(h.submit_request(payload))

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: run(), range(4)))
        # 同键并发只产生一条申请、一个占用，且所有重试都读到同一结果。
        reqs = h.list_requests(specimen=code14)["items"]
        assert len(reqs) == 1
        with h._tx() as db:
            occ_rows = [o for o in h._load(db, "handover_occupancy")
                        if o.get("标本编号") == code14 and o.get("状态") == "在用"]
        assert len(occ_rows) == 1 and occ_rows[0]["位置"] == "A"
        assert all(r["entry"]["id"] == reqs[0]["id"] for r in results)


class TestIdempotentRetry:
    def test_same_key_retry_reads_first_result(self, cleanup):
        code14, _, _, _ = make_pair(cleanup)
        payload = {"标本编号": code14, "申请位置": "A", "经办人": "原经办人",
                   "单据编号": f"{cleanup}-K", "单据类型": "原交接单",
                   "幂等键": f"{cleanup}-idem"}
        first = h.submit_request(payload)
        assert first["ok"] is True
        retry = h.submit_request(dict(payload))
        assert retry.get("replayed") is True
        assert retry["entry"]["id"] == first["entry"]["id"]
        assert h.list_requests(specimen=code14)["total"] == 1

    def test_keyless_identical_body_fingerprint_replay(self, cleanup):
        code14, _, _, _ = make_pair(cleanup)
        payload = {"标本编号": code14, "申请位置": "B位", "经办人": "接班人",
                   "单据编号": f"{cleanup}-FP", "单据类型": "更正交接单"}
        first = h.submit_request(payload)
        retry = h.submit_request(dict(payload))
        assert retry.get("replayed") is True
        assert retry["entry"]["id"] == first["entry"]["id"]


class TestReceiptAndRelocate:
    def test_receipt_snapshots_actual_location_and_relocate_keeps_history(self, cleanup):
        code14, _, code15, _ = make_pair(cleanup)
        # 确定性编排：S14 先占 A（原单），S15 申请 A 被挡，S14 凭更正单改 B 释放 A，
        # S15 从原单继续取得 A。
        r1 = h.submit_request({"标本编号": code14, "申请位置": "A", "经办人": "原经办人",
                               "单据编号": f"{cleanup}-O14", "单据类型": "原交接单",
                               "幂等键": f"{cleanup}-a14"})
        assert r1["ok"]
        r3 = h.submit_request({"标本编号": code15, "申请位置": "A", "经办人": "S15当班",
                                "单据编号": f"{cleanup}-O15", "单据类型": "原交接单",
                                "幂等键": f"{cleanup}-a15"})
        assert r3["ok"] is False and r3["entry"]["申请状态"] == "冲突"
        r2 = h.submit_request({"标本编号": code14, "申请位置": "B", "经办人": "接班人",
                               "单据编号": f"{cleanup}-C14", "单据类型": "更正交接单",
                               "是否更正": True, "幂等键": f"{cleanup}-b14"})
        assert r2["ok"]
        cont = h.continue_request(r3["entry"]["id"])
        assert cont["ok"]

        # 交接员按实际接收位置办理：S14 实际在 B 接收（与申请一致）。
        rec14 = h.receive_specimen(code14, {"交接员": "周", "实际位置": "B"})
        assert rec14["ok"] and rec14["entry"]["实际接收位置"] == "B"
        receipt_id = rec14["entry"]["id"]
        # 重复接收幂等返回原回执。
        again = h.receive_specimen(code14, {"交接员": "周"})
        assert again.get("replayed") and again["entry"]["id"] == receipt_id

        rec15 = h.receive_specimen(code15, {"交接员": "周"})
        assert rec15["ok"] and rec15["entry"]["实际接收位置"] == "A"

        # 交接后再调位置 B -> C。
        rel = h.relocate(code14, {"新位置": "C", "操作人": "吴", "原因": "柜位调整"})
        assert rel["ok"] and rel["entry"]["原位置"] == "B" and rel["entry"]["新位置"] == "C"

        history = h.specimen_history(code14)
        receipts = history["receipts"]
        assert len(receipts) == 1
        assert receipts[0]["实际接收位置"] == "B"   # 旧回执不改写
        assert receipts[0]["申请位置"] == "B"
        assert any(a["新位置"] == "C" and a["原位置"] == "B" for a in history["adjustments"])

        # 标本当前位置已变为 C。
        spec_items, _ = SERVICES["specimen"].list_entries(
            filters={"标本编号": code14}, size=50)
        row = SERVICES["specimen"].get_entry(spec_items[0]["id"])
        assert row["保存位置"] == "C"

    def test_receive_actual_location_override_moves_occupancy(self, cleanup):
        code14, _, _, _ = make_pair(cleanup)
        h.submit_request({"标本编号": code14, "申请位置": "B", "经办人": "接班人",
                          "单据编号": f"{cleanup}-C", "单据类型": "更正交接单",
                          "幂等键": f"{cleanup}-b"})
        # 现场实际在 D 位接收（申请 B 与实际不符）。
        rec = h.receive_specimen(code14, {"交接员": "周", "实际位置": "D"})
        assert rec["ok"] and rec["entry"]["实际接收位置"] == "D"
        with h._tx() as db:
            occ = [o for o in h._load(db, "handover_occupancy")
                   if o.get("标本编号") == code14 and o.get("状态") == "在用"]
        assert len(occ) == 1 and occ[0]["位置"] == "D"


class TestGenericContract:
    def test_handover_module_bridge_and_specimen_actions(self, cleanup):
        code14, sample14, _, _ = make_pair(cleanup)
        bridge = SERVICES["handover"]
        items, total = bridge.list_entries(keyword=code14, page=1, size=20)
        assert total == 1 and items[0]["原标本号"] == code14
        voucher_id = items[0]["id"]

        # 通用动作：提交补录（携带 values 与幂等键）。
        entry, message, data = bridge.run_action(
            voucher_id, "提交补录",
            type("P", (), {"values": {"申请位置": "A", "经办人": "甲",
                                      "单据编号": f"{cleanup}-G", "单据类型": "原交接单"},
                            "idempotency_key": f"{cleanup}-gkey", "actor": None})())
        assert entry is not None and data["ok"] is True, message

        # 标本服务富动作分派。
        spec_items, _ = SERVICES["specimen"].list_entries(filters={"标本编号": code14}, size=10)
        spec_id = spec_items[0]["id"]
        result = SERVICES["specimen"].run_action(
            spec_id, "办理交接",
            type("P", (), {"values": {"交接员": "乙"}, "idempotency_key": None, "actor": None})())
        assert result[0] is not None and result[2]["ok"] is True, result[1]
        assert result[2]["entry"]["回执编号"].startswith("HZ")

        # 普通状态动作仍走基类。
        row, msg = SERVICES["specimen"].run_action(spec_id, "标本确认")
        assert row is not None and row["status"] == "已确认", msg


class TestHTTPContract:
    def test_endpoints_via_testclient(self, cleanup):
        pytest.importorskip("httpx")
        from fastapi.testclient import TestClient

        from app.main import app

        code = f"{cleanup}H1"
        with TestClient(app) as client:
            r = client.get("/api/health")
            assert r.status_code == 200 and r.json()["ok"]
            r = client.post("/api/handover/vouchers", json={
                "标本编号": code, "来源样本": f"S-{code}", "经办人": "t"})
            assert r.status_code == 200 and r.json()["ok"]
            r = client.post("/api/handover/requests", json={
                "标本编号": code, "申请位置": "A", "幂等键": f"{cleanup}-h1"})
            assert r.json()["ok"]
            r2 = client.post("/api/handover/requests", json={
                "标本编号": code, "申请位置": "A", "幂等键": f"{cleanup}-h1"})
            assert r2.json()["replayed"] is True
            r = client.get(f"/api/handover/by-sample/S-{code}")
            assert r.status_code == 200 and r.json()["can_receive"] is True
            r = client.get("/api/handover/overview")
            assert r.status_code == 200 and "stats" in r.json()
            # 通用资源路由仍可访问交接凭证模块。
            r = client.get("/api/handover?keyword=" + code)
            assert r.status_code == 200 and r.json()["total"] >= 1
