// ===== 工具函数 =====

// Rust -> JS 回调统一挂在 window.app；先建命名空间，避免后续脚本在 api.js
// 初始化之前赋值时中断整个内联脚本（sidebar.js 的文本查看器就用到了）。
window.app = window.app || {};

// ---- 聊天滚动：只在用户本来就在底部附近时跟随，避免打断向上翻阅 ----
let _scrollScheduled = false;

function isNearBottom(el, threshold) {
  if (!el) return true;
  const gap = el.scrollHeight - el.scrollTop - el.clientHeight;
  return gap <= (threshold == null ? AUTO_SCROLL_THRESHOLD : threshold);
}

// force=true 时无条件滚到底（用户自己发送消息、点击“回到最新”）
function scrollToBottom(opts) {
  const force = !!(opts && opts.force);
  const el = document.getElementById('chatMessages');
  if (!el) return;
  if (force) {
    state.followTail = true;
    state.unread = 0;
    updateScrollButton();
  } else if (!state.followTail) {
    state.unread++;
    updateScrollButton();
    return;
  }
  if (_scrollScheduled) return;
  _scrollScheduled = true;
  requestAnimationFrame(() => {
    _scrollScheduled = false;
    if (el) el.scrollTop = el.scrollHeight;
  });
}

function updateScrollButton() {
  const btn = document.getElementById('scrollBottomBtn');
  if (!btn) return;
  const show = !state.followTail;
  btn.classList.toggle('show', show);
  const badge = btn.querySelector('.scroll-bottom-count');
  if (badge) {
    badge.textContent = state.unread > 99 ? '99+' : String(state.unread);
    badge.style.display = state.unread > 0 ? 'inline-flex' : 'none';
  }
}

(function initChatScroll() {
  const el = document.getElementById('chatMessages');
  if (!el) return;
  el.addEventListener('scroll', () => {
    state.followTail = isNearBottom(el);
    if (state.followTail) state.unread = 0;
    updateScrollButton();
  }, { passive: true });
})();

// “回到最新”按钮贴在输入区上方：输入区高度会随文件 chip / 多行输入变化，
// 用 ResizeObserver 同步偏移，避免按钮压住输入框。
(function initScrollButtonOffset() {
  const area = document.querySelector('.chat-input-area');
  const btn = document.getElementById('scrollBottomBtn');
  if (!area || !btn) return;
  const sync = () => { btn.style.bottom = (area.offsetHeight + 12) + 'px'; };
  sync();
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(sync).observe(area);
})();

// 启动后把焦点放到输入框，用户打开应用即可直接输入
function focusPrompt() {
  const input = document.getElementById('prompt-input');
  if (input) input.focus();
}

window.addEventListener('load', () => setTimeout(focusPrompt, 80));

// ---- 输入防抖（搜索框逐字过滤不必每键都重建整个列表）----
function debounce(fn, wait) {
  let timer = null;
  return function () {
    const args = arguments;
    const ctx = this;
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      fn.apply(ctx, args);
    }, wait == null ? 120 : wait);
  };
}

function nowStr() {
  const d = new Date();
  return d.getHours().toString().padStart(2,'0') + ':' + d.getMinutes().toString().padStart(2,'0') + ':' + d.getSeconds().toString().padStart(2,'0');
}

function escHtml(s) {
  if (s == null) return '';
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

function escAttr(s) {
  if (s == null) return '';
  return String(s).replace(/\\/g,'\\\\').replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/'/g,'&#39;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

// 下载文件名：去掉 Windows 非法字符，保留中文；空值回退 export
function _dpSafeFilename(name, ext) {
  const base = String(name == null ? 'export' : name).replace(/[\\/:*?"<>|]/g, '_').trim() || 'export';
  return base + (ext || '');
}

// ---- 剪贴板：优先异步 API，不可用时退回隐藏 textarea + execCommand ----
function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.top = '-1000px';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand && document.execCommand('copy');
      document.body.removeChild(ta);
      ok ? resolve() : reject(new Error('copy command rejected'));
    } catch (e) {
      reject(e);
    }
  });
}

// ---- 全局异常兜底：不再静默失败，控制台必记、Toast 限流 ----
let _lastErrorAt = 0;
function reportFrontendError(kind, detail) {
  console.error('[Frontend]', kind, detail);
  const now = Date.now();
  if (now - _lastErrorAt < 5000) return;
  _lastErrorAt = now;
  if (window.app && window.app.showToast) {
    window.app.showToast('界面出现异常，已记录到控制台', 'error');
  }
}

window.addEventListener('error', e => reportFrontendError('脚本错误', e && e.message));
window.addEventListener('unhandledrejection', e => {
  const reason = e && e.reason;
  reportFrontendError('异步错误', (reason && (reason.message || reason)) || 'unknown');
});

// ---- 统一确认弹窗 / 弹窗焦点管理 ----
// 所有破坏性操作走同一个 Promise 确认框，避免原生 confirm 的样式割裂，
// 同时记录打开前的焦点，关闭后能回到触发按钮。
let _confirmResolve = null;
let _overlayFocusStack = [];

function rememberOverlayFocus() {
  const active = document.activeElement;
  _overlayFocusStack.push(active && active !== document.body ? active : null);
}

function restoreOverlayFocus() {
  const target = _overlayFocusStack.pop();
  if (target && target.isConnected && typeof target.focus === 'function') {
    setTimeout(() => target.focus(), 0);
  }
}

function showConfirm(options) {
  const modal = document.getElementById('confirmModal');
  const opts = Object.assign({
    title: '确认操作',
    message: '',
    confirmText: '确定',
    cancelText: '取消',
    danger: true,
    icon: '⚠️',
  }, options || {});
  if (!modal) return Promise.resolve(window.confirm((opts.title ? opts.title + '\n' : '') + opts.message));

  // 极端情况下连续触发：先把上一个确认框按取消结束，避免 Promise 悬挂。
  if (_confirmResolve) settleConfirm(false);

  const title = document.getElementById('confirmTitle');
  const body = document.getElementById('confirmBody');
  const icon = document.getElementById('confirmIcon');
  const ok = document.getElementById('confirmOkBtn');
  const cancel = document.getElementById('confirmCancelBtn');
  if (title) title.textContent = opts.title;
  if (body) body.textContent = opts.message;
  if (icon) icon.textContent = opts.icon || '';
  if (ok) {
    ok.textContent = opts.confirmText || '确定';
    ok.className = 'btn ' + (opts.danger ? 'btn-danger' : 'btn-primary');
  }
  if (cancel) cancel.textContent = opts.cancelText || '取消';

  rememberOverlayFocus();
  modal.classList.add('show');
  setTimeout(() => { if (cancel) cancel.focus(); }, 20);
  return new Promise(resolve => { _confirmResolve = resolve; });
}

function settleConfirm(value) {
  const modal = document.getElementById('confirmModal');
  const wasOpen = !!(modal && modal.classList.contains('show')) || !!_confirmResolve;
  if (modal) modal.classList.remove('show');
  const resolve = _confirmResolve;
  _confirmResolve = null;
  if (!wasOpen) return;
  restoreOverlayFocus();
  if (resolve) resolve(!!value);
}

function acceptConfirm() { settleConfirm(true); }
function cancelConfirm() { settleConfirm(false); }

// ---- 通用单行/多行输入弹窗：替代原生 prompt()，保持统一外观与键盘行为 ----
let _promptResolve = null;

function showPromptDialog(options) {
  const modal = document.getElementById('promptModal');
  const opts = Object.assign({
    title: '修改提示词',
    subtitle: '修改后不会自动重新生成',
    value: '',
    placeholder: '',
    hint: 'Ctrl+Enter 保存，Esc 取消',
    confirmText: '保存',
  }, options || {});
  if (!modal) return Promise.resolve(window.prompt(opts.title, opts.value));

  if (_promptResolve) settlePromptDialog(null);
  const title = document.getElementById('promptDialogTitle');
  const sub = document.getElementById('promptDialogSub');
  const input = document.getElementById('promptDialogInput');
  const hint = document.getElementById('promptDialogHint');
  const ok = document.getElementById('promptDialogOk');
  if (title) title.textContent = opts.title;
  if (sub) sub.textContent = opts.subtitle;
  if (input) {
    input.value = opts.value || '';
    input.placeholder = opts.placeholder || '';
  }
  if (hint) hint.textContent = opts.hint;
  if (ok) ok.textContent = opts.confirmText || '保存';

  rememberOverlayFocus();
  modal.classList.add('show');
  setTimeout(() => {
    if (!input) return;
    input.focus();
    input.select();
  }, 20);
  return new Promise(resolve => { _promptResolve = resolve; });
}

function settlePromptDialog(value) {
  const modal = document.getElementById('promptModal');
  const wasOpen = !!(modal && modal.classList.contains('show')) || !!_promptResolve;
  if (modal) modal.classList.remove('show');
  const resolve = _promptResolve;
  _promptResolve = null;
  if (!wasOpen) return;
  restoreOverlayFocus();
  if (resolve) resolve(value);
}

function acceptPromptDialog() {
  const input = document.getElementById('promptDialogInput');
  const value = input ? input.value.trim() : '';
  if (!value) {
    if (input) input.focus();
    if (window.app && window.app.showToast) window.app.showToast('内容不能为空', 'info');
    return;
  }
  settlePromptDialog(value);
}

function cancelPromptDialog() { settlePromptDialog(null); }

// ===== 浮层统一管理（MutationObserver 驱动，零侵入） =====
// 12 个浮层根的 .show 开关散落在各模块；这里监听 class 变化统一做三件事：
// 维护打开栈（Esc 关最上层）、打开时把焦点移入浮层、关闭时把焦点还给触发元素，
// 并给背景 .app 设 inert。所有新浮层只要用 classList.toggle('show') 即自动纳入。
const _OVERLAY_IDS = ['confirmModal', 'promptModal', 'onboardingModal', 'themeBuilderModal', 'skillPickerModal', 'skillManagerModal', 'chartViewer', 'dataPreviewModal', 'textReaderModal', 'settingsModal', 'dbSelectorModal', 'apiConfigModal'];
const _overlayStack = []; // [{el, trigger}]

function _overlayStackTop() {
  return _overlayStack.length ? _overlayStack[_overlayStack.length - 1].el : null;
}

function _updateAppInert() {
  const app = document.querySelector('.app');
  if (app) app.inert = _overlayStack.length > 0;
}

function _onOverlayShown(el) {
  if (_overlayStack.some(e => e.el === el)) return;
  const trigger = (document.activeElement && !el.contains(document.activeElement)) ? document.activeElement : null;
  _overlayStack.push({ el, trigger });
  el.setAttribute('aria-modal', 'true');
  if (!el.getAttribute('role')) el.setAttribute('role', 'dialog');
  _updateAppInert();
  // 调用方可能自己聚焦（如编辑器输入框）；延迟检查，仅当浮层内仍无焦点时移入
  setTimeout(function() {
    if (!el.classList.contains('show')) return;
    if (el.contains(document.activeElement)) return;
    const items = _focusableIn(el);
    (items[0] || el).focus();
  }, 60);
}

function _onOverlayHidden(el) {
  const i = _overlayStack.findIndex(e => e.el === el);
  const trigger = i !== -1 ? _overlayStack[i].trigger : null;
  if (i !== -1) _overlayStack.splice(i, 1);
  _updateAppInert();
  // 调用方常自带焦点还原（restoreOverlayFocus 等）；仅在当前无焦点时归还
  setTimeout(function() {
    const ae = document.activeElement;
    if ((!ae || ae === document.body) && trigger && trigger.isConnected && typeof trigger.focus === 'function') trigger.focus();
  }, 0);
}

(function() {
  const targets = _OVERLAY_IDS.map(id => document.getElementById(id)).filter(Boolean);
  const obs = new MutationObserver(function(muts) {
    muts.forEach(function(m) {
      const el = m.target;
      const shown = el.classList.contains('show');
      const was = (m.oldValue || '').split(' ').indexOf('show') !== -1;
      if (shown && !was) _onOverlayShown(el);
      else if (!shown && was) _onOverlayHidden(el);
    });
  });
  targets.forEach(function(el) {
    obs.observe(el, { attributes: true, attributeFilter: ['class'], attributeOldValue: true });
    if (el.classList.contains('show')) _onOverlayShown(el);
  });
})();

// 遮罩点击关闭（F2 第一批）：原先分散在 HTML 里的
// onclick="if(event.target===this)closeXxx()" 统一收敛到这里。
// onboarding（引导必须走完）与 confirm/prompt（有专门确认逻辑）不在此列。
const _OVERLAY_MASK_CLOSE = [
  ['chartViewer', 'closeChartViewer'],
  ['textReaderModal', 'closeTextReader'],
  ['settingsModal', 'closeSettings'],
  ['skillManagerModal', 'closeSkillManager'],
  ['skillPickerModal', 'closeSkillPicker'],
  ['dataPreviewModal', 'closeDataPreview'],
  ['themeBuilderModal', 'closeThemeBuilder'],
  ['onboardingModal', 'closeOnboarding'],
  ['dbSelectorModal', null], // 无专门关闭函数：直接移除 show
];
_OVERLAY_MASK_CLOSE.forEach(function(pair) {
  const el = document.getElementById(pair[0]);
  if (!el) return;
  el.addEventListener('click', function(ev) {
    if (ev.target !== el) return;
    const name = pair[1];
    if (name && typeof window[name] === 'function') window[name]();
    else el.classList.remove('show');
  });
});

function _topmostOverlayEl() {
  const top = _overlayStackTop();
  if (top) return top;
  const ids = ['confirmModal', 'promptModal', 'onboardingModal', 'themeBuilderModal', 'skillPickerModal', 'skillManagerModal', 'chartViewer', 'dataPreviewModal', 'settingsModal', 'dbSelectorModal', 'apiConfigModal', 'textReaderModal'];
  for (const id of ids) {
    const el = document.getElementById(id);
    if (!el) continue;
    if (el.classList.contains('show') || (id === 'chartViewer' && el.style.display === 'flex')) return el;
  }
  return null;
}

function _focusableIn(root) {
  if (!root) return [];
  const selector = 'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  return Array.from(root.querySelectorAll(selector)).filter(el => {
    if (el.getAttribute('aria-hidden') === 'true') return false;
    return !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  });
}

// ---- Esc 关闭最上层浮层；Tab 在当前弹窗内循环 ----
function _overlayVisible(id) {
  const el = document.getElementById(id);
  return !!(el && el.classList.contains('show'));
}

function closeTopmostOverlay() {
  if (_overlayVisible('confirmModal')) return cancelConfirm(), true;
  if (_overlayVisible('promptModal')) return cancelPromptDialog(), true;
  if (_overlayVisible('onboardingModal') && typeof closeOnboarding === 'function') return closeOnboarding(), true;
  if (_overlayVisible('themeBuilderModal') && typeof closeThemeBuilder === 'function') return closeThemeBuilder(), true;
  if (_overlayVisible('skillPickerModal') && typeof closeSkillPicker === 'function') return closeSkillPicker(), true;
  if (_overlayVisible('skillManagerModal') && typeof closeSkillManager === 'function') return closeSkillManager(), true;
  if (_overlayVisible('chartViewer') && typeof closeChartViewer === 'function') return closeChartViewer(), true;
  if (_overlayVisible('dataPreviewModal') && typeof closeDataPreview === 'function') return closeDataPreview(), true;
  if (_overlayVisible('textReaderModal') && typeof closeTextReader === 'function') return closeTextReader(), true;
  if (_overlayVisible('settingsModal') && typeof closeSettings === 'function') return closeSettings(), true;
  if (_overlayVisible('dbSelectorModal')) return document.getElementById('dbSelectorModal').classList.remove('show'), true;
  if (_overlayVisible('apiConfigModal')) return document.getElementById('apiConfigModal').classList.remove('show'), true;
  if (typeof closeCleanupModal === 'function') {
    const el = document.getElementById('cleanupModal');
    if (el && el.style.display !== 'none') return closeCleanupModal(), true;
  }
  return false;
}

document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && closeTopmostOverlay()) {
    e.preventDefault();
    return;
  }
  if (e.key === 'Tab') {
    const overlay = _topmostOverlayEl();
    if (!overlay) return;
    const items = _focusableIn(overlay);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (!overlay.contains(active)) {
      e.preventDefault();
      first.focus();
    } else if (e.shiftKey && active === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && active === last) {
      e.preventDefault();
      first.focus();
    }
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && _overlayVisible('promptModal')) {
    e.preventDefault();
    acceptPromptDialog();
    return;
  }
  // 弹窗内 Ctrl/Cmd+S：保存当前设置或技能（确认框打开时不穿透到下层）
  if ((e.ctrlKey || e.metaKey) && String(e.key || '').toLowerCase() === 's') {
    e.preventDefault();
    if (_overlayVisible('confirmModal')) return;
    if (_overlayVisible('skillManagerModal') && typeof saveCurrentSkill === 'function') {
      saveCurrentSkill();
    } else if (_overlayVisible('settingsModal') && typeof saveSettings === 'function') {
      saveSettings();
    }
  }
});

// ===== 轻量工具提示：给图标按钮和需要解释的控件补上悬浮说明 =====
// 原生 title 的提示出现慢、样式不可控，而且在按钮上会和 aria-label 重复。
// 这里统一接管 [data-tip] / [title]：鼠标悬浮 320ms 后显示，键盘聚焦立即显示；
// title 会迁移到 data-tip，避免和浏览器原生提示同时出现。
const UI_TIP_DELAY = 320;
const UI_TIP_GAP = 8;
let _tipEl = null;
let _tipTarget = null;
let _tipTimer = null;

function _ensureTipEl() {
  if (_tipEl) return _tipEl;
  _tipEl = document.createElement('div');
  _tipEl.className = 'ui-tooltip';
  _tipEl.id = 'uiTooltip';
  _tipEl.setAttribute('role', 'tooltip');
  document.body.appendChild(_tipEl);
  return _tipEl;
}

function _tipText(el) {
  if (!el) return '';
  let text = el.getAttribute('data-tip');
  if (!text) {
    const title = el.getAttribute('title');
    if (title) {
      text = title;
      el.setAttribute('data-tip', title);
      el.removeAttribute('title');
    }
  }
  return String(text || '').trim();
}

function _restoreTipDescribedBy(el) {
  if (!el) return;
  if (el.hasAttribute('data-tip-describedby')) {
    const old = el.getAttribute('data-tip-describedby');
    if (old) el.setAttribute('aria-describedby', old);
    else el.removeAttribute('aria-describedby');
    el.removeAttribute('data-tip-describedby');
  }
}

function _placeTip(target, tip) {
  const rect = target.getBoundingClientRect();
  if (!rect.width && !rect.height) return false;

  // 先设置文本再测量；tooltip 仍处于 visibility:hidden，不会闪烁。
  tip.style.visibility = 'hidden';
  tip.classList.add('show');
  const size = tip.getBoundingClientRect();
  const vw = window.innerWidth || document.documentElement.clientWidth;
  const vh = window.innerHeight || document.documentElement.clientHeight;
  const margin = 8;
  const canTop = rect.top >= size.height + UI_TIP_GAP + margin;
  const canBottom = vh - rect.bottom >= size.height + UI_TIP_GAP + margin;
  const preferred = target.getAttribute('data-tip-placement');
  const placement = preferred || (canTop || !canBottom ? 'top' : 'bottom');

  let top = placement === 'top'
    ? rect.top - size.height - UI_TIP_GAP
    : rect.bottom + UI_TIP_GAP;
  let left = rect.left + rect.width / 2 - size.width / 2;
  left = Math.max(margin, Math.min(left, vw - size.width - margin));
  top = Math.max(margin, Math.min(top, vh - size.height - margin));

  tip.style.left = Math.round(left) + 'px';
  tip.style.top = Math.round(top) + 'px';
  tip.dataset.placement = placement;
  // 箭头始终指向目标中心；靠近屏幕边缘时夹在圆角范围内。
  const arrow = Math.max(12, Math.min(size.width - 12, rect.left + rect.width / 2 - left));
  tip.style.setProperty('--tip-arrow', arrow + 'px');
  tip.style.visibility = '';
  return true;
}

function showUiTooltip(target, immediate) {
  const text = _tipText(target);
  if (!text) return;
  if (_tipTarget === target && _tipEl && _tipEl.classList.contains('show')) return;

  clearTimeout(_tipTimer);
  if (_tipTarget && _tipTarget !== target) hideUiTooltip();
  // 立即记下目标：这样 pointerout 能在 320ms 延迟到期前取消待显示的提示。
  _tipTarget = target;

  _tipTimer = setTimeout(() => {
    if (_tipTarget !== target || !target.isConnected) return;
    const tip = _ensureTipEl();
    tip.textContent = text;

    const current = target.getAttribute('aria-describedby') || '';
    if (current.split(/\s+/).indexOf('uiTooltip') < 0) {
      target.setAttribute('data-tip-describedby', current);
      target.setAttribute('aria-describedby', (current + ' uiTooltip').trim());
    }
    if (!_placeTip(target, tip)) hideUiTooltip();
  }, immediate ? 0 : UI_TIP_DELAY);
}

function hideUiTooltip() {
  clearTimeout(_tipTimer);
  _tipTimer = null;
  if (_tipTarget) _restoreTipDescribedBy(_tipTarget);
  _tipTarget = null;
  if (_tipEl) _tipEl.classList.remove('show');
}

function _tipTargetFromEvent(e) {
  const node = e && e.target;
  if (!node || node.nodeType !== 1 || !node.closest) return null;
  return node.closest('[data-tip], [title]');
}

(function initUiTooltip() {
  document.addEventListener('pointerover', e => {
    if (e.pointerType === 'touch') return;
    const target = _tipTargetFromEvent(e);
    if (!target || target === _tipTarget) return;
    showUiTooltip(target, false);
  });

  document.addEventListener('pointerout', e => {
    const target = _tipTargetFromEvent(e);
    if (!target) return;
    const related = e.relatedTarget;
    if (related && target.contains(related)) return;
    if (_tipTarget === target) hideUiTooltip();
  });

  document.addEventListener('focusin', e => {
    const target = _tipTargetFromEvent(e);
    if (!target || target === _tipTarget) return;
    // 鼠标点击也会触发 focus，只在键盘聚焦（:focus-visible）时显示。
    let visible = true;
    try { visible = target.matches(':focus-visible'); } catch (err) { visible = true; }
    if (visible) showUiTooltip(target, true);
  });

  document.addEventListener('focusout', e => {
    const target = _tipTargetFromEvent(e);
    if (target && _tipTarget === target) hideUiTooltip();
  });

  document.addEventListener('pointerdown', hideUiTooltip, true);
  document.addEventListener('click', hideUiTooltip, true);
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') hideUiTooltip();
  });
  window.addEventListener('scroll', hideUiTooltip, true);
  window.addEventListener('resize', hideUiTooltip);
})();

// 键盘可达：建议卡片是 div，补上 Enter / Space 激活（与点击等价）
document.addEventListener('keydown', e => {
  if (e.key !== 'Enter' && e.key !== ' ') return;
  const card = e.target.closest ? e.target.closest('.suggestion-card[role="button"]') : null;
  if (card && e.target === card) {
    e.preventDefault();
    card.click();
  }
});

// ===== 数据文件入口 =====

// 打开系统文件选择框；聊天模式支持多选（Excel 多表对比、批量图片/PDF）
function pickDataFile() {
  if (state.isGenerating) {
    window.app.showToast('正在生成图表，请完成后再添加文件', 'info');
    return;
  }
  sendToRust('attachFile', {});
}

// ===== 拖拽上传 =====
// 拖入的是浏览器 File 对象，WebView 拿不到真实路径；这里把内容读成 data URL
// 交给 Rust 落到临时目录，再按普通本地文件加入对话。单次总量限制在 8MB，
// 更大的文件仍走系统文件选择框（Rust 直接流式读取，不受桥接大小限制）。
const DROP_TOTAL_MAX = 8 * 1024 * 1024;
let _dropDepth = 0;

function _hasFileDrag(e) {
  const dt = e && e.dataTransfer;
  if (!dt) return false;
  const types = dt.types ? Array.from(dt.types) : [];
  return types.indexOf('Files') >= 0 || !!(dt.files && dt.files.length > 0);
}

function _showDropOverlay() {
  const el = document.getElementById('dropOverlay');
  if (!el) return;
  el.classList.add('show');
  el.setAttribute('aria-hidden', 'false');
}

function _hideDropOverlay() {
  _dropDepth = 0;
  const el = document.getElementById('dropOverlay');
  if (!el) return;
  el.classList.remove('show');
  el.setAttribute('aria-hidden', 'true');
}

function _dropExtAllowed(name) {
  const exts = (typeof FILE_DATA_EXTS !== 'undefined') ? FILE_DATA_EXTS : ['.csv', '.xlsx', '.xls', '.json', '.pdf', '.png', '.jpg', '.jpeg'];
  const target = String(name || '').toLowerCase();
  const dot = target.lastIndexOf('.');
  return dot >= 0 && exts.indexOf(target.slice(dot)) >= 0;
}

function _readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('读取文件失败'));
    reader.readAsDataURL(file);
  });
}

// 文本 -> base64（示例数据走和拖拽相同的 saveDroppedFiles 通道）
function _utf8ToBase64(text) {
  const source = String(text || '');
  if (typeof TextEncoder !== 'undefined' && typeof btoa === 'function') {
    const bytes = new TextEncoder().encode(source);
    let binary = '';
    for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
    return btoa(binary);
  }
  return btoa(unescape(encodeURIComponent(source)));
}

function _handleDroppedFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  if (state.isGenerating) {
    window.app.showToast('正在生成图表，请完成后再添加文件', 'info');
    return;
  }
  const accepted = [];
  const rejected = [];
  let total = 0;
  files.forEach(file => {
    if (!_dropExtAllowed(file.name)) {
      rejected.push(file.name + '（格式不支持）');
      return;
    }
    if (!file.size) {
      rejected.push(file.name + '（空文件）');
      return;
    }
    total += file.size || 0;
    accepted.push(file);
  });
  if (!accepted.length) {
    window.app.showToast('没有可添加的数据文件：' + rejected.slice(0, 2).join('、'), 'error');
    return;
  }
  if (total > DROP_TOTAL_MAX) {
    window.app.showToast('拖入文件共 ' + (total / 1024 / 1024).toFixed(1) + 'MB，超过 8MB；请改用附件按钮选择', 'info');
    pickDataFile();
    return;
  }
  if (rejected.length) {
    window.app.showToast('已跳过 ' + rejected.length + ' 个不支持的文件', 'info');
  }
  window.app.showToast('正在添加 ' + accepted.length + ' 个文件…', 'info');
  Promise.all(accepted.map(file => _readFileAsDataUrl(file).then(dataUrl => ({ name: file.name, dataUrl: dataUrl }))))
    .then(items => sendToRust('saveDroppedFiles', { files: items }))
    .catch(err => window.app.showToast('读取拖入文件失败：' + (err && err.message ? err.message : '未知错误'), 'error'));
}

(function initDropUpload() {
  if (!document.body) return;
  window.addEventListener('dragenter', e => {
    if (!_hasFileDrag(e)) return;
    e.preventDefault();
    _dropDepth++;
    _showDropOverlay();
  });
  window.addEventListener('dragover', e => {
    if (!_hasFileDrag(e)) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
  });
  window.addEventListener('dragleave', e => {
    if (!_hasFileDrag(e)) return;
    e.preventDefault();
    _dropDepth = Math.max(0, _dropDepth - 1);
    if (_dropDepth === 0) _hideDropOverlay();
  });
  window.addEventListener('drop', e => {
    if (!_hasFileDrag(e)) return;
    e.preventDefault();
    _hideDropOverlay();
    _handleDroppedFiles(e.dataTransfer && e.dataTransfer.files);
  });
})();

// ===== 文案本地化辅助（V7/V8）=====
// 后端下发的是 SUCCESS/FAILED 英文状态码与 ISO 时间，界面直接显示不友好。
function statusLabel(st) {
  const m = { success: '已完成', failed: '失败', running: '进行中', pending: '等待中', cancelled: '已取消' };
  return m[String(st || '').toLowerCase()] || (st || '');
}

function timeLabel(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso).substring(0, 16);
  const p = n => (n < 10 ? '0' : '') + n;
  return (d.getMonth() + 1) + '月' + d.getDate() + '日 ' + p(d.getHours()) + ':' + p(d.getMinutes());
}

// 图表类型英文名 → 中文（未知类型原样返回）
function chartTypeLabel(t) {
  const m = {
    line: '折线图', bar: '柱状图', pie: '饼图', scatter: '散点图', area: '面积图',
    histogram: '直方图', boxplot: '箱线图', heatmap: '热力图', treemap: '矩形树图',
    gauge: '仪表盘', funnel: '漏斗图', map: '地图', sunburst: '旭日图',
    wordcloud: '词云图', themeriver: '主题河流图', sankey: '桑基图', graph: '关系图',
    radar: '雷达图', parallel: '平行坐标图', effectscatter: '涟漪散点图',
    liquidfill: '水球图', tree: '树图',
  };
  const k = String(t || '').toLowerCase();
  return m[k] || (t || '');
}

// 图表卡片/查看器的友好标题：资产缺标题时文件名（chart_1_20261208_170637.html）
// 直接展示没有信息量，换成「类型 · 时间」。
function friendlyChartTitle(item) {
  const t = String(item.title || '');
  if (!/^chart_[^\\/]+\.html$/i.test(t)) return t || chartTypeLabel(item.chartType) || '图表';
  const m = t.match(/^chart_\d+_(\d{8})_(\d{6})\.html$/i);
  const typeText = chartTypeLabel(item.chartType) || '图表';
  if (m) {
    const d = m[1], tm = m[2];
    return typeText + ' · ' + (+d.slice(4, 6)) + '月' + (+d.slice(6, 8)) + '日 ' + tm.slice(0, 2) + ':' + tm.slice(2, 4);
  }
  return typeText + ' · ' + t.replace(/^chart_/i, '').replace(/\.html$/i, '');
}

// ===== 界面主题（三态：跟随系统 / 浅色 / 深色） =====
// 暗色令牌见 app.css 的 [data-theme="dark"] 与 prefers-color-scheme 块。
function applyUiTheme(t) {
  const root = document.documentElement;
  if (t === 'dark' || t === 'light') root.dataset.theme = t;
  else delete root.dataset.theme;
}

function _syncThemeButtons() {
  const t = state.uiTheme || 'system';
  document.querySelectorAll('.theme-switch [data-ui-theme]').forEach(b => {
    b.classList.toggle('active', b.dataset.uiTheme === t);
    b.setAttribute('aria-pressed', b.dataset.uiTheme === t ? 'true' : 'false');
  });
}

function setUiTheme(t) {
  state.uiTheme = (t === 'light' || t === 'dark') ? t : 'system';
  applyUiTheme(state.uiTheme);
  _syncThemeButtons();
  if (typeof _persistUiState === 'function') _persistUiState();
}

// 界面当前有效主题（跟随系统时查 prefers-color-scheme）
function _effectiveTheme() {
  const t = document.documentElement.dataset.theme;
  if (t === 'dark' || t === 'light') return t;
  try { return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'; }
  catch (e) { return 'light'; }
}

// 后端状态探测：先切成“检查中”，避免点击后没有任何反馈。
function checkBackend() {
  const el = document.getElementById('backendStatus');
  const text = document.getElementById('backendStatusText');
  if (el) {
    el.classList.remove('ok', 'offline');
    el.classList.add('checking');
  }
  if (text) text.textContent = '检查连接…';
  const setupBtn = document.getElementById('welcomeSetupBtn');
  if (setupBtn && state.backendOnline === false) setupBtn.textContent = '检查中…';
  sendToRust('checkBackend', {});
}

// 后端离线自动重连（指数退避 1s→2s→5s→10s 封顶）：源码模式先开前端后起后端、
// 或后端临时重启时，状态自动从"服务未连接"恢复，不需要用户手动点检查。
// 在线即停并重置退避；重连只发 checkBackend 探测，绝不自动重发任务。
var _backendRetryTimer = null;
var _backendRetryDelay = 1000;
function _clearBackendRetry() {
  if (_backendRetryTimer) { clearTimeout(_backendRetryTimer); _backendRetryTimer = null; }
  _backendRetryDelay = 1000;
}
function _scheduleBackendRetry() {
  if (_backendRetryTimer) return;
  _backendRetryTimer = setTimeout(function() {
    _backendRetryTimer = null;
    checkBackend();
  }, _backendRetryDelay);
  _backendRetryDelay = Math.min(_backendRetryDelay * 2, 10000);
}

// ===== 初始化 =====
sendToRust('loadHistory', {});
checkBackend();
