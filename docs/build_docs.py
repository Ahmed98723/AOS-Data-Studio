"""
Generates docs/AOS-Studio-Documentation.html from the real source files.

    venv\Scripts\python.exe docs\build_docs.py

Code excerpts are extracted from the project files (functions are found by name), so the
documentation follows the code. If a function was renamed the script tells you which one.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import content_a
import content_b
from docgen import Doc, WARNINGS, render

doc = Doc()
content_a.add(doc)
content_b.add(doc)

out = Path(__file__).resolve().parent / 'AOS-Studio-Documentation.html'
out.write_text(render(doc, 'AOS Studio - Technical Documentation', 'Detailed technical documentation'), encoding='utf-8')
print(f'written: {out}  ({out.stat().st_size // 1024} KB, {len(doc.sections)} sections)')
if WARNINGS:
    print('\nWARNINGS:')
    for w in WARNINGS:
        print(' -', w)
