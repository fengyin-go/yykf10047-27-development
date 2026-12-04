#!/usr/bin/env python3
"""S14/S15 交接补录端到端验收脚本（走真实 HTTP + 线程并发）。

用法：
    WORKBENCH_DB=/tmp/hv-http.sqlite3 .venv/bin/uvicorn app.main:app --port 8011 &
    python3 -I /workspace/scripts/verify_http.py http://127.0.0.1:8011

只使用标准库 urllib / threading，避免额外依赖。
"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8011"
PASS = 0
FAIL = 0


def call(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    url = quote(f"{BASE}{path}", safe=":/?&=%+")
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def check(name: str, condition: bool, detail: str = ""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def main() -> int:
    print(f"== 目标 {BASE} ==")
    status, health = call("GET", "/api/health")
    check("健康检查 200", status == 200 and health.get("ok") is True, str(health))

    # 0. 幂等载入场景（后端 lifespan 通常已载入，这里再调一次验证幂等）
    st, sc = call("POST", "/api/handover/scenario/load", {})
    check("场景载入 ok", st == 200 and sc.get("ok") is True, str(sc)[:200])

    # 1. 缺位置提交后用样本号找标本：可见待补位置，出不了回执
    st, page = call("GET", "/api/specimen?来源样本=SAMP-14")
    s14 = next((r for r in page["items"] if r["标本编号"] == "S14"), None)
    check("按来源样本 SAMP-14 找到 S14", s14 is not None, str(page)[:200])
    check("S14 显示待补位置", s14 is not None and (s14.get("保存位置") == "待补" or s14.get("位置状态") == "待补"), str(s14))

    st, view = call("GET", "/api/handover/by-sample/SAMP-14")
    check("样本页交接为空", view.get("empty") is True and view.get("can_receive") is False, str(view)[:200])
    check("空态说明原因（待补/无有效位置/回执）",
          bool(view.get("reason")) and ("待补" in view["reason"] or "有效位置" in view["reason"]) and "回执" in view["reason"],
          view.get("reason", ""))

    st, denied = call("POST", "/api/handover/list/0/receive", {"标本编号": "S14", "交接员": "周"})
    check("待补标本出不了交接回执", st == 200 and denied.get("ok") is False, str(denied)[:200])

    # 2. 三份交叠申请同时提交（线程 + 栅栏）
    barrier = threading.Barrier(3)
    results: list[tuple[str, dict]] = []
    lock = threading.Lock()

    def submit(payload: dict, tag: str):
        barrier.wait()
        st, resp = call("POST", "/api/handover/requests", payload)
        with lock:
            results.append((tag, resp))

    burst = [
        ({"标本编号": "S14", "申请位置": "A位", "经办人": "原经办人", "单据编号": "HJ-14-ORIG",
          "单据类型": "原交接单", "幂等键": "HTTP-K-S14-A"}, "S14-A"),
        ({"标本编号": "S14", "申请位置": "B", "经办人": "接班人", "单据编号": "HJ-14-CORR",
          "单据类型": "更正交接单", "是否更正": True, "幂等键": "HTTP-K-S14-B"}, "S14-B"),
        ({"标本编号": "S15", "申请位置": "A", "经办人": "S15当班", "单据编号": "HJ-15-ORIG",
          "单据类型": "原交接单", "幂等键": "HTTP-K-S15-A"}, "S15-A"),
    ]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda kv: submit(kv[0], kv[1]), burst))

    for tag, resp in sorted(results):
        print(f"   并发结果 {tag}: ok={resp.get('ok')} state={ (resp.get('entry') or {}).get('申请状态') } "
              f"id={(resp.get('entry') or {}).get('id')} msg={resp.get('message','')[:70]}")
    check("三份申请都有确定处理结果", len(results) == 3 and all(r.get("entry") for _, r in results), str(results)[:300])

    st, ov = call("GET", "/api/handover/overview")
    active = [p for p in ov["positions"] if p["状态"] == "在用"]
    loc_holders: dict[str, list[str]] = {}
    specimen_locs: dict[str, list[str]] = {}
    for p in active:
        loc_holders.setdefault(p["位置"], []).append(p["标本编号"])
        specimen_locs.setdefault(p["标本编号"], []).append(p["位置"])
    check("同一位置至多一个在用标本", all(len(v) == 1 for v in loc_holders.values()), str(loc_holders))
    check("同一标本至多一个在用位置", all(len(v) == 1 for v in specimen_locs.values()), str(specimen_locs))
    check("更正单使 S14 最终落在 B 位", specimen_locs.get("S14") == ["B"], str(specimen_locs))
    check("A 位没有被重复分配", len(loc_holders.get("A", [])) <= 1, str(loc_holders))

    # 3. 幂等：丢失回包后原请求（同键）重试，读到第一次结果，不新增申请
    st, retry = call("POST", "/api/handover/requests", burst[0][0])  # 同键同体
    check("同键重试返回第一次结果", retry.get("replayed") is True, str(retry)[:200])
    st, reqs = call("GET", "/api/handover/requests")
    keys = [r.get("幂等键") for r in reqs["items"]]
    check("幂等键申请各只有一条", all(keys.count(k) == 1 for k in keys if k.startswith("HTTP-K-")), str(keys))

    # 4. S15 若仍为失败项：交接页空态须据原单说明能否办理；再从原单继续
    st, s15list = call("GET", "/api/handover/list?specimen=S15")
    s15_pending = [i for i in s15list["items"] if i["清单状态"] == "待接收"]
    if not s15_pending:
        reason = s15list.get("empty_reason", "")
        print("   S15 空态原因:", reason[:160])
        check("S15 空态据原单说明 A 位占用/当班不能办理",
              "S15" in reason and "A" in reason and ("占用" in reason) and ("当班" in reason or "办理" in reason),
              reason)
        failed = [r for r in ov["requests"] if r["标本编号"] == "S15" and r["申请状态"] == "冲突"]
        check("存在 S15 失败项可继续", bool(failed), str([(r["申请编号"], r["申请状态"]) for r in ov["requests"]]))
        if failed:
            st, cont = call("POST", f"/api/handover/requests/{failed[-1]['id']}/continue", {"经办人": "S15当班"})
            check("失败项从原单继续成功", cont.get("ok") is True, str(cont)[:200])
    else:
        check("S15 并发后已取得 A 位待接收", s15_pending[0]["位置"] == "A", str(s15_pending))

    # 5. 交接员按实际接收位置办理交接，出回执
    st, l14 = call("GET", "/api/handover/list?specimen=S14&status=待接收")
    item14 = l14["items"][0]
    st, rec14 = call("POST", f"/api/handover/list/{item14['id']}/receive",
                     {"交接员": "交接员·周", "实际位置": "B"})
    check("S14 实际接收 B 并出回执", rec14.get("ok") and rec14["entry"]["实际接收位置"] == "B"
          and rec14["entry"]["回执编号"], str(rec14)[:200])
    st, l15 = call("GET", "/api/handover/list?specimen=S15&status=待接收")
    check("S15 有可接收清单", len(l15["items"]) == 1 and l15["items"][0]["位置"] == "A", str(l15)[:200])
    if l15["items"]:
        st, rec15 = call("POST", f"/api/handover/list/{l15['items'][0]['id']}/receive",
                         {"交接员": "交接员·周"})
        check("S15 实际接收 A 并出回执", rec15.get("ok") and rec15["entry"]["实际接收位置"] == "A", str(rec15)[:200])
        # 重复接收幂等
        st, rec15b = call("POST", f"/api/handover/list/{l15['items'][0]['id']}/receive", {"交接员": "交接员·周"})
        check("重复接收返回原回执", rec15b.get("replayed") is True and rec15b["entry"]["id"] == rec15["entry"]["id"],
              str(rec15b)[:200])

    # 6. 交接后再调位置：旧回执仍列当时实际接收地
    st, rel = call("POST", "/api/handover/specimens/S14/relocate",
                   {"新位置": "C", "操作人": "库管·吴", "原因": "柜位调整"})
    check("S14 交接后调位 B->C", rel.get("ok") and rel["entry"]["原位置"] == "B" and rel["entry"]["新位置"] == "C",
          str(rel)[:200])
    st, hist = call("GET", "/api/handover/specimens/S14/history")
    r14receipt = next((r for r in hist["receipts"] if r["标本编号"] == "S14"), None)
    check("旧交接记录仍列出当时实际接收地 B", r14receipt is not None and r14receipt["实际接收位置"] == "B",
          str(hist["receipts"])[:200])
    st, ov2 = call("GET", "/api/handover/overview")
    active2 = {p["位置"]: p.get("标本编号") for p in ov2["positions"] if p["状态"] == "在用"}
    check("调位后 C 由 S14 在用、B 不再被 S14 占用", active2.get("C") == "S14" and active2.get("B") is None, str(active2))

    # 7. 通用资源契约：/api/handover 凭证动作 + /api/specimen 富动作
    ts = int(time.time())
    code = f"HTTP-T{ts}"
    st, created = call("POST", "/api/specimen", {"values": {
        "标本编号": code, "来源样本": f"SAMP-{ts}", "制作方法": "验证切片",
        "保存位置": "", "负责人": "验证经办人"}})
    check("通用登记标本 ok", created.get("ok") is True and created.get("entry"), str(created)[:200])
    sid = created["entry"]["id"]
    st, act = call("POST", f"/api/specimen/{sid}/actions",
                   {"action": "登记补录凭证", "values": {"经办人": "验证经办人"}})
    check("标本动作-登记补录凭证", act.get("ok") is True and act.get("data"), str(act)[:200])
    st, act2 = call("POST", f"/api/specimen/{sid}/actions",
                    {"action": "提交补录", "values": {"申请位置": "D", "经办人": "验证经办人",
                     "单据编号": f"HJ-T-{ts}", "单据类型": "原交接单", "幂等键": f"HTTP-ACT-{ts}"}})
    check("标本动作-提交补录分配 A", act2.get("ok") is True, str(act2)[:200])
    st, act3 = call("POST", f"/api/specimen/{sid}/actions",
                    {"action": "办理交接", "values": {"交接员": "验证交接员"}})
    receipt3 = (act3.get("data") or {}).get("entry") or {}
    check("标本动作-办理交接出回执", act3.get("ok") is True and bool(receipt3.get("回执编号")), str(act3)[:200])

    print(f"\n== 结果：PASS={PASS} FAIL={FAIL} ==")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
