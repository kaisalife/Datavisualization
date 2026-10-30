"""图表明细 CSV 导出：资产反查、数据副本、路径安全（无需 LLM）。"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from service.runtime.chart_assets import ASSETS_FILENAME, record_chart

pytestmark = pytest.mark.whitebox

PLAN = {
    "plan_id": "p1",
    "plan_name": "月度销售趋势",
    "chart_type": "Line",
    "series_id": "销售明细.月度销售额",
}


def _make_chart(output_folder: Path) -> Path:
    path = output_folder / "charts" / "chart_p1_20260101_000000.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("<html><body>echarts</body></html>", encoding="utf-8")
    return path


@pytest.fixture
def chart_assets(client, monkeypatch, tmp_path: Path):
    """准备一个已登记、带持久化数据副本的图表资产。"""
    charts_root = tmp_path / "charts"
    output_folder = charts_root / "sales"
    output_folder.mkdir(parents=True)
    monkeypatch.setenv("CHARTS_DIR", str(charts_root))

    datasets_root = tmp_path / "datasets"
    source = datasets_root / "ds_test" / "sales.parquet"
    source.parent.mkdir(parents=True)
    df = pd.DataFrame(
        {"月份": ["1月", "2月", "3月"], "销售额": [1200, 1350, 1500]}
    )
    df.to_parquet(source, index=False)

    chart = _make_chart(output_folder)
    rec = record_chart(
        output_folder, plan=PLAN, chart_path=str(chart), data_path=str(source)
    )
    assert rec is not None
    return {
        "charts_root": charts_root,
        "output_folder": output_folder,
        "chart": chart,
        "asset": rec,
        "df": df,
    }


def test_export_chart_data_csv(client, chart_assets):
    chart = chart_assets["chart"]

    resp = client.get(f"/api/chart-data/{chart.name}")

    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.mimetype == "text/csv"
    assert "attachment" in resp.headers.get("Content-Disposition", "")
    assert ".csv" in resp.headers.get("Content-Disposition", "")
    assert resp.data.startswith(b"\xef\xbb\xbf")  # Excel 不乱码
    text = resp.data.decode("utf-8-sig")
    assert "月份,销售额" in text
    assert "1月,1200" in text
    assert "3月,1500" in text


def test_export_uses_persisted_copy_after_source_cleanup(client, chart_assets):
    source = Path(chart_assets["asset"]["source_data_path"])
    source.unlink()
    resp = client.get(f"/api/chart-data/{chart_assets['chart'].name}")
    assert resp.status_code == 200
    assert "2月,1350" in resp.data.decode("utf-8-sig")


def test_unknown_chart_404(client):
    resp = client.get("/api/chart-data/chart_missing.html")
    assert resp.status_code == 404
    assert "未找到图表资产" in resp.get_json()["detail"]


def test_traversal_chart_id_400(client):
    resp = client.get("/api/chart-data/chart..html")
    assert resp.status_code == 400
    assert "Invalid chart ID" in resp.get_json()["detail"]


def test_missing_data_path_404(client, chart_assets, monkeypatch):
    import service.runtime.chart_assets as assets

    asset = dict(chart_assets["asset"])
    asset["data_path"] = ""
    monkeypatch.setattr(assets, "find_asset_by_chart_id", lambda *_a, **_k: asset)

    resp = client.get("/api/chart-data/chart_p1_20260101_000000.html")
    assert resp.status_code == 404
    assert "没有可导出的明细数据" in resp.get_json()["detail"]


def test_path_outside_allowed_roots_rejected(client, chart_assets, tmp_path, monkeypatch):
    import service.runtime.chart_assets as assets

    outside = tmp_path / "outside.parquet"
    pd.DataFrame({"x": [1]}).to_parquet(outside, index=False)
    asset = dict(chart_assets["asset"])
    asset["data_path"] = str(outside)
    monkeypatch.setattr(assets, "find_asset_by_chart_id", lambda *_a, **_k: asset)

    resp = client.get("/api/chart-data/chart_p1_20260101_000000.html")
    assert resp.status_code == 400
    assert "路径不可用" in resp.get_json()["detail"]


def test_export_chart_bundle_zip(client, chart_assets):
    chart = chart_assets["chart"]

    resp = client.get(f"/api/chart-bundle/{chart.name}")

    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.mimetype == "application/zip"
    assert ".zip" in resp.headers.get("Content-Disposition", "")
    with zipfile.ZipFile(io.BytesIO(resp.data)) as archive:
        names = set(archive.namelist())
        assert {"chart.html", "README.txt", "data.csv"}.issubset(names)
        assert "echarts" in archive.read("chart.html").decode("utf-8")
        csv_text = archive.read("data.csv").decode("utf-8-sig")
        assert "月份,销售额" in csv_text
        readme = archive.read("README.txt").decode("utf-8")
        assert "月度销售趋势" in readme


def test_bundle_without_data_still_returns_html(client, chart_assets, monkeypatch):
    import service.runtime.chart_assets as assets

    asset = dict(chart_assets["asset"])
    asset["data_path"] = ""
    monkeypatch.setattr(assets, "find_asset_by_chart_id", lambda *_a, **_k: asset)

    resp = client.get("/api/chart-bundle/chart_p1_20260101_000000.html")
    assert resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(resp.data)) as archive:
        names = set(archive.namelist())
        assert "chart.html" in names
        assert "data_missing.txt" in names
        assert "data.csv" not in names


def test_bundle_rejects_chart_html_outside_charts_root(
    client, chart_assets, tmp_path, monkeypatch
):
    import service.runtime.chart_assets as assets

    outside = tmp_path / "outside.html"
    outside.write_text("<html>outside</html>", encoding="utf-8")
    asset = dict(chart_assets["asset"])
    asset["chart_path"] = str(outside)
    monkeypatch.setattr(assets, "find_asset_by_chart_id", lambda *_a, **_k: asset)

    resp = client.get("/api/chart-bundle/chart_p1_20260101_000000.html")
    assert resp.status_code == 404
    assert "路径不合法" in resp.get_json()["detail"]


def test_unknown_api_route_returns_404_not_500(client):
    resp = client.get("/api/does-not-exist")
    assert resp.status_code == 404
    assert resp.is_json


def test_legacy_asset_with_session_data_path_still_works(client, chart_assets):
    """旧 assets.json 没有持久化副本时，仍允许从 datasets 会话目录导出。"""
    asset = dict(chart_assets["asset"])
    source = Path(asset["source_data_path"])
    output_folder = Path(asset["output_folder"])
    # 模拟旧记录：data_path 直接指向 datasets 会话
    asset["data_path"] = str(source)
    asset.pop("source_data_path", None)
    (output_folder / ASSETS_FILENAME).write_text(
        json.dumps([asset], ensure_ascii=False, indent=2), encoding="utf-8"
    )

    resp = client.get(f"/api/chart-data/{chart_assets['chart'].name}")
    assert resp.status_code == 200
    assert "销售额" in resp.data.decode("utf-8-sig")
