"""数据体检与清洗规则引擎测试（批次 2）。

覆盖：体检指标与评分、规则校验（非法规则拒绝）、执行器（各算子 +
逐步日志 + 失败即停）、建议器两档、ingest 接线（规则应用与落盘）、
API（data-profile 的 clean_rules / suggest 端点）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from service.data_cleaning.applier import apply_rules
from service.data_cleaning.proposer import suggest_rules
from service.data_cleaning.quality import profile_quality
from service.data_cleaning.rules import CleaningRules


# ---------------------------------------------------------------------------
# quality
# ---------------------------------------------------------------------------

def test_quality_basic_issues_and_score():
    df = pd.DataFrame({
        "数值": [1.0, 2.0, None, 4.0, None, 6.0, None, 8.0],
        "文本数字": ["1,200", "3,5", "(400)", "未知", "9", "10", "11", "12"],
        "常量": ["x"] * 8,
    })
    q = profile_quality(df)
    assert q["rows"] == 8 and q["cols"] == 3
    assert q["duplicate_rows"] == 0
    by_name = {c["name"]: c for c in q["columns"]}
    assert by_name["数值"]["missing_ratio"] == pytest.approx(3 / 8, abs=0.01)
    assert by_name["常量"]["constant"] is True
    assert by_name["文本数字"]["numeric_like_ratio"] >= 0.3
    issues = "；".join(q["issues"])
    assert "缺失率" in issues and "常量列" in issues and "文本型数字" in issues
    assert 5 <= q["score"] < 100


def test_quality_clean_frame_high_score():
    df = pd.DataFrame({"a": [1, 2, 3, 4], "b": ["x", "y", "z", "w"]})
    q = profile_quality(df)
    assert q["score"] >= 95 and q["issues"] == []


# ---------------------------------------------------------------------------
# rules 校验
# ---------------------------------------------------------------------------

def test_rules_reject_bad_ops():
    with pytest.raises(ValueError, match="不支持的算子"):
        CleaningRules.model_validate({"steps": [{"op": "eval", "expr": "1+1"}]})
    with pytest.raises(ValueError, match="filter"):
        CleaningRules.model_validate({"steps": [{"op": "filter", "where": "x > 0"}]})
    with pytest.raises(ValueError, match="缺少参数"):
        CleaningRules.model_validate({"steps": [{"op": "fill"}]})
    with pytest.raises(ValueError, match="cmp"):
        CleaningRules.model_validate({"steps": [
            {"op": "filter", "where": [{"col": "a", "cmp": "regex", "value": "1"}]}
        ]})


def test_rules_accept_valid():
    rules = CleaningRules.model_validate({"steps": [
        {"op": "drop_empty", "axis": "both"},
        {"op": "dedup", "subset": ["id"]},
        {"op": "fill", "col": "v", "strategy": "median"},
        {"op": "convert", "col": "d", "to": "datetime"},
        {"op": "filter", "where": [{"col": "v", "cmp": "gte", "value": 0}]},
        {"op": "rename", "mapping": {"旧": "新"}},
        {"op": "derive", "name": "利润率", "expr": {"a": "利润", "b": "收入", "op": "/"}},
        {"op": "strip"},
        {"op": "sort", "by": "v", "ascending": False},
        {"op": "limit", "n": 5},
    ]})
    assert len(rules.steps) == 10


# ---------------------------------------------------------------------------
# applier
# ---------------------------------------------------------------------------

def test_apply_full_pipeline_with_log():
    df = pd.DataFrame({
        " 城市 ": [" 北京 ", " 上海", "广州", " 北京 ", "  "],
        "销售额": ["1,000", "2,000", None, "1,000", "abc"],
        "日期": ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"],
    })
    rules = {"steps": [
        {"op": "strip"},
        {"op": "rename", "mapping": {" 城市 ": "城市"}},
        {"op": "convert", "col": "销售额", "to": "float"},
        {"op": "filter", "where": [{"col": "销售额", "cmp": "gte", "value": 0}]},
        {"op": "convert", "col": "日期", "to": "datetime"},
        {"op": "sort", "by": "销售额", "ascending": False},
    ]}
    cleaned, log = apply_rules(df, rules)
    assert log["ok"] is True
    assert len(log["steps"]) == 6
    assert all(s["ok"] for s in log["steps"])
    # strip 后值已去空白；rename 已把列改名
    assert "城市" in cleaned.columns and " 城市 " not in cleaned.columns
    # 文本数字转换后，NaN（"abc" 与空白行）被 gte 0 过滤，按销售额降序
    assert len(cleaned) == 3
    assert cleaned["销售额"].tolist() == [2000.0, 1000.0, 1000.0]
    assert set(cleaned["城市"]) == {"北京", "上海"}
    assert log["rows_before"] == 5 and log["rows_after"] == 3


def test_apply_failure_stops_and_keeps_original():
    df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
    rules = {"steps": [
        {"op": "rename", "mapping": {"a": "A"}},
        {"op": "fill", "col": "不存在的列", "strategy": "zero"},
        {"op": "strip"},
    ]}
    cleaned, log = apply_rules(df, rules)
    assert log["ok"] is False
    assert "第 2 步" in (log.get("error") or "")
    assert list(cleaned.columns) == ["a", "b"]   # 原帧保持，未做任何改动
    assert len(log["steps"]) == 2 and log["steps"][0]["ok"] is True


def test_apply_derive_and_fill_and_limit():
    df = pd.DataFrame({
        "收入": [100.0, 200.0, None, 400.0],
        "利润": [10.0, 50.0, 20.0, 80.0],
    })
    rules = {"steps": [
        {"op": "fill", "col": "收入", "strategy": "median"},
        {"op": "derive", "name": "利润率", "expr": {"a": "利润", "b": "收入", "op": "/"}},
        {"op": "limit", "n": 2},
    ]}
    cleaned, log = apply_rules(df, rules)
    assert log["ok"] is True
    assert len(cleaned) == 2
    assert cleaned["收入"].isna().sum() == 0
    assert cleaned["利润率"].iloc[0] == pytest.approx(0.1)
    assert cleaned["利润率"].iloc[1] == pytest.approx(0.25)


# ---------------------------------------------------------------------------
# proposer
# ---------------------------------------------------------------------------

def test_suggest_two_tiers():
    df = pd.DataFrame({
        "数值": [1.0, 2.0, None, 4.0],
        "空列": [None] * 4,
        "文本数字": ["1,200", "3", "4,5", "6"],
        "  带空格 ": [" x", "y ", " z", "w"],
    })
    out = suggest_rules(df)
    auto_ops = [s["rule"]["op"] for s in out["auto"]]
    confirm_ops = [s["rule"]["op"] for s in out["confirm"]]
    assert "drop_empty" in auto_ops
    assert "strip" in auto_ops
    assert "dedup" not in auto_ops
    assert "convert" in confirm_ops or "fill" in confirm_ops
    for s in out["auto"] + out["confirm"]:
        assert s.get("reason")


# ---------------------------------------------------------------------------
# ingest 接线
# ---------------------------------------------------------------------------

def test_ingest_with_clean_rules(tmp_path):
    from service.data_ingestion import DataSource
    from service.data_ingestion.router import ingest

    csv_path = tmp_path / "销售.csv"
    csv_path.write_text(
        "城市,销售额\n北京,1000\n上海,2000\n上海,2000\n,3000\n",
        encoding="utf-8",
    )

    async def _run():
        return await ingest(
            DataSource(kind="file", path=str(csv_path), name="销售", options={}),
            clean_rules={"steps": [{"op": "dedup"}, {"op": "drop_empty", "axis": "rows"}]},
        )

    import asyncio

    profile = asyncio.run(_run())
    assert profile.clean_log and profile.clean_log["ok"] is True
    assert profile.quality is not None
    # 重复行 "上海,2000" 已去重
    series = profile.series_catalog.series[0]
    frame = pd.read_parquet(series.data_path)
    assert len(frame) <= 3
    # 规则与日志落盘
    session = Path(profile.session_dir)
    assert json.loads((session / "clean_rules.json").read_text(encoding="utf-8"))["steps"]
    assert json.loads((session / "clean_log.json").read_text(encoding="utf-8"))["ok"]


def test_ingest_without_rules_unchanged(tmp_path):
    from service.data_ingestion import DataSource
    from service.data_ingestion.router import ingest

    csv_path = tmp_path / "数据.csv"
    csv_path.write_text("月份,销售额\n1月,100\n2月,200\n", encoding="utf-8")

    import asyncio

    async def _run():
        return await ingest(DataSource(kind="file", path=str(csv_path), name="数据"))

    profile = asyncio.run(_run())
    assert profile.clean_log is None
    assert profile.quality is not None and profile.quality["score"] >= 90


# ---------------------------------------------------------------------------
# API（复用 conftest.client：真实 Flask app + 隔离目录）
# ---------------------------------------------------------------------------

def test_data_profile_with_clean_rules(client, tmp_path):
    csv_path = tmp_path / "销售.csv"
    csv_path.write_text("城市,销售额\n北京,100\n北京,100\n上海,200\n,300\n", encoding="utf-8")
    rules = {"steps": [{"op": "dedup"}, {"op": "drop_empty", "axis": "rows"}]}
    with open(csv_path, "rb") as f:
        resp = client.post(
            "/api/data-profile",
            data={"files": (f, "销售.csv"), "clean_rules": json.dumps(rules, ensure_ascii=False)},
            content_type="multipart/form-data",
        )
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()["profile"]
    assert body["clean_log"] and body["clean_log"]["ok"] is True
    assert body["quality"] is not None
    # 去重后北京只剩一行
    preview = body["preview"]
    assert sum(1 for row in preview if row.get("城市") == "北京") <= 1


def test_data_profile_rejects_bad_rules(client, tmp_path):
    csv_path = tmp_path / "数据.csv"
    csv_path.write_text("a,b\n1,2\n", encoding="utf-8")
    resp = client.post(
        "/api/data-profile",
        data={"files": (open(csv_path, "rb"), "数据.csv"),
              "clean_rules": json.dumps({"steps": [{"op": "eval"}]})},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    assert "不支持" in resp.get_json()["detail"]


def test_suggest_endpoint(client, tmp_path):
    csv_path = tmp_path / "销售.csv"
    csv_path.write_text(
        "城市,销售额\n北京,1200\n上海,3400\n广州,未知\n北京,1200\n",
        encoding="utf-8",
    )
    with open(csv_path, "rb") as f:
        resp = client.post(
            "/api/data-clean/suggest",
            data={"files": (f, "销售.csv")},
            content_type="multipart/form-data",
        )
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["quality"] is not None
    ops_confirm = [s["rule"]["op"] for s in body["confirm"]]
    assert "dedup" in ops_confirm          # 北京,1200 重复行
    assert any(s.get("reason") for s in body["auto"] + body["confirm"])
