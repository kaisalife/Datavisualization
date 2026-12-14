/**
 * 前端纯函数单测（F4）：node 直跑、零依赖。
 *
 * 不从源码复制函数，而是从 utils.js / sidebar.js 里**截取真实实现**再 eval，
 * 保证测试对象与产品代码一致：
 *
 *     node front-winui/scripts/test_pure.js
 *
 * 覆盖：statusLabel / timeLabel / chartTypeLabel / friendlyChartTitle（utils.js）、
 * _convDateGroupIndex（sidebar.js）。
 */
const fs = require('fs');
const path = require('path');

const ROOT = path.join(__dirname, '..');
const failures = [];

function extract(source, name) {
  // 匹配 "function name(args) { ... }" 的平衡花括号体
  const start = source.indexOf('function ' + name + '(');
  if (start === -1) throw new Error('function not found: ' + name);
  let i = source.indexOf('{', start);
  let depth = 0;
  for (; i < source.length; i++) {
    if (source[i] === '{') depth++;
    else if (source[i] === '}') {
      depth--;
      if (depth === 0) break;
    }
  }
  return source.slice(start, i + 1);
}

function loadFrom(file, names) {
  const src = fs.readFileSync(file, 'utf-8');
  const code = names.map(n => extract(src, n)).join('\n');
  const fn = new Function(code + '\nreturn {' + names.join(',') + '};');
  return fn();
}

const utils = loadFrom(path.join(ROOT, 'src', 'js', 'utils.js'),
  ['statusLabel', 'timeLabel', 'chartTypeLabel', 'friendlyChartTitle']);
const sidebar = loadFrom(path.join(ROOT, 'src', 'js', 'sidebar.js'),
  ['_convDateGroupIndex']);

function eq(actual, expected, label) {
  if (JSON.stringify(actual) !== JSON.stringify(expected)) {
    failures.push(`${label}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

// statusLabel：状态码本地化
eq(utils.statusLabel('SUCCESS'), '已完成', 'statusLabel SUCCESS');
eq(utils.statusLabel('failed'), '失败', 'statusLabel failed');
eq(utils.statusLabel('running'), '进行中', 'statusLabel running');
eq(utils.statusLabel('cancelled'), '已取消', 'statusLabel cancelled');
eq(utils.statusLabel(''), '', 'statusLabel empty');

// timeLabel：ISO → 中文本地时间；非法值回退截断
eq(utils.timeLabel('2026-12-08T17:03:00').indexOf('12月8日') > -1, true, 'timeLabel month/day');
eq(utils.timeLabel(''), '', 'timeLabel empty');
eq(utils.timeLabel('not-a-date'), 'not-a-date', 'timeLabel fallback');

// chartTypeLabel：类型中文化 + 未知原样
eq(utils.chartTypeLabel('Line'), '折线图', 'chartTypeLabel Line');
eq(utils.chartTypeLabel('HeatMap'), '热力图', 'chartTypeLabel HeatMap');
eq(utils.chartTypeLabel('Treemap'), '矩形树图', 'chartTypeLabel Treemap');
eq(utils.chartTypeLabel('UnknownType'), 'UnknownType', 'chartTypeLabel passthrough');
eq(utils.chartTypeLabel(''), '', 'chartTypeLabel empty');

// friendlyChartTitle：文件名 → 类型·时间；真实标题原样
const itemFile = { title: 'chart_1_20261208_170637.html', chartType: 'Line' };
eq(utils.friendlyChartTitle(itemFile), '折线图 · 12月8日 17:06', 'friendlyChartTitle filename');
const itemReal = { title: '月度销售趋势', chartType: 'Area' };
eq(utils.friendlyChartTitle(itemReal), '月度销售趋势', 'friendlyChartTitle real title');
const itemNoTitle = { title: '', chartType: 'Pie' };
eq(utils.friendlyChartTitle(itemNoTitle), '饼图', 'friendlyChartTitle fallback type');

// _convDateGroupIndex：0=今天 1=昨天 2=本周 3=更早
const now = new Date();
const iso = d => d.toISOString();
const today = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 10);
eq(sidebar._convDateGroupIndex(iso(today)), 0, 'dateGroup today');
eq(sidebar._convDateGroupIndex(iso(new Date(today.getTime() - 86400000))), 1, 'dateGroup yesterday');
eq(sidebar._convDateGroupIndex(iso(new Date(today.getTime() - 3 * 86400000))), 2, 'dateGroup this week');
eq(sidebar._convDateGroupIndex(iso(new Date(today.getTime() - 30 * 86400000))), 3, 'dateGroup earlier');
eq(sidebar._convDateGroupIndex(''), 3, 'dateGroup empty');
eq(sidebar._convDateGroupIndex('garbage'), 3, 'dateGroup invalid');

if (failures.length) {
  console.error('FAILED:', failures.length);
  failures.forEach(f => console.error('  -', f));
  process.exit(1);
}
console.log('all pure function tests passed');
