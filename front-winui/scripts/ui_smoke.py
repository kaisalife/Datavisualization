"""前端界面冒烟：经 CDP 依次截图欢迎页 / 设置 / 会话 / 查看器。

前置条件：
1. 后端已运行（.venv\\Scripts\\python.exe app.py，/api/health 可访问）；
2. 前端以远程调试端口启动：
   $env:BACKEND_URL="http://127.0.0.1:5000"
   $env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--remote-debugging-port=9222"
   .\\dist\\release\\frontend\\datavisual-winui.exe
3. 依赖 websocket-client（.venv 已装）。

用法（项目根目录）：
    .venv\\Scripts\\python.exe front-winui\\scripts\\ui_smoke.py [--out DIR] [--theme light|dark|system]

--theme 先切换界面主题再截图（dark/light 经 setUiTheme，system 保持当前）。

注意：不要用 CDP 设备模拟改宽度来验证窄屏（会干扰 iframe 内部尺寸），
缩放真实窗口用系统 API。

改前端资源后必须重新 `cargo build --target x86_64-pc-windows-gnu`
（app.html/css/js 是 include_str! 编译进二进制），再跑本脚本核对界面。
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import urllib.request
from pathlib import Path

import websocket

CDP = "http://127.0.0.1:9222/json"


def _target() -> dict:
    data = json.load(urllib.request.urlopen(CDP))
    for t in data:
        if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
            return t
    raise RuntimeError("没有可用的 CDP page 目标；前端需带 --remote-debugging-port=9222 启动")


class Session:
    def __init__(self) -> None:
        self.ws = websocket.create_connection(_target()["webSocketDebuggerUrl"], timeout=30)
        self._id = 0

    def call(self, method: str, **params):
        self._id += 1
        self.ws.send(json.dumps({"id": self._id, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self._id:
                return msg.get("result", {})

    def js(self, expr: str):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True, userGesture=True)
        res = r.get("result", {})
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS 执行失败: {json.dumps(res['exceptionDetails'], ensure_ascii=False)[:300]}")
        return res.get("value")

    def shot(self, out: Path, name: str) -> Path:
        time.sleep(0.9)
        data = self.call("Page.captureScreenshot", format="png")["data"]
        p = out / f"{name}.png"
        p.write_bytes(base64.b64decode(data))
        return p


def _run_axe(s: Session, args, out: Path) -> None:
    """在当前页面状态注入并运行 axe，结果精简后落盘。"""
    axe_src = (Path(__file__).resolve().parent / "vendor" / "axe.min.js").read_text(encoding="utf-8")
    if s.js("(typeof window.axe) === 'object'") is not True:
        s.call("Runtime.evaluate", expression=axe_src, returnByValue=False)
    s.js(
        "window.__axeResult = undefined;"
        "window.axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa']}})"
        ".then(function(r){window.__axeResult={passes:r.passes.length,"
        "violations:r.violations.map(function(v){return{id:v.id,impact:v.impact,help:v.help,nodes:v.nodes.length}})}})"
        ".catch(function(e){window.__axeResult={error:String(e)}});"
    )
    value = None
    for _ in range(60):
        time.sleep(0.5)
        value = s.js("window.__axeResult")
        if value:
            break
    if not value:
        print("axe scan timed out")
        return
    if "error" in value:
        print("axe error:", value["error"])
        return
    path = out / f"axe_{args.theme if args.theme != 'system' else 'system'}.json"
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    print("axe report ->", path)
    for v in value.get("violations", []):
        print(f"  [{v.get('impact')}] {v.get('id')}: {v.get('help')} (x{v.get('nodes')})")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[3] / "runtime" / "ui_smoke"))
    ap.add_argument("--theme", choices=["system", "light", "dark"], default="system",
                    help="截图前切换界面主题；dark/light 各跑一次可得到双主题八屏")
    ap.add_argument("--perf", action="store_true",
                    help="运行性能基线测量（列表渲染/搜索过滤/会话打开），结果写 perf_baseline.json")
    ap.add_argument("--axe", action="store_true",
                    help="截图后注入 axe-core 跑无障碍扫描，报告写 axe_<theme>.json（回归基线，只防新增）")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    s = Session()
    # 跳过首次引导（可重复观看不影响），确保欢迎页可见
    s.js("finishOnboarding(); 1")
    if args.theme != "system":
        s.js(f"setUiTheme('{args.theme}'); 1")
        time.sleep(0.4)

    if args.perf:
        perf = s.js("""
          (() => {
            const out = {};
            // 1) 300 条会话的全量渲染耗时
            const fake = [];
            for (let i = 0; i < 300; i++) {
              fake.push({ id: 'fake' + i, prompt: '性能基线测试对话 ' + i + '：分析示例销售数据并生成月度趋势图表', status: 'success', createdAt: '2026-11-' + String(1 + i % 28).padStart(2, '0') + 'T10:00:00' });
            }
            const real = state.conversations;
            state.conversations = fake;
            let t0 = performance.now();
            renderConversations('');
            out.render_300_ms = Math.round((performance.now() - t0) * 100) / 100;
            // 2) 300 条 + 搜索过滤的渲染耗时
            t0 = performance.now();
            renderConversations('性能基线');
            out.filter_300_ms = Math.round((performance.now() - t0) * 100) / 100;
            state.conversations = real;
            renderConversations('');
            // 3) 恢复真实列表后的单次渲染（对照组）
            t0 = performance.now();
            renderConversations('');
            out.render_real_ms = Math.round((performance.now() - t0) * 100) / 100;
            return out;
          })()
        """)
        perf_path = out / "perf_baseline.json"
        perf_path.write_text(json.dumps(perf, ensure_ascii=False, indent=2), encoding="utf-8")
        print("perf:", json.dumps(perf, ensure_ascii=False))
        print("perf baseline ->", perf_path)

    # axe 在欢迎页状态跑（DOM 简单、无跨域 iframe；会话页的缩略图 iframe 会让
    # axe 的 frame 测量长时间等待）。先回到欢迎页再扫。
    if args.axe:
        s.js("if (typeof clearMessages === 'function') clearMessages(); 1")
        time.sleep(0.5)
        _run_axe(s, args, out)

    results = [s.shot(out, "1_welcome")]

    s.js("openSettings(); 1")
    time.sleep(1.2)
    results.append(s.shot(out, "2_settings"))
    s.js("closeSettings(); 1")

    opened = s.js("(()=>{const r=document.querySelector('#convList [data-action=open]'); if(r) r.click(); return !!r;})()")
    time.sleep(3.5)
    if opened:
        results.append(s.shot(out, "3_chat"))
        s.js("(()=>{const c=document.querySelector('.chart-card'); if(c) c.click(); return 1;})()")
        time.sleep(2.0)
        results.append(s.shot(out, "4_viewer"))
        s.js("closeChartViewer(); 1")
        # 执行轨迹时间线（恢复历史不订阅 trace，有节点才截）
        has_trace = s.js("(()=>{const t=document.querySelector('.trace-toggle'); if(!t) return false; t.click(); return !!document.querySelector('.trace-timeline .trace-node');})()")
        if has_trace:
            results.append(s.shot(out, "5_trace"))

    for p in results:
        print(p)

    if args.axe:
        axe_path = out / f"axe_{args.theme if args.theme != 'system' else 'system'}.json"
        if axe_path.exists():
            data = json.loads(axe_path.read_text(encoding="utf-8")) or {}
            print("axe report (welcome state) ->", axe_path)
            for v in data.get("violations", []):
                print(f"  [{v.get('impact')}] {v.get('id')}: {v.get('help')} (x{v.get('nodes')})")

    print("done: 对比上一轮截图检查布局/颜色/滚动条回归")
    return 0

    print("done: 对比上一轮截图检查布局/颜色/滚动条回归")
    return 0


if __name__ == "__main__":
    sys.exit(main())
