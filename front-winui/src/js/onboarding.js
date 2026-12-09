// ===== 首次使用引导（可重复观看）=====
// 目标：不要求用户编辑 .env 或理解模型网关，第一次启动就能完成
// 「配置模型 → 添加数据 → 描述需求 → 查看/优化」闭环。

// 官方文档（2026）：OpenAI 兼容 base_url 为 https://api.deepseek.com，
// 默认模型 deepseek-flash；模型名会随官方升级映射，不在这里锁定旧名称。
const ONBOARDING_DEEPSEEK_URL = 'https://api.deepseek.com';
const ONBOARDING_DEEPSEEK_MODEL = 'deepseek-flash';
const ONBOARDING_STEPS = 4;

let _onboardingStep = 0;
let _onboardingProvider = 'deepseek';

function _onboardingActiveModel() {
  return (state.modelConfigs || []).filter(m => m && m.enabled && !m._draft)[0] || null;
}

function _onboardingSetStatus(text, cls) {
  const el = document.getElementById('onboardingModelStatus');
  if (!el) return;
  el.textContent = text || '';
  el.className = 'onboarding-model-status' + (cls ? ' ' + cls : '');
}

function _renderOnboardingStep() {
  document.querySelectorAll('.onboarding-step').forEach(step => {
    step.classList.toggle('active', Number(step.getAttribute('data-onboarding-step')) === _onboardingStep);
  });
  document.querySelectorAll('.onboarding-dot').forEach(dot => {
    const idx = Number(dot.getAttribute('data-onboarding-step'));
    dot.classList.toggle('active', idx === _onboardingStep);
    dot.classList.toggle('done', idx < _onboardingStep);
    if (idx === _onboardingStep) dot.setAttribute('aria-current', 'step');
    else dot.removeAttribute('aria-current');
  });
  const back = document.getElementById('onboardingBack');
  if (back) back.style.display = _onboardingStep === 0 ? 'none' : '';
  const next = document.getElementById('onboardingNext');
  if (next) next.textContent = _onboardingStep === 0 ? '保存并继续' : (_onboardingStep === 3 ? '开始使用' : '下一步');
  const hint = document.getElementById('onboardingFooterHint');
  if (hint) {
    hint.textContent = [
      '先配置模型，再开始生成第一张图。',
      '添加文件后继续；右侧设置里还可以连接数据库/API。',
      '点一个示例填入需求，或自己写；发送前可以继续修改。',
      '生成后可以用查看器调整，也可以用资产页管理版本。',
    ][_onboardingStep] || '';
  }
  if (_onboardingStep === 0) _renderOnboardingStatus();
  const active = document.querySelector('.onboarding-step.active');
  const focusTarget = active && active.querySelector('input, button, textarea');
  if (focusTarget && _onboardingStep === 0) {
    setTimeout(() => focusTarget.focus(), 30);
  }
}

function _renderOnboardingStatus() {
  const active = _onboardingActiveModel();
  if (!active) {
    _onboardingSetStatus('还没有启用模型。配置保存后，欢迎页会显示模型状态。');
    return;
  }
  const label = active.name || active.modelType || '当前模型';
  const model = active.modelType ? '（' + active.modelType + '）' : '';
  _onboardingSetStatus('当前启用：' + label + model + '。留空 API Key 会保留已保存的 Key。', 'ok');
}

function openOnboarding() {
  const modal = document.getElementById('onboardingModal');
  if (!modal || modal.classList.contains('show')) return;
  const active = _onboardingActiveModel();
  _onboardingProvider = active && /deepseek\.com/i.test(active.modelUrl || '') ? 'deepseek' : (active ? 'custom' : 'deepseek');

  const dsKey = document.getElementById('onboardingDeepseekKey');
  if (dsKey) dsKey.value = '';
  const customName = document.getElementById('onboardingCustomName');
  const customModel = document.getElementById('onboardingCustomModel');
  const customUrl = document.getElementById('onboardingCustomUrl');
  const customKey = document.getElementById('onboardingCustomKey');
  if (customName) customName.value = active && !/deepseek\.com/i.test(active.modelUrl || '') ? (active.name || '') : '';
  if (customModel) customModel.value = active && !/deepseek\.com/i.test(active.modelUrl || '') ? (active.modelType || '') : '';
  if (customUrl) customUrl.value = active && !/deepseek\.com/i.test(active.modelUrl || '') ? (active.modelUrl || '') : '';
  if (customKey) customKey.value = '';

  selectOnboardingProvider(_onboardingProvider);
  _onboardingStep = 0;
  _renderOnboardingStep();
  rememberOverlayFocus();
  modal.classList.add('show');
}

function selectOnboardingProvider(provider) {
  _onboardingProvider = provider === 'custom' ? 'custom' : 'deepseek';
  const deepseekFields = document.getElementById('onboardingDeepseekFields');
  const customFields = document.getElementById('onboardingCustomFields');
  if (deepseekFields) deepseekFields.style.display = _onboardingProvider === 'deepseek' ? 'block' : 'none';
  if (customFields) customFields.style.display = _onboardingProvider === 'custom' ? 'block' : 'none';
  const dsBtn = document.getElementById('onboardingProviderDeepseek');
  const customBtn = document.getElementById('onboardingProviderCustom');
  if (dsBtn) {
    dsBtn.classList.toggle('active', _onboardingProvider === 'deepseek');
    dsBtn.setAttribute('aria-pressed', _onboardingProvider === 'deepseek' ? 'true' : 'false');
  }
  if (customBtn) {
    customBtn.classList.toggle('active', _onboardingProvider === 'custom');
    customBtn.setAttribute('aria-pressed', _onboardingProvider === 'custom' ? 'true' : 'false');
  }
  _renderOnboardingStatus();
}

function _onboardingValue(id) {
  return String((document.getElementById(id) || {}).value || '').trim();
}

function _saveOnboardingModel() {
  const configs = state.modelConfigs = state.modelConfigs || [];
  let name;
  let modelUrl;
  let modelType;
  let apiKey;
  let existing;

  if (_onboardingProvider === 'deepseek') {
    name = 'DeepSeek 官方';
    modelUrl = ONBOARDING_DEEPSEEK_URL;
    modelType = ONBOARDING_DEEPSEEK_MODEL;
    existing = configs.filter(m => m && /deepseek\.com/i.test(m.modelUrl || ''))[0] || null;
    apiKey = _onboardingValue('onboardingDeepseekKey');
    if (!apiKey && existing && !existing._draft) apiKey = existing.modelApiKey || '';
    if (!apiKey) {
      window.app.showToast('请填写 DeepSeek API Key', 'error');
      const input = document.getElementById('onboardingDeepseekKey');
      if (input) input.focus();
      return false;
    }
  } else {
    name = _onboardingValue('onboardingCustomName') || '自定义模型';
    modelUrl = _onboardingValue('onboardingCustomUrl');
    modelType = _onboardingValue('onboardingCustomModel');
    apiKey = _onboardingValue('onboardingCustomKey');
    if (!modelUrl) {
      window.app.showToast('请填写 API URL', 'error');
      const input = document.getElementById('onboardingCustomUrl');
      if (input) input.focus();
      return false;
    }
    try {
      const parsed = new URL(modelUrl);
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') throw new Error('bad protocol');
    } catch (e) {
      window.app.showToast('API URL 需要是 http:// 或 https:// 开头的完整地址', 'error');
      const input = document.getElementById('onboardingCustomUrl');
      if (input) input.focus();
      return false;
    }
    if (!modelType) {
      window.app.showToast('请填写模型名称，例如 deepseek-chat', 'error');
      const input = document.getElementById('onboardingCustomModel');
      if (input) input.focus();
      return false;
    }
    existing = configs.filter(m => m && m.modelUrl === modelUrl)[0] || null;
    if (!apiKey && existing && !existing._draft) apiKey = existing.modelApiKey || '';
  }

  let target = existing;
  if (target) {
    target.name = name;
    target.modelType = modelType;
    target.modelUrl = modelUrl;
    if (apiKey) target.modelApiKey = apiKey;
    target.enabled = true;
    delete target._draft;
  } else {
    target = {
      id: 'model_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6),
      name: name,
      modelType: modelType,
      modelUrl: modelUrl,
      modelApiKey: apiKey || '',
      enabled: true,
    };
    configs.push(target);
  }
  configs.forEach(m => { if (m && m !== target) m.enabled = false; });

  if (typeof _persistModelConfigs === 'function') _persistModelConfigs();
  if (typeof renderModelList === 'function') renderModelList();
  state.modelName = name;
  _onboardingSetStatus('已保存「' + name + '」。回到主界面后，顶部会显示模型是否就绪。', 'ok');
  window.app.showToast('模型配置已保存', 'success');
  return true;
}

function onboardingNext() {
  if (_onboardingStep === 0 && !_saveOnboardingModel()) return;
  if (_onboardingStep >= ONBOARDING_STEPS - 1) {
    finishOnboarding();
    return;
  }
  _onboardingStep += 1;
  _renderOnboardingStep();
}

function onboardingPrev() {
  if (_onboardingStep > 0) {
    _onboardingStep -= 1;
    _renderOnboardingStep();
  }
}

function useOnboardingExample(el) {
  const prompt = el ? el.getAttribute('data-onboarding-prompt') || '' : '';
  const input = document.getElementById('prompt-input');
  if (prompt && input) {
    input.value = prompt;
    if (typeof autoResize === 'function') autoResize(input);
    input.focus();
  }
  _onboardingStep = 3;
  _renderOnboardingStep();
}

function finishOnboarding() {
  closeOnboarding();
  const input = document.getElementById('prompt-input');
  if (input) {
    input.focus();
    if (input.scrollIntoView) input.scrollIntoView({ block: 'nearest' });
  }
  if (window.app && window.app.showToast) {
    window.app.showToast('引导完成，开始生成第一张图吧', 'success');
  }
}

function closeOnboarding() {
  const modal = document.getElementById('onboardingModal');
  if (!modal || !modal.classList.contains('show')) return;
  modal.classList.remove('show');
  _onboardingSeen = true;
  if (typeof _persistUiState === 'function') _persistUiState();
  if (typeof restoreOverlayFocus === 'function') restoreOverlayFocus();
}

// 引导里的示例按钮使用 data-onboarding-prompt，统一事件委托，避免继续堆内联 onclick。
(function initOnboardingEvents() {
  const body = document.querySelector('#onboardingModal .onboarding-body');
  if (!body) return;
  body.addEventListener('click', ev => {
    const example = ev.target.closest ? ev.target.closest('.onboarding-example') : null;
    if (example) useOnboardingExample(example);
  });
})();
