#!/usr/bin/env python3
"""Build the public, static pryvate.me site from site/index.html.

The public build contains only the browser-side draft builder. Everything that talks to
Pip (search, email review, opt-out sending, dashboard, inbox) is removed, because the Pip
server has no login and must stay private on localhost.
"""
import re, shutil, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'public'
CSP = ("default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
       "form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
FAQ_PUBLIC = {
    'Does this automatically remove my data?':
        'No. This site helps you write a request. You review it, then send it yourself or use the company’s official opt-out process. Nothing is sent for you.',
    'Where does my information go?':
        'The draft builder runs in your browser. What you type is not sent to or saved by this site. If you open the draft in your email app, it goes wherever you send it.',
}


def build(src=None):
    h = (src or (ROOT / 'site' / 'index.html')).read_text('utf-8')
    a = h.index('<section class="section pip-section"'); b = h.index('<section class="section" id="faq">')
    h = h[:a] + h[b:]
    h = re.sub(r'<a class="optional" href="#pip">.*?</a>', '', h, count=1)
    a = h.index("const $=id=>"); b = h.rindex('</script>')
    h = h[:a].rstrip() + '\n' + h[b:]
    for q, ans in FAQ_PUBLIC.items():
        pat = re.compile(r'(<summary>' + re.escape(q) + r'</summary><p>).*?(</p>)', re.S)
        h, n = pat.subn(lambda m: m.group(1) + ans + m.group(2), h, count=1)
        if n != 1: raise SystemExit(f'FAQ entry not found: {q}')
    h = h.replace('<head>', f'<head>\n<meta http-equiv="Content-Security-Policy" content="{CSP}">', 1)
    h = h.replace('; Pip is MIT licensed', '')
    visible = re.sub(r'<style>.*?</style>', '', h, flags=re.S)  # unused CSS rules are harmless
    for bad in ('/api/', 'pip-', 'opt-form', 'opt-listing', 'dash-list', 'dash-inbox', 'chk-', 'Ollama', 'Tavily', 'SSH tunnel', 'Mailcow'):
        if bad in visible: raise SystemExit(f'Private Pip content remains in the public build: {bad}')
    if re.search(r'\bPip\b', visible): raise SystemExit('The word "Pip" remains in the public build.')
    return h


def main():
    html = build()
    if OUT.exists(): shutil.rmtree(OUT)
    OUT.mkdir()
    (OUT / 'index.html').write_text(html, 'utf-8')
    for f in (ROOT / 'site').iterdir():
        if f.name != 'index.html' and f.is_file(): shutil.copy(f, OUT / f.name)
    print(f'Built {OUT} ({len(html)} bytes)')


if __name__ == '__main__': sys.exit(main())
