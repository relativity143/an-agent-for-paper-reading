// 顶栏的“术语表”：随时打开这篇论文的术语表（接口约定 4.10 节）。
// 两个来源：最近一次“回顾”整理的术语表，以及每一轮讲解里实际展开的概念（不用另外调用模型，讲完一轮就补进来）。
// 每个词先给定义：讲解里有模型写的 definition 就用它；旧讲解没有，就取“它本身”一栏的开头。
// 再用一行小字写它在本文中做什么（“在本文中”一栏或回顾里的 meaning）。原话可以展开看。
// 后端判为讲得不够深入（brief）的概念不算讲过，不进术语表。同一个词两边都有时用回顾的说法，缺定义的从讲解里补。
// 每个词的状态按现在的概念记录重新对一遍。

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

  // 表格里放多少：整段不长就全放；长的话放前几句，凑够一半为止，全文可以展开看。
  function shorten(text, limit = 120, enough = 60) {
    const whole = String(text || '').trim();
    if (Array.from(whole).length <= limit) return { text: whole, cut: false };
    const sentences = whole.match(/[^。！？]+[。！？]?/g) || [whole];
    let head = '';
    for (const sentence of sentences) {
      head += sentence;
      if (Array.from(head).length >= enough) break;
    }
    head = head.trim();
    return { text: head, cut: head.length < whole.length };
  }

  // “它本身”常以“背景知识，外部来源未核验。”开头，这句不是定义。
  const DISCLAIMER = /^\s*(?:这是)?背景知识[^。]*?未(?:经)?核[验实][^。]*。\s*/;

  // 一个讲过的概念写成术语表的一条。
  function teaching(name, { definition, itself, role, firstSeen, explainedAt }) {
    const body = String(itself || '').replace(DISCLAIMER, '').trim();
    const fromItself = !definition && body ? shorten(body) : null;
    const roleShort = shorten(role, 80, 40);
    const more = [];
    if (body && (!fromItself || fromItself.cut)) more.push({ label: '它本身', text: body });
    if (roleShort.cut) more.push({ label: '在本文中', text: String(role).trim() });
    return {
      term: name,
      definition: definition || (fromItself ? fromItself.text : null),
      definition_from: definition ? 'model' : fromItself ? 'itself' : null,
      role: roleShort.text || null, more,
      first_seen: firstSeen, explained_at: explainedAt, auto: true,
    };
  }

  function collect() {
    const list = explanations();
    let recap = null;
    for (const x of list) if (x.type === 'recap') recap = x;
    // 先把讲解里讲过的概念按出现顺序收齐；同一个词讲过几次，位置取第一次，定义优先用模型写的。
    const taught = new Map();
    const add = (entry) => {
      const id = key(entry.term);
      if (!id) return;
      const old = taught.get(id);
      if (!old) taught.set(id, entry);
      else if (old.definition_from !== 'model' && entry.definition_from === 'model') {
        taught.set(id, { ...old, definition: entry.definition, definition_from: 'model', more: entry.more });
      }
    };
    for (const x of list) {
      if (x.type === 'point') {
        for (const c of x.concepts || []) {
          if (!c || c.brief) continue;
          add(teaching(c.name, { definition: c.definition, itself: c.itself, role: c.in_this_paper,
            firstSeen: (c.in_this_paper_where || [])[0] || null, explainedAt: whereOf(x.where) }));
        }
      } else if (x.type === 'deep') {
        // 完整讲解里当场补讲的基础（taught 为真）也算讲过。
        for (const f of x.foundations || []) {
          if (!f || !f.taught || f.brief) continue;
          add(teaching(f.name, { definition: f.definition, itself: f.itself, role: f.use,
            firstSeen: null, explainedAt: whereOf(x.where) }));
        }
      }
    }
    const entries = [];
    const used = new Set();
    for (const g of (recap && recap.glossary) || []) {
      const id = key(g.term);
      if (!id || used.has(id)) continue;
      used.add(id);
      const t = taught.get(id);
      const definition = g.definition || (t && t.definition) || null;
      entries.push({ ...g, role: g.meaning || null, definition,
        definition_from: g.definition ? 'model' : t ? t.definition_from : null,
        more: !g.definition && t ? t.more : [] });
    }
    let auto = 0;
    for (const [id, entry] of taught) {
      if (used.has(id)) continue;
      entries.push(entry);
      auto += 1;
    }
    return { recap, entries, auto };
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
    if (!entries.length) summary = '还没有讲过的概念。每讲完一轮，讲解里深入讲过的概念会自动加进来。';
    else if (!recap) summary = `共 ${entries.length} 条，都是从讲解里自动整理的。生成一次回顾，可以把说法整理得更简短。`;
    else if (auto) summary = `共 ${entries.length} 条：${entries.length - auto} 条来自最近一次回顾，${auto} 条是讲解里讲过、回顾里还没有的，自动补入。`;
    else summary = `共 ${entries.length} 条，来自最近一次回顾。`;
    head.append(el('p', 'hint', summary), action);
    parts.push(head);
    if (entries.length) {
      const table = el('div', 'glossary-table');
      table.innerHTML = glossaryTable(withCurrentStatus(entries));
      parts.push(table, el('p', 'hint', '“已经会／讲过／还不懂”按现在的概念记录显示，在右上角的“记录”里可以改；记录里没有的词显示“未讲”。每条先写定义，下面一行小字是它在本文中做什么。标着“取自讲解”的取自那一轮讲解；讲解没有单独写定义时，取“它本身”一栏的开头，并注明。长的只放前几句，可以展开看全文。只简单提到、没有展开讲的词不算讲过，不列在这里。点位置可以跳到原文。'));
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
