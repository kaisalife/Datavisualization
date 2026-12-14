// ===== 数据预览与导出 =====

// 输入框旁的「预览数据」入口：支持本地文件、数据库与 API 数据源
function requestDataPreview() {
  if (state.isGenerating) {
    window.app.showToast('正在生成图表，请完成后再预览数据', 'info');
    return;
  }
  const files = state.files.filter(f => typeof f === 'string');
  const dbConfig = state.selectedDb || null;
  const apiConfig = state.apiConfig || null;
  if (!files.length && !dbConfig && !apiConfig) {
    _warnMissingDataSource();
    return;
  }
  const hintInput = document.getElementById('prompt-input');
  const hint = hintInput ? hintInput.value.trim() : '';
  window.app.showToast('正在解析数据，图片/PDF 可能需要几十秒...', 'info');
  sendToRust('previewData', {
    files: files,
    hint: hint,
    multiTable: !!state.multiTable,
    dbConfig: dbConfig,
    apiConfig: apiConfig,
  });
}

function closeDataPreview() {
  const modal = document.getElementById('dataPreviewModal');
  const wasOpen = !!(modal && modal.classList.contains('show'));
  if (modal) modal.classList.remove('show');
  if (wasOpen) restoreOverlayFocus();
}

function downloadDataExport(url, filename) {
  if (!url) {
    window.app.showToast('没有可下载的数据', 'info');
    return;
  }
  sendToRust('downloadDataExport', { url: url, filename: filename || 'export.csv' });
}

const DP_MAX_PREVIEW_ROWS = 200;

function _dpPreviewTable(profile) {
  const schema = Array.isArray(profile.schema) ? profile.schema : [];
  const rows = Array.isArray(profile.preview) ? profile.preview : [];
  let columns = schema.map(c => c.name);
  if (!columns.length && rows.length) columns = Object.keys(rows[0]);
  if (!columns.length) return '<div class="dp-muted">暂无预览数据</div>';

  // 预览表可能很大，限制渲染行数，避免一次插入上万行 DOM 卡住界面
  const shown = rows.slice(0, DP_MAX_PREVIEW_ROWS);
  const head = '<tr>' + columns.map(c => '<th>' + escHtml(c) + '</th>').join('') + '</tr>';
  const body = shown.map(row => {
    return '<tr>' + columns.map(c => {
      const value = row && Object.prototype.hasOwnProperty.call(row, c) ? row[c] : '';
      return '<td>' + escHtml(value == null ? '' : value) + '</td>';
    }).join('') + '</tr>';
  }).join('');
  const more = rows.length > shown.length
    ? '<div class="dp-muted">仅显示前 ' + shown.length + ' 行，共 ' + rows.length + ' 行</div>'
    : '';
  return '<div class="dp-table-wrap"><table class="dp-table"><thead>' + head + '</thead><tbody>' + body + '</tbody></table></div>' + more;
}

function _dpSeriesList(profile, sessionId) {
  const exports = Array.isArray(profile.exports) ? profile.exports : [];
  const rows = exports.map(item => {
    const name = item.name || item.series_id || 'series';
    const axis = item.axis_kind ? ' · ' + escHtml(item.axis_kind) : '';
    const filename = _dpSafeFilename(name, '.csv');
    const button = item.csv_url
      ? '<button class="btn btn-ghost dp-download" data-url="' + escAttr(item.csv_url) + '" data-filename="' + escAttr(filename) + '" onclick="downloadDataExport(this.dataset.url,this.dataset.filename)">下载 CSV</button>'
      : '';
    return '<div class="dp-item"><div><div class="dp-item-main">' + escHtml(name) + '</div>' +
      '<div class="dp-item-sub">' + escHtml(item.series_id || '') + axis + '</div></div>' + button + '</div>';
  }).join('');
  if (!rows) return '<div class="dp-muted">没有可导出的 series</div>';

  const zipUrl = sessionId
    ? '/api/data-profile/export?session_id=' + encodeURIComponent(sessionId)
    : '';
  const zipButton = zipUrl
    ? '<button class="btn btn-ghost dp-download" data-url="' + escAttr(zipUrl) + '" data-filename="' + escAttr(_dpSafeFilename('series_' + sessionId, '.zip')) + '" onclick="downloadDataExport(this.dataset.url,this.dataset.filename)">全部导出 ZIP</button>'
    : '';
  return '<div class="dp-list">' + rows + '</div>' + (zipButton ? '<div class="dp-actions">' + zipButton + '</div>' : '');
}

function _dpRawTableList(profile, sessionId) {
  const rawTables = Array.isArray(profile.raw_tables) ? profile.raw_tables : [];
  const rows = rawTables.map(item => {
    const name = item.name || ('raw_' + item.index);
    const columns = Array.isArray(item.columns) ? item.columns.join('、') : '';
    const meta = (item.rows || 0) + ' 行' + (columns ? ' · ' + columns : '');
    const filename = _dpSafeFilename(name, '.csv');
    const button = item.csv_url
      ? '<button class="btn btn-ghost dp-download" data-url="' + escAttr(item.csv_url) + '" data-filename="' + escAttr(filename) + '" onclick="downloadDataExport(this.dataset.url,this.dataset.filename)">下载 CSV</button>'
      : '';
    return '<div class="dp-item"><div><div class="dp-item-main">' + escHtml(name) + '</div>' +
      '<div class="dp-item-sub">' + escHtml(meta) + '</div></div>' + button + '</div>';
  }).join('');
  if (!rows) return '<div class="dp-muted">没有可导出的原始表</div>';

  const zipUrl = sessionId
    ? '/api/data-profile/export?session_id=' + encodeURIComponent(sessionId) + '&raw=all'
    : '';
  const zipButton = zipUrl
    ? '<button class="btn btn-ghost dp-download" data-url="' + escAttr(zipUrl) + '" data-filename="' + escAttr(_dpSafeFilename('raw_tables_' + sessionId, '.zip')) + '" onclick="downloadDataExport(this.dataset.url,this.dataset.filename)">全部导出 ZIP</button>'
    : '';
  return '<div class="dp-list">' + rows + '</div>' + (zipButton ? '<div class="dp-actions">' + zipButton + '</div>' : '');
}

function _dpViewsList(profile) {
  // 已物化的派生视图（run_view 产物；spec 摘要可核对聚合口径）
  const views = Array.isArray(profile.views) ? profile.views : [];
  if (!views.length) {
    return '<div class="dp-muted">暂无派生视图；规划 agent 用 run_view 造完视角后会出现在这里</div>';
  }
  const rows = views.map(v => {
    const columns = Array.isArray(v.columns) ? v.columns.join('、') : '';
    const meta = (v.rows || 0) + ' 行' + (columns ? ' · ' + columns : '') + ' · ' + (v.view_id || '');
    return '<div class="dp-item"><div><div class="dp-item-main">' + escHtml(v.spec_summary || v.view_id || 'view') + '</div>' +
      '<div class="dp-item-sub">' + escHtml(meta) + '</div></div></div>';
  }).join('');
  return '<div class="dp-list">' + rows + '</div>';
}

// 数据体检（批次 2）：质量分 + 问题标签 + 已应用清洗的日志（只读展示）
function _dpQualityHtml(profile) {
  const q = profile.quality;
  const log = profile.clean_log;
  if (!q && !log) return '';
  let html = '<div class="dp-section"><div class="dp-section-title">数据体检</div>';
  if (q) {
    const score = typeof q.score === 'number' ? q.score : null;
    const issues = Array.isArray(q.issues) ? q.issues : [];
    if (score !== null) {
      const level = score >= 85 ? 'good' : score >= 60 ? 'mid' : 'low';
      html += '<div class="dp-quality"><span class="dp-quality-score dp-score-' + level +
        '">质量分 ' + score + '</span><span class="dp-muted">' +
        escHtml((q.rows || 0) + ' 行 · ' + (q.cols || 0) + ' 列') + '</span></div>';
    }
    if (issues.length) {
      html += '<div class="dp-quality-issues">' + issues.slice(0, 6).map(i =>
        '<span class="dp-issue-chip">' + escHtml(i) + '</span>').join('') + '</div>';
    } else {
      html += '<div class="dp-muted">未发现明显数据质量问题</div>';
    }
  }
  if (log) {
    if (log.ok) {
      const steps = (log.steps || []).map(s => (s.op || '') + (s.detail ? '：' + s.detail : ''));
      html += '<div class="dp-clean-log">已应用清洗：' + escHtml(steps.join('；')) +
        '（' + (log.rows_before || 0) + ' → ' + (log.rows_after || 0) + ' 行）</div>';
    } else {
      html += '<div class="dp-warning">清洗未生效：' + escHtml(log.error || '') + '</div>';
    }
  }
  return html + '</div>';
}

function showDataPreview(payload) {
  let parsed;
  try {
    parsed = typeof payload === 'string' ? JSON.parse(payload) : payload;
  } catch (e) {
    window.app.showToast('数据预览解析失败', 'error');
    return;
  }
  const profile = (parsed && parsed.profile) ? parsed.profile : (parsed || {});
  const sessionId = profile.session_id || '';
  const title = document.getElementById('dataPreviewTitle');
  const body = document.getElementById('dataPreviewBody');
  if (!title || !body) return;
  state.lastPreview = { profile: profile, sessionId: sessionId };

  title.textContent = '数据预览 · ' + (profile.table_name || '数据集');

  const schema = Array.isArray(profile.schema) ? profile.schema : [];
  const schemaHtml = schema.map(col => {
    const role = col.semantic_role ? ' · ' + escHtml(col.semantic_role) : '';
    return '<span class="dp-schema-chip">' + escHtml(col.name) + '<em>' + escHtml(col.type || '') + role + '</em></span>';
  }).join('');

  const related = Array.isArray(profile.related_tables) ? profile.related_tables.length : 0;
  const degraded = profile.degraded
    ? '<div class="dp-warning">解析降级：' + escHtml(profile.degraded_reason || profile.degraded) + '</div>'
    : '';

  body.innerHTML =
    '<div class="dp-summary">' +
      '<div class="dp-summary-main">' + escHtml(profile.table_name || '数据集') + '</div>' +
      '<div class="dp-summary-sub">' + escHtml(profile.source_kind || 'file') + ' · ' +
        (profile.row_count || 0) + ' 行 · ' + schema.length + ' 列' +
        (related ? ' · ' + related + ' 个关联表' : '') + '</div>' +
      degraded +
    '</div>' +
    _dpQualityHtml(profile) +
    '<div class="dp-section"><div class="dp-section-title">字段</div>' +
      '<div class="dp-schema">' + (schemaHtml || '<span class="dp-muted">无字段信息</span>') + '</div></div>' +
    '<div class="dp-section"><div class="dp-section-title">数据预览（前 ' + ((profile.preview || []).length) + ' 行）</div>' +
      _dpPreviewTable(profile) + '</div>' +
    '<div class="dp-section"><div class="dp-section-title">语义 Series</div>' +
      _dpSeriesList(profile, sessionId) + '</div>' +
    '<div class="dp-section"><div class="dp-section-title">原始表（抽表 / 归一化后）</div>' +
      _dpRawTableList(profile, sessionId) + '</div>' +
    '<div class="dp-section"><div class="dp-section-title">派生视图（run_view 物化）</div>' +
      _dpViewsList(profile) + '</div>';

  const footerHint = document.getElementById('dataPreviewFooterHint');
  if (footerHint) {
    const rows = profile.row_count || 0;
    const cols = schema.length;
    footerHint.textContent = '已解析 ' + rows + ' 行 × ' + cols + ' 列 · 可直接生成，也可先改提示词';
  }
  const modal = document.getElementById('dataPreviewModal');
  if (modal && !modal.classList.contains('show')) rememberOverlayFocus();
  if (modal) modal.classList.add('show');
}

// 预览面板的下一步：关闭预览并把数据源带回对话，自动补一句可用的提示词。
function usePreviewForChart() {
  if (!_hasDataSource()) {
    closeDataPreview();
    _warnMissingDataSource();
    return;
  }
  const profile = state.lastPreview && state.lastPreview.profile;
  closeDataPreview();
  const input = document.getElementById('prompt-input');
  if (input && !input.value.trim()) {
    const name = (profile && profile.table_name) || '这份数据';
    const columns = (profile && Array.isArray(profile.schema) ? profile.schema : [])
      .map(col => col && col.name)
      .filter(Boolean)
      .slice(0, 5);
    const focusCols = columns.length
      ? '，重点看 ' + columns.map(col => '「' + col + '」').join('、')
      : '';
    input.value = '请基于「' + name + '」生成合适的图表' + focusCols + '，突出关键趋势和对比。';
    autoResize(input);
  }
  if (input) {
    input.focus();
    input.scrollIntoView({ block: 'nearest' });
  }
  scrollToBottom({ force: true });
  window.app.showToast('数据已就绪，按 Enter 生成图表；也可以先修改提示词', 'success');
}

window.app.showDataPreview = showDataPreview;

window.app.addClipboardFile = function (path) {
  if (!path) return;
  if (state.files.indexOf(path) < 0) state.files.push(path);
  renderFileChips();
};

// 拖拽落盘后批量加入（Rust 已写临时文件并统一提示，这里只更新界面）
window.app.addDroppedFiles = function (jsonStr) {
  let paths = [];
  try { paths = JSON.parse(jsonStr); } catch (e) { paths = []; }
  if (!Array.isArray(paths)) paths = [];
  paths.forEach(path => {
    if (path && state.files.indexOf(path) < 0) state.files.push(path);
  });
  renderFileChips();
};

// Ctrl+V 粘贴截图：有文字时优先走正常文本粘贴（Excel/网页复制单元格）
document.addEventListener('paste', function (e) {
  const clipboard = e.clipboardData;
  if (!clipboard || !clipboard.items) return;
  const items = Array.from(clipboard.items);
  const imageItem = items.find(it => it.kind === 'file' && it.type && it.type.indexOf('image/') === 0);
  if (!imageItem) return;

  const hasText = items.some(it => it.kind === 'string' && (it.type === 'text/plain' || it.type === 'text/html'));
  const active = document.activeElement;
  const typing = active && (active.tagName === 'TEXTAREA' || active.tagName === 'INPUT');
  if (typing && hasText) return;

  const file = imageItem.getAsFile();
  if (!file) return;
  e.preventDefault();
  if (state.isGenerating) {
    window.app.showToast('正在生成图表，请完成后再添加图片', 'info');
    return;
  }
  if (file.size > 8 * 1024 * 1024) {
    window.app.showToast('图片超过 8MB，请压缩后再粘贴', 'error');
    return;
  }
  const reader = new FileReader();
  reader.onload = function () {
    sendToRust('saveClipboardImage', { dataUrl: String(reader.result || '') });
  };
  reader.onerror = function () {
    window.app.showToast('读取剪贴板图片失败', 'error');
  };
  reader.readAsDataURL(file);
});
