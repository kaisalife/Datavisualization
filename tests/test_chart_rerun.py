"""编辑代码重渲染（rerun_flow + rerun-chart-code API）。

- rerun_flow：注入段剥离/重注入、成功登记新版本资产、失败落盘不登记、早失败校验；
- rerun-chart-code API：参数与资产早失败校验（不进 executor）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

import service.pipeline.rerun_flow as rerun_flow_module
import service.runtime.chart_assets as chart_assets
from service.pipeline.rerun_flow import rerun_chart_code
from service.runtime.chart_assets import (
    find_asset_by_chart_id,
    load_assets,
    record_chart,
)
from service.runtime.exceptions import ConfigError

pytestmark = pytest.mark.whitebox


PLAN = {
    "plan_id": "p1",
    "plan_name": "销售额趋势",
    "chart_type": "Line",
    "series_id": "销售明细.月度销售额",
}

INJECTED_CODE = (
    "# --- series: 销售明细.月度销售额 ---\n"
    "df = pl.read_parquet(r'x.parquet')\n"
    "# --- end series ---\n"
    "line = Line(); line.render()"
)


@pytest.fixture
def output_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "out"
    (folder / "charts").mkdir(parents=True)
    (folder / "code").mkdir()
    (folder / "plans").mkdir()
    return folder


@pytest.fixture
def _asset_lookup_in_tmp(output_folder, monkeypatch):
    """rerun_flow 顶层绑定了 find_asset_by_chart_id；默认根是 runtime/charts，
    流程级测试把根指向 tmp output_folder。"""
    real = chart_assets.find_asset_by_chart_id
    monkeypatch.setattr(
        rerun_flow_module, "find_asset_by_chart_id",
        lambda chart_id, charts_root=None: real(chart_id, charts_root or output_folder),
    )


def _make_asset(output_folder: Path, tmp_path: Path) -> dict:
    """登记一条原图资产（含 plan 文件与 series parquet）。"""
    chart = output_folder / "charts" / "chart_p1_20260101_000000.html"
    chart.write_text("<html><body>echarts</body></html>", encoding="utf-8")
    (output_folder / "plans" / "plan_p1.json").write_text(
        json.dumps(PLAN, ensure_ascii=False), encoding="utf-8"
    )
    data = tmp_path / "session" / "sales.parquet"
    data.parent.mkdir(exist_ok=True)
    pd.DataFrame({"月份": ["1月"], "销售额": [100]}).to_parquet(data, index=False)
    record_chart(
        output_folder, task_id="t1", plan=PLAN, chart_path=str(chart),
        code_path="c.py", data_path=str(data),
    )
    return find_asset_by_chart_id(chart.name, charts_root=output_folder)


class TestRerunFlow:
    async def test_success_records_new_version(self, output_folder, tmp_path, monkeypatch, _asset_lookup_in_tmp):
        import service.pipeline.chart_optimizer as optimizer
        import service.pipeline.chart_sandbox as sandbox

        asset = _make_asset(output_folder, tmp_path)
        new_chart = output_folder / "charts" / "chart_p1_edit1_x.html"
        new_chart.write_text("<html>new</html>", encoding="utf-8")
        captured = {}

        def fake_exec(body, *, charts_folder, plan_id, timeout=None, template="business"):
            captured["body"] = body
            captured["plan_id"] = plan_id
            return sandbox.SandboxResult(True, "", str(new_chart), new_chart.name)

        monkeypatch.setattr(
            optimizer, "_read_code_from_data_path",
            lambda p: "# --- series: 销售明细.月度销售额 ---\nREAD = 1\n# --- end series ---",
        )
        monkeypatch.setattr(sandbox, "execute_chart_code", fake_exec)

        result = await rerun_chart_code(asset["chart_id"], INJECTED_CODE, task_id="t2")

        assert result["successful_charts"], result["agent_logs"]
        item = result["successful_charts"][0]
        assert item["plan"]["plan_id"] == "p1_edit1"
        assert item["plan"]["rerun_of"] == asset["chart_id"]
        # 注入段被剥离后按 series 重新注入（body 以新注入段开头）
        assert captured["body"].startswith("# --- series:")
        assert "READ = 1" in captured["body"]
        assert captured["plan_id"] == "p1_edit1"
        # 新资产登记：版本 1、原图保留、代码落盘
        assets = load_assets(output_folder)
        rerun_assets = [a for a in assets if a.get("rerun") == "edited_code"]
        assert len(rerun_assets) == 1
        assert rerun_assets[0]["origin_chart_id"] == asset["chart_id"]
        assert rerun_assets[0]["version"] == 1
        assert Path(rerun_assets[0]["code_path"]).is_file()
        assert find_asset_by_chart_id(asset["chart_id"], charts_root=output_folder) is not None

    async def test_failure_no_asset_recorded(self, output_folder, tmp_path, monkeypatch, _asset_lookup_in_tmp):
        import service.pipeline.chart_optimizer as optimizer
        import service.pipeline.chart_sandbox as sandbox

        asset = _make_asset(output_folder, tmp_path)
        monkeypatch.setattr(optimizer, "_read_code_from_data_path", lambda p: "READ = 1")
        monkeypatch.setattr(
            sandbox, "execute_chart_code",
            lambda *a, **k: sandbox.SandboxResult(False, "Error: boom", "", ""),
        )

        result = await rerun_chart_code(asset["chart_id"], INJECTED_CODE, task_id="t2")

        assert not result["successful_charts"]
        assert "boom" in result["failed_plans"][0]["error"]
        assert not [a for a in load_assets(output_folder) if a.get("rerun")]
        # 失败代码落盘供追溯
        assert list((output_folder / "code").glob("code_p1_edit1_failed.py"))

    async def test_empty_code_rejected(self, output_folder, tmp_path, _asset_lookup_in_tmp):
        asset = _make_asset(output_folder, tmp_path)

        with pytest.raises(ConfigError):
            await rerun_chart_code(asset["chart_id"], "   \n  ", task_id="t2")

    async def test_unknown_chart_rejected(self):
        with pytest.raises(ConfigError):
            await rerun_chart_code("chart_missing.html", "df = 1", task_id="t2")

    async def test_missing_series_data_rejected(self, output_folder, tmp_path, _asset_lookup_in_tmp):
        asset = _make_asset(output_folder, tmp_path)
        Path(asset["data_path"]).unlink()

        with pytest.raises(ConfigError):
            await rerun_chart_code(asset["chart_id"], INJECTED_CODE, task_id="t2")


class TestRerunChartApi:
    @pytest.fixture
    def client(self):
        import app as app_module

        return app_module.app.test_client()

    @pytest.fixture(autouse=True)
    def _stub_conversation(self, monkeypatch):
        import api.chart_api as chart_api

        monkeypatch.setattr(chart_api, "create_conversation", lambda **kw: "conv_test")

    def test_requires_chart_id(self, client):
        resp = client.post("/api/rerun-chart-code", data={"code": "df = 1"})

        assert resp.status_code == 400

    def test_requires_code(self, client):
        resp = client.post("/api/rerun-chart-code", data={"chart_id": "chart_p1.html"})

        assert resp.status_code == 400

    def test_rejects_traversal_chart_id(self, client):
        resp = client.post(
            "/api/rerun-chart-code",
            data={"chart_id": "../evil.html", "code": "df = 1"},
        )

        assert resp.status_code == 400

    def test_unknown_chart_404(self, client, monkeypatch):
        import service.runtime.chart_assets as assets

        monkeypatch.setattr(assets, "find_asset_by_chart_id", lambda *_a, **_k: None)
        resp = client.post(
            "/api/rerun-chart-code",
            data={"chart_id": "chart_no.html", "code": "df = 1"},
        )

        assert resp.status_code == 404

    def test_valid_asset_returns_202(self, client, monkeypatch, output_folder):
        """资产存在即建任务（executor 打桩，只验证 API 层契约）。"""
        import api.chart_api as chart_api
        import service.runtime.chart_assets as assets

        asset = {
            "chart_id": "chart_p1.html",
            "output_folder": str(output_folder),
            "plan_id": "p1",
            "data_path": "x.parquet",
            "version": 0,
        }
        monkeypatch.setattr(assets, "find_asset_by_chart_id", lambda *_a, **_k: asset)
        submitted = {}
        # executor 同步打桩，避免真线程池的提交/断言竞态
        monkeypatch.setattr(chart_api, "get_executor", lambda: type(
            "_SyncExec", (), {"submit": staticmethod(lambda fn, *a, **k: fn(*a, **k))},
        )())
        monkeypatch.setattr(
            chart_api, "_run_rerun_in_executor",
            lambda *a, **k: submitted.update(task=a[1], chart_id=a[2], code=a[3]),
        )

        resp = client.post(
            "/api/rerun-chart-code",
            data={"chart_id": "chart_p1.html", "code": "df = df.head()"},
        )

        assert resp.status_code == 202
        body = resp.get_json()
        assert body["status"] == "pending"
        assert body["task_id"] == submitted["task"]
        assert submitted["chart_id"] == "chart_p1.html"
        assert submitted["code"] == "df = df.head()"
