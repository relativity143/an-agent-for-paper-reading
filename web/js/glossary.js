// 顶栏的“术语表”：随时打开这篇论文的术语表（接口约定 4.10 节）。
// 两个来源：最近一次“回顾”整理的术语表（模型写的简短说法），以及每一轮讲解里实际展开的概念，
// 后者不用另外调用模型，每讲完一轮就自动补进来：意思取讲解里“在本文中”那一段的第一句，原话可以展开看。
// 同一个词两边都有时用回顾的说法。每个词的状态按现在的概念记录重新对一遍。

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

  // 讲解的位置写成术语表里的位置文字：HTML 取第一个位置编号，PDF 写成“PDF 第 N 页”。
  function whereOf(where) {
    if (!where) return null;
    if (Number.isInteger(where.page)) return `PDF 第 ${where.page} 页`;
    return Array.isArray(where.ids) && where.ids[0] ? where.ids[0] : null;
  }

  // 表格里放多少：整段不长（120 字以内）就全放；长的话放前几句，凑够 60 字为止，全文可以展开看。
  // 只取第一句不够：模型常把第一句写成“第 7 页引言从……说起”这样的位置说明。
  function split(text) {
    const whole = String(text || '').trim();
    if (Array.from(whole).length <= 120) return { meaning: whole, more: null };
    const sentences = whole.match(/[^。！？]+[。！？]?/g) || [whole];
    let meaning = '';
    for (const sentence of sentences) {
      meaning += sentence;
      if (Array.from(meaning).length >= 60) break;
    }
    meaning = meaning.trim();
    return { meaning, more: meaning.length < whole.length ? whole : null };
  }

  function collect() {
    const list = explanations();
    let recap = null;
    for (const x of list) if (x.type === 'recap') recap = x;
    const entries = new Map();
    const put = (term, entry) => {
      const id = key(term);
      if (id && !entries.has(id)) entries.set(id, entry);
    };
    for (const g of (recap && recap.glossary) || []) put(g.term, { ...g });
    let auto = 0;
    for (const x of list) {
      if (x.type === 'point') {
        for (const c of x.concepts || []) {
          if (!c || entries.has(key(c.name))) continue;
          const { meaning, more } = split(c.in_this_paper);
          put(c.name, { term: c.name, meaning, more, first_seen: (c.in_this_paper_where || [])[0] || null,
            explained_at: whereOf(x.where), auto: true });
          auto += 1;
        }
      } else if (x.type === 'deep') {
        // 完整讲解里当场补讲的基础（taught 为真）也算讲过。
        for (const f of x.foundations || []) {
          if (!f || !f.taught || entries.has(key(f.name))) continue;
          const { meaning, more } = split(f.use);
          put(f.name, { term: f.name, meaning, more, first_seen: null, explained_at: whereOf(x.where), auto: true });
          auto += 1;
        }
      }
    }
    return { recap, entries: [...entries.values()], auto };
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
    const { recap, entries, auto } = collect();
    const parts = [];
    const action = el('button', 'btn btn-small', recap ? '重新生成回顾' : '生成回顾，整理说法');
    action.type = 'button';
    action.disabled = !canGenerate();
    action.title = action.disabled ? '现在正在生成，或者还不能请求，稍后再试。' : '会调用一次模型，同时给出一份“前面讲过什么”的回顾，出现在右边的讲解里。';
    action.addEventListener('click', () => { dialog.close(); generate(); });

    const head = el('div', 'glossary-head');
    let summary;
    if (!entries.length) summary = '还没有讲过的概念。每讲完一轮，讲解里展开的概念会自动加进来。';
    else if (!recap) summary = `共 ${entries.length} 条，都是从讲解里自动整理的。生成一次回顾，可以把说法整理得更简短。`;
    else if (auto) summary = `共 ${entries.length} 条：${entries.length - auto} 条来自最近一次回顾，${auto} 条是讲解里讲过、回顾里还没有的，自动补入。`;
    else summary = `共 ${entries.length} 条，来自最近一次回顾。`;
    head.append(el('p', 'hint', summary), action);
    parts.push(head);
    if (entries.length) {
      const table = el('div', 'glossary-table');
      table.innerHTML = glossaryTable(withCurrentStatus(entries));
      parts.push(table, el('p', 'hint', '“已经会／讲过／还不懂”按现在的概念记录显示，在右上角的“记录”里可以改；记录里没有的词显示“未讲”。标着“取自讲解”的，意思取自那一轮讲解里“在本文中”的一段，长的只放前几句，可以展开看全文。点位置可以跳到原文。'));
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
