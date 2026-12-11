"""Extract bracket-numbered bibliographies from PDF text in reading order."""
from collections import Counter
from dataclasses import dataclass
import re


_LABEL = re.compile(r"^\[([1-9][0-9]{0,4})\]\s*(.*)")
_TITLE = re.compile(r"^(?:(?:\d+(?:\.\d+)*|[IVXLCDM]+)\.?\s+)?(?:references|bibliography|参考文献|參考文獻)\s*[:：]?$", re.I)
_END = re.compile(r"^(?:acknowledg(?:e)?ments?\b|致谢)", re.I)
_SUPPLEMENT = re.compile(
    r"^(?:supplement(?:al|ary)\s+(?:materials?|information|references)|supporting information|补充材料)"
    r"(?:\s+(?:for|to|of)\s+.+|\s*[:：–—-]\s*.*)?[.]?$", re.I)
_APPENDIX = re.compile(r"^(?:appendi(?:x|ces)\b|附录|附錄)", re.I)
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff、，。]")
_FOLIO = re.compile(r"(?:[-–—]\s*\d+\s*[-–—]|page\s+\d+(?:\s+of\s+\d+)?|第\s*\d+\s*页)", re.I)
_KINDS = (("heading", _TITLE), ("supplement", _SUPPLEMENT), ("end", _END), ("appendix", _APPENDIX))
_EVIDENCE = re.compile(r"\b(?:1[6-9]\d{2}|20\d{2})\b|(?i:\barxiv\b)|\b10\.\s*\d{4,9}/|\bet al\.|(?:\b[A-Z]\.\s*)+[A-Z][a-z]+")
_STRONG_TAIL = re.compile(r"\b(?:1[6-9]\d{2}|20\d{2})\b|arxiv\s*:|10\.\d{4,9}/", re.I)
_ARXIV = re.compile(
    r"(?:\barxiv\s*:\s*|\barxiv\s*\.\s*org\s*/\s*(?:abs|pdf)\s*/\s*|\b10\.48550/arxiv\.)"
    r"((?:\d{2}(?:0[1-9]|1[0-2])\.\s*\d{4,5}|"
    r"(?:astro-ph|cond-mat|cs|gr-qc|hep-(?:ex|lat|ph|th)|math|math-ph|nlin|nucl-(?:ex|th)|"
    r"physics|quant-ph|q-bio|stat|alg-geom|chao-dyn|cmp-lg|dg-ga|funct-an|q-alg|solv-int|"
    r"adap-org|ao-sci|atom-ph|chem-ph|mtrl-th|patt-sol|plasm-ph|supr-con)(?:\.[a-z-]+)?/\s*\d{7})"
    r"(?:v[1-9]\d*)?)(?:\.pdf)?(?![\w/-])", re.I)
_DOI = re.compile(r"(?<![\w.])10\.\s*(\d{4,9})\s*/\s*([a-z0-9._;():/+-]+)", re.I)
_FRAGMENT = re.compile(r"\s+([a-z0-9][a-z0-9._;():/+-]*)", re.I)


def _links(text):
    # Keep line breaks until after identifier repair. A normal word after a DOI
    # is never evidence for extending it across whitespace.
    links = ["https://arxiv.org/abs/" + "".join(m[1].split()) for m in _ARXIV.finditer(text)]
    for match in _DOI.finditer(text):
        suffix = match[2]
        pos = match.end()
        if text[match.start(2) - 1].isspace() and not re.search(r"[\d/.]", suffix):
            continue
        if re.search(r"arxiv:|https?:|doi:", suffix, re.I):
            continue
        while suffix.endswith(("/", "-", ".")):
            tail = _FRAGMENT.match(text, pos)
            if not tail or not re.search(r"\d", tail[1]) or re.search(r"arxiv:|https?:|doi:", tail[1], re.I):
                break
            if suffix.endswith(".") and not (re.match(r"\d", tail[1]) and
                    (match[1] in ("1103", "48550") or "." in tail[1].rstrip("."))):
                break
            suffix += tail[1]
            pos = tail.end()
        if suffix.endswith(("/", "-")):
            continue
        remainder = text[pos:]
        # Unsupported DOI punctuation (old SICI forms, percent-escaping,
        # etc.) cannot delimit a valid shorter identifier.
        if remainder and not (remainder[0].isspace() or remainder[0] in ",]}’”。，；\"'"):
            continue
        if re.match(r",\w", remainder):
            continue
        # Two ordinary alphanumeric fragments spanning a line break could be
        # parts of one identifier. Neither a partial URL nor a guess is safe.
        if re.match(r"[ \t]*\n[ \t]*(?!arxiv\b|https?\b|doi\b)[a-z0-9]", remainder, re.I):
            continue
        suffix = suffix.rstrip(".,;:")
        while suffix.endswith(")") and suffix.count(")") > suffix.count("("):
            suffix = suffix[:-1]
        if suffix and re.search("[a-z0-9]", suffix, re.I):
            links.append("https://doi.org/10." + match[1] + "/" + suffix)
    return list(dict.fromkeys(links))


@dataclass
class _Entry:
    number: int
    page: int
    text: str
    # Text immediately BEFORE this number in the reading-order column. It may
    # finish the previous entry across a column or page break.
    prefix: str = ""
    detached: bool = False


def _header_key(line):
    # Running titles often print the changing folio on the same line.
    return re.sub(r"^\d{1,4}\s+[|–—-]?\s*|\s+[|–—-]?\s*(?:page\s+)?\d{1,4}$", "", line, flags=re.I)


def _edge_headers(pages):
    counts = Counter()
    for page in pages.values():
        lines = [s.strip() for s in page.splitlines() if s.strip()]
        counts.update({_header_key(s) for s in lines[:2] + lines[-2:]})
    return {s for s, n in counts.items() if n >= 2 and len(s) < 140 and re.search(r"[^\W\d_]", s)
            and not (any(pattern.match(s) for _, pattern in _KINDS) or re.search(r"arxiv", s, re.I)
                     or "/" in s or "[" in s)}


def _blocks(pages):
    headers = _edge_headers(pages)
    for page, text in sorted(pages.items()):
        lines = [s.strip() for s in text.splitlines()]
        nonblank = [i for i, s in enumerate(lines) if s]
        edges = set(nonblank[:2] + nonblank[-2:])
        block = []
        for i, line in enumerate(lines):
            # Physical folios may appear between the columns of a bilingual
            # page. Do not swallow an isolated volume, year or DOI fragment.
            if (i in edges and _header_key(line) in headers) or _FOLIO.fullmatch(line):
                continue
            split_id = block and re.search(r"(?:/|-|\b10(?:\.\d{4,9}/\S*)?\.)$", block[-1])
            if re.fullmatch(r"[0-9]{1,4}", line):
                if abs(int(line) - page) <= 1 or (not split_id and i in edges and len(line) <= 3):
                    continue
            kind = next((name for name, pattern in _KINDS if pattern.match(line)), "")
            if block and (not line or kind):
                yield page, "text", block
                block = []
            if kind:
                yield page, kind, []
            elif line:
                block.append(line)
        if block:
            yield page, "text", block


def _events(pages):
    orphan = ""
    last_page = None
    for page, kind, lines in _blocks(pages):
        first_block = last_page != page
        if first_block:
            orphan = ""
        last_page = page
        if kind != "text":
            orphan = ""
            yield kind, None
            continue
        starts = [(i, m) for i, line in enumerate(lines) if (m := _LABEL.match(line))]
        if not starts:
            # A detached tail can occur between a figure and the next label.
            # General body paragraphs and translated columns aren't tails.
            s = "\n".join(lines)
            tail = _STRONG_TAIL.search(s) or re.fullmatch(r"\[[a-zA-Z.-]+\]", s)
            orphan = s if len(lines) <= 5 and len(s) <= 370 and tail and not _CJK.search(s) else ""
            if first_block:
                yield "page_start", (page, s)
            continue
        detached = starts[0][0] == 0 and bool(orphan)
        prefix = "\n".join(lines[:starts[0][0]]) or orphan
        orphan = ""
        for j, (i, marker) in enumerate(starts):
            stop = starts[j + 1][0] if j + 1 < len(starts) else len(lines)
            entry = _Entry(int(marker[1]), page, "\n".join([marker[2], *lines[i + 1:stop]]).strip(),
                           prefix if j == 0 else "", j == 0 and detached)
            yield "entry", entry


def _extend(previous, prefix):
    if not prefix or len(prefix) > 900 or prefix in previous.text or re.search(r"\[\d+\]", prefix):
        return
    if _CJK.search(prefix) and not _CJK.search(previous.text):
        return
    previous.text += "\n" + prefix


def _read_run(events, headed):
    # Compare both language columns before checking the order: a translated
    # copy of [84] may precede the English [83] and [84].
    latin = {v.number for k, v in events if k == "entry" and not _CJK.search(v.text)}
    rows = []
    invalid = False
    for kind, item in events:
        if kind != "entry" or (item.number in latin and _CJK.search(item.text)):
            continue
        if not rows:
            if item.number == 1:
                rows.append(item)
            elif headed:
                invalid = True
            continue
        if item.number == 1 and (len(rows) > 1 or invalid or (not headed and item.page != rows[0].page)):
            if not invalid and _credible(rows, headed):
                return rows
            if headed and invalid:
                return []
            rows, invalid = [item], False
        elif item.number <= len(rows):
            # A repeated label with different material cannot reorder the
            # sequence. Literal duplicates and adjacent repeats are harmless.
            if item.number != len(rows) and item.text != rows[item.number - 1].text:
                invalid = True
        elif item.number != len(rows) + 1:
            invalid = True
        else:
            if not item.detached or item.page == rows[-1].page + 1:
                _extend(rows[-1], item.prefix)
            rows.append(item)
    if invalid or not _credible(rows, headed):
        return []
    # The final reference can itself finish on a new page without another label.
    last = rows[-1]
    for kind, item in events:
        if kind != "page_start" or item[0] != last.page + 1:
            continue
        tail = item[1]
        identifier = re.match(r"(?:arxiv\s*:|(?:https?:\s*//)?doi\.org/|10\.\d{4,9}/|\[[a-z.-]+\]$)", tail, re.I)
        unfinished = not re.search(r"[.!?。)\]]$", last.text)
        if len(tail) <= 450 and (identifier or (unfinished and _STRONG_TAIL.search(tail))):
            _extend(last, tail)
        break
    return rows


def _credible(rows, headed):
    if not rows or any(not r.text for r in rows):
        return False
    if headed:
        return True
    # A bracketed list in the body or an exercise sheet can also start at 1.
    evidence = sum(bool(_EVIDENCE.search(r.text)) for r in rows)
    return evidence >= 2


def parse_references(pages):
    """Return the main numbered bibliography, or [] when its numbering is unreliable.

    pages maps 1-based file page numbers to reading-order text (pdftotext
    default). Blank lines preserve column blocks and assist bilingual PDFs.
    """
    section = []
    headed = appendix = False
    fallback = []
    for kind, item in _events(pages):
        if kind == "supplement":
            break
        if kind == "appendix":
            # Appendix prose can be interleaved between two columns of main
            # references. Resume when the numbers continue, close on a new list.
            appendix = True
            continue
        if kind == "heading" and headed and not appendix:
            continue
        boundary = kind in ("heading", "end") or (appendix and kind == "entry" and item.number == 1)
        if boundary:
            rows = _read_run(section, headed)
            if rows and (headed or appendix):
                return _records(rows)
            if rows and not fallback:
                fallback = rows
            section = []
            if kind == "heading":
                appendix = False
                # An explicit main heading takes precedence over numbered body
                # text that happened to contain dates or author names.
                fallback = []
            headed = kind == "heading"
        if kind == "entry":
            appendix = False
        if kind in ("entry", "page_start"):
            section.append((kind, item))
    rows = _read_run(section, headed)
    return _records(rows if headed else fallback or rows)


def _records(rows):
    return [{"id": f"bib-{r.number}", "label": f"[{r.number}]", "page": r.page,
             "text": " ".join(r.text.split()), "links": _links(r.text)} for r in rows]
