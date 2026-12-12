"""
Helpers used by build_docs.py to produce the AOS Studio technical documentation.

  * excerpt extractors  - pull REAL code out of the project files (so the docs never drift)
  * code_block()        - Pygments syntax highlighting + numbered inline notes + explanations
  * html helpers        - headings, tables, callouts, page shell with sidebar and search
"""

import ast
import html
import re
import textwrap
from pathlib import Path

from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.styles import get_style_by_name

ROOT = Path(__file__).resolve().parent.parent
WARNINGS = []

_cache = {}


def src(rel):
    if rel not in _cache:
        _cache[rel] = (ROOT / rel).read_text(encoding='utf-8')
    return _cache[rel]


# --------------------------------------------------------------------------
# excerpt extraction
# --------------------------------------------------------------------------

class Excerpt:
    def __init__(self, code, file, start, lang):
        self.code, self.file, self.start, self.lang = code, file, start, lang


def _dedent(lines):
    return textwrap.dedent('\n'.join(lines)).rstrip('\n')


def py(file, dotted, max_lines=None, skip_doc=False):
    """Source of a function / class / method, found with ast (decorators included)."""
    text = src(file)
    tree = ast.parse(text)
    parts = dotted.split('.')
    scope = tree.body
    node = None
    for part in parts:
        node = next((n for n in scope if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == part), None)
        if node is None:
            raise KeyError(f'{file}: {dotted} not found')
        scope = getattr(node, 'body', [])
    first = min([node.lineno] + [d.lineno for d in node.decorator_list])
    lines = text.split('\n')[first - 1:node.end_lineno]
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines] + ['    ...']
    return Excerpt(_dedent(lines), file, first, 'python')


def lines(file, start_pat, end_pat=None, count=None, lang=None, include_end=False):
    """Lines from the first line matching start_pat up to (not including) end_pat, or `count` lines."""
    all_lines = src(file).split('\n')
    s = next((i for i, l in enumerate(all_lines) if re.search(start_pat, l)), None)
    if s is None:
        raise KeyError(f'{file}: pattern not found: {start_pat}')
    if count:
        e = s + count
    else:
        e = next((i for i in range(s + 1, len(all_lines)) if re.search(end_pat, all_lines[i])), len(all_lines))
        if include_end:
            e += 1
    chunk = all_lines[s:e]
    lang = lang or {'.py': 'python', '.html': 'javascript', '.bat': 'bat', '.js': 'javascript'}.get(Path(file).suffix, 'text')
    return Excerpt(_dedent(chunk), file, s + 1, lang)


def js(file, name, max_lines=None):
    """A JavaScript function of index.html located by name, using brace matching."""
    all_lines = src(file).split('\n')
    s = next((i for i, l in enumerate(all_lines) if re.match(rf'\s*(async\s+)?function\s+{re.escape(name)}\s*\(', l)), None)
    if s is None:
        raise KeyError(f'{file}: function {name} not found')
    depth, started, e = 0, False, s
    for i in range(s, len(all_lines)):
        for ch in all_lines[i]:
            if ch == '{':
                depth += 1
                started = True
            elif ch == '}':
                depth -= 1
        if started and depth == 0:
            e = i
            break
    chunk = all_lines[s:e + 1]
    if max_lines and len(chunk) > max_lines:
        chunk = chunk[:max_lines] + ['    // ...']
    return Excerpt(_dedent(chunk), file, s + 1, 'javascript')


def whole(file, lang=None):
    text = src(file).rstrip('\n')
    lang = lang or {'.py': 'python', '.bat': 'bat', '.json': 'json', '.html': 'html'}.get(Path(file).suffix, 'text')
    return Excerpt(text, file, 1, lang)


def snippet(code, lang, file='', start=1):
    return Excerpt(textwrap.dedent(code).strip('\n'), file, start, lang)


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------

_STYLE = get_style_by_name('github-dark')
_FORMATTER = HtmlFormatter(nowrap=True, style=_STYLE)
PYGMENTS_CSS = HtmlFormatter(style=_STYLE).get_style_defs('.hl')

_COMMENT_PREFIX = {'python': '#', 'javascript': '//', 'sql': '--', 'bat': 'REM', 'json': '//', 'html': '<!--', 'text': '#'}


def code_block(ex, notes=None, caption=None):
    """
    ex     : Excerpt
    notes  : list of (needle, short_comment, arabic_explanation). `needle` is a substring of
             the line the note belongs to; the first line containing it gets the marker.
    """
    notes = notes or []
    lexer = get_lexer_by_name(ex.lang)
    body = highlight(ex.code, lexer, _FORMATTER).rstrip('\n').split('\n')
    raw = ex.code.split('\n')
    found = []          # (line index, note index)
    used = set()
    for ni, (needle, short, _) in enumerate(notes):
        idx = next((i for i, l in enumerate(raw) if needle in l and i not in used), None)
        if idx is None:
            WARNINGS.append(f'note needle not found in {ex.file}: {needle!r}')
            continue
        used.add(idx)
        found.append((idx, ni))
    found.sort()        # number the notes in the order the lines appear in the code
    marks = {idx: (n, notes[ni][1]) for n, (idx, ni) in enumerate(found, start=1)}
    order = [ni for _, ni in found]
    prefix = _COMMENT_PREFIX.get(ex.lang, '#')
    out = []
    for i, line_html in enumerate(body):
        mk = ''
        if i in marks:
            n, short = marks[i]
            mk = f'<span class="cm-note"> {html.escape(prefix)} <b>[{n}]</b> {html.escape(short)}</span>'
        out.append(f'<span class="ln" data-n="{ex.start + i}"></span>{line_html}{mk}')
    head_file = html.escape(ex.file) if ex.file else ''
    end_line = ex.start + len(raw) - 1
    where = f'{head_file}:{ex.start}-{end_line}' if head_file else ''
    cap = f'<span class="cb-cap">{html.escape(caption)}</span>' if caption else ''
    expl = ''
    if order:
        items = ''.join(f'<li><b class="nbadge">{n}</b><span>{inline(notes[ni][2])}</span></li>'
                        for n, ni in enumerate(order, start=1))
        expl = f'<ol class="notes">{items}</ol>'
    return (
        f'<div class="cb"><div class="cb-head"><span class="cb-lang">{html.escape(ex.lang)}</span>{cap}'
        f'<span class="cb-file" dir="ltr">{where}</span>'
        f'<button class="cb-copy" onclick="copyCode(this)" title="Copy the code">Copy</button></div>'
        f'<pre class="hl" dir="ltr"><code>{chr(10).join(out)}</code></pre>{expl}</div>'
    )


# --------------------------------------------------------------------------
# html helpers
# --------------------------------------------------------------------------

def esc(s):
    return html.escape(str(s))


def inline(text):
    """tiny markup: `code` and **bold**"""
    t = html.escape(text)
    t = re.sub(r'`([^`]+)`', r'<code class="ic" dir="ltr">\1</code>', t)
    t = re.sub(r'\*\*([^*]+)\*\*', r'<b>\1</b>', t)
    return t


def p(text):
    return f'<p>{inline(text)}</p>'


def ul(items):
    return '<ul>' + ''.join(f'<li>{inline(i)}</li>' for i in items) + '</ul>'


def ol(items):
    return '<ol>' + ''.join(f'<li>{inline(i)}</li>' for i in items) + '</ol>'


def callout(kind, text, title=None):
    icons = {'info': 'ℹ️', 'warn': '⚠️', 'tip': '💡', 'danger': '⛔'}
    t = f'<b>{esc(title)}</b> ' if title else ''
    return f'<div class="callout {kind}"><span class="ci">{icons.get(kind, "")}</span><div>{t}{inline(text)}</div></div>'


def table(headers, rows, cls=''):
    th = ''.join(f'<th>{inline(h)}</th>' for h in headers)
    tr = ''.join('<tr>' + ''.join(f'<td>{inline(c)}</td>' for c in r) + '</tr>' for r in rows)
    return f'<div class="tw"><table class="{cls}"><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>'


class Doc:
    def __init__(self):
        self.sections = []     # (id, title, level, html)

    def section(self, sid, title, body, level=2):
        self.sections.append((sid, title, level, body))


CSS = r'''
:root{--bg:#0a1020;--side:#0d1526;--surface:#111b30;--surface2:#17243f;--border:#22345a;--text:#e8eef9;--muted:#8ea2c4;--faint:#5d7196;--b1:#22d3ee;--b2:#3b82f6;}
[data-theme=light]{--bg:#f2f5fa;--side:#fff;--surface:#fff;--surface2:#eef2f9;--border:#d6deec;--text:#0f1b33;--muted:#55678a;--faint:#8496b5;}
*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:70px}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.8 'Segoe UI',Tahoma,Arial,sans-serif}
a{color:var(--b1)}
.top{position:fixed;top:0;left:0;right:0;height:54px;background:var(--side);border-bottom:1px solid var(--border);display:flex;align-items:center;gap:14px;padding:0 18px;z-index:50}
.top .brand{font-weight:800;font-size:1.05rem;background:linear-gradient(135deg,var(--b1),var(--b2));-webkit-background-clip:text;background-clip:text;color:transparent}
.top .sub{color:var(--muted);font-size:.82rem}
.top input{margin-inline-start:auto;width:260px;background:var(--surface2);color:var(--text);border:1px solid var(--border);border-radius:9px;padding:7px 12px;font:inherit;font-size:.85rem}
.top button{background:var(--surface2);color:var(--text);border:1px solid var(--border);border-radius:9px;padding:6px 12px;cursor:pointer;font:inherit;font-size:.82rem}
.top button:hover{border-color:var(--b1)}
nav.toc{position:fixed;top:54px;bottom:0;inset-inline-start:0;width:290px;background:var(--side);border-inline-end:1px solid var(--border);overflow-y:auto;padding:14px 10px 30px}
nav.toc a{display:block;padding:6px 12px;border-radius:8px;color:var(--muted);text-decoration:none;font-size:.86rem}
nav.toc a:hover{background:var(--surface2);color:var(--text)}
nav.toc a.l3{padding-inline-start:28px;font-size:.8rem}
nav.toc a.on{color:var(--text);background:linear-gradient(135deg,rgba(34,211,238,.16),rgba(59,130,246,.14));box-shadow:inset 3px 0 0 var(--b1)}
main{margin-top:54px;margin-inline-start:290px;padding:30px 46px 90px;max-width:1180px}
h1{font-size:2rem;margin:.2em 0}h2{font-size:1.55rem;margin:2.2em 0 .5em;padding-bottom:.35em;border-bottom:1px solid var(--border)}
h3{font-size:1.15rem;margin:1.8em 0 .3em;color:var(--b1)}h4{margin:1.3em 0 .2em}
p{margin:.6em 0}.muted{color:var(--muted)}
code.ic{background:var(--surface2);border:1px solid var(--border);border-radius:6px;padding:1px 6px;font:13px Consolas,'Courier New',monospace;direction:ltr;unicode-bidi:isolate}
ul,ol{padding-inline-start:1.5em}li{margin:.25em 0}
.hero{background:linear-gradient(135deg,rgba(34,211,238,.12),rgba(59,130,246,.12));border:1px solid var(--border);border-radius:16px;padding:26px 30px;margin-bottom:10px}
.hero p{color:var(--muted);max-width:800px}
.tw{overflow-x:auto;margin:.8em 0}table{border-collapse:collapse;width:100%;font-size:.88rem}
th,td{border:1px solid var(--border);padding:8px 11px;text-align:start;vertical-align:top}th{background:var(--surface2);color:var(--muted);font-size:.78rem}
tbody tr:hover{background:rgba(34,211,238,.05)}
.callout{display:flex;gap:12px;border:1px solid var(--border);border-inline-start:4px solid var(--b2);border-radius:10px;background:var(--surface);padding:11px 15px;margin:1em 0}
.callout.warn{border-inline-start-color:#f59e0b}.callout.tip{border-inline-start-color:#22c55e}.callout.danger{border-inline-start-color:#ef4444}.ci{font-size:1.1rem}
.cb{margin:1em 0;border:1px solid var(--border);border-radius:12px;overflow:hidden;background:#0d1117;direction:ltr}
.cb-head{display:flex;align-items:center;gap:10px;padding:7px 12px;background:#161b22;border-bottom:1px solid #21262d;font-size:.78rem;color:#8b949e}
.cb-lang{background:#238636;color:#fff;border-radius:6px;padding:1px 8px;font-weight:700;text-transform:uppercase;font-size:.68rem}
.cb-cap{color:#c9d1d9;font-weight:600;font-family:'Segoe UI',Tahoma,sans-serif}.cb-file{margin-inline-start:auto;font-family:Consolas,monospace;font-size:.72rem}
.cb-copy{background:#21262d;color:#c9d1d9;border:1px solid #30363d;border-radius:6px;padding:2px 9px;cursor:pointer;font-size:.72rem}.cb-copy:hover{border-color:#58a6ff}
pre.hl{margin:0;padding:12px 0;overflow-x:auto;font:13px/1.55 Consolas,'Courier New',monospace;background:#0d1117 !important;counter-reset:l}
pre.hl code{display:block;min-width:max-content}
.ln::before{content:attr(data-n);display:inline-block;width:3.4em;padding-inline-end:1em;text-align:right;color:#484f58;user-select:none}
.cm-note{color:#7ee787;background:rgba(46,160,67,.13);border-radius:5px;padding:0 6px;margin-inline-start:6px;font-style:italic;user-select:none}
.cm-note b{color:#fff;background:#238636;border-radius:4px;padding:0 4px;font-style:normal}
ol.notes{list-style:none;margin:0;padding:10px 16px 12px;background:#0f1722;border-top:1px solid #21262d;font-size:.86rem;color:#c9d1d9}
ol.notes li{display:flex;gap:10px;align-items:flex-start;margin:.35em 0}.nbadge{flex:none;background:#238636;color:#fff;border-radius:50%;width:21px;height:21px;display:flex;align-items:center;justify-content:center;font-size:.72rem;margin-top:3px}
svg.diagram{width:100%;height:auto;background:var(--surface);border:1px solid var(--border);border-radius:12px;margin:1em 0}
svg.diagram text{font-family:'Segoe UI',Tahoma,sans-serif;fill:var(--text)}svg.diagram .box{fill:var(--surface2);stroke:var(--border)}
.kbd{display:inline-block;border:1px solid var(--border);border-bottom-width:2px;border-radius:6px;padding:0 7px;font:12px Consolas,monospace;background:var(--surface2)}
.badge{display:inline-block;border-radius:999px;padding:1px 9px;font-size:.72rem;font-weight:700;background:var(--surface2);border:1px solid var(--border);color:var(--muted)}
.m-get{color:#22c55e}.m-post{color:#3b82f6}.m-put{color:#f59e0b}.m-delete{color:#ef4444}
.flow{display:flex;flex-direction:column;margin:1em 0;max-width:760px}.fs{border:1px solid var(--border);background:var(--surface);border-radius:10px;padding:9px 15px;display:flex;flex-direction:column;border-inline-start:4px solid var(--b1)}.fs b{color:var(--b1)}.fs span{color:var(--muted);font-size:.86rem}.fa{text-align:center;color:var(--faint);line-height:1.1;font-size:1.1rem}
footer{margin-top:60px;color:var(--faint);font-size:.8rem;border-top:1px solid var(--border);padding-top:16px}
@media (max-width:1000px){nav.toc{display:none}main{margin-inline-start:0;padding:24px 18px}}
@media print{.top,nav.toc{display:none}main{margin:0;max-width:none}.cb{break-inside:avoid}body{background:#fff;color:#000}}
'''.strip() + '\n' + PYGMENTS_CSS

JS = r'''
function copyCode(btn){const code=btn.closest('.cb').querySelector('pre code').cloneNode(true);code.querySelectorAll('.cm-note,.ln').forEach(e=>e.remove());navigator.clipboard.writeText(code.textContent).then(()=>{btn.textContent='Copied ✓';setTimeout(()=>btn.textContent='Copy',1400)})}
function toggleTheme(){const r=document.documentElement;const t=r.getAttribute('data-theme')==='light'?'dark':'light';r.setAttribute('data-theme',t);try{localStorage.setItem('aosdoc',t)}catch(e){}}
try{const t=localStorage.getItem('aosdoc');if(t)document.documentElement.setAttribute('data-theme',t)}catch(e){}
const secs=[...document.querySelectorAll('main section')],links=[...document.querySelectorAll('nav.toc a')];
const io=new IntersectionObserver(es=>{es.forEach(e=>{if(e.isIntersecting){links.forEach(l=>l.classList.toggle('on',l.getAttribute('href')==='#'+e.target.id))}})},{rootMargin:'-20% 0px -70% 0px'});secs.forEach(s=>io.observe(s));
document.getElementById('q').addEventListener('input',e=>{const q=e.target.value.trim().toLowerCase();secs.forEach(s=>{s.style.display=(!q||s.textContent.toLowerCase().includes(q))?'':'none'});links.forEach(l=>{const s=document.getElementById(l.getAttribute('href').slice(1));l.style.display=(!s||s.style.display!=='none')?'':'none'})});
'''.strip()


def render(doc, title, subtitle):
    toc = ''.join(
        f'<a href="#{sid}" class="{"l3" if lvl == 3 else ""}">{esc(t)}</a>' for sid, t, lvl, _ in doc.sections)
    body = ''.join(
        f'<section id="{sid}"><h{lvl}>{esc(t)}</h{lvl}>{b}</section>' for sid, t, lvl, b in doc.sections)
    return (
        f'<!DOCTYPE html><html lang="en" dir="ltr" data-theme="dark"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(title)}</title>'
        f'<style>{CSS}</style></head><body>'
        f'<div class="top"><span class="brand">AOS Studio</span><span class="sub">{esc(subtitle)}</span>'
        f'<input id="q" type="search" placeholder="Search the document..."><button onclick="toggleTheme()">☀ / 🌙</button>'
        f'<button onclick="window.print()">Print / PDF</button></div>'
        f'<nav class="toc">{toc}</nav><main>{body}'
        f'<footer>This document is generated automatically from the source code by docs/build_docs.py. The code excerpts are pulled from the real files, so run the script again after any change to refresh them.</footer></main><script>{JS}</script></body></html>'
    )
