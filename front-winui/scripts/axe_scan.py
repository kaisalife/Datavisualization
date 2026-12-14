"""axe-core 无障碍扫描（独立于 ui_smoke 的截图流程）。

为什么独立：axe.run 对页面里的跨域 iframe（缩略图/查看器）的 frame 测量
可能长时间等待；放在长连接的截图序列里会互相干扰。本脚本每次新建
WebSocket 连接、跑完即关。

用法（项目根目录，前端需带 --remote-debugging-port=9222 启动）：
    .venv\\Scripts\\python.exe front-winui\\scripts\\axe_scan.py --theme light --state welcome
    .venv\\Scripts\\python.exe front-winui\\scripts\\axe_scan.py --theme dark --state chat

输出 runtime/axe_scan/axe_<theme>_<state>.json（精简报告），并打印违规清单。
报告作为回归基线：只防新增违规，存量按需处理。
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

import websocket

CDP = "http://127.0.0.1:9222/json"
ROOT = Path(__file__).resolve().parents[2]
AXE_SRC = ROOT / "front-winui" / "scripts" / "vendor" / "axe.min.js"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--theme", choices=["system", "light", "dark"], default="system")
    ap.add_argument("--state", choices=["welcome", "chat"], default="welcome",
                    help="welcome=回到欢迎页（无 iframe）；chat=打开第一条会话（含缩略图 iframe，偶发挂起可重试）")
    ap.add_argument("--out", default=str(ROOT / "runtime" / "axe_scan"))
    args = ap.parse_args()

    data = json.load(urllib.request.urlopen(CDP))
    target = next(t for t in data if t.get("type") == "page" and t.get("webSocketDebuggerUrl"))
    ws = websocket.create_connection(target["webSocketDebuggerUrl"], timeout=60)
    mid = [0]

    def call(method, **params):
        mid[0] += 1
        ws.send(json.dumps({"id": mid[0], "method": method, "params": params}))
        while True:
            m = json.loads(ws.recv())
            if m.get("id") == mid[0]:
                return m.get("result", {})

    def js(expr):
        r = call("Runtime.evaluate", expression=expr, returnByValue=True)
        res = r.get("result", {})
        if "exceptionDetails" in res:
            return {"__error__": res["exceptionDetails"].get("exception", {}).get("description", "")[:300]}
        return res.get("value")

    js("finishOnboarding(); 1")
    if args.theme != "system":
        js(f"setUiTheme('{args.theme}'); 1")
        time.sleep(0.4)
    if args.state == "chat":
        js("if (typeof clearMessages === 'function') clearMessages(); 1")
        time.sleep(0.5)
        js("(()=>{const r=document.querySelector('#convList [data-action=open]'); if(r) r.click(); return !!r;})()")
        time.sleep(3.5)
    else:
        js("if (typeof clearMessages === 'function') clearMessages(); 1")
        time.sleep(0.5)

    if js("(typeof window.axe) === 'object'") is not True:
        call("Runtime.evaluate", expression=AXE_SRC.read_text(encoding="utf-8"), returnByValue=False)
        time.sleep(0.5)

    js(
        "window.__axeResult = undefined;"
        "window.axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa']}})"
        ".then(function(r){window.__axeResult={passes:r.passes.length,"
        "violations:r.violations.map(function(v){return{id:v.id,impact:v.impact,help:v.help,nodes:v.nodes.length,"
        "targets:v.nodes.slice(0,6).map(function(n){return (n.target||[]).join('>')})}})}})"
        ".catch(function(e){window.__axeResult={error:String(e)}});"
    )
    value = None
    for _ in range(60):
        time.sleep(0.5)
        value = js("window.__axeResult")
        if value:
            break
    ws.close()

    if not value:
        print("axe scan timed out（chat 状态含跨域 iframe，偶发挂起可重试或改 --state welcome）")
        return 1
    if "error" in value:
        print("axe error:", value["error"])
        return 1

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"axe_{args.theme}_{args.state}.json"
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"passes={value.get('passes')}  report -> {path}")
    for v in value.get("violations", []):
        print(f"  [{v.get('impact')}] {v.get('id')}: {v.get('help')} (x{v.get('nodes')})")
        for t in v.get("targets", []):
            print(f"      {t}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
