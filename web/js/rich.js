// 把带 $...$ 公式和少量 Markdown 的文字变成安全的 HTML。
// 论文和讲解的文字都当作数据：先转义，再只放行这里认识的几种标记。

const MARK_OPEN = '';
const MARK_CLOSE = '';

function escapeHtml(text) {
  return text.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function inlineMarkdown(escaped) {
  return escaped
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replaceAll(MARK_OPEN, '<mark>')
    .replaceAll(MARK_CLOSE, '</mark>');
}

// inline 为真时即使是行间公式也用 span（放在 <p> 里面不能用 div），靠样式独占一行。
function mathSpan(tex, display, inline = false) {
  const tag = display && !inline ? 'div' : 'span';
  return `<${tag} class="math${display ? ' math-display' : ''}" data-tex="${escapeHtml(tex)}">${escapeHtml(tex)}</${tag}>`;
}

// 模型写公式的四种分隔符：行间 $$…$$ 和 \[…\]，行内 \(…\) 和 $…$。
// 提示里没有规定用哪种，模型两种写法都会用，这里都认。
const MATH = /(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+\$)/g;

function mathPart(part) {
  if (part.length > 4 && part.startsWith('$$') && part.endsWith('$$')) return [part.slice(2, -2), true];
  if (part.length > 4 && part.startsWith('\\[') && part.endsWith('\\]')) return [part.slice(2, -2), true];
  if (part.length > 4 && part.startsWith('\\(') && part.endsWith('\\)')) return [part.slice(2, -2), false];
  if (part.length > 2 && part.startsWith('$') && part.endsWith('$')) return [part.slice(1, -1), false];
  return null;
}

// 模型有时不写 LaTeX，直接写 e₀、ρpc、h_c²、log₁₀ 这样的纯文字。withSymbols 把认得准的几种补成公式，只用在讲解上，
// 不用在论文原文上。认不准的（单位 m²、复合词 μm、乘积 πf、代码、网址、in_this_paper 这类名字）一律不动。
const GREEK = {
  α: 'alpha', β: 'beta', γ: 'gamma', δ: 'delta', ε: 'varepsilon', ζ: 'zeta', η: 'eta', θ: 'theta', κ: 'kappa', λ: 'lambda',
  μ: 'mu', ν: 'nu', ξ: 'xi', π: 'pi', ρ: 'rho', σ: 'sigma', τ: 'tau', φ: 'varphi', ϕ: 'phi', χ: 'chi', ψ: 'psi', ω: 'omega',
  Γ: 'Gamma', Δ: 'Delta', Θ: 'Theta', Λ: 'Lambda', Ξ: 'Xi', Π: 'Pi', Σ: 'Sigma', Φ: 'Phi', Ψ: 'Psi', Ω: 'Omega',
};
const SUBS = Object.fromEntries([...'₀₁₂₃₄₅₆₇₈₉₊₋ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ'].map((c, i) => [c, '0123456789+-aehijklmnoprstuvx'[i]]));
const SUPS = Object.fromEntries([...'⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻ⁿⁱ'].map((c, i) => [c, '0123456789+-ni'[i]]));
const raw = String.raw;
const G = Object.keys(GREEK).join(''), B = Object.keys(SUBS).join(''), P = Object.keys(SUPS).join('');
const WORD = raw`A-Za-z0-9_\\${G}${B}${P}`;
const SYMBOL = new RegExp([
  '`[^`]*`', raw`https?:\/\/[^\s)]+`, // 代码和网址整段跳过
  raw`(?<![${WORD}])(?:([ρσ])([A-Za-z]{1,4})|([δΔ])([A-Za-z])|(log|ln|[A-Za-z${G}])(?:([${B}]+)|_([A-Za-z0-9]{1,4}))?)`
    + raw`([${P}]+)?(\([A-Za-z${G}]\))?(?![${WORD}])`,
].join('|'), 'gu');
const tex = (c) => (GREEK[c] ? `\\${GREEK[c]}` : c);
const spell = (text, table) => [...text].map((c) => table[c]).join('');
const subscript = (text) => (/^[A-Za-z]{2,}$/.test(text) ? `_{\\mathrm{${text}}}` : `_{${text}}`);

export function withSymbols(text) {
  return String(text).split(MATH).map((part) => {
    if (mathPart(part)) return part;
    return part.replace(SYMBOL, (all, density, name, change, variable, base, small, plain, power, call) => {
      let out;
      if (density) out = tex(density) + subscript(name);
      else if (change) out = `${tex(change)} ${variable}`;
      else if (base && (small || plain || GREEK[base])) {
        out = (base.length > 1 ? `\\${base}` : tex(base)) + (small ? subscript(spell(small, SUBS)) : plain ? subscript(plain) : '');
      } else return all;
      if (power) out += `^{${spell(power, SUPS)}}`;
      if (call) out += `(${tex(call[1])})`;
      return `\\(${out}\\)`;
    });
  }).join('');
}

// 行内文字：公式原样保留给 KaTeX，其余部分转义后处理标记。
export function renderInline(text) {
  return String(text).split(MATH).map((part) => {
    const math = mathPart(part);
    if (math && math[0].trim()) return mathSpan(math[0].trim(), math[1], true);
    return inlineMarkdown(escapeHtml(part));
  }).join('');
}

// 多段文字：空行分段。
export function renderBlocks(text) {
  return String(text).split(/\n{2,}/).map((p) => `<p>${renderInline(p.trim())}</p>`).join('');
}

// 在一段原文里标出读者选中的片段。片段跨过公式时不标，退回整段高亮。
export function markQuote(text, quote) {
  if (!quote || quote.includes('$') || quote.includes('⟨')) return text;
  const at = text.indexOf(quote);
  if (at < 0) return text;
  const before = text.slice(0, at);
  if ((before.match(/\$/g) || []).length % 2 === 1) return text;
  return before + MARK_OPEN + quote + MARK_CLOSE + text.slice(at + quote.length);
}

export function displayMath(tex) {
  return mathSpan(tex, true);
}

const MACROS = { '\\nicefrac': '\\frac{#1}{#2}' };

// 用 KaTeX 排公式。库没加载到时保留 LaTeX 原文，页面照常可读。
export function typeset(root) {
  if (!window.katex) return;
  root.querySelectorAll('.math[data-tex]:not([data-done])').forEach((el) => {
    try {
      window.katex.render(el.dataset.tex, el, {
        displayMode: el.classList.contains('math-display'),
        throwOnError: false,
        macros: MACROS,
      });
      el.dataset.done = '1';
    } catch { /* 保留原文 */ }
  });
}

export { escapeHtml };
