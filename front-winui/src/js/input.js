// ===== 输入框与发送逻辑 =====

const CHART_TEMPLATE_KEYS = [
  'business', 'editorial', 'vibrant', 'dark', 'consulting', 'ocean', 'forest',
];

// 首页示例卡：先把示例需求填好，再引导用户完成“选数据”这一步。
// 之前只填提示词不选文件，用户按 Enter 会直接撞上“请先选择数据”的后端错误。
function useSuggestion(type) {
  const presets = {
    csv: { prompt: '分析这份销售数据，按季度生成趋势折线图', source: 'file' },
    excel: { prompt: '对比多个 Excel 表格的产品类别表现', source: 'file' },
    db: { prompt: '连接数据库，分析用户注册趋势', source: 'db' },
    pdf: { prompt: '从 PDF 报表中提取表格数据并可视化', source: 'file' },
  };
  const preset = presets[type] || { prompt: '', source: 'file' };
  const input = document.getElementById('prompt-input');
  hideChatCommandMenu();
  if (input) {
    input.value = preset.prompt;
    autoResize(input);
  }
  if (preset.source === 'db') {
    showDbSelector();
    window.app.showToast('先选择一个数据库连接，选好后按 Enter 发送', 'info');
  } else if (!_hasDataSource()) {
    pickDataFile();
    window.app.showToast('先选择数据文件，选好后按 Enter 发送', 'info');
  } else {
    window.app.showToast('数据已就绪，按 Enter 生成图表', 'success');
  }
  if (input) input.focus();
}

// 没有数据也能先体验：生成一份内置销售 CSV，走和拖拽相同的落盘/接入通道。
// 不直接写后端临时目录，避免前端绕过桥接协议。
function useSampleData() {
  const csv = [
    '日期,销售额,利润',
    '2025-01,128000,23600',
    '2025-02,115000,20800',
    '2025-03,142000,26700',
    '2025-04,156000,30100',
    '2025-05,149000,28400',
    '2025-06,168000,32600',
    '2025-07,175000,34200',
    '2025-08,162000,31500',
    '2025-09,188000,36900',
    '2025-10,205000,40800',
    '2025-11,198000,39100',
    '2025-12,236000,47200',
  ].join('\n');
  let dataUrl;
  try {
    dataUrl = 'data:text/csv;base64,' + _utf8ToBase64(csv);
  } catch (e) {
    window.app.showToast('示例数据生成失败，请手动选择文件', 'error');
    return;
  }
  sendToRust('saveDroppedFiles', {
    files: [{ name: '示例销售数据.csv', dataUrl: dataUrl }],
  });
  const input = document.getElementById('prompt-input');
  if (input) {
    input.value = '分析这份示例销售数据，生成月度销售额与利润趋势折线图，并标出销售额最高的月份';
    autoResize(input);
    input.focus();
  }
}

function _hasDataSource() {
  return (state.files || []).some(f => typeof f === 'string' || (f && f.isDb)) ||
    !!state.selectedDb || !!state.apiConfig;
}

// 发送前拦住“没选数据就发需求”的高频错误，并高亮可用的数据入口。
// 输入内容保留，用户添加文件后可以直接再按 Enter，不用重打一遍。
let _dataAttentionTimer = null;
function highlightDataSource() {
  const buttons = document.querySelectorAll('.input-action-btn[data-action="attach"], .input-action-btn[data-action="db"], .input-action-btn[data-action="api"]');
  buttons.forEach(btn => btn.classList.add('attention'));
  clearTimeout(_dataAttentionTimer);
  _dataAttentionTimer = setTimeout(() => {
    buttons.forEach(btn => btn.classList.remove('attention'));
  }, 1800);
}

function _warnMissingDataSource() {
  window.app.showToast('请先添加数据：点输入框右侧的附件按钮、连接数据库，或把文件拖进窗口', 'info');
  highlightDataSource();
  focusPromptInput();
}

function focusPromptInput() {
  const input = document.getElementById('prompt-input');
  if (!input) return;
  input.focus();
  input.scrollIntoView({ block: 'nearest' });
}

// ===== 聊天命令：输入 / 打开命令菜单，/skill 打开技能选择器 =====
const CHAT_COMMANDS = [
  { id: 'skill', icon: '🧩', label: '加载技能', desc: '选择一个场景技能带入本次对话', keys: '/skill', keywords: 'skill 技能 加载 场景' },
  { id: 'skill-manager', icon: '⚙️', label: '管理技能', desc: '打开技能管理，新建 / 编辑 / 删除技能', keys: '/skills', keywords: 'skills 技能 技能管理 管理 编辑 删除' },
  { id: 'clear', icon: '⌫', label: '清空输入', desc: '清空当前输入框内容', keys: '/clear', keywords: 'clear 清空 重置' },
];

let _chatCommands = [];
let _chatCommandIndex = 0;
let _chatCommandOpen = false;

function handleChatInput(el) {
  autoResize(el);
  updateChatCommandMenu(el ? el.value : '');
}

function hideChatCommandMenu() {
  _chatCommandOpen = false;
  _chatCommands = [];
  _chatCommandIndex = 0;
  const menu = document.getElementById('chatCommandMenu');
  if (menu) {
    menu.classList.remove('show');
    menu.innerHTML = '';
  }
  const input = document.getElementById('prompt-input');
  if (input) {
    // aria-expanded 对 textarea 不是合法属性（axe: aria-allowed-attr critical），
    // 命令菜单的 listbox 语义由 #chatCommandMenu 自身携带
    input.removeAttribute('aria-expanded');
    input.removeAttribute('aria-controls');
  }
}

function _renderChatCommandMenu(items) {
  const menu = document.getElementById('chatCommandMenu');
  if (!menu) return;
  _chatCommands = items;
  if (_chatCommandIndex >= items.length) _chatCommandIndex = 0;
  menu.innerHTML = items.map((cmd, idx) => {
    const active = idx === _chatCommandIndex;
    return '<button type="button" class="chat-command-item' + (active ? ' active' : '') + '" role="option" aria-selected="' + (active ? 'true' : 'false') + '" data-command="' + escAttr(cmd.id) + '">' +
      '<span class="chat-command-icon" aria-hidden="true">' + escHtml(cmd.icon) + '</span>' +
      '<span class="chat-command-main"><span class="chat-command-title">' + escHtml(cmd.label) + '</span>' +
      '<span class="chat-command-desc">' + escHtml(cmd.desc) + '</span></span>' +
      '<span class="chat-command-key">' + escHtml(cmd.keys) + '</span>' +
      '</button>';
  }).join('');
  menu.classList.add('show');
  _chatCommandOpen = true;
  const input = document.getElementById('prompt-input');
  if (input) {
    input.removeAttribute('aria-expanded');
    input.setAttribute('aria-controls', 'chatCommandMenu');
  }
}

function updateChatCommandMenu(value) {
  const leading = String(value || '').replace(/^\s+/, '');
  if (!leading.startsWith('/')) { hideChatCommandMenu(); return; }
  const body = leading.slice(1);
  if (/\s/.test(body)) { hideChatCommandMenu(); return; }
  const query = body.toLowerCase();
  const items = CHAT_COMMANDS.filter(cmd => {
    if (!query) return true;
    return (cmd.label + ' ' + cmd.desc + ' ' + cmd.keys + ' ' + cmd.keywords).toLowerCase().indexOf(query) >= 0;
  });
  if (!items.length) { hideChatCommandMenu(); return; }
  _chatCommandIndex = 0;
  _renderChatCommandMenu(items);
}

function _moveChatCommand(delta) {
  if (!_chatCommands.length) return;
  _chatCommandIndex = (_chatCommandIndex + delta + _chatCommands.length) % _chatCommands.length;
  document.querySelectorAll('#chatCommandMenu .chat-command-item').forEach((el, idx) => {
    const active = idx === _chatCommandIndex;
    el.classList.toggle('active', active);
    el.setAttribute('aria-selected', active ? 'true' : 'false');
  });
}

function runChatCommand(id) {
  const input = document.getElementById('prompt-input');
  hideChatCommandMenu();
  if (id === 'skill') {
    if (input) { input.value = ''; autoResize(input); }
    openSkillPicker();
    return;
  }
  if (id === 'skill-manager') {
    if (input) { input.value = ''; autoResize(input); }
    openSkillManager();
    return;
  }
  if (id === 'clear') {
    if (input) {
      input.value = '';
      autoResize(input);
      input.focus();
    }
  }
}

function runActiveChatCommand() {
  const cmd = _chatCommands[_chatCommandIndex];
  if (cmd) runChatCommand(cmd.id);
}

// ===== 已加载技能：输入区 chip + 发送时拼到 prompt 前 =====
function setActiveSkill(skill) {
  if (!skill || !skill.name) return;
  if (state.optimizeTarget) {
    state.optimizeTarget = null;
    renderOptimizeChip();
  }
  state.activeSkill = {
    name: skill.name,
    title: skill.title || skill.name,
    description: skill.description || '',
    chartTypes: Array.isArray(skill.chart_types) ? skill.chart_types.slice() : [],
    analysisTasks: Array.isArray(skill.analysis_tasks) ? skill.analysis_tasks.slice() : [],
    userKeywords: Array.isArray(skill.user_keywords) ? skill.user_keywords.slice() : [],
    requireKeywords: !!skill.require_keywords,
    source: skill.source || '',
  };
  renderSkillChip();
}

function clearActiveSkill() {
  state.activeSkill = null;
  renderSkillChip();
}

function renderSkillChip() {
  const chip = document.getElementById('skillChip');
  const label = document.getElementById('skillChipLabel');
  if (!chip || !label) return;
  const skill = state.activeSkill;
  if (!skill) {
    chip.style.display = 'none';
    label.textContent = '';
    label.removeAttribute('title');
    label.removeAttribute('data-tip');
    return;
  }
  label.textContent = '技能：' + skill.title;
  label.setAttribute('data-tip', skill.title + '（' + skill.name + '）');
  chip.style.display = 'flex';
}

function _skillPromptDirective(skill) {
  const bits = ['请优先使用技能「' + skill.title + '」（name: ' + skill.name + '）中的分析口径和图表规范。'];
  if (skill.description) bits.push('技能用途：' + skill.description + '。');
  if (skill.chartTypes && skill.chartTypes.length) bits.push('推荐图表：' + skill.chartTypes.join(' / ') + '。');
  if (skill.analysisTasks && skill.analysisTasks.length) bits.push('分析任务：' + skill.analysisTasks.join(' / ') + '。');
  if (skill.userKeywords && skill.userKeywords.length) bits.push('场景关键词：' + skill.userKeywords.join('、') + '。');
  return bits.join('') + '\n';
}

function selectMode(el, mode) {
  document.querySelectorAll('.mode-chip[data-mode]').forEach(c => {
    c.classList.remove('active');
    c.setAttribute('aria-pressed', 'false');
  });
  el.classList.add('active');
  el.setAttribute('aria-pressed', 'true');
  state.vizMode = mode;
}

const THEME_DEFAULT = {
  background: '#FAF8F4',
  colors: ['#1F4E5F', '#C26D4B', '#7A9A7E', '#C9A227', '#546A7B'],
  font: 'Microsoft YaHei, PingFang SC, Hiragino Sans GB, Noto Sans CJK SC, sans-serif',
  titleAlign: 'left',
  grid: '#E8E1D7',
  tooltipBg: '#FFFFFF',
  tooltipBorder: '#E5E0D8',
  typeOptions: {
    radar: { line_width: 2, area_opacity: 0.12, shape: 'polygon' },
    gauge: { progress_width: 10, pointer_width: 5 },
    funnel: { gap: 2, label_position: 'inside' },
    sankey: { node_width: 16, node_gap: 12, link_opacity: 0.28 },
    graph: { link_opacity: 0.35, curveness: 0.12 },
    pie: { border_width: 2, border_radius: 4 },
    wordcloud: { shadow_blur: 8 },
    heatmap: { border_width: 2, border_radius: 4 },
  },
};

let _themeBuilderOpen = false;
let _customTemplates = [];
let _editingTemplateId = '';
let _uiStateDirty = false;
let _onboardingSeen = false;

function _customTemplateId(value) {
  const text = String(value || '');
  return text.indexOf('custom:') === 0 ? text.slice(7) : '';
}

function _findCustomTemplate(id) {
  return _customTemplates.filter(item => item && item.id === id)[0] || null;
}

function _persistCustomTemplates() {
  try {
    localStorage.setItem('dvs_custom_templates', JSON.stringify(_customTemplates));
  } catch (e) {}
}

// data: URL 下 localStorage 可能被 WebView2 拒绝；模板库通过 Rust 落到
// front-winui/ui_state.json，localStorage 仅作为浏览器预览时的兜底。
function _persistUiState() {
  _uiStateDirty = true;
  _persistCustomTemplates();
  try { localStorage.setItem('dvs_chart_template', state.chartTemplate); } catch (e) {}
  if (typeof sendToRust === 'function') {
    sendToRust('saveUiState', {
      chartTemplate: state.chartTemplate || '',
      customTemplates: _customTemplates,
      onboardingSeen: !!_onboardingSeen,
      uiTheme: state.uiTheme || 'system',
    });
  }
}

function _maybeOpenOnboarding() {
  if (_onboardingSeen || _uiStateDirty) return;
  setTimeout(() => {
    if (_onboardingSeen) return;
    const modal = document.getElementById('onboardingModal');
    if (modal && modal.classList.contains('show')) return;
    if (typeof openOnboarding === 'function') openOnboarding();
  }, 500);
}

// Rust 读取 ui_state.json 后回调；浏览器直接打开 app.html 时没有这个回调，
// 仍可使用 localStorage。
window.app.loadUiState = function (jsonStr) {
  if (_uiStateDirty) return;
  let data;
  try { data = JSON.parse(jsonStr); } catch (e) { return; }
  if (!data || typeof data !== 'object') return;
  // 主题要在引导 early-return 之前应用，避免跳过
  state.uiTheme = (data.uiTheme === 'light' || data.uiTheme === 'dark') ? data.uiTheme : 'system';
  if (typeof applyUiTheme === 'function') applyUiTheme(state.uiTheme);
  if (typeof _syncThemeButtons === 'function') _syncThemeButtons();
  _onboardingSeen = data.onboardingSeen === true;
  const hasTemplates = Array.isArray(data.customTemplates);
  if (hasTemplates) {
    _customTemplates = data.customTemplates
      .filter(item => item && item.id && item.template)
      .slice(0, 50);
  }
  if (!data.chartTemplate && !hasTemplates) {
    _maybeOpenOnboarding();
    return;
  }
  let value = String(data.chartTemplate || '');
  if (value) {
    const customId = _customTemplateId(value);
    if (customId) {
      const item = _findCustomTemplate(customId);
      if (item) {
        state.chartTemplate = value;
        state.customChartTemplate = item.template;
      } else {
        value = '';
      }
    } else if (CHART_TEMPLATE_KEYS.indexOf(value) >= 0) {
      state.chartTemplate = value;
      state.customChartTemplate = null;
    } else {
      value = '';
    }
  }
  if (!value) {
    const currentId = _customTemplateId(state.chartTemplate);
    if (currentId && !_findCustomTemplate(currentId)) {
      state.chartTemplate = 'editorial';
      state.customChartTemplate = null;
    } else if (state.chartTemplate === 'custom') {
      state.chartTemplate = 'editorial';
      state.customChartTemplate = null;
    }
  }
  _renderCustomTemplateOptions();
  const select = document.getElementById('chart-template-select');
  if (select) select.value = state.chartTemplate;
  _maybeOpenOnboarding();
};

function _renderCustomTemplateOptions() {
  const select = document.getElementById('chart-template-select');
  if (!select) return;
  select.querySelectorAll('option[data-custom-template]').forEach(opt => opt.remove());
  _customTemplates.forEach(item => {
    if (!item || !item.id) return;
    const opt = document.createElement('option');
    opt.value = 'custom:' + item.id;
    opt.textContent = item.name || '我的模板';
    opt.setAttribute('data-custom-template', '1');
    select.appendChild(opt);
  });
}

function _setThemeBuilderValues(custom) {
  const c = custom || THEME_DEFAULT;
  const set = (id, value) => {
    const el = document.getElementById(id);
    if (el && value != null) el.value = value;
  };
  set('tbBackground', c.background);
  set('tbTitleAlign', c.titleAlign || 'left');
  set('tbFont', c.font);
  set('tbGrid', c.grid);
  const colors = Array.isArray(c.colors) ? c.colors : THEME_DEFAULT.colors;
  for (let i = 0; i < 5; i++) set('tbColor' + (i + 1), colors[i] || THEME_DEFAULT.colors[i]);
  set('tbTooltipBg', c.tooltipBg);
  set('tbTooltipBorder', c.tooltipBorder);
  const typeOptions = c.typeOptions || c.type_options || THEME_DEFAULT.typeOptions;
  const radar = typeOptions.radar || {};
  const gauge = typeOptions.gauge || {};
  const funnel = typeOptions.funnel || {};
  set('tbRadarWidth', radar.line_width != null ? radar.line_width : THEME_DEFAULT.typeOptions.radar.line_width);
  set('tbRadarOpacity', radar.area_opacity != null ? radar.area_opacity : THEME_DEFAULT.typeOptions.radar.area_opacity);
  set('tbRadarShape', radar.shape || THEME_DEFAULT.typeOptions.radar.shape);
  set('tbGaugeProgress', gauge.progress_width != null ? gauge.progress_width : THEME_DEFAULT.typeOptions.gauge.progress_width);
  set('tbGaugePointer', gauge.pointer_width != null ? gauge.pointer_width : THEME_DEFAULT.typeOptions.gauge.pointer_width);
  set('tbFunnelGap', funnel.gap != null ? funnel.gap : THEME_DEFAULT.typeOptions.funnel.gap);
  set('tbFunnelLabel', funnel.label_position || THEME_DEFAULT.typeOptions.funnel.label_position);
  const sankey = typeOptions.sankey || {};
  const graph = typeOptions.graph || {};
  const pie = typeOptions.pie || {};
  const wordcloud = typeOptions.wordcloud || {};
  const heatmap = typeOptions.heatmap || {};
  set('tbSankeyNode', sankey.node_width != null ? sankey.node_width : THEME_DEFAULT.typeOptions.sankey.node_width);
  set('tbSankeyOpacity', sankey.link_opacity != null ? sankey.link_opacity : THEME_DEFAULT.typeOptions.sankey.link_opacity);
  set('tbGraphOpacity', graph.link_opacity != null ? graph.link_opacity : THEME_DEFAULT.typeOptions.graph.link_opacity);
  set('tbGraphCurveness', graph.curveness != null ? graph.curveness : THEME_DEFAULT.typeOptions.graph.curveness);
  set('tbPieBorder', pie.border_width != null ? pie.border_width : THEME_DEFAULT.typeOptions.pie.border_width);
  set('tbPieRadius', pie.border_radius != null ? pie.border_radius : THEME_DEFAULT.typeOptions.pie.border_radius);
  set('tbWordShadow', wordcloud.shadow_blur != null ? wordcloud.shadow_blur : THEME_DEFAULT.typeOptions.wordcloud.shadow_blur);
  set('tbHeatmapBorder', heatmap.border_width != null ? heatmap.border_width : THEME_DEFAULT.typeOptions.heatmap.border_width);
}

function openThemeBuilder() {
  const modal = document.getElementById('themeBuilderModal');
  if (!modal || _themeBuilderOpen) return;
  let selectedId = _customTemplateId(state.chartTemplate);
  if (!selectedId && state.chartTemplate === 'custom' && state.customChartTemplate && state.customChartTemplate.id) {
    selectedId = state.customChartTemplate.id;
  }
  const saved = selectedId ? _findCustomTemplate(selectedId) : null;
  _editingTemplateId = saved ? selectedId : '';
  const custom = saved ? saved.template : state.customChartTemplate;
  const nameEl = document.getElementById('tbName');
  if (nameEl) nameEl.value = saved ? saved.name : ((custom && custom.label) || '我的模板');
  const delBtn = document.getElementById('tbDeleteTemplate');
  if (delBtn) delBtn.style.display = saved ? 'inline-flex' : 'none';
  _setThemeBuilderValues(custom
    ? {
        background: (custom.background && custom.background.color) || THEME_DEFAULT.background,
        colors: (custom.palette && custom.palette.colors) || THEME_DEFAULT.colors,
        font: (custom.typography && custom.typography.font_family) || THEME_DEFAULT.font,
        titleAlign: (custom.typography && custom.typography.title_align) || THEME_DEFAULT.titleAlign,
        grid: (custom.axis && custom.axis.grid_line) || THEME_DEFAULT.grid,
        tooltipBg: (custom.tooltip && custom.tooltip.background) || THEME_DEFAULT.tooltipBg,
        tooltipBorder: (custom.tooltip && custom.tooltip.border) || THEME_DEFAULT.tooltipBorder,
        typeOptions: custom.type_options || THEME_DEFAULT.typeOptions,
      }
    : THEME_DEFAULT);
  rememberOverlayFocus();
  modal.classList.add('show');
  _themeBuilderOpen = true;
  setTimeout(() => {
    const el = document.getElementById('tbName');
    if (el) el.focus();
  }, 20);
}

function closeThemeBuilder() {
  const modal = document.getElementById('themeBuilderModal');
  if (!modal || !_themeBuilderOpen) return;
  modal.classList.remove('show');
  _themeBuilderOpen = false;
  const select = document.getElementById('chart-template-select');
  if (select) select.value = state.chartTemplate;
  restoreOverlayFocus();
}

function resetThemeBuilder() {
  _setThemeBuilderValues(THEME_DEFAULT);
}

function applyCustomTheme() {
  const value = (id) => {
    const el = document.getElementById(id);
    return el ? String(el.value || '').trim() : '';
  };
  const colors = [];
  for (let i = 1; i <= 5; i++) colors.push(value('tbColor' + i));
  const num = (id, fallback) => {
    const n = Number(value(id));
    return Number.isFinite(n) ? n : fallback;
  };
  const name = value('tbName');
  if (!name) {
    window.app.showToast('请填写模板名称', 'error');
    const nameEl = document.getElementById('tbName');
    if (nameEl) nameEl.focus();
    return;
  }
  const id = _editingTemplateId || ('tpl_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6));
  const custom = {
    base: 'editorial',
    label: name,
    background: { color: value('tbBackground') },
    palette: {
      colors: colors,
      sequential: [value('tbBackground'), colors[0], colors[1], colors[3]],
    },
    typography: {
      font_family: value('tbFont') || THEME_DEFAULT.font,
      title_align: value('tbTitleAlign') || 'left',
    },
    axis: { grid_line: value('tbGrid') },
    tooltip: {
      background: value('tbTooltipBg'),
      border: value('tbTooltipBorder'),
    },
    type_options: {
      radar: {
        line_width: num('tbRadarWidth', 2),
        area_opacity: num('tbRadarOpacity', 0.12),
        shape: value('tbRadarShape') || 'polygon',
      },
      gauge: {
        progress_width: num('tbGaugeProgress', 10),
        pointer_width: num('tbGaugePointer', 5),
      },
      funnel: {
        gap: num('tbFunnelGap', 2),
        label_position: value('tbFunnelLabel') || 'inside',
      },
      sankey: {
        node_width: num('tbSankeyNode', 16),
        link_opacity: num('tbSankeyOpacity', 0.28),
      },
      graph: {
        link_opacity: num('tbGraphOpacity', 0.35),
        curveness: num('tbGraphCurveness', 0.12),
      },
      pie: {
        border_width: num('tbPieBorder', 2),
        border_radius: num('tbPieRadius', 4),
      },
      wordcloud: {
        shadow_blur: num('tbWordShadow', 8),
      },
      heatmap: {
        border_width: num('tbHeatmapBorder', 2),
      },
    },
  };
  _editingTemplateId = id;
  const existingIndex = _customTemplates.findIndex(item => item && item.id === id);
  const entry = { id: id, name: name, template: custom };
  if (existingIndex >= 0) _customTemplates[existingIndex] = entry;
  else _customTemplates.push(entry);
  state.customChartTemplate = custom;
  state.chartTemplate = 'custom:' + id;
  try { localStorage.removeItem('dvs_custom_template'); } catch (e) {}
  _persistUiState();
  _renderCustomTemplateOptions();
  const select = document.getElementById('chart-template-select');
  if (select) select.value = state.chartTemplate;
  closeThemeBuilder();
  window.app.showToast('模板「' + name + '」已保存并应用', 'success');
}

async function deleteCustomTemplate() {
  if (!_editingTemplateId) return;
  const item = _findCustomTemplate(_editingTemplateId);
  if (!item) return;
  const ok = await showConfirm({
    title: '删除自定义模板？',
    message: '「' + (item.name || '我的模板') + '」删除后不可恢复，已生成的图表不受影响。',
    confirmText: '删除',
    danger: true,
  });
  if (!ok) return;
  _customTemplates = _customTemplates.filter(entry => entry && entry.id !== _editingTemplateId);
  if (state.chartTemplate === 'custom:' + _editingTemplateId) {
    state.chartTemplate = 'editorial';
    state.customChartTemplate = null;
  }
  _persistUiState();
  _editingTemplateId = '';
  _renderCustomTemplateOptions();
  closeThemeBuilder();
  window.app.showToast('模板已删除', 'info');
}

function selectChartTemplate(value) {
  if (value === 'custom') {
    openThemeBuilder();
    return;
  }
  const customId = _customTemplateId(value);
  if (customId) {
    const item = _findCustomTemplate(customId);
    if (!item) {
      const el = document.getElementById('chart-template-select');
      if (el) el.value = state.chartTemplate;
      return;
    }
    state.chartTemplate = value;
    state.customChartTemplate = item.template;
    const el = document.getElementById('chart-template-select');
    if (el) el.value = value;
    _persistUiState();
    return;
  }
  // '' = 「跟随界面主题」：按当前有效主题解析（暗色 → dark 模板，浅色 → editorial）；
  // 显式选择了具体模板的用户不受联动影响
  state.chartTemplate = (value === '' || CHART_TEMPLATE_KEYS.indexOf(value) >= 0) ? value : 'editorial';
  state.customChartTemplate = null;
  const el = document.getElementById('chart-template-select');
  if (el) el.value = state.chartTemplate;
  _persistUiState();
}

(function initChartTemplate() {
  try {
    const savedList = localStorage.getItem('dvs_custom_templates');
    if (savedList) {
      const parsed = JSON.parse(savedList);
      if (Array.isArray(parsed)) {
        _customTemplates = parsed.filter(item => item && item.id && item.template);
      }
    }
    if (!_customTemplates.length) {
      // 兼容上一版只保存一个自定义模板
      const savedCustom = localStorage.getItem('dvs_custom_template');
      if (savedCustom) {
        const parsed = JSON.parse(savedCustom);
        if (parsed && typeof parsed === 'object') {
          _customTemplates = [{
            id: 'legacy',
            name: parsed.label || '我的模板',
            template: parsed,
          }];
          _persistCustomTemplates();
        }
      }
    }
    const saved = localStorage.getItem('dvs_chart_template');
    const savedId = _customTemplateId(saved);
    if (savedId) {
      const item = _findCustomTemplate(savedId);
      if (item) {
        state.chartTemplate = saved;
        state.customChartTemplate = item.template;
      }
    } else if (saved === 'custom') {
      const legacy = _findCustomTemplate('legacy');
      if (legacy) {
        state.chartTemplate = 'custom:legacy';
        state.customChartTemplate = legacy.template;
      }
    } else if (saved && CHART_TEMPLATE_KEYS.indexOf(saved) >= 0) {
      state.chartTemplate = saved;
    }
  } catch (e) {}
  _renderCustomTemplateOptions();
  const el = document.getElementById('chart-template-select');
  if (el) el.value = state.chartTemplate;
  // localStorage 在 data: 页面里可能不可用，真正的模板库以 Rust 侧为准。
  if (typeof sendToRust === 'function') sendToRust('loadUiState', {});
})();

function _chartConfigPayload() {
  let cfg = {};
  if (state.config) {
    try {
      const parsed = JSON.parse(state.config);
      if (parsed && typeof parsed === 'object') cfg = parsed;
    } catch (e) {}
  }
  let chosen = String(state.chartTemplate || '');
  if (chosen === '') {
    chosen = (typeof _effectiveTheme === 'function' && _effectiveTheme() === 'dark') ? 'dark' : 'editorial';
  }
  cfg.template = (
    state.customChartTemplate && chosen.indexOf('custom') === 0
      ? state.customChartTemplate
      : (chosen.indexOf('custom') === 0 ? 'editorial' : chosen)
  );
  return JSON.stringify(cfg);
}

function toggleMultiTable() {
  state.multiTable = !state.multiTable;
  const chip = document.getElementById('multi-table-chip');
  if (chip) {
    chip.classList.toggle('active', state.multiTable);
    chip.setAttribute('aria-pressed', state.multiTable ? 'true' : 'false');
  }
}

// ===== 二次优化：选中某张已生成的图，输入区进入优化模式 =====
function setOptimizeTarget(chartId, title) {
  state.optimizeTarget = { chartId: chartId, title: title || chartId };
  clearActiveSkill();
  renderOptimizeChip();
  if (typeof updateDataSourceHints === 'function') updateDataSourceHints();
  const input = document.getElementById('prompt-input');
  if (input) {
    input.value = '优化“' + (title || chartId) + '”：';
    if (typeof autoResize === 'function') autoResize(input);
    input.focus();
    if (input.scrollIntoView) input.scrollIntoView({ block: 'nearest' });
  }
}

function clearOptimizeTarget() {
  state.optimizeTarget = null;
  renderOptimizeChip();
  if (typeof updateDataSourceHints === 'function') updateDataSourceHints();
}

function renderOptimizeChip() {
  const chip = document.getElementById('optimizeChip');
  const label = document.getElementById('optimizeChipLabel');
  if (!chip || !label) return;
  if (state.optimizeTarget) {
    label.textContent = '优化：' + state.optimizeTarget.title + '（只改图形，不重跑数据）';
    chip.style.display = 'flex';
  } else {
    chip.style.display = 'none';
    label.textContent = '';
  }
}

function sendPrompt() {
  const input = document.getElementById('prompt-input');
  const basePrompt = input.value.trim();
  if (!basePrompt || state.isGenerating) return;
  // 点击发送按钮时也识别聊天命令，避免把 /skill 当普通提示词发出去。
  const textCommand = basePrompt.toLowerCase();
  const matchedCommand = CHAT_COMMANDS.filter(cmd => cmd.keys === textCommand || ('/' + cmd.id) === textCommand)[0];
  if (matchedCommand) {
    input.value = '';
    autoResize(input);
    runChatCommand(matchedCommand.id);
    return;
  }
  const skillArg = basePrompt.match(/^\/(?:skill|技能)\s+(.+)$/i);
  if (skillArg) {
    input.value = '';
    autoResize(input);
    openSkillPicker(skillArg[1].trim());
    return;
  }
  const optimizeTarget = state.optimizeTarget;
  const activeSkill = state.activeSkill;
  // 图表任务必须有数据源。这里先拦住，保留输入内容并高亮附件/数据库/API 入口；
  // 不要让用户先看到自己的消息、再从后端收到一句“请先选择数据”。
  if (!optimizeTarget && state.mode !== 'code' && !_hasDataSource()) {
    _warnMissingDataSource();
    return;
  }
  if (optimizeTarget) clearOptimizeTarget();
  const prompt = activeSkill ? _skillPromptDirective(activeSkill) + basePrompt : basePrompt;
  const filesToSend = state.files.filter(f => typeof f === 'string');
  const displayFiles = state.files.map(f => (typeof f === 'object' ? { ...f } : f));
  if (state.apiConfig && !displayFiles.some(f => f && typeof f === 'object' && f.isApi)) {
    displayFiles.push({ name: 'API 数据源', isApi: true });
  }
  // 保留本次输入的数据源，供“补充说明并重试”恢复，不必重新选文件
  state.lastFiles = state.files.map(f => (typeof f === 'object' ? { ...f } : f));
  // 记录最近一次提交：失败后可原样重试，或恢复到输入框修改
  state.lastRequest = {
    kind: optimizeTarget ? 'optimize' : (state.mode === 'code' ? 'code' : 'chart'),
    basePrompt: basePrompt,
    prompt: prompt,
    files: filesToSend.slice(),
    displayFiles: displayFiles,
    vizMode: state.vizMode,
    multiTable: state.multiTable,
    dbConfig: state.selectedDb || null,
    apiConfig: state.apiConfig ? { ...state.apiConfig } : null,
    config: _chartConfigPayload(),
    activeSkill: activeSkill ? { ...activeSkill } : null,
    optimizeChartId: optimizeTarget ? optimizeTarget.chartId : null,
    optimizeTitle: optimizeTarget ? optimizeTarget.title : null,
  };
  let bubbleText;
  if (optimizeTarget) bubbleText = '🛠 优化《' + optimizeTarget.title + '》：' + basePrompt;
  else if (activeSkill) bubbleText = '🧩 使用技能：' + activeSkill.title + '\n' + basePrompt;
  else bubbleText = basePrompt;
  appendUserRequestMessage(bubbleText, displayFiles);
  // 清空输入、技能和文件
  input.value = '';
  input.style.height = 'auto';
  state.files = [];
  state.selectedDb = null;
  state.apiConfig = null;
  state.activeSkill = null;
  renderSkillChip();
  renderFileChips();
  // 发送到 Rust
  _dispatchRequest(state.lastRequest);
  scrollToBottom({ force: true });
}

// 把一次请求交给 Rust；重试时复用同一份 payload，避免界面和数据源状态漂移。
function _dispatchRequest(req) {
  if (!req) return;
  if (req.kind === 'optimize') {
    sendToRust('optimizeChart', {
      chartId: req.optimizeChartId,
      prompt: req.prompt,
      config: _chartConfigPayload(),
    });
  } else if (req.kind === 'code') {
    sendToRust('completeCode', { prompt: req.prompt, files: req.files || [] });
  } else {
    sendToRust('sendPrompt', {
      prompt: req.prompt,
      files: req.files || [],
      vizMode: req.vizMode,
      multiTable: req.multiTable,
      dbConfig: req.dbConfig || null,
      apiConfig: req.apiConfig || null,
      config: req.config || null,
    });
  }
}

function retryLastRequest() {
  const req = state.lastRequest;
  if (!req) {
    window.app.showToast('没有可重试的请求，请重新输入需求', 'info');
    return;
  }
  if (state.isGenerating) {
    window.app.showToast('正在生成图表，请等待当前任务完成', 'info');
    return;
  }
  const bubbleText = req.kind === 'optimize'
    ? '🛠 重试优化《' + (req.optimizeTitle || '图表') + '》：' + req.basePrompt
    : (req.activeSkill ? '🧩 使用技能：' + req.activeSkill.title + '\n' + req.basePrompt : req.basePrompt);
  appendUserRequestMessage(bubbleText, req.displayFiles || []);
  _dispatchRequest(req);
  scrollToBottom({ force: true });
}

// 恢复最近一次请求的数据源（文件 / 数据库 / API），供“修改需求”和上下文卡片复用。
function restoreLastDataSources() {
  const req = state.lastRequest;
  if (!req) return false;
  state.files = (req.displayFiles || [])
    .filter(f => !(f && typeof f === 'object' && f.isApi))
    .map(f => (typeof f === 'object' ? { ...f } : f));
  state.selectedDb = req.dbConfig || null;
  state.apiConfig = req.apiConfig ? { ...req.apiConfig } : null;
  renderFileChips();
  return true;
}

// 失败恢复：把上一次需求和数据源放回输入框，用户改完再发；不会自动提交。
function restoreLastRequest() {
  const req = state.lastRequest;
  if (!req) {
    window.app.showToast('没有可恢复的请求，请重新输入需求', 'info');
    return;
  }
  if (state.isGenerating) {
    window.app.showToast('正在生成图表，请等待当前任务完成', 'info');
    return;
  }
  restoreLastDataSources();
  state.activeSkill = req.activeSkill ? { ...req.activeSkill } : null;
  if (req.kind === 'optimize' && req.optimizeChartId) {
    state.optimizeTarget = { chartId: req.optimizeChartId, title: req.optimizeTitle || '图表' };
  } else {
    state.optimizeTarget = null;
  }
  renderOptimizeChip();
  renderSkillChip();
  renderFileChips();
  const input = document.getElementById('prompt-input');
  if (input) {
    input.value = req.basePrompt || '';
    autoResize(input);
    input.focus();
    input.scrollIntoView({ block: 'nearest' });
  }
  window.app.showToast('已恢复到输入框，修改后按 Enter 重新发送', 'info');
}

function cancelTask() { sendToRust('cancelTask', {}); }

function newChat() {
  state.files = [];
  state.lastFiles = [];
  state.lastRequest = null;
  state.lastPreview = null;
  state.selectedDb = null;
  state.apiConfig = null;
  state.optimizeTarget = null;
  state.activeSkill = null;
  renderOptimizeChip();
  renderSkillChip();
  renderFileChips();
  hideChatCommandMenu();
  sendToRust('newChat', {});
}

function handleInputKey(e) {
  // 中文输入法组词中按 Enter 是“上屏”，不能当成发送
  if (e.isComposing || e.keyCode === 229) return;

  if (_chatCommandOpen) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      _moveChatCommand(e.key === 'ArrowDown' ? 1 : -1);
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      hideChatCommandMenu();
      return;
    }
    if (e.key === 'Tab') {
      hideChatCommandMenu();
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      runActiveChatCommand();
      return;
    }
  }

  // 支持 /skill 关键词：直接带着搜索词打开技能选择器
  if (e.key === 'Enter' && !e.shiftKey) {
    const input = document.getElementById('prompt-input');
    const match = input && input.value.match(/^\/(?:skill|技能)\s+(.+)$/i);
    if (match) {
      e.preventDefault();
      input.value = '';
      autoResize(input);
      openSkillPicker(match[1].trim());
      return;
    }
    e.preventDefault();
    sendPrompt();
  }
}

// 自动撑高输入框：逐字触发时合并到一帧内完成，避免每按一键都强制同步布局
const _resizeTargets = new Set();
let _resizeScheduled = false;

function autoResize(el) {
  if (!el) return;
  _resizeTargets.add(el);
  if (_resizeScheduled) return;
  _resizeScheduled = true;
  requestAnimationFrame(() => {
    _resizeScheduled = false;
    _resizeTargets.forEach(target => {
      target.style.height = 'auto';
      target.style.height = Math.min(target.scrollHeight, 120) + 'px';
    });
    _resizeTargets.clear();
  });
}

(function initChatCommandMenu() {
  const menu = document.getElementById('chatCommandMenu');
  if (menu) {
    menu.addEventListener('click', ev => {
      const item = ev.target.closest ? ev.target.closest('[data-command]') : null;
      if (item) runChatCommand(item.getAttribute('data-command'));
    });
  }
  document.addEventListener('pointerdown', ev => {
    if (!_chatCommandOpen) return;
    const current = document.getElementById('chatCommandMenu');
    const input = document.getElementById('prompt-input');
    if (current && current.contains(ev.target)) return;
    if (input && input === ev.target) return;
    hideChatCommandMenu();
  });
})();
