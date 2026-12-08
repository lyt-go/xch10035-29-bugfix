"""审核与归档交错、审核归档回执、养护登记收卷的领域规则测试。

以 A5 档案为主线：资料员提交审核申请，审核人在另一窗口确认时归档请求同步到达，
审核成功回应迟到；验证未经有效审核不能归档、退回原因保留、回执只在审核生效后成立、
掉线重进三态、同一版最多一个有效归档、已收卷不二次核销。
"""
from __future__ import annotations

import os
import sys
import tempfile

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    old_db = os.environ.get("WORKBENCH_DB")
    os.environ["WORKBENCH_DB"] = path
    for mod in list(sys.modules):
        if mod.startswith("app"):
            del sys.modules[mod]

    from app.main import app
    test_client = TestClient(app)
    yield test_client

    if old_db is not None:
        os.environ["WORKBENCH_DB"] = old_db
    else:
        os.environ.pop("WORKBENCH_DB", None)
    try:
        os.unlink(path)
    except OSError:
        pass


def create_a5(client: TestClient) -> int:
    """登记 A5 保护档案（编制中）。"""
    resp = client.post("/api/archive_report", json={"values": {
        "档案编号": "ARCH-A5", "古树编号": "TREE-0005",
        "档案类型": "专项保护档案", "档案摘要": "A5交错审核归档场景",
        "编制人": "资料员", "编制日期": "2026-12-08",
    }})
    assert resp.json()["ok"] is True
    return resp.json()["entry"]["id"]


def create_plan(client: TestClient) -> int:
    resp = client.post("/api/conserve_plan", json={"values": {
        "方案编号": "CONS-A5", "古树编号": "TREE-0005",
        "养护类型": "复壮养护", "养护措施": "A5关联养护验收",
    }})
    assert resp.json()["ok"] is True
    return resp.json()["entry"]["id"]


def act(client: TestClient, module: str, entry_id: int, action: str, remark: str | None = None):
    return client.post(
        f"/api/{module}/{entry_id}/actions",
        json={"action": action, "remark": remark},
    )


class TestArchiveCannotBypassReview:
    """未经有效审核的档案不能归档，不能靠直接点归档绕过审核步骤。"""

    def test_archive_from_draft_does_not_set_archived(self, client):
        archive_id = create_a5(client)
        resp = act(client, "archive_report", archive_id, "归档档案")
        data = resp.json()
        # 请求被登记，但状态仍是编制中，列表不会误显示已归档
        assert data["ok"] is True
        assert data["entry"]["status"] == "编制中"
        assert data["entry"]["归档请求状态"] == "等待原请求完成"
        assert data["entry"]["归档回执号"] == ""
        detail = client.get(f"/api/archive_report/{archive_id}").json()
        assert detail["status"] == "编制中"
        assert detail["正式审核结论"] == ""
        assert detail["审核人"] == ""

    def test_archive_from_submitted_waits_for_review(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "提交审核")
        resp = act(client, "archive_report", archive_id, "归档档案")
        data = resp.json()
        assert data["ok"] is True
        assert data["entry"]["status"] == "已提交"
        assert data["entry"]["归档回执号"] == ""
        assert data["entry"]["归档请求状态"] == "等待原请求完成"

    def test_duplicate_waiting_request_rejected(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "归档档案")
        resp = act(client, "archive_report", archive_id, "归档档案")
        assert resp.json()["ok"] is False
        assert "等待" in resp.json()["message"]

    def test_reject_requires_reason_and_keeps_it(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "提交审核")
        # 没有原因不能退回
        no_reason = act(client, "archive_report", archive_id, "退回核查", remark=None)
        assert no_reason.json()["ok"] is False
        assert "退回原因" in no_reason.json()["message"]
        # 带原因退回，原因随版本保留，版本号递增
        resp = act(client, "archive_report", archive_id, "退回核查", remark="监测数据缺签字")
        data = resp.json()
        assert data["ok"] is True
        assert data["entry"]["status"] == "编制中"
        assert data["entry"]["退回原因"] == "监测数据缺签字"
        assert data["entry"]["版本号"] == 2
        assert data["entry"]["abnormal"] is True
        # 审核记录里保留了退回结论
        assert any(r["结论"] == "退回核查" for r in data["entry"]["审核记录"])

    def test_cannot_archive_after_reject_without_new_review(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "提交审核")
        act(client, "archive_report", archive_id, "退回核查", remark="资料不全")
        resp = act(client, "archive_report", archive_id, "归档档案")
        assert resp.json()["ok"] is True
        assert resp.json()["entry"]["status"] == "编制中"
        assert resp.json()["entry"]["归档回执号"] == ""


class TestA5Interleaving:
    """A5：一边审核一边提交归档，审核回应迟到，重开养护验收。"""

    def test_request_arrives_before_late_approval_completes_archive(self, client):
        archive_id = create_a5(client)
        # 资料员提交 A5 的审核申请
        act(client, "archive_report", archive_id, "提交审核")
        # 审核人在另一窗口确认时，资料员的归档请求同步到达（审核成功回应迟到）
        waiting = act(client, "archive_report", archive_id, "归档档案")
        assert waiting.json()["entry"]["status"] == "已提交"
        assert waiting.json()["entry"]["归档请求状态"] == "等待原请求完成"
        # 迟到的审核成功回应到达：同版请求随审核生效自动完成归档并出具回执
        approved = act(client, "archive_report", archive_id, "审核通过", remark="王主任")
        data = approved.json()
        assert data["ok"] is True
        assert data["entry"]["status"] == "已归档"
        assert data["entry"]["审核人"] == "王主任"
        assert data["entry"]["正式审核结论"] == "审核通过"
        assert data["entry"]["归档回执号"].startswith("RC-ARCH-A5-V1-")
        assert data["entry"]["归档请求状态"] == "已归档"
        # 审核记录里有正式结论
        assert data["entry"]["审核记录"][-1]["结论"] == "审核通过"

    def test_approval_without_request_only_marks_reviewed(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "提交审核")
        resp = act(client, "archive_report", archive_id, "审核通过", remark="王主任")
        data = resp.json()
        assert data["entry"]["status"] == "已审核"
        assert data["entry"]["归档回执号"] == ""
        assert data["entry"]["归档请求状态"] == "无进行中的归档请求"
        # 审核通过后再办理归档，立即生效出回执
        later = act(client, "archive_report", archive_id, "归档档案")
        assert later.json()["entry"]["status"] == "已归档"
        assert later.json()["entry"]["归档回执号"]

    def test_same_version_only_one_effective_archive(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "提交审核")
        act(client, "archive_report", archive_id, "归档档案")
        act(client, "archive_report", archive_id, "审核通过", remark="王主任")
        again = act(client, "archive_report", archive_id, "归档档案")
        assert again.json()["ok"] is False
        assert "有效归档" in again.json()["message"]

    def test_stale_request_after_reject_must_redo_same_draft(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "提交审核")
        # V1 归档请求先到
        act(client, "archive_report", archive_id, "归档档案")
        # 审核人退回核查：V1 请求失效
        act(client, "archive_report", archive_id, "退回核查", remark="附件缺失")
        # 掉线重进：旧版请求应提示需重新办理
        status = client.get(f"/api/archive_report/{archive_id}/archive-request").json()
        assert status["state"] == "redo"
        assert "重新办理" in status["guide"]
        assert status["当前版本号"] == 2
        # 不能继续等待旧请求
        stale = act(client, "archive_report", archive_id, "归档档案")
        # 退回后按同一稿重新办理：登记的是 V2 的新请求
        assert stale.json()["ok"] is True
        assert stale.json()["entry"]["归档请求状态"] == "等待原请求完成"
        assert stale.json()["entry"]["归档请求"]["版本号"] == 2

    def test_waiting_request_status_while_review_pending(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "提交审核")
        act(client, "archive_report", archive_id, "归档档案")
        status = client.get(f"/api/archive_report/{archive_id}/archive-request").json()
        assert status["state"] == "waiting"
        assert status["当前状态"] == "已提交"
        assert "继续等待" in status["guide"]

    def test_archived_request_status_is_final(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "提交审核")
        act(client, "archive_report", archive_id, "归档档案")
        act(client, "archive_report", archive_id, "审核通过", remark="王主任")
        status = client.get(f"/api/archive_report/{archive_id}/archive-request").json()
        assert status["state"] == "archived"
        assert status["归档回执号"]
        assert status["label"] == "已归档"


class TestVolumeReceiptRegistration:
    """养护方案核对验收：只对正式生效的归档用审核归档回执登记已收卷。"""

    def _archive_a5(self, client, archive_id: int) -> str:
        act(client, "archive_report", archive_id, "提交审核")
        act(client, "archive_report", archive_id, "归档档案")
        resp = act(client, "archive_report", archive_id, "审核通过", remark="王主任")
        return resp.json()["entry"]["归档回执号"]

    def test_cannot_register_volume_without_effective_archive(self, client):
        archive_id = create_a5(client)
        plan_id = create_plan(client)
        # 档案还在编制中、没有有效审核
        resp = act(client, "conserve_plan", plan_id, "登记收卷", remark="ARCH-A5")
        assert resp.json()["ok"] is False
        assert "审核归档回执" in resp.json()["message"]
        # 提交审核但仍未生效时同样不能登记
        act(client, "archive_report", archive_id, "提交审核")
        act(client, "archive_report", archive_id, "归档档案")
        resp = act(client, "conserve_plan", plan_id, "登记收卷", remark="ARCH-A5")
        assert resp.json()["ok"] is False

    def test_register_volume_with_receipt_succeeds(self, client):
        archive_id = create_a5(client)
        plan_id = create_plan(client)
        receipt_no = self._archive_a5(client, archive_id)
        resp = act(client, "conserve_plan", plan_id, "登记收卷", remark="ARCH-A5")
        data = resp.json()
        assert data["ok"] is True
        assert data["entry"]["关联卷号"] == "ARCH-A5"
        assert data["entry"]["收卷回执号"] == receipt_no
        # 登记收卷不改变养护方案自身状态（新登记方案仍是编制中）
        assert data["entry"]["status"] == "编制中"

    def test_volume_receipt_not_written_off_twice(self, client):
        archive_id = create_a5(client)
        plan_id = create_plan(client)
        self._archive_a5(client, archive_id)
        first = act(client, "conserve_plan", plan_id, "登记收卷", remark="ARCH-A5")
        assert first.json()["ok"] is True
        second = act(client, "conserve_plan", plan_id, "登记收卷", remark="ARCH-A5")
        assert second.json()["ok"] is False
        assert "不得核销第二次" in second.json()["message"]

    def test_register_volume_requires_archive_code(self, client):
        plan_id = create_plan(client)
        resp = act(client, "conserve_plan", plan_id, "登记收卷", remark="")
        assert resp.json()["ok"] is False
        assert "关联卷号" in resp.json()["message"]

    def test_unknown_archive_cannot_be_registered(self, client):
        plan_id = create_plan(client)
        resp = act(client, "conserve_plan", plan_id, "登记收卷", remark="ARCH-NOPE")
        assert resp.json()["ok"] is False


class TestListDetailConsistency:
    """两个入口（列表页与详情）状态、审核信息、回执必须对得上。"""

    def test_list_and_detail_match_while_waiting(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "提交审核")
        act(client, "archive_report", archive_id, "归档档案")
        listed = next(
            row for row in client.get("/api/archive_report").json()["items"]
            if row["id"] == archive_id
        )
        detail = client.get(f"/api/archive_report/{archive_id}").json()
        assert listed["status"] == detail["status"] == "已提交"
        assert listed["归档请求状态"] == detail["归档请求状态"] == "等待原请求完成"
        assert listed["归档回执号"] == detail["归档回执号"] == ""
        assert listed["审核人"] == ""

    def test_list_and_detail_match_after_archive(self, client):
        archive_id = create_a5(client)
        act(client, "archive_report", archive_id, "提交审核")
        act(client, "archive_report", archive_id, "归档档案")
        act(client, "archive_report", archive_id, "审核通过", remark="王主任")
        listed = next(
            row for row in client.get("/api/archive_report").json()["items"]
            if row["id"] == archive_id
        )
        detail = client.get(f"/api/archive_report/{archive_id}").json()
        assert listed["status"] == detail["status"] == "已归档"
        assert listed["归档回执号"] == detail["归档回执号"]
        assert listed["审核人"] == "王主任"
        assert listed["正式审核结论"] == "审核通过"

    def test_reviewed_archive_seed_has_no_receipt_until_archived(self, client):
        # 种子数据 ARCH-0001 已审核但未归档：不应凭空出现回执
        listed = next(
            row for row in client.get("/api/archive_report").json()["items"]
            if row["档案编号"] == "ARCH-0001"
        )
        assert listed["status"] == "已审核"
        assert listed["归档回执号"] == ""
        assert listed["归档请求状态"] == "无进行中的归档请求"


class TestManagedFieldHardening:
    """系统/派生字段不能经登记接口写入，也不能用于过滤。"""

    def test_create_archive_ignores_managed_fields(self, client):
        resp = client.post("/api/archive_report", json={"values": {
            "档案编号": "ARCH-FORGE", "古树编号": "TREE-0001", "档案类型": "年度",
            "正式审核结论": "审核通过", "退回原因": "伪造原因",
            "归档请求状态": "已归档", "归档回执号": "RC-FORGE",
        }})
        entry = resp.json()["entry"]
        assert entry["正式审核结论"] == ""
        assert entry["退回原因"] == ""
        assert entry["归档回执号"] == ""
        assert entry["status"] == "编制中"

    def test_create_plan_ignores_volume_fields(self, client):
        resp = client.post("/api/conserve_plan", json={"values": {
            "方案编号": "CONS-FORGE", "古树编号": "TREE-0001", "养护类型": "日常",
            "关联卷号": "ARCH-0001", "收卷回执号": "RC-FORGE",
        }})
        entry = resp.json()["entry"]
        assert entry["关联卷号"] == ""
        assert entry["收卷回执号"] == ""

    def test_derived_field_filter_does_not_break_listing(self, client):
        create_a5(client)
        # 按派生列过滤不会把结果清空（派生列不参与服务端过滤）
        resp = client.get("/api/archive_report", params={"归档回执号": "RC-WHATEVER"})
        assert resp.json()["total"] >= 1
