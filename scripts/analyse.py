"""Recalculate question-stem matches from EduTap 2021–25 PDF compilations."""
import json
import re
import subprocess
import sys
from pathlib import Path
from topics import PATTERNS, TOPICS

# Physical PDF pages, inclusive, excluding English, answer keys and other Phase I papers.
SECTIONS = {
    "ESI": [(11,20), (36,46), (62,72), (89,99), (117,128)],
    "FM": [(21,28), (47,55), (73,81), (100,109), (129,138)],
    "GA": [(7,24), (68,84), (127,147), (192,211), (255,273)],
}
ROOT = Path(__file__).resolve().parents[1]


def stems(pages, start, end, count):
    section = '\n'.join(pages[start-1:end])
    section = re.sub(r'(?m)^.*RBI Grade B 20\d\d Phase [12].*$', '', section)
    blocks = re.split(r'(?m)^\s*Q\s*\d+\s*[.):]', section)[1:]
    if len(blocks) != count:
        raise ValueError(f'Unexpected question count on pages {start}-{end}: {len(blocks)}')
    for block in blocks:
        stem = re.split(r'(?im)^\s*(?:[a-e][.)]\s|directions?\b|descriptive\s*$|options?:)', block)[0]
        yield " ".join(stem.replace('-\n','').split())


def analyse(p1, p2):
    counts = {key: {p: [] for p in SECTIONS} for key in TOPICS}
    for paper, spans in SECTIONS.items():
        for first, last in spans:
            items = list(stems(p1 if paper == 'GA' else p2, first,last,80 if paper == 'GA' else 36))
            for key in TOPICS:
                counts[key][paper].append(sum(bool(PATTERNS[key].search(q)) for q in items))
    return counts


if __name__ == '__main__':
    pages = [subprocess.check_output(['pdftotext','-layout',f,'-'], text=True).split('\f') for f in sys.argv[1:]]
    result = analyse(*pages)
    (ROOT/'scripts/history.json').write_text(json.dumps(result, indent=2)+'\n')
    for key, counts in result.items():
        print(f'{key:<14}', counts, sum(map(sum,counts.values())))
