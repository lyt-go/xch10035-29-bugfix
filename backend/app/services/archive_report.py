"""保护档案领域服务：审核与归档分离，归档回执只在审核正式生效后成立。

规则要点：
- 「归档档案」只登记归档请求，不允许绕过审核直接把状态改成已归档。
- 审核通过产生正式审核结论并生成有效审核；同版存在等待中的归档请求时才完成归档、
  出具审核归档回执，同一版最多形成一个有效归档。
- 审核与归档交错时，迟到的请求按版本判定：同版等待完成，旧版请求需按当前稿重新办理。
- 退回核查必须填写原因并随版本保留，不能用归档动作绕过该步骤。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any
from uuid import uuid4

from app.services.base import BaseModuleService
from app.store import store

# 列表/详情页面上展示的派生字段（只读，不落库）在 LIST_FIELDS 中声明
ARCHIVED_STATUS = "已归档"
REVIEWED_STATUS = "已审核"


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class ArchiveReportService(BaseModuleService):
    MODULE = "archive_report"
    ENTITY = "档案记录"
    OPERATION_TERM = "提交审核"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "档案编号", "古树编号", "档案类型", "档案摘要", "编制人", "编制日期",
        "审核人", "正式审核结论", "退回原因", "归档请求状态", "归档回执号", "备注说明",
    ]
    REQUIRED_FIELDS = ["档案编号", "古树编号", "档案类型"]
    STATUS_ORDER = ["编制中", "已提交", "已审核", "已归档"]
    # 退回核查不推进状态顺序，单独在领域逻辑里处理
    ACTION_RULES = {"提交审核": "已提交", "审核通过": "已审核", "归档档案": "已归档"}
    NEGATIVE_ACTIONS = ["退回核查"]

    # 由领域逻辑维护、登记接口不允许外部写入的字段（派生列 + 正式结论类字段）
    READONLY_FIELDS = ("正式审核结论", "退回原因", "归档请求状态", "归档回执号")

    # ------------------------------------------------------------------
    # 读取：给旧数据补齐结构字段，并为两个入口（列表/详情）标注一致的派生信息
    # ------------------------------------------------------------------
    def list_entries(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        filters = kwargs.get("filters")
        if filters:
            kwargs["filters"] = {
                key: value for key, value in filters.items() if key not in self.READONLY_FIELDS
            }
        items, total = super().list_entries(**kwargs)
        return [self._annotate(deepcopy(row)) for row in items], total

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        for field in self.READONLY_FIELDS:
            values.pop(field, None)
        entry, missing = super()._create_entry(values)
        if entry is not None:
            self._ensure_fields(entry)
        return entry, missing

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with store.edit(self.MODULE):
            entry, missing = self._create_entry(values)
        if entry is None:
            return None, missing
        return self._annotate(deepcopy(entry)), []

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        return self._annotate(deepcopy(entry)) if entry is not None else None

    def _ensure_fields(self, entry: dict[str, Any]) -> None:
        """为历史/种子数据补齐领域字段（写事务内调用，随后续写操作持久化）。"""
        entry.setdefault("版本号", 1)
        entry.setdefault("审核记录", [])
        entry["退回原因"] = entry.get("退回原因") or ""
        entry["正式审核结论"] = entry.get("正式审核结论") or ""
        entry["审核时间"] = entry.get("审核时间") or ""
        entry["审核人"] = entry.get("审核人") or ""
        entry.setdefault("归档请求", None)
        entry.setdefault("有效归档", None)

    def _effective_receipt(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        archived = entry.get("有效归档")
        if isinstance(archived, dict) and archived.get("回执号") and entry.get("status") == ARCHIVED_STATUS:
            return archived
        return None

    def _request_view(self, entry: dict[str, Any]) -> dict[str, Any]:
        """归档请求在浏览器掉线重进时的三态判定。"""
        current_version = entry.get("版本号", 1)
        request = entry.get("归档请求")
        receipt = self._effective_receipt(entry)
        if receipt is not None:
            return {
                "state": "archived",
                "label": "已归档",
                "request_version": receipt.get("版本号", current_version),
                "receipt_no": receipt.get("回执号", ""),
                "guide": "该版本已形成有效归档，无需再次办理，已收卷登记不会被二次核销。",
            }
        if isinstance(request, dict):
            waiting = request.get("状态") == "等待审核"
            stale = request.get("状态") == "已失效" or request.get("版本号") != current_version
            if waiting and request.get("版本号") == current_version:
                return {
                    "state": "waiting",
                    "label": "等待原请求完成",
                    "request_version": request.get("版本号", current_version),
                    "receipt_no": "",
                    "guide": "原归档请求仍在等待审核生效，可继续等待，不要重复提交。",
                }
            if stale:
                return {
                    "state": "redo",
                    "label": "需按当前稿重新办理",
                    "request_version": request.get("版本号", current_version),
                    "receipt_no": "",
                    "guide": "原请求针对旧版本，档案已退回改版，需按同一稿重新办理归档。",
                }
        return {
            "state": "none",
            "label": "无进行中的归档请求",
            "request_version": current_version,
            "receipt_no": "",
            "guide": "暂无归档请求；档案须经有效审核后才能归档。",
        }

    def _annotate(self, entry: dict[str, Any]) -> dict[str, Any]:
        self._ensure_fields(entry)
        view = self._request_view(entry)
        entry["归档请求状态"] = view["label"]
        entry["归档回执号"] = view["receipt_no"]
        return entry

    # ------------------------------------------------------------------
    # 动作：审核与归档分离，所有状态变更都经过领域校验
    # ------------------------------------------------------------------
    def run_action(
        self,
        entry_id: int,
        action: str,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        # 档案的归档联动全部在领域内按版本/回执处理，不走通用跨模块自动建单
        with store.edit(self.MODULE):
            entry, message = self._dispatch(entry_id, action, remark)
        if entry is not None:
            entry = self._annotate(deepcopy(entry))
        return entry, message

    def _dispatch(
        self, entry_id: int, action: str, remark: str | None
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        self._ensure_fields(entry)
        reason = (remark or "").strip()

        if action == "提交审核":
            return self._submit_for_review(entry)
        if action == "审核通过":
            return self._approve(entry, reason)
        if action == "退回核查":
            return self._reject(entry, reason)
        if action == "归档档案":
            return self._request_archive(entry)
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

    def _submit_for_review(self, entry: dict[str, Any]) -> tuple[dict[str, Any], str]:
        if entry["status"] not in ("编制中",):
            return None, f"当前状态为「{entry['status']}」，仅编制中的档案可提交审核"
        entry["status"] = "已提交"
        entry["pending"] = True
        entry["abnormal"] = False
        entry["提交时间"] = now_text()
        return self._annotate(deepcopy(entry)), "档案已提交审核，等待审核人形成正式审核结论"

    def _approve(self, entry: dict[str, Any], reviewer: str) -> tuple[dict[str, Any], str]:
        if entry["status"] != "已提交":
            return None, f"当前状态为「{entry['status']}」，只有已提交的档案能审核通过"
        reviewer = reviewer or "审核人"
        current_version = entry["版本号"]
        entry["审核人"] = reviewer
        entry["审核时间"] = now_text()
        entry["正式审核结论"] = "审核通过"
        entry["退回原因"] = ""
        entry["审核记录"].append({
            "版本号": current_version,
            "结论": "审核通过",
            "审核人": reviewer,
            "时间": entry["审核时间"],
        })
        entry["abnormal"] = False

        request = entry.get("归档请求")
        if isinstance(request, dict) and request.get("状态") == "等待审核" \
                and request.get("版本号") == current_version:
            # 资料员的归档请求已先到、且针对同一版：审核生效随即完成归档并出回执
            message = self._complete_archive(entry, request, via="审核生效自动完成")
            entry["pending"] = False
            return self._annotate(deepcopy(entry)), message

        # 没有同版等待中的归档请求：只形成有效审核，归档仍需单独办理
        entry["status"] = REVIEWED_STATUS
        entry["pending"] = False
        return self._annotate(deepcopy(entry)), "审核已生效，档案进入已审核；归档须另行办理并以审核归档回执为准"

    def _reject(self, entry: dict[str, Any], reason: str) -> tuple[dict[str, Any], str]:
        if entry["status"] != "已提交":
            return None, f"当前状态为「{entry['status']}」，只有已提交的档案可退回核查"
        if not reason:
            return None, "退回核查必须填写退回原因，原因将随该版本保留"
        current_version = entry["版本号"]
        entry["审核记录"].append({
            "版本号": current_version,
            "结论": "退回核查",
            "原因": reason,
            "时间": now_text(),
        })
        # 退回原因随版本保留，不能靠点归档绕过该步骤
        entry["退回原因"] = reason
        entry["正式审核结论"] = "退回核查"
        entry["版本号"] = current_version + 1
        entry["status"] = "编制中"
        entry["pending"] = True
        entry["abnormal"] = True
        request = entry.get("归档请求")
        if isinstance(request, dict) and request.get("状态") == "等待审核":
            request["状态"] = "已失效"
            request["失效原因"] = "档案退回核查，原归档请求不成立，须按当前稿重新办理"
            request["失效时间"] = now_text()
        return self._annotate(deepcopy(entry)), f"档案已退回核查（版本升至 V{entry['版本号']}），退回原因已保留"

    def _request_archive(self, entry: dict[str, Any]) -> tuple[dict[str, Any], str]:
        current_version = entry["版本号"]
        if entry["status"] == ARCHIVED_STATUS and self._effective_receipt(entry) is not None:
            return None, "该版本已存在有效归档与审核归档回执，同一版不能重复归档"

        request = entry.get("归档请求")
        if isinstance(request, dict) and request.get("状态") == "等待审核":
            if request.get("版本号") == current_version:
                return None, "同版归档请求仍在等待审核生效，可继续等待，请勿重复提交"
            return None, "原归档请求针对旧版本，档案已退回改版，请按当前稿重新办理归档"
        # 已失效的旧版请求：允许按当前稿重新办理，下面直接覆盖为新请求

        if entry["status"] == REVIEWED_STATUS:
            # 已具备有效审核：直接完成归档、出具回执
            new_request = {
                "请求号": f"AR-{uuid4().hex[:12]}",
                "版本号": current_version,
                "状态": "等待审核",
                "请求时间": now_text(),
            }
            entry["归档请求"] = new_request
            message = self._complete_archive(entry, new_request, via="归档登记")
            entry["pending"] = False
            return self._annotate(deepcopy(entry)), message

        # 审核尚未生效：只登记请求，状态保持不变，列表不会误显示为已归档
        entry["归档请求"] = {
            "请求号": f"AR-{uuid4().hex[:12]}",
            "版本号": current_version,
            "状态": "等待审核",
            "请求时间": now_text(),
        }
        entry["pending"] = True
        return self._annotate(deepcopy(entry)), \
            "归档请求已登记，当前档案尚无有效审核，请求等待审核生效后才成立，状态保持「{0}」".format(
                entry["status"])

    def _complete_archive(
        self, entry: dict[str, Any], request: dict[str, Any], *, via: str
    ) -> str:
        """审核已生效且存在同版归档请求时才调用：同一版最多一个有效归档。"""
        current_version = entry["版本号"]
        existing = self._effective_receipt(entry)
        if existing is not None:
            entry["status"] = ARCHIVED_STATUS
            return f"该版本已有有效归档（回执 {existing['回执号']}），不重复出具回执"
        receipt = {
            "回执号": f"RC-{entry['档案编号']}-V{current_version}-{uuid4().hex[:8]}",
            "档案编号": entry["档案编号"],
            "版本号": current_version,
            "审核人": entry.get("审核人", ""),
            "审核结论": entry.get("正式审核结论", ""),
            "请求号": request.get("请求号", ""),
            "生效方式": via,
            "生效时间": now_text(),
        }
        request["状态"] = "已完成"
        request["完成时间"] = receipt["生效时间"]
        request["回执号"] = receipt["回执号"]
        entry["有效归档"] = receipt
        entry["status"] = ARCHIVED_STATUS
        entry["pending"] = False
        entry["abnormal"] = False
        return f"审核已生效，归档成立并出具审核归档回执 {receipt['回执号']}"

    # ------------------------------------------------------------------
    # 掉线重进：原归档请求三态查询
    # ------------------------------------------------------------------
    def request_status(self, entry_id: int) -> dict[str, Any] | None:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        self._ensure_fields(entry)
        view = self._request_view(entry)
        return {
            "档案id": entry_id,
            "档案编号": entry.get("档案编号", ""),
            "当前状态": entry.get("status", ""),
            "当前版本号": entry.get("版本号", 1),
            "归档请求": entry.get("归档请求"),
            "有效归档": self._effective_receipt(entry),
            "归档请求状态": view["label"],
            "归档回执号": view["receipt_no"],
            **view,
        }

    def effective_receipt_for_archive(self, archive_code: str) -> dict[str, Any] | None:
        """供养护验收登记收卷调用：只承认正式生效的归档。"""
        for row in store.rows(self.MODULE):
            if row.get("档案编号") != archive_code:
                continue
            receipt = self._effective_receipt(row)
            if receipt is not None:
                return receipt
        return None
