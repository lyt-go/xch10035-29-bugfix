"""养护方案领域服务：验收时凭审核归档回执登记关联卷号，只承认正式生效的归档。"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ConservePlanService(BaseModuleService):
    MODULE = "conserve_plan"
    ENTITY = "养护方案"
    OPERATION_TERM = "提交审批"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "方案编号", "古树编号", "养护类型", "养护措施", "实施周期", "经费预算",
        "编制人", "编制日期", "关联卷号", "收卷回执号",
    ]
    REQUIRED_FIELDS = ["方案编号", "古树编号", "养护类型"]
    STATUS_ORDER = ["编制中", "待审批", "实施中", "已验收"]
    ACTION_RULES = {"提交审批": "待审批", "开始实施": "实施中", "验收完成": "已验收"}
    # 登记收卷不改变方案状态，属于验收阶段的关联登记，单独在领域逻辑处理
    EXTRA_ACTIONS = ["登记收卷"]
    NEGATIVE_ACTIONS = []

    # 登记收卷由领域逻辑维护，登记接口不允许外部直接写入
    READONLY_FIELDS = ("关联卷号", "收卷回执号")

    def list_entries(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        filters = kwargs.get("filters")
        if filters:
            kwargs["filters"] = {
                key: value for key, value in filters.items() if key not in self.READONLY_FIELDS
            }
        items, total = super().list_entries(**kwargs)
        annotated = []
        for row in items:
            copy_row = deepcopy(row)
            self._normalize_volume_fields(copy_row)
            annotated.append(copy_row)
        return annotated, total

    def _normalize_volume_fields(self, entry: dict[str, Any]) -> None:
        entry["关联卷号"] = entry.get("关联卷号") or ""
        entry["收卷回执号"] = entry.get("收卷回执号") or ""

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        for field in self.READONLY_FIELDS:
            values.pop(field, None)
        entry, missing = super()._create_entry(values)
        if entry is not None:
            self._normalize_volume_fields(entry)
        return entry, missing

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with store.edit(self.MODULE):
            entry, missing = self._create_entry(values)
        if entry is None:
            return None, missing
        return deepcopy(entry), []

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        if entry is None:
            return None
        self._normalize_volume_fields(entry)
        return entry

    def run_action(
        self,
        entry_id: int,
        action: str,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action in self.EXTRA_ACTIONS:
            with store.edit(self.MODULE):
                return self._register_volume_receipt(entry_id, (remark or "").strip())
        return super().run_action(entry_id, action, remark)

    def _register_volume_receipt(
        self, entry_id: int, archive_code: str
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if not archive_code:
            return None, "登记收卷必须填写要核对的保护档案编号（关联卷号）"
        if entry.get("收卷回执号"):
            return None, (
                f"该养护方案已登记收卷（回执 {entry['收卷回执号']}），"
                "已收卷不得核销第二次"
            )

        # 延迟导入避免服务注册阶段的循环依赖
        from app.services import service_for
        archive_service = service_for("archive_report")
        receipt = archive_service.effective_receipt_for_archive(archive_code)
        if receipt is None:
            return None, (
                f"档案 {archive_code} 尚无正式生效的审核归档回执，"
                "办理期间未通过有效审核的档案不得登记为已收卷"
            )

        entry["关联卷号"] = archive_code
        entry["收卷回执号"] = receipt["回执号"]
        entry["收卷时间"] = receipt["生效时间"]
        entry["收卷登记"] = {
            "档案编号": archive_code,
            "回执号": receipt["回执号"],
            "档案版本号": receipt.get("版本号", 1),
        }
        # 登记收卷是验收核对动作，不推进养护方案自身状态
        return deepcopy(entry), (
            f"已凭审核归档回执 {receipt['回执号']} 登记关联卷号 {archive_code}，标记已收卷"
        )
