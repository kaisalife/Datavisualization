// ===== 图表卡片网格 =====

// 缩略图按需挂载：每张图表 HTML 内联了 echarts（约 1.1MB），一次性给几十张
// 历史图表建 iframe 会明显拖慢首屏并吃内存。只有进入视口（外扩 300px）的卡片
// 才真正创建 iframe，滚出视口即卸载；全屏查看用的是独立的 #cvIframe，不受影响。
const _scrollRoot = document.getElementById('chatMessages');
const _observedThumbs = new Set();
const _thumbMountObserver = (typeof IntersectionObserver !== 'undefined')
  ? new IntersectionObserver(function(entries) {
      entries.forEach(entry => {
        if (entry.isIntersecting) mountChartThumb(entry.target);
        else unmountChartThumb(entry.target);
      });
    }, { root: _scrollRoot || null, rootMargin: '300px 0px' })
  : null;

function mountChartThumb(wrap) {
  if (!wrap || wrap.dataset.mounted === '1') return;
  const src = wrap.dataset.src;
  if (!src) return;
  _queueThumbMount(wrap);
}

// 多张图同时进入视口时逐张挂载（间隔 150ms）：每个图表页内联了 ~1.1MB 的
// echarts，同时解析多个 iframe 会把首屏卡住。挂载期间显示加载占位。
const _thumbMountQueue = [];
let _thumbMountBusy = false;
function _queueThumbMount(wrap) {
  if (_thumbMountQueue.indexOf(wrap) !== -1) return;
  _thumbMountQueue.push(wrap);
  _drainThumbMountQueue();
}
function _drainThumbMountQueue() {
  if (_thumbMountBusy || !_thumbMountQueue.length) return;
  const wrap = _thumbMountQueue.shift();
  // 排队期间可能已被滚出视口卸载或换成别的会话，跳过过期任务
  if (!wrap.isConnected || wrap.dataset.mounted === '1') {
    _drainThumbMountQueue();
    return;
  }
  _thumbMountBusy = true;
  _createThumbIframe(wrap);
  setTimeout(function() {
    _thumbMountBusy = false;
    _drainThumbMountQueue();
  }, 150);
}

function _createThumbIframe(wrap) {
  const src = wrap.dataset.src;
  wrap.classList.add('thumb-loading');
  const ifr = document.createElement('iframe');
  ifr.src = src;
  ifr.sandbox = 'allow-scripts allow-same-origin';
  ifr.setAttribute('tabindex', '-1');
  ifr.setAttribute('aria-hidden', 'true');
  ifr.addEventListener('load', function() {
    wrap.classList.remove('thumb-loading');
    fitChartThumb(wrap);
  });
  wrap.appendChild(ifr);
  wrap.dataset.mounted = '1';
  fitChartThumb(wrap);
}

// 图表页默认 900×500；缩略图容器较矮，直接按 1:1 放会只露出左上角。
// 按比例整体缩放并居中，用户能看到完整图形（点击卡片仍可全屏看细节）。
const THUMB_SRC_W = 900;
const THUMB_SRC_H = 500;
function fitChartThumb(wrap) {
  const ifr = wrap.querySelector('iframe');
  if (!ifr) return;
  const w = wrap.clientWidth;
  const h = wrap.clientHeight;
  if (!w || !h) return;
  const scale = Math.min(w / THUMB_SRC_W, h / THUMB_SRC_H);
  ifr.style.width = THUMB_SRC_W + 'px';
  ifr.style.height = THUMB_SRC_H + 'px';
  ifr.style.transform = 'scale(' + scale + ')';
  ifr.style.left = Math.max(0, (w - THUMB_SRC_W * scale) / 2) + 'px';
  ifr.style.top = Math.max(0, (h - THUMB_SRC_H * scale) / 2) + 'px';
}

// 全屏查看器 iframe 同样按容器适配：容器窄于 900px 时整体缩小（避免右侧被裁掉），
// 容器更宽时保持 1:1（不放大，避免模糊），居中显示。
// 注意必须在查看器可见（.show 已加上）之后调用：display:none 时容器尺寸为 0，
// 直接返回会让 iframe 退回浏览器默认的 300×150（2026-12-14 审查发现的缺陷）。
function fitChartViewer() {
  const ifr = document.getElementById('cvIframe');
  const wrap = ifr && ifr.parentElement;
  if (!ifr || !wrap) return;
  const w = wrap.clientWidth;
  const h = wrap.clientHeight;
  if (!w || !h) return;
  const scale = Math.min(1, Math.min(w / THUMB_SRC_W, h / THUMB_SRC_H));
  ifr.style.width = THUMB_SRC_W + 'px';
  ifr.style.height = THUMB_SRC_H + 'px';
  ifr.style.transform = 'scale(' + scale + ')';
  ifr.style.left = Math.max(0, (w - THUMB_SRC_W * scale) / 2) + 'px';
  ifr.style.top = Math.max(0, (h - THUMB_SRC_H * scale) / 2) + 'px';
}

// iframe 内容加载完成后再适配一次，防止加载期间容器尺寸变化
(function() {
  const cv = document.getElementById('cvIframe');
  if (cv) cv.addEventListener('load', fitChartViewer);
})();

// 窗口宽度变化时重新适配已挂载的缩略图（合并到一帧，避免每张图各算一次）
let _thumbFitScheduled = false;
window.addEventListener('resize', function() {
  if (_thumbFitScheduled) return;
  _thumbFitScheduled = true;
  requestAnimationFrame(function() {
    _thumbFitScheduled = false;
    _observedThumbs.forEach(function(w) {
      if (w.dataset.mounted === '1') fitChartThumb(w);
    });
    fitChartViewer();
  });
});

function unmountChartThumb(wrap) {
  if (!wrap || wrap.dataset.mounted !== '1') return;
  const ifr = wrap.querySelector('iframe');
  if (ifr) ifr.remove();
  wrap.dataset.mounted = '';
  wrap.classList.remove('thumb-loading');
}

function _observeThumb(wrap) {
  if (_thumbMountObserver) {
    _observedThumbs.add(wrap);
    _thumbMountObserver.observe(wrap);
  } else {
    mountChartThumb(wrap);
  }
}

function _unobserveThumbs(root) {
  if (!root) return;
  root.querySelectorAll('.chart-card-iframe[data-src]').forEach(w => {
    if (_thumbMountObserver) _thumbMountObserver.unobserve(w);
    _observedThumbs.delete(w);
  });
}

// 聊天区被整体清空时调用，避免观察器持有已脱离 DOM 的卡片
function clearAllChartThumbs() {
  _observedThumbs.forEach(w => { if (_thumbMountObserver) _thumbMountObserver.unobserve(w); });
  _observedThumbs.clear();
}

function renderChartGrid(container, items) {
  if (!container) return;
  _unobserveThumbs(container);
  if (!items || items.length === 0) { container.innerHTML = ''; return; }
  const grid = document.createElement('div');
  grid.className = 'chart-grid';
  items.forEach((item, i) => {
    const card = document.createElement('div');
    card.className = 'chart-card';
    const status = item.status || 'success';
    const badgeCls = status === 'success' ? 'badge-success' : 'badge-failed';
    const badgeTxt = status === 'success' ? '✓' : '✗';
    // chartId：后端直接给；旧消息从预览路径解析（/api/chart/<文件名>）
    if (!item.chartId && item.path) {
      const m = String(item.path).match(/\/api\/chart\/(.+)$/);
      if (m) { try { item.chartId = decodeURIComponent(m[1]); } catch (e) { item.chartId = m[1]; } }
    }
    const thumb = document.createElement('div');
    thumb.className = 'chart-card-thumb';
    if (status === 'success' && item.path) {
      const wrap = document.createElement('div');
      wrap.className = 'chart-card-iframe';
      wrap.dataset.src = item.path;
      _observeThumb(wrap);
      thumb.appendChild(wrap);
    } else {
      const fail = document.createElement('div');
      fail.className = 'chart-card-failed';
      fail.innerHTML = '<svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="var(--error)" stroke-width="1.5"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg><span>生成失败</span>';
      thumb.appendChild(fail);
    }
    const badge = document.createElement('div');
    badge.className = 'chart-card-badge ' + badgeCls;
    badge.textContent = badgeTxt;
    thumb.appendChild(badge);
    // 图表快捷操作：hover / 键盘聚焦时出现。查看走查看器；优化只跑优化 agent；
    // 导出 / 定位直接传 chartId，避免从 iframe src 反解析旧消息的路径。
    if (status === 'success' && item.chartId) {
      const actions = document.createElement('div');
      actions.className = 'chart-card-actions';
      actions.setAttribute('role', 'toolbar');
      actions.setAttribute('aria-label', '图表操作');
      const addAction = function(label, tip, fn) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'chart-action-btn';
        btn.textContent = label;
        btn.setAttribute('data-tip', tip);
        btn.setAttribute('aria-label', tip);
        btn.onclick = function(ev) {
          ev.stopPropagation();
          fn();
        };
        actions.appendChild(btn);
      };
      addAction('查看', '全屏查看图表', function() { openChartViewer(item); });
      addAction('优化', '基于这张图提出修改（标题/配色/TopN…），只跑优化 agent', function() {
        setOptimizeTarget(item.chartId, friendlyChartTitle(item));
      });
      addAction('导出', '选择文件夹导出图表 HTML', function() {
        sendToRust('exportChart', { chartId: item.chartId });
      });
      addAction('定位', '在文件夹中定位图表文件', function() {
        sendToRust('revealChart', { chartId: item.chartId });
      });
      thumb.appendChild(actions);
    }
    const info = document.createElement('div');
    info.className = 'chart-card-info';
    const typeEl = document.createElement('div');
    typeEl.className = 'chart-card-type';
    // 类型行显示中文（如「折线图 Line」），英文原码放徽章，不再重复两次同一个词
    typeEl.textContent = chartTypeLabel(item.chartType) || item.chartType || '图表';
    const tag = document.createElement('span');
    tag.className = 'chart-type-tag';
    tag.textContent = item.chartType || '';
    typeEl.appendChild(tag);
    const titleEl = document.createElement('div');
    titleEl.className = 'chart-card-title';
    titleEl.textContent = friendlyChartTitle(item);
    titleEl.title = item.title || item.path || '';
    info.appendChild(typeEl);
    info.appendChild(titleEl);
    card.appendChild(thumb);
    card.appendChild(info);
    if (status === 'success') {
      const cardLabel = '查看图表：' + friendlyChartTitle(item);
      card.tabIndex = 0;
      card.setAttribute('role', 'button');
      card.setAttribute('aria-label', cardLabel);
      card.onclick = function() { openChartViewer(item); };
      card.addEventListener('keydown', function(ev) {
        if (ev.target !== card) return;
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          openChartViewer(item);
        }
      });
    }
    grid.appendChild(card);
  });
  container.innerHTML = '';
  container.appendChild(grid);
}

// ===== 上下文卡片：需求 / 数据 / 计划 / 校验 / 产物 =====
function contextKindMeta(kind) {
  const map = {
    request: { icon: '📝', label: '需求' },
    data: { icon: '📊', label: '数据' },
    plan: { icon: '🧭', label: '计划' },
    workflow: { icon: '🔁', label: '工作流' },
    validation: { icon: '✅', label: '校验' },
    insight: { icon: '💡', label: '数据解读' },
    artifact: { icon: '📁', label: '产物' },
  };
  return map[kind] || { icon: '•', label: '信息' };
}

function renderContextCards(container, cards, options) {
  if (!container) return;
  const interactive = !options || options.interactive !== false;
  container.innerHTML = '';
  if (!cards || cards.length === 0) {
    container.style.display = 'none';
    return;
  }
  container.style.display = 'block';

  const panel = document.createElement('details');
  panel.className = 'context-panel';
  panel.open = true;

  const summary = document.createElement('summary');
  summary.className = 'context-summary';
  const errorCount = cards.filter(c => c.status === 'error').length;
  const warnCount = cards.filter(c => c.status === 'warning').length;
  let summaryText = '方案与校验 · ' + cards.length + ' 项';
  if (errorCount > 0) summaryText += ' · ' + errorCount + ' 个错误';
  else if (warnCount > 0) summaryText += ' · ' + warnCount + ' 个提示';
  summary.textContent = summaryText;
  panel.appendChild(summary);

  const grid = document.createElement('div');
  grid.className = 'context-grid';
  cards.forEach(card => {
    const el = document.createElement('div');
    el.className = 'context-card context-' + (card.status || 'info');

    const header = document.createElement('div');
    header.className = 'context-card-header';
    const dot = document.createElement('span');
    dot.className = 'context-dot';
    const meta = contextKindMeta(card.kind);
    const title = document.createElement('span');
    title.className = 'context-card-title';
    title.textContent = meta.icon + ' ' + (card.title || meta.label);
    header.appendChild(dot);
    header.appendChild(title);
    el.appendChild(header);

    if (card.text) {
      const text = document.createElement('div');
      text.className = 'context-card-text';
      text.textContent = card.text;
      el.appendChild(text);
    }
    if (card.items && card.items.length > 0) {
      const list = document.createElement('ul');
      list.className = 'context-card-items';
      card.items.slice(0, 8).forEach(item => {
        const li = document.createElement('li');
        li.textContent = item;
        list.appendChild(li);
      });
      el.appendChild(list);
    }
    if (
      interactive &&
      card.kind === 'plan' &&
      card.meta &&
      Array.isArray(card.meta.clarification) &&
      card.meta.clarification.length > 0
    ) {
      const action = document.createElement('button');
      action.type = 'button';
      action.className = 'context-action';
      action.textContent = '补充说明';
      action.setAttribute('data-tip', '恢复本次数据源，并在输入框中继续调整');
      action.addEventListener('click', () => {
        const input = document.getElementById('prompt-input');
        if (!input) return;
        if (typeof restoreLastDataSources === 'function' && restoreLastDataSources()) {
          // 已恢复文件 / 数据库 / API 三类数据源
        } else if (state.lastFiles && state.lastFiles.length > 0) {
          state.files = state.lastFiles.map(f => (typeof f === 'object' ? { ...f } : f));
          if (typeof renderFileChips === 'function') renderFileChips();
        }
        input.value = '在“' + (card.title || '刚才的图表') + '”的基础上调整：';
        if (typeof autoResize === 'function') autoResize(input);
        input.focus();
        if (input.scrollIntoView) input.scrollIntoView({ block: 'nearest' });
      });
      el.appendChild(action);
    }
    grid.appendChild(el);
  });
  panel.appendChild(grid);
  container.appendChild(panel);
}

// ===== Chart Viewer 全屏查看器 =====
function openChartViewer(item) {
  state.viewerChart = item || null;
  document.getElementById('cvTitle').textContent = friendlyChartTitle(item);
  document.getElementById('cvTitle').title = item.title || item.path || '';
  const cvIframe = document.getElementById('cvIframe');
  const nextSrc = item.path || '';
  // 同一张图重复打开时不重新加载 1MB+ 的图表页面
  if (cvIframe.getAttribute('src') !== nextSrc) cvIframe.src = nextSrc;
  document.getElementById('cvType').textContent = (chartTypeLabel(item.chartType) || item.chartType || '-');
  document.getElementById('cvStatus').innerHTML = item.status === 'success' ? '<span style="color:var(--success)">● 生成成功</span>' : '<span style="color:var(--error)">● 失败</span>';
  document.getElementById('cvFile').textContent = item.title || item.path || '-';
  document.getElementById('cvDesc').textContent = item.desc || '';
  const logsEl = document.getElementById('cvLogs');
  if (state.activeLogs.length > 0) {
    logsEl.innerHTML = '';
    // 只渲染最近一批日志，避免一次塞入几千行拖慢查看器打开速度
    const logs = state.activeLogs.slice(-LOG_DOM_MAX);
    if (state.activeLogs.length > logs.length) {
      const more = document.createElement('div');
      more.className = 'log-entry';
      more.textContent = '… 已省略前 ' + (state.activeLogs.length - logs.length) + ' 条日志';
      logsEl.appendChild(more);
    }
    logs.forEach(l => {
      const div = document.createElement('div');
      div.className = 'log-entry';
      const t = document.createElement('span'); t.className = 'log-time'; t.textContent = '';
      const m = document.createElement('span'); m.className = 'log-msg'; m.textContent = l;
      div.appendChild(t); div.appendChild(m);
      logsEl.appendChild(div);
    });
  } else {
    logsEl.textContent = '暂无日志';
  }
  document.getElementById('cvCode').textContent = item.code || '暂无代码';
  resetChartCodeEdit();
  document.getElementById('chartViewer').classList.add('show');
  // 关键：必须在 show 之后调用——display:none 时容器尺寸为 0，fit 会直接返回
  fitChartViewer();
}

function closeChartViewer() {
  document.getElementById('chartViewer').classList.remove('show');
  document.getElementById('cvIframe').src = '';
  state.viewerChart = null;
}

// ===== 代码面板编辑 + 重执行（FR-61：允许用户编辑代码并重新执行，原图保留）=====
function resetChartCodeEdit() {
  const edit = document.getElementById('cvCodeEdit');
  if (edit) edit.value = '';
  document.getElementById('cvCode').style.display = '';
  document.getElementById('cvCodeEditBtn').style.display = '';
  document.getElementById('cvCodeRerunBtn').style.display = 'none';
  document.getElementById('cvCodeCancelBtn').style.display = 'none';
}

function editChartCode() {
  const item = state.viewerChart;
  const code = item ? (item.code || '') : '';
  if (!code.trim()) {
    window.app.showToast('这张图没有可编辑的代码', 'info');
    return;
  }
  document.getElementById('cvCodeEdit').value = code;
  document.getElementById('cvCode').style.display = 'none';
  document.getElementById('cvCodeEditBtn').style.display = 'none';
  document.getElementById('cvCodeRerunBtn').style.display = '';
  document.getElementById('cvCodeCancelBtn').style.display = '';
}

function cancelChartCodeEdit() {
  document.getElementById('cvCode').style.display = '';
  document.getElementById('cvCodeEditBtn').style.display = '';
  document.getElementById('cvCodeRerunBtn').style.display = 'none';
  document.getElementById('cvCodeCancelBtn').style.display = 'none';
}

function rerunChartCode() {
  const item = state.viewerChart;
  const code = document.getElementById('cvCodeEdit').value;
  if (!item || !item.chartId) {
    window.app.showToast('这张图缺少图表 ID，无法重渲染', 'info');
    return;
  }
  if (!code.trim()) {
    window.app.showToast('编辑后的代码为空', 'info');
    return;
  }
  closeChartViewer();
  sendToRust('rerunChartCode', { chartId: item.chartId, code: code });
  window.app.showToast('重渲染任务已提交，原图保留', 'success');
}

// 查看器里的「优化」入口：关掉查看器后把当前图表设为优化目标，只跑优化 agent
function optimizeCurrentChart() {
  const item = state.viewerChart;
  if (!item || !item.chartId) {
    window.app.showToast('这张图缺少图表 ID，无法进入优化模式', 'info');
    return;
  }
  const chartId = item.chartId;
  const title = item.title || chartId;
  closeChartViewer();
  setOptimizeTarget(chartId, title);
  window.app.showToast('已进入优化模式，请描述要调整的地方', 'info');
}

function cvTab(tab, el) {
  document.querySelectorAll('.cv-tab').forEach(t => {
    t.classList.remove('active');
    t.setAttribute('aria-selected', 'false');
  });
  el.classList.add('active');
  el.setAttribute('aria-selected', 'true');
  document.querySelectorAll('.cv-panel').forEach(p => p.classList.remove('active'));
  document.getElementById('cvPanel-' + tab).classList.add('active');
}

function openChartNewTab() {
  const src = document.getElementById('cvIframe').src;
  if (src) sendToRust('openChart', { path: src });
}

function exportCurrentChart() {
  const src = document.getElementById('cvIframe').src || '';
  const m = src.match(/\/api\/chart\/(.+)$/);
  if (m && m[1]) sendToRust('exportChart', { chartId: decodeURIComponent(m[1]) });
}

// 下载当前图表对应的 series 明细 CSV（后端从资产 data_path 读取）
function downloadCurrentChartData() {
  const item = state.viewerChart;
  if (!item || !item.chartId) {
    window.app.showToast('这张图缺少图表 ID，无法下载明细', 'info');
    return;
  }
  const filename = _dpSafeFilename(item.title || item.chartId, '.csv');
  downloadDataExport('/api/chart-data/' + encodeURIComponent(item.chartId), filename);
}

function revealChartInFolder() {
  const src = document.getElementById('cvIframe').src || '';
  const m = src.match(/\/api\/chart\/(.+)$/);
  if (m && m[1]) sendToRust('revealChart', { chartId: decodeURIComponent(m[1]) });
}
