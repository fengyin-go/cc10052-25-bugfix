"""统一资源接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    # 字段级校验错误：{字段名: 错误说明}，供页面定位非法录入项
    field_errors: dict[str, str] | None = None
    # 附加领域数据（凭证、快照、判定结果等）
    data: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    # 允许 {"values": {...}} 包裹体，也兼容直接平铺字段的登记/更正请求
    model_config = ConfigDict(extra="allow")

    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class UpdatePayload(BaseModel):
    # 兼容 {"values": {...}} 与直接提交字段字典两种请求体
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    action: str
    remark: str | None = None
    # 允许在执行动作的同时提交更正后的字段值
    values: dict[str, Any] | None = None

    def merged_values(self) -> dict[str, Any]:
        """合并嵌套 values 与平铺在动作体里的字段（不同客户端提交习惯）。"""
        merged: dict[str, Any] = dict(self.values or {})
        for key, value in (self.model_extra or {}).items():
            if key not in merged:
                merged[key] = value
        return merged
