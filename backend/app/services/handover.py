"""交接补录领域服务。

标本制作出现“保存位置缺失”后，经办人先登记**交接补录凭证**（保留原标本号与来源样本），
再围绕原交接单 / 更正交接单提交**补录申请**；位置占用在单个 SQLite 写事务内判定，
保证两人同时提交时同一标本只有一个在用位置、同一位置不会重分给另一件标本。

补录成功的结果同步到**样本交接清单**，交接员按实际接收位置办理并生成不可变的**交接回执**；
交接后再调位置也不会改写旧回执中的当时实际接收地，失败项可凭原单继续办理。

所有业务判定都在本服务内完成，路由层只做参数分派（见 README 约定）。
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from app.store import store
from app.services.base import BaseModuleService

# ---- 持久化集合（store.modules 表中的多行 JSON 记录） -----------------------
VOUCHER_TABLE = "handover_voucher"        # 交接补录凭证
REQUEST_TABLE = "handover_request"        # 补录申请（含首次处理结果）
OCCUPANCY_TABLE = "handover_occupancy"    # 位置在用占用
LIST_TABLE = "handover_list"              # 样本交接清单（同步结果）
RECEIPT_TABLE = "handover_receipt"        # 交接回执（不可变快照）
ADJUSTMENT_TABLE = "handover_adjustment"  # 交接后调位记录
HANDOVER_TABLES = [
    VOUCHER_TABLE,
    REQUEST_TABLE,
    OCCUPANCY_TABLE,
    LIST_TABLE,
    RECEIPT_TABLE,
    ADJUSTMENT_TABLE,
]

# ---- 入参字段别名：兼容中文契约、英文契约与 {values:{...}} 包装 -----------
SPECIMEN_KEYS = [
    "标本编号", "原标本号", "标本号", "目标标本", "specimen_code", "specimen",
    "specimen_id", "code",
]
SAMPLE_KEYS = [
    "来源样本", "样本编号", "样本号", "来源样本编号", "source_sample", "sample_code",
    "sample", "sample_no",
]
LOCATION_KEYS = [
    "申请位置", "目标位置", "补填位置", "拟补位置", "位置", "保存位置", "实际位置",
    "location", "position", "target_location", "slot",
]
ACTOR_KEYS = [
    "经办人", "申请人", "提交人", "原经办人", "接班人", "办理人", "操作人",
    "actor", "operator", "applicant", "handler",
]
OFFICER_KEYS = ["交接员", "接收人", "交接人", "办理交接人", "officer", "receiver", "handover_officer"]
SHEET_KEYS = [
    "单据编号", "原单编号", "交接单编号", "原交接单编号", "更正交接单编号", "依据单据",
    "单据号", "交接单号", "sheet_no", "order_no", "sheet_id", "document_no",
]
SHEET_TYPE_KEYS = ["单据类型", "单据类别", "交接单类型", "类型", "sheet_type", "order_type", "document_type"]
IDEM_KEYS = [
    "幂等键", "幂等号", "请求键", "去重键", "idempotency_key", "idempotencyKey",
    "request_id", "client_request_id", "client_token", "token", "nonce", "retry_key",
]
NOTE_KEYS = ["备注", "说明", "原因", "情况说明", "note", "remark", "reason", "comment"]
LIMIT_KEYS = [
    "位置限制", "仅可接收位置", "限定位置", "只能接收位置", "可接收位置",
    "location_limit", "allowed_location", "allowed_locations",
]
NEW_LOCATION_KEYS = ["新位置", "调整后位置", "目标位置", "new_location", "new_position", "location"]

MISSING_LOCATION_MARKERS = {"", "待补", "待补位置", "无", "空缺", "缺失", "—", "-", "/", "暂无"}


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def norm_location(value: Any) -> str:
    """把 'A位' / 'a' / ' A ' 规范化为 'A'；无法识别字母位时保留原文。"""
    if value is None:
        return ""
    text = str(value).strip()
    if text in MISSING_LOCATION_MARKERS:
        return ""
    upper = text.upper()
    if re.fullmatch(r"[A-Z]", upper):
        return upper
    match = re.search(r"(?<![A-Za-z])([A-Z])(?:\s*位)?(?![A-Za-z])", upper)
    if match:
        return match.group(1)
    match = re.search(r"([A-Z])", upper)
    if match:
        return match.group(1)
    return text


def is_valid_location(value: Any) -> bool:
    return bool(norm_location(value))


def _normalize_key(name: str) -> str:
    return re.sub(r"[\s_\-（）()]", "", str(name)).casefold()


def pick(values: Any, keys: list[str], default: Any = None) -> Any:
    """按别名从字典取值，支持大小写/下划线/空格差异。"""
    if not isinstance(values, dict):
        return default
    for key in keys:
        if key in values and values[key] not in (None, ""):
            return values[key]
    folded = {_normalize_key(k): v for k, v in values.items()}
    for key in keys:
        nk = _normalize_key(key)
        if nk in folded and folded[nk] not in (None, ""):
            return folded[nk]
    return default


def unwrap_body(body: Any) -> dict[str, Any]:
    """兼容裸字段与 {"values": {...}} / {"payload": {...}} 两种请求包装。"""
    if not isinstance(body, dict):
        return {}
    merged: dict[str, Any] = {}
    for wrapper in ("values", "payload", "data", "form"):
        inner = body.get(wrapper)
        if isinstance(inner, dict):
            merged.update(inner)
    merged.update({k: v for k, v in body.items() if k not in ("values", "payload", "data", "form")})
    return merged


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0) or 0) for row in rows), default=0) + 1


def _code(prefix: str, seq: int) -> str:
    return f"{prefix}{seq:04d}"


def _fingerprint(parts: dict[str, Any]) -> str:
    import hashlib

    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "fp-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _request_fingerprint(
    *, code: str, loc: str, sheet_no: str, sheet_type: str, actor: str, voucher_ref: Any
) -> str:
    return _fingerprint({
        "code": str(code or "").strip(),
        "loc": norm_location(loc),
        "sheet_no": str(sheet_no or "").strip(),
        "sheet_type": str(sheet_type or "").strip(),
        "actor": str(actor or "").strip(),
        "voucher_ref": str(voucher_ref or "").strip(),
    })


class HandoverService:
    """交接补录全部领域逻辑；每个写操作在一个 BEGIN IMMEDIATE 事务内完成。"""

    # ---- 事务与集合读写 -------------------------------------------------
    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        db = store.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _load(db: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
        return store.read(db, table)

    @staticmethod
    def _save(db: sqlite3.Connection, table: str, rows: list[dict[str, Any]]) -> None:
        db.execute(
            "INSERT INTO modules(name, records) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
            (table, json.dumps(rows, ensure_ascii=False)),
        )

    def _load_all(self, db: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
        return {table: self._load(db, table) for table in HANDOVER_TABLES} | {
            "specimen": self._load(db, "specimen"),
            "sample": self._load(db, "sample"),
        }

    def _save_all(self, db: sqlite3.Connection, tables: dict[str, list[dict[str, Any]]]) -> None:
        for table in HANDOVER_TABLES:
            self._save(db, table, tables[table])
        self._save(db, "specimen", tables["specimen"])
        self._save(db, "sample", tables["sample"])

    # ---- 只读查询 --------------------------------------------------------
    def list_vouchers(
        self, *, keyword: str | None = None, status: str | None = None
    ) -> dict[str, Any]:
        rows = list(store.rows(VOUCHER_TABLE))
        if status:
            rows = [r for r in rows if r.get("凭证状态") == status or r.get("status") == status]
        if keyword:
            kw = keyword.casefold()
            rows = [
                r for r in rows
                if kw in str(r.get("凭证编号", "")).casefold()
                or kw in str(r.get("原标本号", r.get("标本编号", ""))).casefold()
                or kw in str(r.get("来源样本", "")).casefold()
                or kw in str(r.get("经办人", "")).casefold()
            ]
        return {"items": rows, "total": len(rows)}

    def get_voucher(self, ref: Any) -> dict[str, Any] | None:
        return self._find_voucher(list(store.rows(VOUCHER_TABLE)), ref)

    @staticmethod
    def _find_voucher(vouchers: list[dict[str, Any]], ref: Any) -> dict[str, Any] | None:
        if ref is None:
            return None
        text = str(ref).strip()
        if text.isdigit():
            match = next((v for v in vouchers if int(v.get("id", -1)) == int(text)), None)
            if match:
                return match
        return next(
            (
                v for v in vouchers
                if str(v.get("凭证编号", "")) == text
                or str(v.get("原标本号", "")) == text
                or str(v.get("标本编号", "")) == text
            ),
            None,
        )

    def list_requests(self, *, specimen: str | None = None, status: str | None = None) -> dict[str, Any]:
        rows = list(store.rows(REQUEST_TABLE))
        if specimen:
            rows = [r for r in rows if r.get("标本编号") == specimen or r.get("原标本号") == specimen]
        if status:
            rows = [r for r in rows if r.get("申请状态") == status]
        rows.sort(key=lambda r: int(r.get("id", 0)))
        return {"items": rows, "total": len(rows)}

    def list_receipts(self, *, specimen: str | None = None) -> dict[str, Any]:
        rows = list(store.rows(RECEIPT_TABLE))
        if specimen:
            rows = [r for r in rows if r.get("标本编号") == specimen or r.get("原标本号") == specimen]
        rows.sort(key=lambda r: int(r.get("id", 0)))
        return {"items": rows, "total": len(rows)}

    def list_adjustments(self, *, specimen: str | None = None) -> dict[str, Any]:
        rows = list(store.rows(ADJUSTMENT_TABLE))
        if specimen:
            rows = [r for r in rows if r.get("标本编号") == specimen]
        rows.sort(key=lambda r: int(r.get("id", 0)))
        return {"items": rows, "total": len(rows)}

    def specimen_history(self, specimen_code: str) -> dict[str, Any]:
        """标本维度的交接历史：回执（固定当时实际接收地）+ 调位 + 补录申请。"""
        code = str(specimen_code)
        return {
            "ok": True,
            "specimen": code,
            "receipts": self.list_receipts(specimen=code)["items"],
            "adjustments": self.list_adjustments(specimen=code)["items"],
            "requests": self.list_requests(specimen=code)["items"],
            "reason": self.empty_reason(code=code),
        }

    def handover_list(
        self, *, specimen: str | None = None, sample: str | None = None, status: str | None = None
    ) -> dict[str, Any]:
        items = list(store.rows(LIST_TABLE))
        if specimen:
            items = [i for i in items if i.get("标本编号") == specimen]
        if sample:
            items = [i for i in items if i.get("来源样本") == sample]
        if status:
            items = [i for i in items if i.get("清单状态") == status]
        items.sort(key=lambda r: int(r.get("id", 0)))
        result: dict[str, Any] = {"items": items, "total": len(items)}
        if (specimen or sample) and not items:
            code = specimen or self._specimen_by_sample(sample)
            result["empty_reason"] = self.empty_reason(code=code, sample=sample)
        return result

    def _specimen_by_sample(self, sample_code: str | None) -> str | None:
        if not sample_code:
            return None
        for row in store.rows("specimen"):
            if str(row.get("来源样本", "")) == sample_code:
                return str(row.get("标本编号", ""))
        for v in store.rows(VOUCHER_TABLE):
            if str(v.get("来源样本", "")) == sample_code:
                return str(v.get("原标本号", v.get("标本编号", "")))
        return None

    def empty_reason(self, *, code: str | None = None, sample: str | None = None) -> str:
        """据原单说明某标本 / 某样本当前为何没有可办理的交接事项。"""
        if not code and sample:
            code = self._specimen_by_sample(sample)
        if not code:
            return "未找到对应标本或来源样本的交接补录登记，无法据原单说明办理条件；请先登记交接补录凭证。"
        vouchers = list(store.rows(VOUCHER_TABLE))
        voucher = self._find_voucher(vouchers, code) or next(
            (v for v in vouchers if v.get("原标本号") == code or v.get("标本编号") == code), None
        )
        specimens = list(store.rows("specimen"))
        specimen_row = next((s for s in specimens if str(s.get("标本编号", "")) == code), None)
        current_loc = ""
        if specimen_row and is_valid_location(specimen_row.get("保存位置")):
            current_loc = norm_location(specimen_row.get("保存位置"))
        if voucher and is_valid_location(voucher.get("当前位置")):
            current_loc = norm_location(voucher.get("当前位置"))
        active_occs = [
            o for o in store.rows(OCCUPANCY_TABLE)
            if o.get("状态") == "在用" and o.get("标本编号") == code
        ]
        if active_occs:
            current_loc = norm_location(active_occs[0].get("位置")) or current_loc
        limit = norm_location(
            (voucher or {}).get("位置限制")
            or (specimen_row or {}).get("位置限制")
            or pick(specimen_row or {}, LIMIT_KEYS)
        )
        pending_items = [
            i for i in store.rows(LIST_TABLE)
            if i.get("标本编号") == code and i.get("清单状态") == "待接收"
        ]
        receipts = [r for r in store.rows(RECEIPT_TABLE) if r.get("标本编号") == code]
        if pending_items:
            return f"标本 {code} 已有待接收的交接清单事项（位置 {pending_items[0].get('位置')}），交接员可直接实际接收。"
        if receipts:
            return f"标本 {code} 已完成交接（回执 {receipts[-1].get('回执编号')}，当时实际接收地 {receipts[-1].get('实际接收位置')}）；当前没有未接收事项。"
        # 位置受限标本（如 S15 只能接收 A）：优先据原单说明当班能否办理
        if limit:
            blocking = [
                o for o in store.rows(OCCUPANCY_TABLE)
                if o.get("状态") == "在用" and norm_location(o.get("位置")) == limit
                and o.get("标本编号") != code
            ]
            if blocking:
                b = blocking[0]
                return (
                    f"据原单，标本 {code} 只能接收 {limit} 位；但 {limit} 位当前仍被标本 "
                    f"{b.get('标本编号')} 在用占用（申请 {b.get('申请编号')}，依据 {b.get('依据单据') or '原交接单'}），"
                    f"同一位置不能重复使用，{code} 当班暂不能办理交接；失败项可从原单继续，"
                    f"待占用释放后重新办理。"
                )
            failed = [
                r for r in store.rows(REQUEST_TABLE)
                if r.get("标本编号") == code and r.get("申请状态") in ("冲突", "已拒绝")
            ]
            if failed:
                return (
                    f"据原单，标本 {code} 仅限 {limit} 位，其 {failed[-1].get('申请位置')} 补录申请未取得位置："
                    f"{failed[-1].get('结果说明') or '分配冲突'}；请从原单继续办理。"
                )
        failed = [
            r for r in store.rows(REQUEST_TABLE)
            if r.get("标本编号") == code and r.get("申请状态") in ("冲突", "已拒绝")
        ]
        if failed:
            return f"标本 {code} 的补录申请未取得有效位置：{failed[-1].get('结果说明') or '分配冲突'}；失败项可凭原单继续办理。"
        if not current_loc:
            return (
                f"标本 {code} 尚未取得有效保存位置（登记为“待补”），样本页面的交接查看为空，"
                f"不能出具交接回执；须先凭原交接单提交补录申请、完成位置分配并同步交接清单。"
            )
        return f"标本 {code} 当前位置为 {current_loc}，但交接清单中暂无待接收事项；请提交补录结果同步后再办理交接。"

    def handover_by_sample(self, sample_code: str) -> dict[str, Any]:
        """样本页面“查看交接”：按样本号聚合交接清单、回执与空态原因。"""
        sample_row = next(
            (s for s in store.rows("sample") if str(s.get("样本编号", "")) == str(sample_code)),
            None,
        )
        code = self._specimen_by_sample(str(sample_code))
        codes = {code} if code else set()
        for s in store.rows("specimen"):
            if str(s.get("来源样本", "")) == str(sample_code):
                codes.add(str(s.get("标本编号", "")))
        vouchers = [v for v in store.rows(VOUCHER_TABLE) if v.get("来源样本") == sample_code or v.get("原标本号") in codes]
        items = [i for i in store.rows(LIST_TABLE) if i.get("来源样本") == sample_code or i.get("标本编号") in codes]
        receipts = [r for r in store.rows(RECEIPT_TABLE) if r.get("来源样本") == sample_code or r.get("标本编号") in codes]
        requests = [r for r in store.rows(REQUEST_TABLE) if r.get("来源样本") == sample_code or r.get("标本编号") in codes]
        pending = [i for i in items if i.get("清单状态") == "待接收"]
        reason = None
        if not items and not receipts:
            reason = self.empty_reason(code=code or (vouchers[0].get("原标本号") if vouchers else None), sample=str(sample_code))
        return {
            "ok": True,
            "sample_code": sample_code,
            "sample": sample_row,
            "specimen_codes": sorted(c for c in codes if c),
            "vouchers": vouchers,
            "items": items,
            "pending_items": pending,
            "receipts": receipts,
            "requests": requests,
            "can_receive": bool(pending),
            "empty": not items and not receipts,
            "reason": reason,
        }

    def overview(self) -> dict[str, Any]:
        vouchers = list(store.rows(VOUCHER_TABLE))
        requests = list(store.rows(REQUEST_TABLE))
        occs = list(store.rows(OCCUPANCY_TABLE))
        items = list(store.rows(LIST_TABLE))
        receipts = list(store.rows(RECEIPT_TABLE))
        adjustments = list(store.rows(ADJUSTMENT_TABLE))
        active = [o for o in occs if o.get("状态") == "在用"]
        position_board: dict[str, dict[str, Any]] = {}
        for occ in active:
            loc = norm_location(occ.get("位置")) or str(occ.get("位置"))
            req = next((r for r in requests if r.get("id") == occ.get("请求id")), None)
            receipt = next((r for r in receipts if r.get("标本编号") == occ.get("标本编号")), None)
            position_board[loc] = {
                "位置": loc,
                "状态": "在用",
                "标本编号": occ.get("标本编号"),
                "申请编号": occ.get("申请编号"),
                "依据单据": occ.get("依据单据"),
                "占用时间": occ.get("占用时间"),
                "交接状态": "已交接" if receipt else "待接收",
                "实际接收位置": (receipt or {}).get("实际接收位置"),
            }
        for loc in ("A", "B", "C"):
            position_board.setdefault(loc, {"位置": loc, "状态": "空闲", "标本编号": None})
        availability = []
        for v in vouchers:
            code = str(v.get("原标本号", v.get("标本编号", "")))
            limit = norm_location(v.get("位置限制"))
            pending = [i for i in items if i.get("标本编号") == code and i.get("清单状态") == "待接收"]
            blocking = []
            if limit:
                blocking = [
                    o for o in active
                    if norm_location(o.get("位置")) == limit and o.get("标本编号") != code
                ]
            can_process = bool(pending) or not blocking
            availability.append({
                "标本编号": code,
                "来源样本": v.get("来源样本", ""),
                "位置限制": limit,
                "凭证状态": v.get("凭证状态", ""),
                "当前位置": v.get("当前位置", ""),
                "待接收事项": len(pending),
                "can_process": can_process,
                "blocking": [
                    {"位置": norm_location(o.get("位置")), "占用标本": o.get("标本编号"), "申请编号": o.get("申请编号")}
                    for o in blocking
                ],
                "reason": None if can_process else self.empty_reason(code=code),
            })
        return {
            "ok": True,
            "stats": {
                "vouchers": len(vouchers),
                "pending_location": sum(1 for v in vouchers if v.get("凭证状态") == "待补位置"),
                "requests": len(requests),
                "conflicts": sum(1 for r in requests if r.get("申请状态") == "冲突"),
                "list_pending": sum(1 for i in items if i.get("清单状态") == "待接收"),
                "receipts": len(receipts),
                "active_positions": len(active),
                "adjustments": len(adjustments),
            },
            "positions": [position_board[k] for k in sorted(position_board)],
            "availability": availability,
            "vouchers": vouchers,
            "requests": sorted(requests, key=lambda r: int(r.get("id", 0))),
            "list": sorted(items, key=lambda i: int(i.get("id", 0))),
            "receipts": sorted(receipts, key=lambda r: int(r.get("id", 0))),
            "adjustments": sorted(adjustments, key=lambda r: int(r.get("id", 0))),
        }

    # ---- 场景初始化（幂等） ---------------------------------------------
    SCENARIO = [
        {
            "标本编号": "S14",
            "样本编号": "SAMP-14",
            "来源样本": "SAMP-14",
            "制作方法": "石蜡包埋切片",
            "保存位置": "待补",
            "负责人": "原经办人（甲班）",
            "位置限制": "",
            "原交接单": "HJ-2026-014-ORIG",
            "凭证经办人": "原经办人",
            "附注": "保存位置缺失，原经办人在原交接单填 A 位；接班人凭更正交接单改填 B 位。",
        },
        {
            "标本编号": "S15",
            "样本编号": "SAMP-15",
            "来源样本": "SAMP-15",
            "制作方法": "冷冻组织标本",
            "保存位置": "待补",
            "负责人": "S15 当班",
            "位置限制": "A",
            "原交接单": "HJ-2026-015-ORIG",
            "凭证经办人": "S15 当班经办人",
            "附注": "该标本只能接收 A 位；A 位若分给 S14，S15 当班须继续等待。",
        },
    ]

    def load_scenario(self) -> dict[str, Any]:
        """幂等载入 S14/S15 初始状态：样本、待补标本与交接补录凭证（不含申请）。"""
        created: list[str] = []
        with self._tx() as db:
            tables = self._load_all(db)
            samples = tables["sample"]
            specimens = tables["specimen"]
            vouchers = tables[VOUCHER_TABLE]
            for spec in self.SCENARIO:
                sample_code = spec["样本编号"]
                if not any(str(s.get("样本编号")) == sample_code for s in samples):
                    sid = _next_id(samples)
                    samples.append({
                        "id": sid,
                        "status": "已确认",
                        "pending": False,
                        "abnormal": False,
                        "样本编号": sample_code,
                        "样本类型": "交接补录来源样本",
                        "采集日期": "2026-12-01",
                        "保存条件": "按交接单待入库",
                        "负责人": spec["负责人"],
                        "附注": f"{spec['标本编号']} 的来源样本",
                    })
                    created.append(f"样本 {sample_code}")
                code = spec["标本编号"]
                specimen_row = next((s for s in specimens if str(s.get("标本编号")) == code), None)
                if specimen_row is None:
                    pid = _next_id(specimens)
                    specimen_row = {
                        "id": pid,
                        "status": "待确认",
                        "pending": True,
                        "abnormal": False,
                        "标本编号": code,
                        "来源样本": spec["来源样本"],
                        "制作方法": spec["制作方法"],
                        "保存位置": "待补",
                        "位置状态": "待补",
                        "位置限制": spec["位置限制"],
                        "负责人": spec["负责人"],
                        "附注": spec["附注"],
                        "场景": "S14-S15交接补录",
                    }
                    specimens.append(specimen_row)
                    created.append(f"标本 {code}（待补位置）")
                else:
                    specimen_row.setdefault("位置状态", "待补")
                    specimen_row.setdefault("位置限制", spec["位置限制"])
                    if not is_valid_location(specimen_row.get("保存位置")):
                        specimen_row["保存位置"] = "待补"
                        specimen_row["位置状态"] = "待补"
                if not self._find_voucher(vouchers, code):
                    vid = _next_id(vouchers)
                    vouchers.append({
                        "id": vid,
                        "凭证编号": _code("JJB", vid),
                        "凭证类型": "交接补录凭证",
                        "原标本号": code,
                        "标本编号": code,
                        "来源样本": spec["来源样本"],
                        "标本名称": code,
                        "经办人": spec["凭证经办人"],
                        "原交接单编号": spec["原交接单"],
                        "位置限制": spec["位置限制"],
                        "凭证状态": "待补位置",
                        "当前位置": "",
                        "缺位置原因": "标本制作完成时未登记有效保存位置",
                        "备注": spec["附注"],
                        "创建时间": now_text(),
                        "更新时间": now_text(),
                    })
                    created.append(f"补录凭证 JJB{vid:04d}（{code}）")
            self._save_all(db, tables)
        return {
            "ok": True,
            "message": "S14/S15 交接补录场景已就绪：S14 处于待补（可申请 A/B），S15 仅限 A 位；可提交三份交叠补录申请。"
            + (f" 本次新建：{'、'.join(created)}。" if created else " 场景数据已存在，未重复创建。"),
            "created": created,
            "entry": self.overview(),
        }

    # ---- 凭证登记 --------------------------------------------------------
    def create_voucher(self, values: dict[str, Any]) -> dict[str, Any]:
        data = unwrap_body(values)
        code = str(pick(data, SPECIMEN_KEYS, "") or "").strip()
        sample_code = str(pick(data, SAMPLE_KEYS, "") or "").strip()
        actor = str(pick(data, ACTOR_KEYS, "") or "").strip()
        limit = norm_location(pick(data, LIMIT_KEYS))
        note = str(pick(data, NOTE_KEYS, "") or "").strip()
        if not code:
            return {"ok": False, "message": "缺少原标本号：登记交接补录凭证必须能查到原标本号", "missing": ["原标本号"]}
        if not sample_code:
            return {"ok": False, "message": "缺少来源样本：补录登记须保留来源样本编号", "missing": ["来源样本"]}
        with self._tx() as db:
            tables = self._load_all(db)
            vouchers = tables[VOUCHER_TABLE]
            existing = self._find_voucher(vouchers, code)
            if existing is not None:
                return {
                    "ok": True,
                    "message": f"标本 {code} 的交接补录凭证 {existing.get('凭证编号')} 已存在，直接返回原凭证（不重复登记）。",
                    "entry": existing,
                    "replayed": True,
                    "data": {"voucher": existing, "idempotent": True},
                }
            specimens = tables["specimen"]
            samples = tables["sample"]
            specimen_row = next((s for s in specimens if str(s.get("标本编号")) == code), None)
            if specimen_row is None:
                specimen_row = {
                    "id": _next_id(specimens),
                    "status": "待确认", "pending": True, "abnormal": False,
                    "标本编号": code, "来源样本": sample_code,
                    "制作方法": str(pick(data, ["制作方法", "method"], "待补制作方法")),
                    "保存位置": "待补", "位置状态": "待补", "位置限制": limit,
                    "负责人": actor or "待指派经办人", "附注": note,
                }
                specimens.append(specimen_row)
            else:
                specimen_row.setdefault("来源样本", sample_code)
                if not is_valid_location(specimen_row.get("保存位置")):
                    specimen_row["保存位置"] = "待补"
                    specimen_row["位置状态"] = "待补"
                if limit:
                    specimen_row["位置限制"] = limit
            if not any(str(s.get("样本编号")) == sample_code for s in samples):
                samples.append({
                    "id": _next_id(samples),
                    "status": "草稿", "pending": True, "abnormal": False,
                    "样本编号": sample_code,
                    "样本类型": str(pick(data, ["样本类型"], "交接补录来源样本")),
                    "采集日期": str(pick(data, ["采集日期"], now_text()[:10])),
                    "保存条件": str(pick(data, ["保存条件"], "待交接")),
                    "负责人": actor or "待指派", "附注": f"交接补录来源样本（{code}）",
                })
            vid = _next_id(vouchers)
            voucher = {
                "id": vid,
                "凭证编号": _code("JJB", vid),
                "凭证类型": "交接补录凭证",
                "原标本号": code,
                "标本编号": code,
                "来源样本": sample_code,
                "标本名称": str(pick(data, ["标本名称", "name"], code)),
                "经办人": actor or str(specimen_row.get("负责人", "")),
                "原交接单编号": str(pick(data, SHEET_KEYS, "") or ""),
                "位置限制": limit or str(specimen_row.get("位置限制", "") or ""),
                "凭证状态": "待补位置",
                "当前位置": "",
                "缺位置原因": note or "保存位置缺失，需交接补录",
                "备注": note,
                "创建时间": now_text(),
                "更新时间": now_text(),
            }
            vouchers.append(voucher)
            self._save_all(db, tables)
        return {
            "ok": True,
            "message": f"交接补录凭证 {voucher['凭证编号']} 已登记：标本 {code}（原标本号与来源样本 {sample_code} 已留存）处于待补位置，尚不能出具交接回执。",
            "entry": voucher,
            "data": {"voucher": voucher, "specimen": specimen_row},
        }

    # ---- 补录申请 + 位置分配（核心并发控制） -----------------------------
    def submit_request(self, values: dict[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        data = unwrap_body(values)
        key = str(pick(data, IDEM_KEYS, "") or idempotency_key or "").strip() or None
        parsed = self._parse_request_data(data)
        with self._tx() as db:
            tables = self._load_all(db)
            requests = tables[REQUEST_TABLE]
            # 1) 幂等：同一幂等键或同一业务指纹的原请求重试，直接读第一次处理结果
            existing = None
            if key:
                existing = next((r for r in requests if r.get("幂等键") == key), None)
            voucher_ref_for_fp = parsed.get("voucher_ref")
            voucher_for_fp = None
            if voucher_ref_for_fp is not None:
                voucher_for_fp = self._find_voucher(tables[VOUCHER_TABLE], voucher_ref_for_fp)
            if voucher_for_fp is None and parsed["code"]:
                voucher_for_fp = next(
                    (v for v in tables[VOUCHER_TABLE]
                     if v.get("原标本号") == parsed["code"] or v.get("标本编号") == parsed["code"]),
                    None,
                )
            fingerprint = _request_fingerprint(
                code=parsed["code"], loc=parsed["loc"], sheet_no=parsed["sheet_no"],
                sheet_type=parsed["sheet_type"], actor=parsed["actor"],
                voucher_ref=(voucher_for_fp["id"] if voucher_for_fp is not None
                             else (voucher_ref_for_fp or parsed["code"])),
            )
            if existing is None:
                existing = next((r for r in requests if r.get("指纹") == fingerprint), None)
            if existing is not None:
                return self._replay(existing)
            result = self._allocate(tables=tables, parsed=parsed, key=key, continue_req=None)
            self._save_all(db, tables)
            return result

    def continue_request(self, ref: Any, values: dict[str, Any] | None = None) -> dict[str, Any]:
        """失败项从原单继续：用原申请留存的单据/位置重新参与分配，申请编号不变。"""
        extra = unwrap_body(values or {})
        with self._tx() as db:
            tables = self._load_all(db)
            requests = tables[REQUEST_TABLE]
            req = self._find_request(requests, ref)
            if req is None:
                return {"ok": False, "message": f"补录申请 {ref} 不存在，无法从原单继续办理。", "entry": None}
            if req.get("申请状态") == "已占用" or req.get("申请状态") == "已交接":
                return self._replay(req, note="该原单申请已取得位置，返回当前办理结果。")
            parsed = {
                "code": req.get("标本编号", req.get("原标本号", "")),
                "sample_code": req.get("来源样本", ""),
                "loc": norm_location(req.get("申请位置")),
                "loc_raw": req.get("申请位置原文", req.get("申请位置", "")),
                "actor": str(pick(extra, ACTOR_KEYS, "") or req.get("经办人", "")),
                "sheet_no": req.get("单据编号", req.get("依据单据", "")),
                "sheet_type": req.get("单据类型", ""),
                "note": str(pick(extra, NOTE_KEYS, "") or req.get("备注", "")),
                "limit": norm_location(req.get("位置限制")),
                "correction": bool(req.get("是否更正")),
                "voucher_ref": req.get("凭证id"),
                "fingerprint_parts": {
                    "code": req.get("标本编号"), "loc": norm_location(req.get("申请位置")),
                    "sheet_no": req.get("单据编号"), "sheet_type": req.get("单据类型"),
                    "actor": req.get("经办人"), "voucher_id": req.get("凭证id"),
                },
            }
            result = self._allocate(tables=tables, parsed=parsed, key=req.get("幂等键") or None, continue_req=req)
            self._save_all(db, tables)
            return result

    def continue_voucher(self, voucher_ref: Any, values: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._tx() as db:
            vouchers = self._load(db, VOUCHER_TABLE)
            voucher = self._find_voucher(vouchers, voucher_ref)
            if voucher is None:
                return {"ok": False, "message": f"交接补录凭证 {voucher_ref} 不存在。", "entry": None}
            requests = self._load(db, REQUEST_TABLE)
            failed = [
                r for r in requests
                if r.get("凭证id") == voucher["id"] and r.get("申请状态") in ("冲突", "已拒绝")
            ]
            if not failed:
                return {"ok": False, "message": f"凭证 {voucher.get('凭证编号')} 下没有可继续的失败补录项。", "entry": voucher}
            return self.continue_request(failed[-1]["id"], values)

    @staticmethod
    def _find_request(requests: list[dict[str, Any]], ref: Any) -> dict[str, Any] | None:
        text = str(ref).strip()
        if text.isdigit():
            match = next((r for r in requests if int(r.get("id", -1)) == int(text)), None)
            if match:
                return match
        return next((r for r in requests if str(r.get("申请编号", "")) == text), None)

    def _parse_request_data(self, data: dict[str, Any]) -> dict[str, Any]:
        sheet_type = str(pick(data, SHEET_TYPE_KEYS, "") or "").strip()
        correction_flag = pick(data, ["是否更正", "更正", "更正交接单", "is_correction", "correction", "corrected"], None)
        correction = bool(correction_flag) or ("更正" in sheet_type) or ("更正" in str(pick(data, SHEET_KEYS, "")))
        return {
            "code": str(pick(data, SPECIMEN_KEYS, "") or "").strip(),
            "sample_code": str(pick(data, SAMPLE_KEYS, "") or "").strip(),
            "loc": norm_location(pick(data, LOCATION_KEYS)),
            "loc_raw": str(pick(data, LOCATION_KEYS, "") or "").strip(),
            "actor": str(pick(data, ACTOR_KEYS, "") or "").strip(),
            "sheet_no": str(pick(data, SHEET_KEYS, "") or "").strip(),
            "sheet_type": sheet_type or ("更正交接单" if correction else "原交接单"),
            "note": str(pick(data, NOTE_KEYS, "") or "").strip(),
            "limit": norm_location(pick(data, LIMIT_KEYS)),
            "correction": correction,
            "voucher_ref": pick(data, ["凭证id", "凭证ID", "voucher_id", "凭证编号", "voucher_ref"]),
            "fingerprint_parts": {},
        }

    def _replay(self, req: dict[str, Any], *, note: str | None = None) -> dict[str, Any]:
        ok = bool(req.get("ok", req.get("申请状态") == "已占用" or req.get("申请状态") == "已交接"))
        message = note or (
            f"请求重试命中第一次处理结果：申请 {req.get('申请编号')}（标本 {req.get('标本编号')} → "
            f"{req.get('申请位置')} 位，{req.get('单据类型') or '原交接单'} {req.get('单据编号', '')}），"
            f"当前状态「{req.get('申请状态')}」。{req.get('结果说明', '')}"
        )
        return {"ok": ok, "message": message, "entry": req, "replayed": True,
                "data": {"request": req, "replayed": True, "first_result": req.get("first_result")}}

    def _allocate(
        self,
        *,
        tables: dict[str, list[dict[str, Any]]],
        parsed: dict[str, Any],
        key: str | None,
        continue_req: dict[str, Any] | None,
    ) -> dict[str, Any]:
        vouchers = tables[VOUCHER_TABLE]
        requests = tables[REQUEST_TABLE]
        occs = tables[OCCUPANCY_TABLE]
        items = tables[LIST_TABLE]
        specimens = tables["specimen"]

        code = parsed["code"]
        # 解析 / 补建凭证
        voucher = None
        if parsed.get("voucher_ref") is not None:
            voucher = self._find_voucher(vouchers, parsed["voucher_ref"])
        if voucher is None and code:
            voucher = next(
                (v for v in vouchers if v.get("原标本号") == code or v.get("标本编号") == code), None
            )
        if voucher is None and code:
            voucher, _spec = self._ensure_voucher_rows(
                vouchers, specimens, tables["sample"],
                code=code, sample_code=parsed["sample_code"],
                actor=parsed["actor"], limit=parsed["limit"], note=parsed["note"],
            )
        if voucher is None:
            return {"ok": False, "message": "找不到原标本号对应的交接补录凭证，请先登记交接补录凭证（须含原标本号与来源样本）。",
                    "entry": continue_req}
        code = str(voucher.get("原标本号", voucher.get("标本编号", code)))
        parsed["code"] = code
        sample_code = parsed["sample_code"] or str(voucher.get("来源样本", ""))
        parsed["sample_code"] = sample_code
        limit = parsed["limit"] or norm_location(voucher.get("位置限制"))
        parsed["limit"] = limit
        loc = parsed["loc"]
        if not loc:
            return {"ok": False, "message": f"补录申请缺少有效位置：请填写申请位置（如 A 位 / B 位），标本 {code} 仍为待补。",
                    "entry": continue_req}
        if limit and loc != limit:
            message = (f"标本 {code} 据原单只能接收 {limit} 位，本次申请 {loc} 位不符合位置限制，未分配；"
                       f"请按原单可接收位置重新提交。")
            return self._persist_decision(
                requests, continue_req, parsed, key, voucher, status="已拒绝",
                message=message, ok=False, conflict={"type": "location_limit", "limit": limit, "requested": loc},
            )

        active_for_specimen = [o for o in occs if o.get("状态") == "在用" and o.get("标本编号") == code]
        occ_same = active_for_specimen[0] if active_for_specimen else None
        occ_target = next(
            (o for o in occs if o.get("状态") == "在用" and norm_location(o.get("位置")) == loc),
            None,
        )

        # 同一标本、同一位置的重复申请：返回已占用的原申请
        if occ_same and norm_location(occ_same.get("位置")) == loc:
            winner = self._find_request(requests, occ_same.get("请求id")) if occ_same.get("请求id") else None
            if winner is not None and (continue_req is None or winner["id"] != continue_req["id"]):
                return self._replay(winner, note=f"标本 {code} 的 {loc} 位已在本标本名下在用，重复申请返回首次办理结果。")

        # 同一标本已有不同在用位置
        if occ_same and norm_location(occ_same.get("位置")) != loc:
            old_loc = norm_location(occ_same.get("位置"))
            old_req = self._find_request(requests, occ_same.get("请求id")) if occ_same.get("请求id") else None
            old_sheet = (old_req or {}).get("单据编号") or occ_same.get("依据单据") or "原交接单"
            old_type = (old_req or {}).get("单据类型") or "原交接单"
            if parsed["correction"]:
                # 更正交接单优先：先确认新位置未被其他标本占用，再取代旧占用
                if occ_target is not None and occ_target.get("标本编号") != code:
                    message = (
                        f"更正交接单要求标本 {code} 改配 {loc} 位，但 {loc} 位当前被标本 "
                        f"{occ_target.get('标本编号')} 占用（申请 {occ_target.get('申请编号')}），更正申请暂不能分配；"
                        f"原在用位置 {old_loc} 保留，失败项可凭更正单继续办理。"
                    )
                    return self._persist_decision(
                        requests, continue_req, parsed, key, voucher, status="冲突",
                        message=message, ok=False,
                        conflict={"type": "target_occupied_during_correction", "target": loc,
                                  "blocking_occ": occ_target, "keep_occ": occ_same},
                    )
                self._release_occ(occs, occ_same, reason=f"更正交接单 {parsed['sheet_no'] or parsed['sheet_type']} 将 {code} 由 {old_loc} 改配至 {loc}")
                if old_req is not None:
                    old_req["申请状态"] = "已更正取代"
                    old_req["处理时间"] = now_text()
                    old_req["结果说明"] = f"被更正交接单 {parsed['sheet_no'] or ''} 取代，改配 {loc} 位".strip()
                for item in items:
                    if item.get("请求id") == (old_req or {}).get("id") and item.get("清单状态") == "待接收":
                        item["清单状态"] = "已取代"
            else:
                message = (
                    f"标本 {code} 同时只能有一个在用位置：现有 {old_loc} 位（{old_type} {old_sheet}，"
                    f"申请 {occ_same.get('申请编号')}）；本次 {loc} 位申请依据「{parsed['sheet_type']}」"
                    f"{' ' + parsed['sheet_no'] if parsed['sheet_no'] else ''}与既有补录交叠，未分配。"
                    f"如接班人依据更正交接单改填 {loc} 位，请以“更正交接单”类型提交；失败项也可从原单继续办理。"
                )
                return self._persist_decision(
                    requests, continue_req, parsed, key, voucher, status="冲突",
                    message=message, ok=False,
                    conflict={"type": "same_specimen", "existing_location": old_loc,
                              "blocking_occ": occ_same},
                )

        # 目标位置被另一件标本占用：同一位置不能重分
        if occ_target is not None and occ_target.get("标本编号") != code:
            b = occ_target
            b_req = self._find_request(requests, b.get("请求id")) if b.get("请求id") else None
            b_sheet = (b_req or {}).get("单据编号") or b.get("依据单据") or "原交接单"
            limit_note = ""
            if limit:
                limit_note = f" 标本 {code} 只能接收 {limit} 位，按原单其当班能否办理取决于 {loc} 位是否释放；当前不能办理。"
            message = (
                f"位置 {loc} 仍被标本 {b.get('标本编号')} 在用占用（申请 {b.get('申请编号')}，"
                f"依据 {b_req.get('单据类型', '原交接单') if b_req else '原交接单'} {b_sheet}）；"
                f"同一位置不能重分给另一件标本，标本 {code} 的补录申请未分配位置，"
                f"已作为失败项凭原单 {parsed['sheet_no'] or parsed['sheet_type']} 保留，待占用释放后可从原单继续。{limit_note}"
            )
            return self._persist_decision(
                requests, continue_req, parsed, key, voucher, status="冲突",
                message=message, ok=False,
                conflict={"type": "location_occupied", "location": loc, "blocking_occ": b},
            )

        # ---- 分配成功：建申请 / 占用 / 清单同步 ---------------------------
        ts = now_text()
        if continue_req is not None:
            req = continue_req
            req.update({
                "幂等键": key or req.get("幂等键", ""),
                "申请位置": loc,
                "申请位置原文": parsed["loc_raw"] or loc,
                "位置限制": limit,
                "经办人": parsed["actor"] or req.get("经办人", ""),
                "申请人": parsed["actor"] or req.get("申请人", ""),
                "单据编号": parsed["sheet_no"] or req.get("单据编号", ""),
                "依据单据": parsed["sheet_no"] or req.get("依据单据", ""),
                "单据类型": parsed["sheet_type"],
                "是否更正": parsed["correction"],
                "备注": parsed["note"] or req.get("备注", ""),
                "申请状态": "已占用",
                "ok": True,
                "结果说明": "失败项已从原单继续，位置分配成功并同步样本交接清单。",
                "可继续": False,
                "处理时间": ts,
                "冲突": None,
            })
            req_id = int(req["id"])
        else:
            req_id = _next_id(requests)
            req = {
                "id": req_id,
                "申请编号": _code("BL", req_id),
                "幂等键": key or "",
                "指纹": _request_fingerprint(
                    code=code, loc=loc, sheet_no=parsed["sheet_no"],
                    sheet_type=parsed["sheet_type"], actor=parsed["actor"],
                    voucher_ref=voucher["id"],
                ),
                "凭证id": voucher["id"],
                "凭证编号": voucher.get("凭证编号", ""),
                "标本编号": code,
                "原标本号": code,
                "来源样本": sample_code,
                "申请位置": loc,
                "申请位置原文": parsed["loc_raw"] or loc,
                "位置限制": limit,
                "经办人": parsed["actor"],
                "申请人": parsed["actor"],
                "单据编号": parsed["sheet_no"],
                "依据单据": parsed["sheet_no"],
                "单据类型": parsed["sheet_type"],
                "是否更正": parsed["correction"],
                "备注": parsed["note"],
                "申请状态": "已占用",
                "ok": True,
                "结果说明": f"位置 {loc} 分配成功，补录结果已同步样本交接清单。",
                "可继续": False,
                "冲突": None,
                "创建时间": ts,
                "处理时间": ts,
                "first_result": {"ok": True, "message": f"位置 {loc} 分配成功"},
            }
            requests.append(req)

        occ_id = _next_id(occs)
        occ = {
            "id": occ_id,
            "位置": loc,
            "标本编号": code,
            "凭证id": voucher["id"],
            "请求id": req_id,
            "申请编号": req["申请编号"],
            "依据单据": parsed["sheet_no"],
            "单据类型": parsed["sheet_type"],
            "状态": "在用",
            "占用时间": ts,
            "释放时间": None,
            "释放原因": "",
        }
        occs.append(occ)

        item_id = _next_id(items)
        item = {
            "id": item_id,
            "清单编号": _code("QJ", item_id),
            "请求id": req_id,
            "申请编号": req["申请编号"],
            "凭证id": voucher["id"],
            "凭证编号": voucher.get("凭证编号", ""),
            "标本编号": code,
            "原标本号": code,
            "来源样本": sample_code,
            "位置": loc,
            "申请位置": loc,
            "依据单据": parsed["sheet_no"],
            "单据类型": parsed["sheet_type"],
            "经办人": parsed["actor"],
            "清单状态": "待接收",
            "回执编号": "",
            "实际接收位置": "",
            "同步时间": ts,
            "接收时间": None,
            "备注": parsed["note"],
        }
        items.append(item)

        voucher["凭证状态"] = "待交接"
        voucher["当前位置"] = loc
        voucher["更新时间"] = ts
        specimen_row = next((s for s in specimens if str(s.get("标本编号", "")) == code), None)
        if specimen_row is not None:
            specimen_row["保存位置"] = loc
            specimen_row["位置状态"] = "待交接"
            specimen_row["当前位置"] = loc
        message = (
            f"补录申请 {req['申请编号']} 已处理：标本 {code} 取得 {loc} 位"
            f"（{parsed['sheet_type']}{(' ' + parsed['sheet_no']) if parsed['sheet_no'] else ''}，"
            f"经办人 {parsed['actor'] or '未署名'}）；位置已占用且不可重复分配，"
            f"补录结果已同步样本交接清单（{item['清单编号']}），交接员可按实际接收位置办理接收。"
        )
        req["first_result"] = req.get("first_result") or {"ok": True, "message": message}
        return {"ok": True, "message": message, "entry": req, "data": {"request": req, "occupancy": occ, "list_item": item}}

    def _persist_decision(
        self,
        requests: list[dict[str, Any]],
        continue_req: dict[str, Any] | None,
        parsed: dict[str, Any],
        key: str | None,
        voucher: dict[str, Any],
        *,
        status: str,
        message: str,
        ok: bool,
        conflict: dict[str, Any],
    ) -> dict[str, Any]:
        ts = now_text()
        if continue_req is not None:
            req = continue_req
            req.update({
                "申请位置": parsed["loc"] or req.get("申请位置", ""),
                "位置限制": parsed["limit"],
                "经办人": parsed["actor"] or req.get("经办人", ""),
                "单据编号": parsed["sheet_no"] or req.get("单据编号", ""),
                "依据单据": parsed["sheet_no"] or req.get("依据单据", ""),
                "单据类型": parsed["sheet_type"],
                "申请状态": status,
                "ok": ok,
                "结果说明": message,
                "可继续": True,
                "冲突": conflict,
                "处理时间": ts,
            })
        else:
            req_id = _next_id(requests)
            req = {
                "id": req_id,
                "申请编号": _code("BL", req_id),
                "幂等键": key or "",
                "指纹": _request_fingerprint(
                    code=parsed["code"], loc=parsed["loc"], sheet_no=parsed["sheet_no"],
                    sheet_type=parsed["sheet_type"], actor=parsed["actor"],
                    voucher_ref=voucher["id"],
                ),
                "凭证id": voucher["id"],
                "凭证编号": voucher.get("凭证编号", ""),
                "标本编号": parsed["code"],
                "原标本号": parsed["code"],
                "来源样本": parsed["sample_code"] or voucher.get("来源样本", ""),
                "申请位置": parsed["loc"],
                "申请位置原文": parsed["loc_raw"] or parsed["loc"],
                "位置限制": parsed["limit"],
                "经办人": parsed["actor"],
                "申请人": parsed["actor"],
                "单据编号": parsed["sheet_no"],
                "依据单据": parsed["sheet_no"],
                "单据类型": parsed["sheet_type"],
                "是否更正": parsed["correction"],
                "备注": parsed["note"],
                "申请状态": status,
                "ok": ok,
                "结果说明": message,
                "可继续": True,
                "冲突": conflict,
                "创建时间": ts,
                "处理时间": ts,
                "first_result": {"ok": ok, "message": message},
            }
            requests.append(req)
        return {"ok": ok, "message": message, "entry": req,
                "data": {"request": req, "conflict": conflict, "continueable": True}}

    @staticmethod
    def _release_occ(occs: list[dict[str, Any]], occ: dict[str, Any], *, reason: str) -> None:
        occ["状态"] = "已释放"
        occ["释放时间"] = now_text()
        occ["释放原因"] = reason

    def _ensure_voucher_rows(
        self,
        vouchers: list[dict[str, Any]],
        specimens: list[dict[str, Any]],
        samples: list[dict[str, Any]],
        *,
        code: str,
        sample_code: str,
        actor: str,
        limit: str,
        note: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        specimen_row = next((s for s in specimens if str(s.get("标本编号")) == code), None)
        if specimen_row is None:
            specimen_row = {
                "id": _next_id(specimens), "status": "待确认", "pending": True, "abnormal": False,
                "标本编号": code, "来源样本": sample_code or code, "制作方法": "待补制作方法",
                "保存位置": "待补", "位置状态": "待补", "位置限制": limit,
                "负责人": actor or "待指派", "附注": note,
            }
            specimens.append(specimen_row)
        if sample_code and not any(str(s.get("样本编号")) == sample_code for s in samples):
            samples.append({
                "id": _next_id(samples), "status": "草稿", "pending": True, "abnormal": False,
                "样本编号": sample_code, "样本类型": "交接补录来源样本", "采集日期": now_text()[:10],
                "保存条件": "待交接", "负责人": actor or "待指派", "附注": f"交接补录来源样本（{code}）",
            })
        vid = _next_id(vouchers)
        voucher = {
            "id": vid, "凭证编号": _code("JJB", vid), "凭证类型": "交接补录凭证",
            "原标本号": code, "标本编号": code, "来源样本": sample_code or str(specimen_row.get("来源样本", "")),
            "标本名称": code, "经办人": actor or str(specimen_row.get("负责人", "")),
            "原交接单编号": "", "位置限制": limit or str(specimen_row.get("位置限制", "") or ""),
            "凭证状态": "待补位置", "当前位置": "", "缺位置原因": note or "保存位置缺失，需交接补录",
            "备注": note, "创建时间": now_text(), "更新时间": now_text(),
        }
        vouchers.append(voucher)
        return voucher, specimen_row

    # ---- 实际交接接收（回执，快照实际接收地） ---------------------------
    def receive_item(self, item_ref: Any, values: dict[str, Any] | None = None) -> dict[str, Any]:
        data = unwrap_body(values or {})
        officer = str(pick(data, OFFICER_KEYS, "") or "交接员").strip()
        actual_raw = pick(data, [
            "实际位置", "实际接收位置", "接收位置", "实际存放位置",
            "actual_location", "actual_position", "received_location",
        ])
        note = str(pick(data, NOTE_KEYS, "") or "").strip()
        key = str(pick(data, IDEM_KEYS, "") or "").strip() or None
        specimen_ref = pick(data, SPECIMEN_KEYS)
        with self._tx() as db:
            tables = self._load_all(db)
            items = tables[LIST_TABLE]
            receipts = tables[RECEIPT_TABLE]
            requests = tables[REQUEST_TABLE]
            occs = tables[OCCUPANCY_TABLE]
            vouchers = tables[VOUCHER_TABLE]
            specimens = tables["specimen"]

            item = self._find_list_item(items, item_ref)
            if item is None and specimen_ref is not None:
                code = str(specimen_ref)
                item = next(
                    (i for i in items if i.get("标本编号") == code and i.get("清单状态") == "待接收"),
                    None,
                )
            if item is None:
                return {"ok": False, "message": "样本交接清单中没有可接收的事项：未取得有效位置的标本不能办理交接、出不了交接回执。",
                        "entry": None}
            existing = next((r for r in receipts if r.get("清单id") == item["id"]), None)
            if existing is not None:
                return {"ok": True, "replayed": True, "entry": existing,
                        "message": f"该清单事项已办理接收，返回原交接回执 {existing.get('回执编号')}（实际接收地 {existing.get('实际接收位置')}）。",
                        "data": {"receipt": existing, "replayed": True}}
            claimed = norm_location(item.get("位置") or item.get("申请位置"))
            actual = norm_location(actual_raw) or claimed
            if not actual:
                return {"ok": False, "message": f"事项 {item.get('清单编号')} 没有有效位置，不能出具交接回执。", "entry": item}
            code = item["标本编号"]
            occ_actual = next(
                (o for o in occs if o.get("状态") == "在用" and norm_location(o.get("位置")) == actual),
                None,
            )
            if occ_actual is not None and occ_actual.get("标本编号") != code:
                return {"ok": False,
                        "message": f"实际接收位置 {actual} 已被标本 {occ_actual.get('标本编号')} 占用，不能在该位置重复接收；请核对实际接收地。",
                        "entry": item}
            ts = now_text()
            claimed_occ = next(
                (o for o in occs if o.get("状态") == "在用" and o.get("标本编号") == code
                 and (o.get("请求id") == item.get("请求id") or norm_location(o.get("位置")) == claimed)),
                None,
            )
            if claimed_occ is not None and norm_location(claimed_occ.get("位置")) != actual:
                self._release_occ(occs, claimed_occ, reason=f"交接时按实际接收位置 {actual} 办理")
                occs.append({
                    "id": _next_id(occs), "位置": actual, "标本编号": code,
                    "凭证id": item.get("凭证id"), "请求id": item.get("请求id"),
                    "申请编号": item.get("申请编号"), "依据单据": item.get("依据单据"),
                    "单据类型": item.get("单据类型"), "状态": "在用", "占用时间": ts,
                    "释放时间": None, "释放原因": "",
                })
            elif claimed_occ is None and occ_actual is None:
                occs.append({
                    "id": _next_id(occs), "位置": actual, "标本编号": code,
                    "凭证id": item.get("凭证id"), "请求id": item.get("请求id"),
                    "申请编号": item.get("申请编号"), "依据单据": item.get("依据单据"),
                    "单据类型": item.get("单据类型"), "状态": "在用", "占用时间": ts,
                    "释放时间": None, "释放原因": "",
                })

            rid = _next_id(receipts)
            receipt = {
                "id": rid,
                "回执编号": _code("HZ", rid),
                "回执类型": "标本交接回执",
                "幂等键": key or "",
                "清单id": item["id"],
                "清单编号": item.get("清单编号"),
                "请求id": item.get("请求id"),
                "申请编号": item.get("申请编号"),
                "凭证id": item.get("凭证id"),
                "凭证编号": item.get("凭证编号", ""),
                "标本编号": code,
                "原标本号": code,
                "来源样本": item.get("来源样本", ""),
                "申请位置": claimed,
                "实际接收位置": actual,
                "交接员": officer,
                "接收人": officer,
                "接收时间": ts,
                "依据单据": item.get("依据单据", ""),
                "单据类型": item.get("单据类型", ""),
                "经办人": item.get("经办人", ""),
                "备注": note,
                "不可变": True,
            }
            receipts.append(receipt)
            item["清单状态"] = "已接收"
            item["回执编号"] = receipt["回执编号"]
            item["实际接收位置"] = actual
            item["接收时间"] = ts
            req = self._find_request(requests, item.get("请求id")) if item.get("请求id") else None
            if req is not None:
                req["申请状态"] = "已交接"
                req["处理时间"] = ts
            voucher = self._find_voucher(vouchers, item.get("凭证id")) if item.get("凭证id") else None
            if voucher is None:
                voucher = next((v for v in vouchers if v.get("原标本号") == code), None)
            if voucher is not None:
                voucher["凭证状态"] = "已交接"
                voucher["当前位置"] = actual
                voucher["更新时间"] = ts
            specimen_row = next((s for s in specimens if str(s.get("标本编号", "")) == code), None)
            if specimen_row is not None:
                specimen_row["保存位置"] = actual
                specimen_row["位置状态"] = "已交接"
                specimen_row["当前位置"] = actual
            self._save_all(db, tables)
        return {
            "ok": True,
            "message": f"交接接收完成：标本 {code} 按实际接收位置 {actual} 由交接员 {officer} 接收，"
                       f"交接回执 {receipt['回执编号']} 已出具并同步样本页面；回执固定记录当时实际接收地。",
            "entry": receipt,
            "data": {"receipt": receipt, "list_item": item},
        }

    def receive_voucher(self, voucher_ref: Any, values: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._tx() as db:
            voucher = self._find_voucher(self._load(db, VOUCHER_TABLE), voucher_ref)
            if voucher is None:
                return {"ok": False, "message": f"交接补录凭证 {voucher_ref} 不存在。", "entry": None}
            items = self._load(db, LIST_TABLE)
            item = next(
                (i for i in items if i.get("凭证id") == voucher["id"] and i.get("清单状态") == "待接收"),
                None,
            )
        if item is None:
            return {"ok": False,
                    "message": f"凭证 {voucher.get('凭证编号')}（标本 {voucher.get('原标本号')}）尚无已同步的待接收清单事项："
                               f"未取得有效位置的标本查看交接为空，不能出具交接回执。",
                    "entry": voucher}
        return self.receive_item(item["id"], values)

    def receive_specimen(self, specimen_code: str, values: dict[str, Any] | None = None) -> dict[str, Any]:
        """按标本号接收其当前待接收的清单事项（标本页动作入口）。"""
        code = str(specimen_code).strip()
        with self._tx() as db:
            items = self._load(db, LIST_TABLE)
            receipts = self._load(db, RECEIPT_TABLE)
            item = next(
                (i for i in items if i.get("标本编号") == code and i.get("清单状态") == "待接收"),
                None,
            )
            if item is None:
                receipt = next((r for r in receipts if r.get("标本编号") == code), None)
        if item is None:
            if receipt is not None:
                return {
                    "ok": True, "replayed": True, "entry": receipt,
                    "message": f"标本 {code} 已办理交接，返回原回执 {receipt.get('回执编号')}（当时实际接收地 {receipt.get('实际接收位置')}）。",
                    "data": {"receipt": receipt, "replayed": True},
                }
            reason = self.empty_reason(code=code)
            return {"ok": False, "message": reason, "entry": None}
        return self.receive_item(item["id"], values)

    def continue_specimen_failed(self, specimen_code: str, values: dict[str, Any] | None = None) -> dict[str, Any]:
        """继续某标本最近一个冲突 / 拒绝的补录申请（失败项从原单继续）。"""
        code = str(specimen_code).strip()
        requests = list(store.rows(REQUEST_TABLE))
        failed = [
            r for r in requests
            if r.get("标本编号") == code and r.get("申请状态") in ("冲突", "已拒绝")
        ]
        if not failed:
            return {"ok": False, "message": f"标本 {code} 没有可从原单继续的失败补录项。", "entry": None}
        return self.continue_request(failed[-1]["id"], values)

    @staticmethod
    def _find_list_item(items: list[dict[str, Any]], ref: Any) -> dict[str, Any] | None:
        if ref is None:
            return None
        text = str(ref).strip()
        if text.isdigit():
            match = next((i for i in items if int(i.get("id", -1)) == int(text)), None)
            if match:
                return match
        return next((i for i in items if str(i.get("清单编号", "")) == text), None)

    # ---- 交接后调位置：旧回执不动，只新增调位记录与新占用 ---------------
    def relocate(self, specimen_code: str, values: dict[str, Any]) -> dict[str, Any]:
        data = unwrap_body(values)
        code = str(specimen_code).strip()
        new_loc = norm_location(pick(data, NEW_LOCATION_KEYS))
        operator = str(pick(data, ACTOR_KEYS + OFFICER_KEYS, "") or "库管员").strip()
        reason = str(pick(data, NOTE_KEYS, "") or "柜位调整").strip()
        if not code:
            return {"ok": False, "message": "缺少标本编号，无法调整位置。", "entry": None}
        if not new_loc:
            return {"ok": False, "message": "缺少新位置：交接后调位须填写调整后的保存位置。", "entry": None}
        with self._tx() as db:
            tables = self._load_all(db)
            occs = tables[OCCUPANCY_TABLE]
            adjustments = tables[ADJUSTMENT_TABLE]
            receipts = tables[RECEIPT_TABLE]
            vouchers = tables[VOUCHER_TABLE]
            specimens = tables["specimen"]
            specimen_row = next((s for s in specimens if str(s.get("标本编号", "")) == code), None)
            voucher = next((v for v in vouchers if v.get("原标本号") == code or v.get("标本编号") == code), None)
            current_occ = next(
                (o for o in occs if o.get("状态") == "在用" and o.get("标本编号") == code), None
            )
            old_loc = norm_location(
                (current_occ or {}).get("位置")
                or (specimen_row or {}).get("保存位置")
                or (voucher or {}).get("当前位置")
            )
            latest_receipt = next((r for r in receipts if r.get("标本编号") == code), None)
            occ_new = next(
                (o for o in occs if o.get("状态") == "在用" and norm_location(o.get("位置")) == new_loc),
                None,
            )
            if occ_new is not None and occ_new.get("标本编号") != code:
                return {"ok": False,
                        "message": f"新位置 {new_loc} 已被标本 {occ_new.get('标本编号')} 占用，不能调入；同一位置不能重复使用。",
                        "entry": specimen_row}
            ts = now_text()
            if current_occ is not None and norm_location(current_occ.get("位置")) != new_loc:
                self._release_occ(occs, current_occ, reason=f"交接后调位：{reason}")
            if occ_new is None:
                occs.append({
                    "id": _next_id(occs), "位置": new_loc, "标本编号": code,
                    "凭证id": (voucher or {}).get("id"), "请求id": None, "申请编号": "调位",
                    "依据单据": (latest_receipt or {}).get("回执编号", ""), "单据类型": "调位单",
                    "状态": "在用", "占用时间": ts, "释放时间": None, "释放原因": "",
                })
            adj_id = _next_id(adjustments)
            adjustment = {
                "id": adj_id,
                "调整编号": _code("TZ", adj_id),
                "标本编号": code,
                "原位置": old_loc,
                "新位置": new_loc,
                "操作人": operator,
                "调整原因": reason,
                "关联回执": (latest_receipt or {}).get("回执编号", ""),
                "调整时间": ts,
            }
            adjustments.append(adjustment)
            if specimen_row is not None:
                specimen_row["保存位置"] = new_loc
                specimen_row["当前位置"] = new_loc
                specimen_row["位置状态"] = "已调位" if specimen_row.get("位置状态") == "已交接" else specimen_row.get("位置状态", "待交接")
            if voucher is not None:
                voucher["当前位置"] = new_loc
                voucher["更新时间"] = ts
            self._save_all(db, tables)
        return {
            "ok": True,
            "message": f"标本 {code} 已由 {old_loc or '待补'} 调至 {new_loc}（调位单 {adjustment['调整编号']}）；"
                       f"历史交接回执仍固定列出当时实际接收地 {((latest_receipt or {}).get('实际接收位置') or old_loc or '—')}，不受本次调位影响。",
            "entry": adjustment,
            "data": {"adjustment": adjustment, "latest_receipt": latest_receipt},
        }


# 进程内单例，与 store / SERVICES 的用法保持一致。
handover_service = HandoverService()


class HandoverVoucherModuleService(BaseModuleService):
    """把交接补录凭证挂到统一资源路由：GET/POST /api/handover 与动作分派。

    丰富的补录/交接/回执流程走 app.routers.handover 的专用路由；
    这里保证通用列表、导出、登记与 ``{action, values}`` 动作契约同样可用。
    """

    MODULE = "handover"
    ENTITY = "交接补录凭证"
    OPERATION_TERM = "补录登记"
    LIST_FIELDS = [
        "凭证编号", "原标本号", "来源样本", "经办人", "凭证状态", "当前位置",
        "位置限制", "原交接单编号", "备注",
    ]
    REQUIRED_FIELDS = ["原标本号", "来源样本"]
    STATUS_ORDER = ["待补位置", "待交接", "已交接", "已关闭"]
    ACTION_RULES = {
        "提交补录": "待交接",
        "办理交接": "已交接",
        "实际接收": "已交接",
        "继续办理": "待补位置",
    }
    NEGATIVE_ACTIONS: list[str] = []

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows(VOUCHER_TABLE))
        if status:
            rows = [r for r in rows if r.get("凭证状态") == status]
        for field, expected in (filters or {}).items():
            if field in self.LIST_FIELDS:
                rows = [r for r in rows if expected.casefold() in str(r.get(field, "")).casefold()]
        if keyword:
            kw = keyword.casefold()
            rows = [
                r for r in rows
                if any(kw in str(r.get(field, "")).casefold() for field in ("凭证编号", "原标本号", "来源样本", "经办人"))
            ]
        rows.sort(key=lambda r: int(r.get("id", 0)))
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return handover_service.get_voucher(entry_id)

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        result = handover_service.create_voucher(values or {})
        if not result.get("ok"):
            return None, result.get("missing") or ["原标本号", "来源样本"]
        return result.get("entry"), []

    def run_action(self, entry_id: int, action: str, payload: Any = None) -> tuple[Any, str, Any]:
        values = dict(getattr(payload, "values", None) or {})
        key = getattr(payload, "idempotency_key", None)
        if action == "提交补录":
            values.setdefault("凭证id", entry_id)
            result = handover_service.submit_request(values, idempotency_key=key)
        elif action in ("办理交接", "实际接收", "交接接收"):
            result = handover_service.receive_voucher(entry_id, values)
        elif action in ("继续办理", "继续补录", "重试"):
            result = handover_service.continue_voucher(entry_id, values)
        else:
            return (*super().run_action(entry_id, action, payload), None)
        entry = result.get("entry")
        if not result.get("ok"):
            return None, result.get("message", "交接补录操作未完成"), result
        return entry, result.get("message", f"{self.ENTITY}已{action}"), result
