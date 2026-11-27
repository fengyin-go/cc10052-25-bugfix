"""显著性检验领域服务：管理实验分组差异的P值、置信区间计算与检验批次流转。

数据链路位置：统计检验层，消费指标计算层产出的指标结果，对分组差异执行
显著性检验，并把**通过业务校验且显著**的结果换上「归因受理凭证」推送给
归因分析；无效输入与有效但不显著的结果都不会进入待归因队列。

关键不变量：
- P 值必须是有限数字（拒绝 NaN/Infinity），且落在 [0, 1]；
- 置信区间必须能解析出两个数值，且下界 <= 上界；
- 只有校验通过且 P < 0.05 的确认结果才登记归因受理凭证；
- 同一确认结果（来源检验 + 修订版本）重复登记只产生一个归因批次；
- 更正会生成新的修订版本，首次发现的问题保留在「原问题/问题历史」中可回查。
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

SIGNIFICANCE_ALPHA = 0.05

# 置信区间里的数值：支持负数与科学计数法
_NUMBER_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")

# 动作别名：同一业务动作可能以不同措辞被调用/点击
EXECUTE_ACTIONS = {"执行检验", "运行检验", "确认检验", "检验", "execute", "run"}
RETRY_ACTIONS = {"重试检验", "重新检验", "重试", "retry"}
CORRECT_ACTIONS = {"更正", "修订", "编辑", "保存更正", "修改", "update", "edit", "patch"}
CONFIRM_CORRECT_ACTIONS = {"确认更正", "更正并检验", "确认修订", "保存并执行"}
REGISTER_ACTIONS = {"登记归因", "推送归因", "生成受理凭证", "提交归因", "register"}
CLAIM_RESIDUE_ACTIONS = {"领取", "领取残留", "领取残留批次", "处理残留", "认领残留", "claim"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_p_value(raw: Any) -> tuple[float | None, str | None]:
    """解析并校验 P 值，返回 (数值, 错误说明)。"""
    if raw is None or str(raw).strip() == "":
        return None, "P值不能为空，须为 0 到 1 之间的有限数字"
    text = str(raw).strip()
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None, f"P值「{text}」无法解析为数字，须为 0 到 1 之间的有限数字"
    if not math.isfinite(value):
        return None, "P值必须为有限数字，NaN 或无穷大（Infinity）不是有效检验结果"
    if value < 0:
        return None, f"P值不能为负值（当前 {text}），合法范围为 0 到 1"
    if value > 1:
        return None, f"P值不能大于 1（当前 {text}），合法范围为 0 到 1"
    return value, None


def parse_confidence_interval(raw: Any) -> tuple[tuple[float, float] | None, str | None]:
    """解析置信区间，返回 ((下界, 上界), 错误说明)。

    兼容 ``[-0.05, 0.05]``、``(0.01, 0.09)``、``0.01，0.09``、
    ``0.01~0.09``、``0.01-0.09`` 等常见写法。
    """
    if raw is None or str(raw).strip() == "":
        return None, "置信区间不能为空，须能解析为「下界, 上界」且下界不大于上界"
    text = str(raw).strip()
    # 优先只取成对括号内部，避免 "95% CI [a, b]" 中的 95 被当成端点
    bracket_match = re.search(r"[\[\(（【{]([^\]\)）】}]*)[\]\)）】}]", text)
    scope = bracket_match.group(1) if bracket_match else text
    numbers = _NUMBER_RE.findall(scope)
    if len(numbers) != 2:
        numbers = _NUMBER_RE.findall(text)
    if len(numbers) < 2:
        return None, (
            f"置信区间「{text}」无法解析，须包含下界和上界两个数值，如 [0.01, 0.05]"
        )
    if len(numbers) > 2:
        return None, f"置信区间「{text}」包含多于两个数值，无法确定下界与上界"
    try:
        lower, upper = float(numbers[0]), float(numbers[1])
    except ValueError:
        return None, f"置信区间「{text}」端点无法解析为有限数字"
    if not (math.isfinite(lower) and math.isfinite(upper)):
        return None, "置信区间端点必须为有限数字，不能是 NaN 或无穷大"
    if lower > upper:
        return None, f"置信区间下界 {lower:g} 不能大于上界 {upper:g}"
    return (lower, upper), None


def validate_test_values(p_raw: Any, ci_raw: Any) -> dict[str, str]:
    """返回字段级错误字典；为空表示通过全部业务校验。"""
    errors: dict[str, str] = {}
    _, p_error = parse_p_value(p_raw)
    if p_error:
        errors["P值"] = p_error
    _, ci_error = parse_confidence_interval(ci_raw)
    if ci_error:
        errors["置信区间"] = ci_error
    return errors


class SignificanceTestService(BaseModuleService):
    MODULE = "significance_test"
    ENTITY = "检验结果"
    OPERATION_TERM = "校验"
    LIST_FIELDS = ["检验批次", "实验编码", "指标编码", "P值", "置信区间"]
    REQUIRED_FIELDS = ["检验批次", "实验编码", "指标编码"]
    STATUS_ORDER = ["待检验", "已检验", "检验异常"]
    ACTION_RULES = {"执行检验": "已检验", "重试检验": "检验异常"}
    NEGATIVE_ACTIONS = []

    # ---- 录入与更正 ----

    def validate_values(self, values: dict[str, Any]) -> dict[str, Any]:
        """供实时校验接口调用：返回 ok、字段错误与解析后的判定要素。"""
        p_raw = values.get("P值", values.get("p_value", values.get("pValue", "")))
        ci_raw = values.get("置信区间", values.get("confidence_interval", values.get("ci", "")))
        p_num, p_error = parse_p_value(p_raw)
        interval, ci_error = parse_confidence_interval(ci_raw)
        errors: dict[str, str] = {}
        if p_error:
            errors["P值"] = p_error
        if ci_error:
            errors["置信区间"] = ci_error
        return {
            "ok": not errors,
            "field_errors": errors,
            "errors": errors,
            "p_value": p_num,
            "confidence_interval": list(interval) if interval else None,
            "significant": (not errors and p_num is not None and p_num < SIGNIFICANCE_ALPHA),
        }

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super().create_entry(values)
        if entry is not None:
            # 录入时允许先保存任意 P 值/区间（待检验），业务校验在「执行检验」时发生，
            # 这样录入员可以保留并修订原始记录。
            entry.setdefault("判定", "待判定")
            entry.setdefault("字段错误", {})
            entry.setdefault("校验错误", "")
            entry.setdefault("原问题", "")
            entry.setdefault("原始录入", {})
            entry.setdefault("问题历史", [])
            entry.setdefault("修订版本", 1)
            entry.setdefault("确认版本", 0)
            entry.setdefault("受理凭证号", "")
            entry.setdefault("归因批次", "")
            entry.setdefault("归因批次id", None)
        return entry, missing

    def update_entry(
        self, entry_id: int, values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, list[str]]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, []
        changed = False
        for field in self.LIST_FIELDS:
            if field in values and str(entry.get(field, "")) != str(values.get(field) or ""):
                entry[field] = values.get(field)
                changed = True
        # 允许更正请求同时写入备注类追踪字段（一般不需要）
        for field in ("更正人", "修订人", "更正说明"):
            if field in values:
                entry[field] = values.get(field)
        if changed:
            entry["修订版本"] = int(entry.get("修订版本") or 1) + 1
            # 更正后需要重新执行检验才能形成新的确认结果
            entry["status"] = "待检验"
            entry["pending"] = True
            entry["abnormal"] = False
            entry["判定"] = "待判定"
            entry["字段错误"] = {}
            entry["校验错误"] = ""
        return entry, []

    # ---- 动作分派 ----

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """保留二元组契约；富结果请走 handle_action。失败时按基类约定返回 None。"""
        result = self.handle_action(entry_id, type("P", (), {"action": action, "values": None})())
        if not result.get("ok"):
            return None, result["message"]
        return result.get("entry"), result["message"]

    def handle_action(self, entry_id: int, payload: Any) -> dict[str, Any]:
        action = str(getattr(payload, "action", "") or "").strip()
        if hasattr(payload, "merged_values"):
            values = payload.merged_values()
        else:
            values = getattr(payload, "values", None) or {}

        if action in CORRECT_ACTIONS:
            return self._correct(entry_id, values, then_run=False)
        if action in CONFIRM_CORRECT_ACTIONS:
            return self._correct(entry_id, values, then_run=True)
        if action in EXECUTE_ACTIONS or action in RETRY_ACTIONS:
            return self.run_test_rich(entry_id)
        if action in REGISTER_ACTIONS:
            return self.register_attribution(entry_id)
        if action in CLAIM_RESIDUE_ACTIONS:
            return self.claim_residue(entry_id)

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

    def _correct(
        self, entry_id: int, values: dict[str, Any] | None, *, then_run: bool
    ) -> dict[str, Any]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在或已归档", "entry": None}
        if values:
            self.update_entry(entry_id, values)
        if not then_run:
            return {
                "ok": True,
                "message": "更正内容已保存，记录保留在列表中，可继续执行/重试检验",
                "entry": entry,
            }
        return self.run_test_rich(entry_id)

    # ---- 检验执行与结果流转 ----

    def run_test(self, entry_id: int) -> dict[str, Any]:
        """执行检验（保留历史字典契约）。"""
        result = self.run_test_rich(entry_id)
        return {"ok": result["ok"], "message": result["message"], "entry": result.get("entry")}

    def run_test_rich(self, entry_id: int) -> dict[str, Any]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在或已归档", "entry": None}

        p_raw = entry.get("P值", "")
        ci_raw = entry.get("置信区间", "")
        p_num, p_error = parse_p_value(p_raw)
        interval, ci_error = parse_confidence_interval(ci_raw)
        errors: dict[str, str] = {}
        if p_error:
            errors["P值"] = p_error
        if ci_error:
            errors["置信区间"] = ci_error

        if errors:
            return self._mark_invalid(entry, p_raw, ci_raw, errors)

        assert p_num is not None and interval is not None
        lower, upper = interval
        significant = p_num < SIGNIFICANCE_ALPHA

        entry["字段错误"] = {}
        entry["校验错误"] = ""
        entry["status"] = "已检验"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["判定"] = "显著" if significant else "不显著"
        entry["P值数值"] = p_num
        entry["置信下界"] = lower
        entry["置信上界"] = upper
        entry["确认版本"] = int(entry.get("修订版本") or 1)
        entry["检验时间"] = _now()
        history = entry.setdefault("问题历史", [])
        history.append({
            "时间": entry["检验时间"],
            "类型": "确认",
            "修订版本": entry["确认版本"],
            "P值": str(p_raw),
            "置信区间": str(ci_raw),
            "判定": entry["判定"],
        })

        if significant:
            voucher = self._register_voucher(entry)
            batch = voucher.get("batch") or {}
            self._set_voucher_pointer(entry, batch)
            duplicated = voucher.get("duplicated")
            prefix = "该确认结果已登记过受理凭证（幂等返回，不重复建批次）；" if duplicated else ""
            return {
                "ok": True,
                "message": (
                    f"{prefix}检验有效且显著（P={p_num:g} < {SIGNIFICANCE_ALPHA:g}），"
                    f"归因受理凭证 {entry['受理凭证号']}，已进入待领取归因队列"
                ),
                "entry": entry,
                "field_errors": None,
                "data": {
                    "verdict": "显著",
                    "voucher": entry["受理凭证号"],
                    "attr_batch_id": entry["归因批次id"],
                    "duplicated": bool(duplicated),
                },
            }

        # 有效但不显著：不得进入待归因；清掉可能挂在当前确认版本上的凭证指针，
        # 但不去改动历史版本已领取/已办结的归因批次（保护原依据）。
        for key in ("受理凭证号", "受理凭证", "凭证号", "归因受理凭证", "归因批次", "归因批次id"):
            entry[key] = "" if key != "归因批次id" else None
        return {
            "ok": True,
            "message": (
                f"检验有效但不显著（P={p_num:g} ≥ {SIGNIFICANCE_ALPHA:g}），"
                "结果单独归入「有效但不显著」，不生成归因受理凭证、不进入待归因"
            ),
            "entry": entry,
            "data": {"verdict": "不显著"},
        }

    def _mark_invalid(
        self,
        entry: dict[str, Any],
        p_raw: Any,
        ci_raw: Any,
        errors: dict[str, str],
    ) -> dict[str, Any]:
        message = "；".join(errors.values())
        entry["status"] = "检验异常"
        # 异常记录仍需录入员更正，保留在待处理视野中
        entry["pending"] = True
        entry["abnormal"] = True
        entry["判定"] = "无效"
        entry["字段错误"] = errors
        entry["校验错误"] = message
        # 首次出现的问题与原始录入永久保留，修订成功后也可「回查原问题」
        if not entry.get("原问题"):
            entry["原问题"] = message
            entry["原始录入"] = {"P值": str(p_raw), "置信区间": str(ci_raw)}
        entry.setdefault("问题历史", []).append({
            "时间": _now(),
            "类型": "无效输入",
            "修订版本": int(entry.get("修订版本") or 1),
            "P值": str(p_raw),
            "置信区间": str(ci_raw),
            "错误": message,
            "字段错误": dict(errors),
        })
        return {
            "ok": False,
            "message": f"校验未通过，属于无效输入：{message}。记录已保留，可定位并更正后重试。",
            "entry": entry,
            "field_errors": errors,
            "data": {"verdict": "无效"},
        }

    # ---- 归因交接 ----

    def _attr_service(self):
        # 延迟导入避免服务注册表初始化期的循环依赖
        from app.services import service_for

        return service_for("attr_analysis")

    @staticmethod
    def _set_voucher_pointer(entry: dict[str, Any], batch: dict[str, Any]) -> None:
        voucher_no = batch.get("受理凭证号", "")
        entry["受理凭证号"] = voucher_no
        # 兼容不同命名习惯的凭证字段
        entry["受理凭证"] = voucher_no
        entry["凭证号"] = voucher_no
        entry["归因受理凭证"] = voucher_no
        entry["归因批次"] = batch.get("归因批次", "")
        entry["归因批次id"] = batch.get("id")

    def _register_voucher(self, entry: dict[str, Any]) -> dict[str, Any]:
        attr = self._attr_service()
        assert attr is not None
        return attr.register_from_test(entry)

    def register_attribution(self, entry_id: int) -> dict[str, Any]:
        """显式登记/重发归因受理凭证：按确认结果幂等。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在或已归档", "entry": None}
        errors = validate_test_values(entry.get("P值"), entry.get("置信区间"))
        if errors:
            return {
                "ok": False,
                "message": "该检验未通过业务校验，不能登记归因受理凭证",
                "entry": entry,
                "field_errors": errors,
            }
        p_num, _ = parse_p_value(entry.get("P值"))
        if p_num is None or p_num >= SIGNIFICANCE_ALPHA:
            return {
                "ok": False,
                "message": "该检验有效但不显著，不得进入待归因",
                "entry": entry,
                "data": {"verdict": "不显著"},
            }
        voucher = self._register_voucher(entry)
        batch = voucher.get("batch") or {}
        self._set_voucher_pointer(entry, batch)
        return {
            "ok": True,
            "message": (
                "同一确认结果已存在受理凭证，未重复登记"
                if voucher.get("duplicated")
                else f"已登记归因受理凭证 {entry['受理凭证号']}"
            ),
            "entry": entry,
            "data": {"voucher": entry["受理凭证号"], "duplicated": voucher.get("duplicated")},
        }

    def claim_residue(self, entry_id: int) -> dict[str, Any]:
        """在显著性列表直接领取/处理该检验遗留的归因队列残留。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return {"ok": False, "message": f"{self.ENTITY} {entry_id} 不存在或已归档", "entry": None}
        attr = self._attr_service()
        assert attr is not None
        residues = [
            row for row in store.rows("attr_analysis")
            if int(row.get("来源检验id") or 0) == entry_id
            and row.get("status") in ("排队中", "归因失败")
        ]
        if not residues:
            return {"ok": True, "message": "该检验没有待处理的归因残留批次", "entry": entry, "data": {"claimed": 0}}
        results = []
        for row in residues:
            results.append(attr.claim_batch(int(row["id"])))
        rejected = [r for r in results if not r.get("ok")]
        entry["残留领取"] = {
            "领取时间": _now(),
            "处理批次数": len(results),
            "终止批次数": len(rejected),
            "归因批次ids": [int(r.get("entry", {}).get("id", 0)) for r in results if r.get("entry")],
        }
        return {
            "ok": not rejected,
            "message": "；".join(r.get("message", "") for r in results),
            "entry": entry,
            "data": {"results": results, "claimed": len(results) - len(rejected), "rejected": len(rejected)},
        }

    def voucher_detail(self, entry_id: int) -> dict[str, Any] | None:
        """回查该检验采用的受理凭证与归因批次。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        batches = [
            row for row in store.rows("attr_analysis")
            if int(row.get("来源检验id") or 0) == entry_id
        ]
        return {"test": entry, "batches": batches, "vouchers": batches}

    # ---- 历史兼容：重试异常批次 ----

    def retry_abnormal(self, entry_id: int) -> dict[str, Any]:
        """重试检验异常批次：按当前（可能已更正的）值重新完整校验与判定。"""
        result = self.run_test_rich(entry_id)
        return {"ok": result["ok"], "message": result["message"]}

    def batch_run_pending(self) -> dict[str, Any]:
        """批量执行全部待检验批次并推送显著结果。"""
        pending_rows = [r for r in store.rows(self.MODULE) if r.get("status") == "待检验"]
        significant = 0
        invalid = 0
        for row in pending_rows:
            result = self.run_test_rich(int(row.get("id", 0)))
            if not result.get("ok"):
                invalid += 1
            elif result.get("data", {}).get("verdict") == "显著":
                significant += 1
        return {
            "ok": True,
            "message": f"批量检验完成，显著 {significant} 条，无效输入 {invalid} 条",
            "total": len(pending_rows),
            "significant": significant,
            "invalid": invalid,
        }

    def produce_to_segment_slice(self, exp_code: str) -> dict[str, Any]:
        """把显著检验结果推送给切片分析器，登记待计算切片。"""
        rows = [
            r for r in store.rows(self.MODULE)
            if r.get("实验编码") == exp_code and r.get("status") == "已检验"
        ]
        if not rows:
            return {"ok": False, "message": f"实验 {exp_code} 无已检验批次"}
        slice_rows = store.rows("segment_slice")
        slice_rows.append({
            "id": max((int(r.get("id", 0)) for r in slice_rows), default=0) + 1,
            "实验编码": exp_code,
            "切片维度": "分组",
            "切片值": "实验组/对照组",
            "分组差异": rows[-1].get("置信区间", ""),
            "status": "待计算",
            "pending": True,
            "abnormal": False,
        })
        return {"ok": True, "message": f"切片批次已登记（覆盖 {len(rows)} 条检验结果）"}

    def consume_from_metric_compute(self, metric_code: str) -> list[dict[str, Any]]:
        """读取指标计算层该指标的完成作业，返回可检验窗口。"""
        return [
            {"作业名称": r.get("作业名称", ""), "窗口水位": r.get("窗口水位", "")}
            for r in store.rows("metric_compute")
            if r.get("指标编码") == metric_code and r.get("status") == "已完成"
        ]

    def list_significant(self, exp_code: str) -> list[dict[str, Any]]:
        """列出实验当前仍有效且显著的检验结果，供报告生成器写入结论。"""
        results = []
        for r in store.rows(self.MODULE):
            if r.get("实验编码") != exp_code or r.get("status") != "已检验":
                continue
            p_num, p_error = parse_p_value(r.get("P值", "1.0"))
            _, ci_error = parse_confidence_interval(r.get("置信区间", ""))
            if p_error or ci_error or p_num is None:
                continue
            if p_num < SIGNIFICANCE_ALPHA:
                results.append({
                    "指标编码": r.get("指标编码", ""),
                    "P值": r.get("P值", ""),
                    "置信区间": r.get("置信区间", ""),
                    "来源检验id": r.get("id"),
                    "检验批次": r.get("检验批次", ""),
                })
        return results

    def sync_to_freshness(self, exp_code: str) -> dict[str, Any]:
        """同步检验批次完成时间到数据时效监控。"""
        rows = [r for r in store.rows(self.MODULE) if r.get("实验编码") == exp_code]
        if not rows:
            return {"ok": False, "message": "无检验批次"}
        latest = max(str(r.get("检验时间", "")) for r in rows) if rows else ""
        freshness_rows = store.rows("data_freshness")
        freshness_rows.append({
            "id": max((int(r.get("id", 0)) for r in freshness_rows), default=0) + 1,
            "监控对象": f"significance_test:{exp_code}",
            "数据域": "统计检验",
            "最新水位": latest or _now(),
            "延迟分钟": "0",
            "时效等级": "新鲜",
            "status": "新鲜",
            "pending": True,
            "abnormal": False,
        })
        return {"ok": True, "message": "时效监控已同步"}
