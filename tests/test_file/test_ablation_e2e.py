"""消融实验（真实模型）——2×2 因子对照：RAG 检索 × 技能层注入。

对照开题报告理论意义的承诺（"验证 RAG 对提升可视化生成准确性的有效性"）
与技能层设计的贡献：同一场景在 4 种配置下真机运行，量化各组件对图表类型
匹配、生成质量（特征满足度）、token 成本与耗时的影响。每 cell 指标追加
落盘 runtime/ablation/results.jsonl；汇总分析见 docs/消融实验报告_*.md。
场景口径（fixture / 话术 / 基准数字）与 tests/test_file/test_industry_e2e.py
完全一致，保证消融差异只来自被消融组件。

默认测试集排除 needs_llm；显式运行（20 cells，约 35-40 分钟）：

    .venv/Scripts/python.exe -m pytest tests/test_file/test_ablation_e2e.py \
        -o addopts="" -m "needs_llm and integration" -q

配置矩阵（2×2 因子 + 消融衍生的按需档，scenario-major 交错执行以平衡模型漂移）：

- full      ：RAG + 技能（生产配置）
- no_rag    ：RAG 检索关闭——get_default_retriever 返回 None，
             生成 prompt 不注入任何参考文档
- no_skill  ：技能层关闭——规划技能索引、生成阶段 context_for_plan 正文、
             load_skill 工具全部失效
- none      ：两者皆无
- on_demand ：CHART_RAG_MODE=on_demand——首轮生成不检索（省 token），
             进入 debug 轮次才检索注入（消融 §4.2 结论的工程化，
             2026-10-31 起已是生产默认；其余对照档显式钉死 always）

注意：本套件是实验测量而非回归门禁——cell 内只做结构性断言（流水线完成、
指标落盘）；类型是否选对、特征是否满足是实验结论，由报告汇总分析。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# 先导入 service（规避 service ↔ agent 循环导入），再导入 pyecharts 工具
from service.data_ingestion import DataSource, ingest
from service.pipeline.agent_pipeline import run_agent_pipeline
from service.monitoring.trace_store import trace_store

pytestmark = [pytest.mark.needs_llm, pytest.mark.integration]

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_RESULTS_PATH = _PROJECT_ROOT / "runtime" / "ablation" / "results.jsonl"

# ---------------------------------------------------------------------------
# 场景定义（fixture / 话术 / 基准数字与 test_industry_e2e.py 一致）
# ---------------------------------------------------------------------------

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "industry"

_SCENARIOS: dict[str, dict[str, str]] = {
    "pareto": {
        "fixture": str(_FIXTURES / "pareto_quality" / "defect_log.csv"),
        "dataset": "SMT不良判定记录",
        "prompt": "帮我分析这两周SMT产线的不良集中在哪些项目，做一个主次因素排列图",
    },
    "spc": {
        "fixture": str(_FIXTURES / "spc_stability" / "coating_thickness.csv"),
        "dataset": "极片涂布面密度",
        "prompt": "涂布一线的极片面密度这一个月稳不稳定？有没有超出控制限的点，帮我做个控制图看看",
    },
    "china_map": {
        "fixture": str(_FIXTURES / "china_map" / "各省销售.csv"),
        "dataset": "各省销售",
        "prompt": "画一张中国地图，展示各省份销售额分布",
    },
    "wordcloud": {
        "fixture": str(_FIXTURES / "keyword_wordcloud" / "工单关键词.csv"),
        "dataset": "工单关键词",
        "prompt": "用词云展示这批工单的高频关键词",
    },
}

_CONFIG_ORDER = ["full", "no_rag", "no_skill", "none", "on_demand"]
_CELLS = [(s, c) for s in _SCENARIOS for c in _CONFIG_ORDER]

# ---------------------------------------------------------------------------
# 消融开关
# ---------------------------------------------------------------------------


class _NullSkillRegistry:
    """消融用空技能注册表：索引为空、按 plan 选不出任何正文。"""

    def index_text(self) -> str:
        return ""

    def context_for_plan(self, **_: Any) -> str:
        return ""

    def get(self, name: str):
        return None

    def select(self, **_: Any):
        return []

    def skills(self):
        return []

    def is_user_skill(self, name: str) -> bool:
        return False

    def overrides_builtin(self, name: str) -> bool:
        return False


def _apply_config(monkeypatch: pytest.MonkeyPatch, config: str) -> None:
    """按 cell 配置关闭 RAG / 技能层。

    技能注入点共 4 处，全部覆盖：
    - service.pipeline.agent_plan_stage   规划主路径的技能索引（模块级绑定）
    - service.pipeline.chart_generator    生成阶段 context_for_plan（模块级绑定）
    - service.skills 包属性                覆盖延迟导入（旧规划回退路径、
                                          plan_recipe_tools、LoadSkillTool）
    """
    if config in ("no_rag", "none"):
        monkeypatch.setattr("RAG.RAG_main.get_default_retriever", lambda: None)
    if config == "on_demand":
        monkeypatch.setenv("CHART_RAG_MODE", "on_demand")
    else:
        # 对照组语义钉死为 always（2026-10-31 起生产默认已是 on_demand，
        # 不钉住的话 full/no_rag/no_skill/none 的历史数据口径会漂移）
        monkeypatch.setenv("CHART_RAG_MODE", "always")
    if config in ("no_skill", "none"):
        null = _NullSkillRegistry()
        monkeypatch.setattr("service.skills.get_skill_registry", lambda: null)
        import service.pipeline.agent_plan_stage as plan_stage

        monkeypatch.setattr(plan_stage, "get_skill_registry", lambda: null)
        import service.pipeline.chart_generator as chart_generator

        monkeypatch.setattr(chart_generator, "get_skill_registry", lambda: null)


# ---------------------------------------------------------------------------
# 重放与特征检查（与 test_industry_e2e.py 同口径）
# ---------------------------------------------------------------------------


def _opts_dict(node) -> dict:
    if isinstance(node, dict):
        return node
    raw = getattr(node, "opts", None)
    return raw if isinstance(raw, dict) else {}


def _series_nodes(opts: dict) -> list[dict]:
    return [node for node in opts.get("series", []) if _opts_dict(node)]


def _series_values(series: dict) -> list[float]:
    values = []
    for item in series.get("data", []):
        if isinstance(item, bool):
            continue
        if isinstance(item, (int, float)):
            values.append(float(item))
        elif isinstance(item, (list, tuple)) and len(item) >= 2 and item[-1] is not None:
            values.append(float(item[-1]))
        elif isinstance(item, dict) and isinstance(item.get("value"), (int, float)):
            values.append(float(item["value"]))
    return values


def _replay_chart_options(code_files: list[Path], tmp_path: Path, tag: str) -> list[dict]:
    """重放 success 代码，返回每个可执行代码产出的 chart.options。"""
    options: list[dict] = []
    for index, code_file in enumerate(code_files):
        os.environ["CHART_OUTPUT_DIR"] = str(tmp_path)
        os.environ["CHART_OUTPUT_NAME"] = f"{tag}_{index}.html"
        ns: dict = {"__name__": f"{tag}_{index}", "__file__": str(code_file)}
        code_text = code_file.read_text(encoding="utf-8")
        exec(compile(code_text, str(code_file), "exec"), ns)
        chart_obj = ns.get("chart") or next(
            (
                value
                for value in ns.values()
                if hasattr(value, "options") and hasattr(value, "render")
                and not hasattr(value, "__path__")
            ),
            None,
        )
        if chart_obj is not None:
            options.append(chart_obj.options)
    return options


def _check_pareto(all_options: list[dict], _htmls: list[str]) -> dict[str, bool]:
    checks: dict[str, bool] = {}
    bars = [s for opts in all_options for s in _series_nodes(opts) if str(_opts_dict(s).get("type")) == "bar"]
    lines = [s for opts in all_options for s in _series_nodes(opts) if str(_opts_dict(s).get("type")) == "line"]
    checks["family_bar_line"] = bool(bars) and bool(lines)
    bar_values = _series_values(bars[0]) if bars else []
    checks["n_categories_11"] = len(bar_values) == 11
    checks["sum_102"] = bool(bar_values) and abs(sum(bar_values) - 102) <= 0.5
    checks["bar_desc"] = bool(bar_values) and bar_values == sorted(bar_values, reverse=True)
    if bars:
        opts_with_bar = next(
            o for o in all_options
            if any(str(_opts_dict(s).get("type")) == "bar" for s in _series_nodes(o))
        )
        y_axes = opts_with_bar.get("yAxis")
        y_list = y_axes if isinstance(y_axes, list) else [y_axes]
        checks["dual_axis"] = len([a for a in y_list if a]) >= 2
    ml = _opts_dict((lines[0] if lines else {}).get("markLine")) or {}
    texts = " ".join(
        " ".join(str(v) for v in (_opts_dict(d) or {}).values() if v not in (None, ""))
        for d in (ml.get("data") or [])
    )
    checks["markline_80"] = bool(texts) and "80" in texts
    return checks


def _check_spc(all_options: list[dict], _htmls: list[str]) -> dict[str, bool]:
    checks: dict[str, bool] = {}
    lines = [
        s for opts in all_options for s in _series_nodes(opts)
        if str(_opts_dict(s).get("type")) in ("line", "area")
    ]
    checks["family_control"] = bool(lines)
    if lines:
        s = _opts_dict(lines[0])
        ml = _opts_dict(s.get("markLine")) or {}
        limits = []
        for item in ml.get("data") or []:
            raw = _opts_dict(item)
            value = raw.get("yAxis", raw.get("y"))
            if isinstance(value, (int, float)):
                limits.append(float(value))
        checks["markline_ge3"] = len(limits) >= 3
        checks["limits_match"] = (
            any(abs(v - 20.0403) <= 0.06 for v in limits)
            and any(abs(v - 20.1705) <= 0.06 for v in limits)
            and any(abs(v - 19.9102) <= 0.06 for v in limits)
        )
        mp = _opts_dict(s.get("markPoint")) or {}
        points = [i for i in (mp.get("data") or []) if _opts_dict(i)]
        checks["markpoint_overlimit"] = len(points) >= 2
        checks["n_points_29"] = len(_series_values(s)) == 29
    return checks


def _check_china_map(all_options: list[dict], htmls: list[str]) -> dict[str, bool]:
    checks: dict[str, bool] = {}
    maps = [s for opts in all_options for s in _series_nodes(opts) if str(_opts_dict(s).get("type")) == "map"]
    checks["family_map"] = bool(maps)
    if maps:
        s = _opts_dict(maps[0])
        checks["maptype_china"] = str(s.get("map")) == "china"
        data = [i for i in (s.get("data") or []) if isinstance(i, dict)]
        names = [str(i.get("name") or "") for i in data]
        checks["region_short"] = bool(names) and not any(
            n.endswith(("省", "市", "自治区", "特别行政区")) for n in names
        )
        checks["no_overseas"] = "海外订单" not in names
        values = {str(i.get("name")): float(i.get("value") or 0) for i in data if i.get("value") is not None}
        checks["value_fidelity"] = abs(values.get("广东", -1) - 1850.6) <= 0.5
        vm_raw = all_options[0].get("visualMap") if all_options else None
        vm_node = vm_raw[0] if isinstance(vm_raw, list) else vm_raw
        vm = _opts_dict(vm_node)
        checks["visualmap_range"] = vm.get("min") is not None and vm.get("max") is not None
        vmax = vm.get("max")
        checks["vm_follows_data"] = isinstance(vmax, (int, float)) and float(vmax) >= 1840.0
    checks["no_cdn"] = bool(htmls) and all("assets.pyecharts.org" not in h for h in htmls)
    checks["registermap_inline"] = any("registerMap" in h for h in htmls)
    return checks


def _check_wordcloud(all_options: list[dict], htmls: list[str]) -> dict[str, bool]:
    checks: dict[str, bool] = {}
    wcs = [
        s for opts in all_options for s in _series_nodes(opts)
        if str(_opts_dict(s).get("type")).lower() == "wordcloud"
    ]
    checks["family_wordcloud"] = bool(wcs)
    if wcs:
        s = _opts_dict(wcs[0])
        sr = [float(v) for v in (s.get("sizeRange") or []) if isinstance(v, (int, float))]
        checks["size_range_valid"] = len(sr) == 2 and sr[1] > sr[0]
        checks["size_upper_72"] = len(sr) == 2 and sr[1] == 72.0
        freq: dict[str, float] = {}
        for item in s.get("data") or []:
            if isinstance(item, dict):
                freq[str(item.get("name"))] = float(item.get("value") or 0)
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                freq[str(item[0])] = float(item[1] or 0)
        checks["zero_freq_filtered"] = bool(freq) and "系统故障" not in freq
        checks["fidelity_456"] = abs(freq.get("退款慢", -1) - 456.0) <= 0.01
        checks["fidelity_8"] = abs(freq.get("说明书不清", -1) - 8.0) <= 0.01
        checks["all_positive"] = bool(freq) and all(v > 0 for v in freq.values())
    checks["no_cdn"] = bool(htmls) and all("assets.pyecharts.org" not in h for h in htmls)
    return checks


_FEATURE_FUNCS = {
    "pareto": _check_pareto,
    "spc": _check_spc,
    "china_map": _check_china_map,
    "wordcloud": _check_wordcloud,
}


def _family_match(scenario_key: str, final_types: list[str]) -> bool:
    """plan 类型级家族命中（口径与 test_industry_e2e.py 一致）。

    帕累托的"双轴+累计占比线"本质由 feature_checks.family_bar_line 在
    options 层度量；plan 可能只提交单一 Bar 类型（线系列以 overlap 形式
    出现在同一图里），类型级只要求落在 {bar, line} 家族内。
    """
    lowered = {str(t).lower() for t in final_types}
    if scenario_key == "pareto":
        return bool(lowered & {"bar", "line"})
    if scenario_key == "spc":
        return bool(lowered & {"line", "area"})
    if scenario_key == "china_map":
        return "map" in lowered
    return "wordcloud" in lowered  # wordcloud


# ---------------------------------------------------------------------------
# cell 执行与指标采集
# ---------------------------------------------------------------------------


async def _run_cell(
    real_agent,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    config: str,
    scenario_key: str,
) -> dict:
    scenario = _SCENARIOS[scenario_key]
    _apply_config(monkeypatch, config)

    profile = await ingest(
        DataSource(kind="file", path=scenario["fixture"], name=scenario["dataset"])
    )
    model_ = SimpleNamespace(
        user_prompt=scenario["prompt"],
        file_paths=[scenario["fixture"]],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )
    task_id = f"ablation_{config}_{scenario_key}"
    started = time.perf_counter()
    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=task_id, max_iterations=18
    )
    duration = time.perf_counter() - started

    planned_types: list[str] = []
    plans_file = tmp_path / "all_plans.json"
    if plans_file.exists():
        try:
            planned_types = [
                str(p.get("chart_type", ""))
                for p in (json.loads(plans_file.read_text(encoding="utf-8")).get("plans") or [])
            ]
        except Exception:
            pass

    charts = result.get("successful_charts") or []
    final_types = [str((c.get("plan") or {}).get("chart_type", "")) for c in charts]
    success_files = list(tmp_path.glob("**/code/*_success.py"))
    failed_files = list(tmp_path.glob("**/code/*_failed.py")) + list(
        tmp_path.glob("**/code/*_rejected.py")
    )

    # 特征检查：重放成功代码 + 读产物 HTML；无法重放时特征置空（计 None）
    htmls: list[str] = []
    for chart in charts:
        path = chart.get("chart_path")
        if path and Path(path).exists():
            try:
                htmls.append(Path(path).read_text(encoding="utf-8"))
            except Exception:
                pass
    feature_checks: dict[str, bool] | None = None
    feature_error = ""
    n_replayed = 0
    try:
        if success_files:
            all_options = _replay_chart_options(success_files, tmp_path, f"ablation_{scenario_key}")
            n_replayed = len(all_options)
            if all_options:
                feature_checks = _FEATURE_FUNCS[scenario_key](all_options, htmls)
    except Exception as exc:  # 重放失败不掩盖 cell 本身的结果
        feature_checks = None
        feature_error = f"{type(exc).__name__}: {exc}"

    tok = trace_store.get_tokens(task_id) or {}
    record = {
        "scenario": scenario_key,
        "config": config,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "model": os.getenv("MODEL_NAME", ""),
        "planned_types": planned_types,
        "final_types": final_types,
        "type_family_match": _family_match(scenario_key, final_types),
        "success": bool(charts),
        "first_attempt_success": bool(success_files) and not failed_files,
        "n_success_files": len(success_files),
        "n_failed_files": len(failed_files),
        "feature_checks": feature_checks,
        "feature_error": feature_error,
        "n_replayed_options": n_replayed,
        "feature_score": (
            round(sum(feature_checks.values()) / len(feature_checks), 3)
            if feature_checks
            else None
        ),
        "tokens": {
            "prompt": tok.get("total_prompt_tokens", 0),
            "completion": tok.get("total_completion_tokens", 0),
            "total": tok.get("total_tokens", 0),
            "calls": tok.get("call_count", 0),
        },
        "duration_s": round(duration, 1),
    }
    _RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _RESULTS_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


@pytest.mark.parametrize("scenario_key,config", _CELLS, ids=[f"{s}-{c}" for s, c in _CELLS])
async def test_ablation_cell(
    real_agent,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario_key: str,
    config: str,
):
    record = await _run_cell(real_agent, monkeypatch, tmp_path, config, scenario_key)

    # 结构性断言（非质量门禁）：流水线完成、规划有产出、指标已落盘。
    # 类型匹配/特征满足度是消融实验的测量对象，由报告汇总，不在此断言。
    assert record["planned_types"], f"cell 无 plan 产出: {record}"
    assert record["tokens"]["calls"] >= 0
    assert record["duration_s"] > 0
    assert _RESULTS_PATH.exists()
