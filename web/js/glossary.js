// 顶栏的“术语表”：随时打开这篇论文最新一份回顾里的术语表（接口约定 4.10 节）。
// 术语表本身由“回顾”那一轮生成，要调用一次模型；这里只是把它单独拿出来看。
// 每个词的状态按现在的概念记录重新对一遍：回顾之后在“记录”里改过的，这里马上看得到。

import { glossaryTable } from './cards.js';
import { typeset } from './rich.js';

const key = (name) => String(name || '').trim().toLowerCase();

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// explanations()：按顺序排好的讲解；record()：当前的概念记录或 null；
// linkWhere(root)：把位置文字变成可以点的标签；jump(target)：点了位置标签（data-loc / data-page）；
// generate()：请求一轮回顾；canGenerate()：现在能不能请求。
export function createGlossary({ explanations, record, linkWhere, jump, generate, canGenerate }) {
  const button = document.getElementById('glossary-btn');
  const dialog = document.getElementById('glossary-dialog');
  const body = document.getElementById('glossary-body');

  function latest() {
    const list = explanations();
    let recap = null, after = 0;
    for (const x of list) {
      if (x.type === 'recap') { recap = x; after = 0; } else if (x.type === 'point') after += 1;
    }
    return { recap, after };
  }

  // 状态以现在的记录为准；记录里没有的词是“未讲”，讲过的位置照回顾里写的。
  function withCurrentStatus(entries) {
    const concepts = new Map(((record() || {}).concepts || []).map((c) => [key(c.name), c]));
    return (entries || []).map((g) => {
      const c = concepts.get(key(g.term));
      return { ...g, status: c ? c.status : 'untaught' };
    });
  }

  function render() {
    const { recap, after } = latest();
    const parts = [];
    const action = el('button', 'btn btn-small', recap ? '重新生成术语表' : '生成回顾与术语表');
    action.type = 'button';
    action.disabled = !canGenerate();
    action.title = action.disabled ? '现在正在生成，或者还不能请求，稍后再试。' : '';
    action.addEventListener('click', () => { dialog.close(); generate(); });
    const note = '会调用一次模型，同时给出一份“前面讲过什么”的回顾，出现在右边的讲解里。';

    if (!recap) {
      parts.push(el('p', '', '这篇论文还没有术语表。术语表是“回顾”那一轮整理出来的：按你实际读过的讲解，列出本篇用到的术语和符号、它们在本文里的意思、首次出现和讲过的位置。'));
      parts.push(el('p', 'hint', note), action);
    } else {
      const entries = recap.glossary || [];
      const head = el('div', 'glossary-head');
      head.append(el('p', 'hint', after
        ? `这份术语表来自较早的一次回顾，之后又讲了 ${after} 个点，新讲的词可能不在里面。`
        : `共 ${entries.length} 条，来自最近一次回顾。`), action);
      parts.push(head);
      if (after) parts.push(el('p', 'hint', note));
      const table = el('div', 'glossary-table');
      table.innerHTML = glossaryTable(withCurrentStatus(entries)) || '<p class="hint">这次回顾没有列出术语。</p>';
      parts.push(table, el('p', 'hint', '“已经会／讲过／还不懂”按现在的概念记录显示，在右上角的“记录”里可以改；记录里没有的词显示“未讲”。点位置可以跳到原文。'));
    }
    body.replaceChildren(...parts);
    linkWhere(body);
    typeset(body);
  }

  button.addEventListener('click', () => { render(); dialog.showModal(); });
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog || event.target.closest('[data-close]')) { dialog.close(); return; }
    const target = event.target.closest('[data-loc], [data-page]');
    if (target) { dialog.close(); jump(target); }
  });

  return {
    // 有导读、后端支持“读完之后”时才出现，和“读完之后”按钮一样。
    sync(visible) { button.hidden = !visible; },
  };
}
