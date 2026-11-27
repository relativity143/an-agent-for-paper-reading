// PDF 论文的公式转写（docs/agent-architecture.md 4.11 节）。
// PDF 抽出的文字会把公式拆散，后端让模型看页面图片把行间公式抄成 LaTeX，存下来每轮都用。
// 页面这边只做两件事：顶栏的“公式”按钮显示转写到了哪一步；点开后列出抄出来的公式，
// 读者可以跳到那一页和原图对照。LaTeX 来自模型，只交给 KaTeX 排版，不当作 HTML。

import { displayMath, typeset } from './rich.js';

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// 后端给的状态对象：{status, count, reason}，或 null（不是 PDF、开关关了、还没做）。
function validStatus(value) {
  if (!value || typeof value !== 'object') return null;
  if (!['done', 'partial', 'unavailable'].includes(value.status)) return null;
  return {
    status: value.status,
    count: Number.isInteger(value.count) && value.count >= 0 ? value.count : 0,
    reason: typeof value.reason === 'string' && value.reason.trim() ? value.reason.trim() : null,
  };
}

function validRows(list) {
  if (!Array.isArray(list)) return [];
  return list.filter((row) => row && Number.isInteger(row.page) && row.page >= 1
    && typeof row.latex === 'string' && row.latex.trim()
    && (row.label === null || row.label === undefined || typeof row.label === 'string'));
}

// 按钮上的字和悬停说明。
function describe(state) {
  if (state.status === 'unavailable') {
    return { text: '公式没能识别', title: state.reason || '这篇 PDF 的公式没能识别，讲解里的公式可能不准。', warn: true };
  }
  if (state.status === 'partial') {
    return { text: `公式 ${state.count} 条（未完）`, title: '有的页面还没识别完，下一轮讲解时会接着做。', warn: true };
  }
  if (!state.count) return { text: '没有行间公式', title: '每一页都看过了，没有找到独立成行的公式。', warn: false };
  return { text: `公式 ${state.count} 条`, title: '模型看页面图片抄出的公式，讲解以它为准。点开可以和原文对照。', warn: false };
}

// api：getPaper、getContent；paper()：当前论文编号；gotoPage(n)：左边跳到第 n 页。
export function createEquations({ api, paper, gotoPage }) {
  const button = document.getElementById('equation-btn');
  const dialog = document.getElementById('equation-dialog');
  const body = document.getElementById('equation-body');
  let state = null;
  let rows = [];

  function show() {
    button.hidden = !state;
    if (!state) return;
    const view = describe(state);
    button.textContent = view.text;
    button.title = view.title;
    button.classList.toggle('chip-warn', view.warn);
  }

  // meta 是论文信息（GET /api/papers/<p>），content 是正文接口的结果（PDF 时带 equations 列表）。
  function update(meta, content) {
    state = validStatus(meta && meta.equations);
    rows = state ? validRows(content && content.equations) : [];
    show();
    if (dialog.open) render();
  }

  // 一轮任务结束后重新读一次：转写是在任务里顺带做的。读不到就保留原来的样子。
  async function refresh() {
    const current = paper();
    if (!current) return;
    try {
      const [meta, content] = await Promise.all([api.getPaper(current), api.getContent(current)]);
      if (paper() === current) update(meta, content);
    } catch { /* 下次再读 */ }
  }

  function render() {
    const parts = [];
    const lead = el('p', 'hint');
    lead.textContent = 'PDF 抽出的文字会把公式拆散，这些公式是模型看页面图片抄成 LaTeX 的，讲解以它为准。抄错也是可能的：点页码跳到原文对照。';
    parts.push(lead);
    if (state && state.status !== 'done') {
      parts.push(el('p', 'status equation-status',
        state.reason || (state.status === 'partial' ? '有的页面还没识别完，下一轮讲解时会接着做。' : '这篇 PDF 的公式没能识别，讲解里的公式可能不准。')));
    }
    if (!rows.length) {
      parts.push(el('p', 'hint', state && state.status === 'done' ? '没有找到独立成行的公式。' : '还没有抄出来的公式。'));
    } else {
      const list = el('ol', 'equation-list');
      for (const row of rows) {
        const item = el('li', 'equation-item');
        const head = el('div', 'equation-head');
        const jump = el('button', 'equation-jump', `第 ${row.page} 页`);
        jump.type = 'button';
        jump.title = '在左边打开这一页，对照原图';
        jump.addEventListener('click', () => { dialog.close(); gotoPage(row.page); });
        head.append(jump, el('span', 'equation-label', row.label ? `式 (${row.label})` : '无编号'));
        const math = el('div', 'equation-math');
        math.innerHTML = displayMath(row.latex);
        item.append(head, math);
        list.append(item);
      }
      parts.push(list);
    }
    body.replaceChildren(...parts);
    typeset(body);
  }

  button.addEventListener('click', () => { render(); dialog.showModal(); });
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog || event.target.closest('[data-close]')) dialog.close();
  });

  return { update, refresh };
}
