"""归因分析器领域服务：管理实验差异的贡献因子分解、归因方法调度与结果复核。

数据链路位置：归因分析层，消费显著性检验的**有效且显著**结果。只有通过
业务校验的检验确认结果才能换取「归因受理凭证」并生成关联归因批次。

一致性设计：
- 受理凭证与「来源检验 id + 确认版本」绑定，重复登记幂等返回同一批次；
- 领取（入账）时按来源检验的**当前**有效性与显著性复核，不通过则终止残留；
- 领取时把采用的检验证据冻结进 ``凭证快照``，其后检验被更正（例如
  P=0.03 修订为 P=0.07 且不显著）不会改变已领批次的原受理依据；
- 已领取批次办结时依据冻结证据发布，并在 ``发布依据/办结说明`` 中说明
  与新证据的关系；也可按确认后的不显著结论走「终止」路径；
- ``因子明细`` 中每个采用因子都可追查回对应的检验结果。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.services.significance_test import (
    SIGNIFICANCE_ALPHA,
    parse_confidence_interval,
    parse_p_value,
    validate_test_values,
)
from app.store import store

CLAIMED_STATUSES = {"已领取", "归因中", "待办结", "处理中"}
TERMINAL_BAD_STATUSES = {"已终止", "已驳回"}

CLAIM_ACTIONS = {"领取", "领取批次", "领取关联批次", "claim", "intake"}
COMPLETE_ACTIONS = {"开始归因", "办结", "办结归因", "完成归因", "complete", "finish"}
TERMINATE_ACTIONS = {"终止", "终止归因", "不予归因", "驳回", "terminate", "reject"}
VOUCHER_ACTIONS = {"受理凭证", "查看凭证", "凭证", "查看受理凭证", "voucher"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(r.get("id", 0) or 0) for r in rows), default=0) + 1


class AttrAnalysisService(BaseModuleService):
    MODULE = "attr_analysis"
    ENTITY = "归因结果"
    OPERATION_TERM = "校验"
    LIST_FIELDS = ["归因批次", "实验编码", "贡献因子", "贡献权重", "归因方法"]
    REQUIRED_FIELDS = ["归因批次", "实验编码", "贡献因子"]
    STATUS_ORDER = ["排队中", "已领取", "已归因", "归因失败", "已终止"]
    ACTION_RULES = {"开始归因": "已归因", "重试归因": "归因失败"}
    NEGATIVE_ACTIONS = []

    # ---------- 登记与幂等 ----------

    def handle_create(self, values: dict[str, Any], remark: str | None = None) -> dict[str, Any]:
        before = {id(r) for r in store.rows(self.MODULE)}
        entry, missing = self.create_entry(values)
        if missing:
            return {"ok": False, "message": f"缺少必填字段：{'、'.join(missing)}", "entry": None}
        duplicated = id(entry) in before
        if duplicated:
            return {
                "ok": True,
                "message": "同一确认结果已登记过归因批次，幂等返回原批次，不重复建批",
                "entry": entry,
                "data": {"duplicated": True, "voucher": entry.get("受理凭证号", "")},
            }
        return {"ok": True, "message": "归因结果已登记", "entry": entry, "data": {"duplicated": False}}

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        values = dict(values or {})
        self._normalize_link_aliases(values)
        self._hydrate_from_source(values)

        tid = values.get("来源检验id")
        rev = values.get("采用版本") or 1
        if not str(values.get("受理凭证号") or "").strip() and tid:
            values["受理凭证号"] = f"PZ-{tid}-R{rev}"
        if not str(values.get("归因批次") or "").strip():
            values["归因批次"] = f"AT-{tid or 'X'}-R{rev}"

        existing = self._find_duplicate(values)
        if existing is not None:
            return existing, []

        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing
        # 保留通用 LIST_FIELDS 之外的受理/追溯字段
        for key, value in values.items():
            if key not in self.LIST_FIELDS:
                entry[key] = value
        entry.setdefault("受理凭证号", values.get("受理凭证号", ""))
        entry.setdefault("受理凭证", entry.get("受理凭证号", ""))
        entry.setdefault("凭证号", entry.get("受理凭证号", ""))
        entry.setdefault("归因受理凭证", entry.get("受理凭证号", ""))
        entry.setdefault("来源检验id", tid)
        entry.setdefault("因子明细", values.get("因子明细", []))
        entry.setdefault("凭证快照", values.get("凭证快照", {}))
        entry.setdefault("处理说明", "")
        return entry, []

    def _normalize_link_aliases(self, values: dict[str, Any]) -> None:
        alias_map = {
            "来源检验id": ("检验id", "test_id", "source_test_id", "来源ID", "检验ID", "关联检验id", "关联检验"),
            "来源检验批次": ("检验批次", "来源批次", "test_batch"),
            "受理凭证号": ("凭证号", "受理凭证", "voucher", "voucher_no"),
            "采用版本": ("确认版本", "修订版本", "revision", "rev"),
        }
        for canonical, aliases in alias_map.items():
            if values.get(canonical) not in (None, ""):
                continue
            for alias in aliases:
                if values.get(alias) not in (None, ""):
                    values[canonical] = values[alias]
                    break
        # 数字 id 尽量转 int
        tid = values.get("来源检验id")
        if tid not in (None, ""):
            try:
                values["来源检验id"] = int(tid)
            except (TypeError, ValueError):
                # 可能直接给的是批次编码，留给来源解析处理
                values["来源检验批次"] = values.get("来源检验批次") or str(tid)
                values.pop("来源检验id", None)

    def _find_duplicate(self, values: dict[str, Any]) -> dict[str, Any] | None:
        voucher = str(values.get("受理凭证号") or "").strip()
        code = str(values.get("归因批次") or "").strip()
        tid = values.get("来源检验id")
        rev = values.get("采用版本")
        for row in store.rows(self.MODULE):
            if voucher and str(row.get("受理凭证号") or "") == voucher:
                return row
            if code and str(row.get("归因批次") or "") == code:
                return row
            if tid and row.get("来源检验id") == tid:
                if rev is not None and row.get("采用版本") == rev:
                    return row
                fingerprint = (
                    str(values.get("采用P值") or ""),
                    str(values.get("采用置信区间") or ""),
                )
                if fingerprint != ("", "") and (
                    str(row.get("采用P值") or ""),
                    str(row.get("采用置信区间") or ""),
                ) == fingerprint:
                    return row
        return None

    def _hydrate_from_source(self, values: dict[str, Any]) -> None:
        """若给了来源检验，回填实验/因子/采用证据与因子明细。"""
        source = self._resolve_source(values)
        if source is None:
            return
        values.setdefault("来源模块", "significance_test")
        values["来源检验id"] = int(source.get("id", 0))
        values.setdefault("来源检验批次", source.get("检验批次", ""))
        values.setdefault("实验编码", source.get("实验编码", ""))
        values.setdefault("贡献因子", source.get("指标编码", ""))
        values.setdefault("来源实验编码", source.get("实验编码", ""))
        values.setdefault("来源指标编码", source.get("指标编码", ""))
        values.setdefault("采用版本", source.get("确认版本") or source.get("修订版本") or 1)
        values.setdefault("采用P值", source.get("P值", ""))
        values.setdefault("采用置信区间", source.get("置信区间", ""))
        snapshot = self.snapshot_test(source)
        values.setdefault("凭证快照", snapshot)
        values.setdefault("因子明细", [self.factor_trace(source, values.get("受理凭证号", ""))])

    # ---------- 凭证/快照/因子追溯 ----------

    @staticmethod
    def snapshot_test(test: dict[str, Any]) -> dict[str, Any]:
        """生成不可变的采用检验证据快照（只取标量值，避免后续修订污染）。"""
        return {
            "来源检验id": test.get("id"),
            "检验批次": test.get("检验批次", ""),
            "实验编码": test.get("实验编码", ""),
            "指标编码": test.get("指标编码", ""),
            "P值": test.get("P值", ""),
            "P值数值": test.get("P值数值", parse_p_value(test.get("P值"))[0]),
            "置信区间": test.get("置信区间", ""),
            "置信下界": test.get("置信下界"),
            "置信上界": test.get("置信上界"),
            "判定": test.get("判定", "显著"),
            "采用版本": test.get("确认版本") or test.get("修订版本") or 1,
            "检验时间": test.get("检验时间", ""),
            "快照时间": _now(),
        }

    @staticmethod
    def factor_trace(test: dict[str, Any], voucher: str = "") -> dict[str, Any]:
        tid = test.get("id")
        batch = test.get("检验批次", "")
        return {
            "贡献因子": test.get("指标编码", ""),
            "因子": test.get("指标编码", ""),
            "factor": test.get("指标编码", ""),
            "来源检验id": tid,
            "来源检验ID": tid,
            "test_id": tid,
            "source_test_id": tid,
            "来源检验批次": batch,
            "test_batch": batch,
            "检验批次": batch,
            "实验编码": test.get("实验编码", ""),
            "指标编码": test.get("指标编码", ""),
            "P值": test.get("P值", ""),
            "置信区间": test.get("置信区间", ""),
            "判定": test.get("判定", "显著"),
            "受理凭证号": voucher or test.get("受理凭证号", ""),
        }

    def register_from_test(self, test: dict[str, Any]) -> dict[str, Any]:
        """显著检验结果换取受理凭证并登记归因批次；按确认版本幂等。"""
        tid = int(test.get("id", 0))
        rev = int(test.get("确认版本") or test.get("修订版本") or 1)
        voucher_no = f"PZ-{tid}-R{rev}"
        code = f"AT-{tid}-R{rev}"

        existing = next(
            (
                row for row in store.rows(self.MODULE)
                if int(row.get("来源检验id") or 0) == tid
                and int(row.get("采用版本") or 0) == rev
            ),
            None,
        )
        if existing is not None:
            return {"batch": existing, "duplicated": True}

        rows = store.rows(self.MODULE)
        batch = {
            "id": _next_id(rows),
            "status": "排队中",
            "pending": True,
            "abnormal": False,
            "归因批次": code,
            "实验编码": test.get("实验编码", ""),
            "贡献因子": test.get("指标编码", ""),
            "贡献权重": "0.62",
            "归因方法": "shapley",
            "受理凭证号": voucher_no,
            "受理凭证": voucher_no,
            "凭证号": voucher_no,
            "归因受理凭证": voucher_no,
            "来源模块": "significance_test",
            "来源检验id": tid,
            "来源检验ID": tid,
            "test_id": tid,
            "source_test_id": tid,
            "significance_test_id": tid,
            "来源检验批次": test.get("检验批次", ""),
            "来源实验编码": test.get("实验编码", ""),
            "来源指标编码": test.get("指标编码", ""),
            "采用版本": rev,
            "采用P值": test.get("P值", ""),
            "采用置信区间": test.get("置信区间", ""),
            "凭证快照": self.snapshot_test(test),
            "因子明细": [self.factor_trace(test, voucher_no)],
            "登记时间": _now(),
            "处理说明": "检验有效且显著，已生成归因受理凭证，等待归因分析入口领取",
        }
        rows.append(batch)
        return {"batch": batch, "duplicated": False}

    def _resolve_source(self, ref: dict[str, Any]) -> dict[str, Any] | None:
        tests = store.rows("significance_test")
        tid = ref.get("来源检验id")
        if tid not in (None, ""):
            try:
                source = store.find("significance_test", int(tid))
                if source is not None:
                    return source
            except (TypeError, ValueError):
                pass
        batch_code = str(ref.get("来源检验批次") or ref.get("检验批次") or "").strip()
        if batch_code:
            source = next((t for t in tests if str(t.get("检验批次") or "") == batch_code), None)
            if source is not None:
                return source
        attr_code = str(ref.get("归因批次") or "")
        match = re.match(r"AT-(\d+)", attr_code)
        if match:
            source = store.find("significance_test", int(match.group(1)))
            if source is not None:
                return source
        exp = str(ref.get("实验编码") or "").strip()
        factor = str(ref.get("贡献因子") or ref.get("来源指标编码") or "").strip()
        if exp and factor:
            candidates = [
                t for t in tests
                if str(t.get("实验编码") or "") == exp
                and str(t.get("指标编码") or "") == factor
            ]
            if candidates:
                return max(candidates, key=lambda t: int(t.get("id", 0)))
        return None

    def _review_source(self, row: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """按来源检验的**当前**录入判定有效性与显著性。"""
        source = self._resolve_source(row)
        if source is None:
            return None, {"valid": False, "significant": False, "reason": "找不到可查回的来源检验"}
        errors = validate_test_values(source.get("P值"), source.get("置信区间"))
        if errors:
            return source, {
                "valid": False,
                "significant": False,
                "reason": "来源检验当前为无效输入：" + "；".join(errors.values()),
                "errors": errors,
            }
        p_num, _ = parse_p_value(source.get("P值"))
        assert p_num is not None
        if source.get("status") != "已检验":
            return source, {
                "valid": True,
                "significant": p_num < SIGNIFICANCE_ALPHA,
                "reason": f"来源检验当前状态为「{source.get('status')}」，尚未形成已检验确认结果",
            }
        if p_num >= SIGNIFICANCE_ALPHA:
            return source, {
                "valid": True,
                "significant": False,
                "reason": f"来源检验当前判定为有效但不显著（P={p_num:g} ≥ {SIGNIFICANCE_ALPHA:g}）",
            }
        return source, {"valid": True, "significant": True, "reason": "来源检验有效且显著"}

    # ---------- 动作分派 ----------

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        payload = type("P", (), {"action": action, "values": None, "remark": None})()
        result = self.handle_action(entry_id, payload)
        if not result.get("ok"):
            return None, result["message"]
        return result.get("entry"), result["message"]

    def handle_action(self, entry_id: int, payload: Any) -> dict[str, Any]:
        action = str(getattr(payload, "action", "") or "").strip()
        remark = getattr(payload, "remark", None)
        if hasattr(payload, "merged_values"):
            extra_values = payload.merged_values()
        else:
            extra_values = getattr(payload, "values", None) or {}
        operator = extra_values.get("领取人") or remark or "归因分析入口"

        if action in CLAIM_ACTIONS:
            return self.claim_batch(entry_id, operator=str(operator))
        if action in COMPLETE_ACTIONS:
            return self.complete_batch(entry_id, operator=str(operator))
        if action in TERMINATE_ACTIONS:
            reason = remark or extra_values.get("原因") or extra_values.get("终止原因") or ""
            return self.terminate_batch(entry_id, reason=str(reason))
        if action in VOUCHER_ACTIONS:
            detail = self.voucher_detail(entry_id)
            if detail is None:
                return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在", "entry": None}
            return {"ok": True, "message": "已查回受理凭证采用的检验", "entry": detail["batch"], "data": detail}
        if action == "重试归因":
            result = self.retry_failed(entry_id)
            entry = store.find(self.MODULE, entry_id)
            return {"ok": result.get("ok", False), "message": result["message"], "entry": entry}

        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在或已归档", "entry": None}
        target = self.ACTION_RULES.get(action)
        if target is None:
            return {"ok": False, "message": f"动作「{action}」不属于{self.MODULE}可执行范围", "entry": entry}
        entry["status"] = target
        entry["pending"] = target != self.STATUS_ORDER[-1]
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return {"ok": True, "message": f"{self.ENTITY}已{action}", "entry": entry}

    # ---------- 领取（入账闸门） ----------

    def claim_batch(self, entry_id: int, operator: str = "归因分析入口") -> dict[str, Any]:
        row = store.find(self.MODULE, entry_id)
        if row is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在或已归档", "entry": None}
        if row.get("status") in CLAIMED_STATUSES:
            return {"ok": True, "message": f"批次已由 {row.get('领取人', operator)} 领取，不重复入账", "entry": row, "data": {"duplicated": True}}
        if row.get("status") == "已归因":
            return {"ok": True, "message": "批次已办结归因，无需重复领取", "entry": row, "data": {"duplicated": True}}
        if row.get("status") in TERMINAL_BAD_STATUSES:
            return {"ok": False, "message": f"批次已终止：{row.get('终止原因', '')}", "entry": row}

        source, review = self._review_source(row)
        linked = bool(row.get("来源检验id") or row.get("受理凭证号") or source is not None)
        if linked and (not review["valid"] or not review["significant"]):
            reason = review["reason"]
            self._set_terminated(row, f"领取复核未通过，不予入账：{reason}")
            return {
                "ok": False,
                "message": f"关联归因批次 {row.get('归因批次')} 领取被拒绝并终止：{reason}",
                "entry": row,
                "data": {"decision": "rejected", "review": review},
            }

        # 无来源关联的手工/历史批次：允许领取但标注未经检验复核，
        # 以保留通用登记数据的可操作性。
        row["status"] = "已领取"
        row["pending"] = True
        row["abnormal"] = False
        row["领取人"] = operator
        row["领取时间"] = _now()
        if source is not None and review["valid"] and review["significant"]:
            row["领取复核"] = f"领取入账复核通过：{review['reason']}"
            row["领取时来源判定"] = {
                "P值": source.get("P值", ""),
                "置信区间": source.get("置信区间", ""),
                "status": source.get("status", ""),
                "复核时间": _now(),
            }
            # 领取时若尚无冻结快照（外部直接登记的批次），补冻一份
            if not row.get("凭证快照"):
                row["凭证快照"] = self.snapshot_test(source)
            if not row.get("因子明细"):
                voucher = str(row.get("受理凭证号") or "")
                row["因子明细"] = [self.factor_trace(source, voucher)]
        else:
            row["领取复核"] = "该批次未关联可查回的显著性检验，按手工批次领取"
        return {
            "ok": True,
            "message": f"归因批次 {row.get('归因批次')} 已领取并入账",
            "entry": row,
            "data": {"decision": "claimed", "review": review},
        }

    def claim_associated(self, operator: str = "归因分析入口") -> dict[str, Any]:
        """归因分析入口的统一领取动作：扫描待领取队列并按检验现状入账/驳回。"""
        queued = [r for r in store.rows(self.MODULE) if r.get("status") == "排队中"]
        claimed, rejected, details = 0, 0, []
        for row in queued:
            result = self.claim_batch(int(row["id"]), operator=operator)
            details.append({"id": row["id"], "ok": result["ok"], "message": result["message"]})
            if result["ok"]:
                claimed += 1
            else:
                rejected += 1
        return {
            "ok": rejected == 0,
            "message": f"领取关联归因批次完成：入账 {claimed} 个，复核未通过终止 {rejected} 个",
            "claimed": claimed,
            "rejected": rejected,
            "items": details,
        }

    # ---------- 办结 / 终止 ----------

    def complete_batch(self, entry_id: int, operator: str = "归因分析入口") -> dict[str, Any]:
        row = store.find(self.MODULE, entry_id)
        if row is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在或已归档", "entry": None}
        if row.get("status") == "已归因":
            return {"ok": True, "message": "该批次已办结归因，重复办结不会再次发布或新建批次", "entry": row, "data": {"duplicated": True}}
        if row.get("status") in TERMINAL_BAD_STATUSES:
            return {"ok": False, "message": f"批次已终止，不能办结：{row.get('终止原因', '')}", "entry": row}

        # 仍在排队中就直接办结：必须先过「领取/入账」复核闸门
        if row.get("status") == "排队中":
            claim = self.claim_batch(entry_id, operator=operator)
            if not claim.get("ok"):
                return claim
            row = claim["entry"]

        # 权重兼容校验（保留历史行为）
        weight = str(row.get("贡献权重", "0") or "0")
        try:
            weight_num = float(weight)
        except (TypeError, ValueError):
            row["status"] = "归因失败"
            row["abnormal"] = True
            row["pending"] = True
            row["失败原因"] = "贡献权重非法，批次归因失败"
            return {"ok": False, "message": "贡献权重非法，批次归因失败", "entry": row}
        if weight_num <= 0 or weight_num > 1:
            row["贡献权重"] = "0.5"

        basis = self._build_publish_basis(row)
        row["status"] = "已归因"
        row["pending"] = False
        row["abnormal"] = False
        row["办结时间"] = _now()
        row["办结人"] = operator
        row["发布依据"] = basis["publish_basis"]
        row["办结说明"] = basis["explanation"]
        row["依据类型"] = basis["basis_type"]

        self._enqueue_report(row)
        return {
            "ok": True,
            "message": f"归因已办结（{row.get('归因方法', 'shapley')}）。{basis['explanation']}",
            "entry": row,
            "data": {"basis": basis, "voucher": row.get("受理凭证号", "")},
        }

    def _build_publish_basis(self, row: dict[str, Any]) -> dict[str, str]:
        """说明 T8 类情形：按领取时已冻结证据发布，还是因新证据终止。"""
        snapshot = row.get("凭证快照") if isinstance(row.get("凭证快照"), dict) else {}
        adopted_p = snapshot.get("P值", row.get("采用P值", row.get("来源P值", "")))
        adopted_ci = snapshot.get("置信区间", row.get("采用置信区间", row.get("来源置信区间", "")))
        adopted_batch = snapshot.get("检验批次", row.get("来源检验批次", ""))
        adopted_rev = snapshot.get("采用版本", row.get("采用版本", ""))
        voucher = row.get("受理凭证号", "")
        source = self._resolve_source(row)

        base = (
            f"本批次在来源检验 {adopted_batch}（第 {adopted_rev} 版确认结果，"
            f"P={adopted_p}，置信区间 {adopted_ci}）合法有效且显著时领取入账，"
            f"受理凭证 {voucher} 已冻结该采用证据。"
        )
        current_note = ""
        basis_type = "已领证据（冻结快照）"
        if source is not None:
            current_errors = validate_test_values(source.get("P值"), source.get("置信区间"))
            current_p, _ = parse_p_value(source.get("P值"))
            changed = (
                str(source.get("P值", "")) != str(adopted_p)
                or str(source.get("置信区间", "")) != str(adopted_ci)
            )
            if changed:
                if current_errors:
                    current_note = (
                        f"其后该检验被更正为无效输入（{ '；'.join(current_errors.values()) }）；"
                        "新证据不改变已领取批次的原受理依据。"
                    )
                elif current_p is not None and current_p >= SIGNIFICANCE_ALPHA:
                    current_note = (
                        f"其后该检验更正为 P={current_p:g} 并经确认，判定为有效但不显著；"
                        "依据「已完成/已领取归因引用不得因新证据失去原依据」，"
                        "本批次仍依据领取时已采用并冻结的显著证据发布，"
                        "该不显著的新确认结果不另开归因批次。"
                    )
                elif current_p is not None:
                    current_note = (
                        f"其后该检验证据更新为 P={current_p:g}，与冻结依据不一致；"
                        "本批次仍按领取时冻结的原依据发布。"
                    )
        explanation = base + current_note + " 本次办结即按上述已领证据发布，原因留痕可查。"
        return {
            "basis_type": basis_type,
            "publish_basis": base,
            "explanation": explanation,
        }

    def terminate_batch(self, entry_id: int, reason: str = "") -> dict[str, Any]:
        row = store.find(self.MODULE, entry_id)
        if row is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在或已归档", "entry": None}
        if row.get("status") == "已归因":
            return {"ok": False, "message": "已办结发布的归因不能被新证据终止，原依据继续保留", "entry": row}
        if not reason:
            source, review = self._review_source(row)
            reason = review.get("reason", "业务确认不再归因") if source is not None or row.get("来源检验id") else "业务确认终止"
        self._set_terminated(row, reason)
        return {
            "ok": True,
            "message": f"归因批次 {row.get('归因批次')} 已终止：{reason}",
            "entry": row,
            "data": {"decision": "terminated"},
        }

    @staticmethod
    def _set_terminated(row: dict[str, Any], reason: str) -> None:
        row["status"] = "已终止"
        row["pending"] = False
        row["abnormal"] = True
        row["终止时间"] = _now()
        row["终止原因"] = reason
        row["处理说明"] = reason

    def _enqueue_report(self, entry: dict[str, Any]) -> None:
        report_rows = store.rows("report_gen")
        report_rows.append({
            "id": _next_id(report_rows),
            "报告编码": f"RPT-{entry.get('id')}-{datetime.now(timezone.utc).timestamp():.0f}",
            "实验编码": entry.get("实验编码", ""),
            "报告模板": "归因分析模板",
            "数据窗口": "最近7天",
            "生成状态": "排队中",
            "status": "排队中",
            "pending": True,
            "abnormal": False,
            "来源归因批次": entry.get("归因批次", ""),
            "受理凭证号": entry.get("受理凭证号", ""),
        })

    # ---------- 凭证查询 ----------

    def voucher_detail(self, entry_id: int) -> dict[str, Any] | None:
        row = store.find(self.MODULE, entry_id)
        if row is None:
            return None
        source = self._resolve_source(row)
        snapshot = row.get("凭证快照") if isinstance(row.get("凭证快照"), dict) else {}
        return {
            "voucher": row.get("受理凭证号", ""),
            "受理凭证号": row.get("受理凭证号", ""),
            "batch": row,
            "采用的检验": snapshot,
            "adopted_test": snapshot,
            "current_test": source,
            "来源检验": source,
            "source_test": source,
            "factors": row.get("因子明细", []),
            "因子明细": row.get("因子明细", []),
            "publish_basis": row.get("发布依据", ""),
            "explanation": row.get("办结说明", row.get("终止原因", "")),
        }

    # ---------- 历史兼容方法 ----------

    def run_attribution(self, entry_id: int) -> dict[str, Any]:
        """执行归因分析（历史字典契约），等价于办结。"""
        result = self.complete_batch(entry_id)
        return {"ok": result["ok"], "message": result["message"]}

    def retry_failed(self, entry_id: int) -> dict[str, Any]:
        """重试归因失败批次，切换归因方法重新排队。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None or entry.get("status") != "归因失败":
            return {"ok": False, "message": "仅归因失败批次可重试"}
        method = str(entry.get("归因方法", "shapley"))
        entry["归因方法"] = "last_touch" if method == "shapley" else "shapley"
        entry["status"] = "排队中"
        entry["pending"] = True
        entry["abnormal"] = False
        entry["失败原因"] = ""
        return {"ok": True, "message": f"已切换为 {entry['归因方法']} 并重新排队"}

    def batch_run_queued(self) -> dict[str, Any]:
        """批量执行排队中的归因批次（先领取复核，再办结）。"""
        queued = [r for r in store.rows(self.MODULE) if r.get("status") == "排队中"]
        done = 0
        for row in queued:
            if self.complete_batch(int(row.get("id", 0))).get("ok"):
                done += 1
        return {"ok": True, "message": f"批量归因完成 {done} 条", "total": len(queued)}

    def consume_from_significance_test(self, exp_code: str) -> list[dict[str, Any]]:
        """读取显著性检验层当前有效且显著的结果，返回可追溯的归因因子清单。"""
        factors = []
        for r in store.rows("significance_test"):
            if r.get("实验编码") != exp_code or r.get("status") != "已检验":
                continue
            errors = validate_test_values(r.get("P值"), r.get("置信区间"))
            if errors:
                continue
            p_num, _ = parse_p_value(r.get("P值", "1.0"))
            if p_num is not None and p_num < SIGNIFICANCE_ALPHA:
                trace = self.factor_trace(r, str(r.get("受理凭证号") or ""))
                factors.append(trace)
        return factors

    def consume_from_metric_catalog(self, metric_code: str) -> dict[str, Any]:
        """读取指标口径中心的口径定义，校验归因因子是否可计算。"""
        metric = next(
            (m for m in store.rows("metric_catalog") if m.get("指标编码") == metric_code),
            None,
        )
        if metric is None:
            return {"ok": False, "message": f"口径 {metric_code} 不存在"}
        return {
            "ok": True,
            "计算口径": metric.get("计算口径", ""),
            "口径版本": metric.get("口径版本", ""),
            "状态": metric.get("status", ""),
        }

    def export_factor_weights(self, exp_code: str) -> list[dict[str, Any]]:
        """导出实验的因子贡献权重清单，供切片分析器对照分组差异。"""
        return [
            {
                "贡献因子": r.get("贡献因子", ""),
                "贡献权重": r.get("贡献权重", ""),
                "归因方法": r.get("归因方法", ""),
            }
            for r in store.rows(self.MODULE)
            if r.get("实验编码") == exp_code and r.get("status") == "已归因"
        ]

    def normalize_weights(self, exp_code: str) -> dict[str, Any]:
        """归一化实验全部因子的贡献权重使总和为1。"""
        rows = [r for r in store.rows(self.MODULE) if r.get("实验编码") == exp_code and r.get("status") == "已归因"]
        if not rows:
            return {"ok": False, "message": "无已归因结果可归一化"}
        weights = []
        for r in rows:
            try:
                weights.append(float(r.get("贡献权重", "0")))
            except ValueError:
                weights.append(0.0)
        total = sum(weights)
        if total <= 0:
            for r in rows:
                r["贡献权重"] = str(round(1.0 / len(rows), 4))
        else:
            for r, w in zip(rows, weights):
                r["贡献权重"] = str(round(w / total, 4))
        return {"ok": True, "message": f"已归一化 {len(rows)} 个因子权重"}
