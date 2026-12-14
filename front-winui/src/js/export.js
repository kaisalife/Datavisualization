// ===== 图表导出（批次 3）：PNG 单张 / DOCX 报告 =====
// 取图通道：图表页注入了 dvs-export-hook（chart_asset_inliner）。应用页是
// data: 来源，WebView2 下父→子 iframe 的 postMessage 不可达，因此 iframe
// 加载图表页时带 ?dvs-export=<token>，页面自动取图并 fetch 回同源后端
// /api/export/collect；这里轮询取回（CORS 已全局放开）。
// 图片落盘与 DOCX 组装都由 Rust 完成（saveExportImages / exportReport）。

window.app = window.app || {};

window.app._dvsCaptureChart = function (chartId) {
  return new Promise(function (resolve) {
    const backend = (state.backendUrl || 'http://127.0.0.1:5000').replace(/\/$/, '');
    const token = 'cap' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
    const ifr = document.createElement('iframe');
    ifr.style.cssText = 'position:fixed;left:-99999px;top:0;width:940px;height:540px;visibility:hidden;';
    ifr.setAttribute('aria-hidden', 'true');
    ifr.sandbox = 'allow-scripts allow-same-origin';
    let done = false;
    const finish = function (result) {
      if (done) return;
      done = true;
      try { ifr.remove(); } catch (e) { /* 已移除 */ }
      resolve(result);
    };
    const poll = function () {
      if (done) return;
      fetch(backend + '/api/export/collect?token=' + token).then(r => {
        if (done) return;
        if (r.status === 200) {
          r.json().then(payload => {
            const images = payload && Array.isArray(payload.images) ? payload.images : [];
            if (payload && payload.error) {
              window.app.showToast(payload.error, 'error');
              finish(null);
            } else if (images.length) {
              finish(images[0]);
            } else {
              finish(null);
            }
          }).catch(() => finish(null));
          return;
        }
        if (Date.now() > deadline) { finish(null); return; }
        setTimeout(poll, 400);
      }).catch(() => {
        if (Date.now() > deadline) { finish(null); return; }
        setTimeout(poll, 600);
      });
    };
    const deadline = Date.now() + 20000;
    setTimeout(poll, 800);
    setTimeout(function () { finish(null); }, 21000);
    ifr.src = backend + '/api/chart/' + encodeURIComponent(chartId) + '?dvs-export=' + token;
    document.body.appendChild(ifr);
  });
};

// 单张导出 PNG（查看器工具栏）
window.app.exportChartPng = async function (chartId, title) {
  const id = chartId || (state.viewerChart && state.viewerChart.chartId);
  if (!id) { window.app.showToast('未找到要导出的图表', 'error'); return; }
  const name = title || (state.viewerChart && state.viewerChart.title) || id;
  window.app.showToast('正在生成图片…', 'info');
  const shot = await window.app._dvsCaptureChart(id);
  if (!shot || !shot.dataURL) {
    window.app.showToast('取图失败：图表页未响应（可能是旧版本图表）', 'error');
    return;
  }
  sendToRust('saveExportImages', {
    files: [{ name: name, dataUrl: shot.dataURL }],
  });
};

// 批量报告 DOCX（资产页签批量操作）
window.app.exportReportDocx = async function (chartIds, title) {
  const ids = (chartIds || []).filter(Boolean).slice(0, 20);
  if (!ids.length) { window.app.showToast('请先选择要进报告的图表', 'error'); return; }
  const items = state.assets || [];
  window.app.showToast('正在生成图片 0/' + ids.length + '…', 'info');
  const charts = [];
  for (let i = 0; i < ids.length; i++) {
    const id = ids[i];
    const meta = items.find(it => it && it.chart_id === id) || {};
    window.app.showToast('正在生成图片 ' + (i + 1) + '/' + ids.length + '…', 'info');
    const shot = await window.app._dvsCaptureChart(id);
    if (!shot || !shot.dataURL) {
      window.app.showToast('「' + (meta.title || id) + '」取图失败，已跳过', 'warning');
      continue;
    }
    charts.push({
      chart_id: id,
      title: meta.title || id,
      chart_type: meta.chart_type || '',
      contract_text: meta.contract_text || '',
      facts: Array.isArray(meta.facts) ? meta.facts : [],
      verified: !!meta.verified,
      data_url: shot.dataURL,
    });
  }
  if (!charts.length) {
    window.app.showToast('没有成功取到任何图片，报告未生成', 'error');
    return;
  }
  sendToRust('exportReport', { title: title || '数据图表报告', charts: charts });
};

// 资产页签批量入口：从当前选中的资产生成报告
window.app.exportReportFromSelection = function () {
  const ids = (state.selectedAssetIds || []).slice(0, 20);
  if (!ids.length) { window.app.showToast('请先选择要进报告的图表', 'error'); return; }
  window.app.exportReportDocx(ids);
};

// 查看器工具栏入口
window.app.exportCurrentChartPng = function () {
  const viewer = state.viewerChart || {};
  window.app.exportChartPng(viewer.chart_id, viewer.title);
};

console.log('[export.js] loaded');
