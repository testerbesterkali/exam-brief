"""Daily run: fetch feeds, rank by 2021–25 RBI Grade B question patterns, write public/index.html.

Usage: python3 scripts/daily.py          (set ANTHROPIC_API_KEY for written summaries)
"""
import html
import json
import math
import os
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from topics import PATTERNS, TOPICS

ROOT = Path(__file__).resolve().parents[1]
IST = timezone(timedelta(hours=5, minutes=30))
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 Chrome/131 Safari/537.36"
MAX_AGE_H = 36
RBI_MAX_AGE_H = 96  # RBI posts a few releases a day and none at weekends
KEEP = 30
DAYS = 7
DATA = ROOT / "public/data"
PAPER_NAME = {"ESI": "Economic & Social Issues", "FM": "Finance & Management", "GA": "General Awareness"}

FEEDS = [
    ("RBI", "https://www.rbi.org.in/pressreleases_rss.xml"),
    ("The Hindu", "https://www.thehindu.com/business/Economy/feeder/default.rss"),
    ("The Hindu", "https://www.thehindu.com/news/national/feeder/default.rss"),
    ("The Hindu", "https://www.thehindu.com/sci-tech/feeder/default.rss"),
    ("Economic Times", "https://economictimes.indiatimes.com/news/economy/rssfeeds/1373380680.cms"),
    ("Economic Times", "https://economictimes.indiatimes.com/industry/banking/finance/rssfeeds/13358259.cms"),
    ("BusinessLine", "https://www.thehindubusinessline.com/economy/feeder/default.rss"),
    ("BusinessLine", "https://www.thehindubusinessline.com/money-and-banking/feeder/default.rss"),
    ("Mint", "https://www.livemint.com/rss/economy"),
]


def get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def clean(s):
    s = re.sub(r"<[^>]+>", " ", html.unescape(s or ""))
    return " ".join(html.unescape(s).split())


# Daily RBI operational notices: no exam value on their own.
ROUTINE = re.compile(r"auction|money market operations|weekly statistical|lending facility|"
                     r"reserve money|ways and means|results? of|cut.off|underwriting|devolvement", re.I)


def parse_feed(source, xml_text, now):
    items = []
    for it in ET.fromstring(xml_text.lstrip()).iter("item"):
        title, link = clean(it.findtext("title")), (it.findtext("link") or "").strip()
        if not title or not link.startswith("http") or ROUTINE.search(title):
            continue
        try:
            when = parsedate_to_datetime(it.findtext("pubDate") or "")
            when = when.replace(tzinfo=IST) if when.tzinfo is None else when  # RBI omits the zone
        except (TypeError, ValueError):
            continue
        if now - when > timedelta(hours=RBI_MAX_AGE_H if source == "RBI" else MAX_AGE_H):
            continue
        items.append({"source": source, "title": title, "link": link, "when": when,
                      "desc": clean(it.findtext("description"))[:900]})
    return items


def weights(history):
    """Topic weight 0–100: question-stem matches 2021–25, later years count more (×1..×5).
    Square root so schemes (asked ~3× more than anything else) leads without drowning the rest."""
    raw = {k: sum((i + 1) * n for counts in papers.values() for i, n in enumerate(counts))
           for k, papers in history.items()}
    top = max(raw.values())
    return {k: round(100 * math.sqrt(v / top), 1) for k, v in raw.items()}


# News phrasing that trips past-paper patterns: "next fiscal" is a year, not fiscal policy.
NOISE = re.compile(r"\b(?:next|this|last|current|previous|the) fiscal\b|\bfiscal (?:year|20\d\d)\b", re.I)


def classify(item):
    """Topics that clearly apply: a hit in the headline, or two in the teaser."""
    found = []
    title, desc = NOISE.sub(" ", item["title"]), NOISE.sub(" ", item["desc"])
    for k, pat in PATTERNS.items():
        in_title = bool(pat.search(title))
        if in_title or len(pat.findall(desc)) >= 2:
            found.append((k, in_title))
    return found


def score(item, w, now):
    found = classify(item)
    if not found:
        return 0, []
    vals = sorted(((w[k] * (1.25 if t else 1.0), k) for k, t in found), reverse=True)
    s = vals[0][0] + 0.3 * sum(v for v, _ in vals[1:])
    if item["source"] == "RBI":
        s += 12  # primary source: circulars and policy statements get asked directly
    age_h = max(0, (now - item["when"]).total_seconds() / 3600)
    s *= 1 - 0.25 * min(age_h, MAX_AGE_H) / MAX_AGE_H  # RBI items older than that keep the floor
    return round(s, 1), [k for _, k in vals]


COMMON = set("bank banks india indian govt government crore lakh says said will with from after over into amid "
             "rbi sets plans report reports likely could may year years first new top the and for its".split())


def words(t):
    return {x for x in re.findall(r"[a-z0-9]+", t.lower()) if (len(x) > 2 or x.isdigit()) and x not in COMMON}


def same_story(a, b):
    """Headlines share most distinctive words, or two of them plus a similar teaser."""
    ta, tb = words(a["title"]), words(b["title"])
    shared = len(ta & tb)
    if shared >= 3 or shared / max(1, min(len(ta), len(tb))) >= 0.5:
        return True
    da, db = words(a["desc"]), words(b["desc"])
    return shared >= 2 and len(da & db) / max(1, len(da | db)) >= 0.1


def dedupe(items):
    kept = []
    for it in items:  # already sorted best-first
        twin = next((k for k in kept if same_story(it, k)), None)
        if twin:
            if it["source"] not in twin["also"] and it["source"] != twin["source"]:
                twin["also"].append(it["source"])
        else:
            it["also"] = []
            kept.append(it)
    return kept


def find_key(obj, key):
    """First non-empty string under `key` anywhere in parsed JSON."""
    if isinstance(obj, dict):
        if isinstance(obj.get(key), str) and obj[key].strip():
            return obj[key]
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            if found := find_key(v, key):
                return found
    return ""


def whole_sentences(text, limit=2500):
    """Cut to the limit without leaving a half sentence at the end."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut[:cut.rfind(". ") + 1] or cut


def body_text(url):
    """First paragraphs of the article, used only as summariser input."""
    try:
        page = get(url, timeout=12)
    except Exception:
        return ""
    # Structured data for search engines holds the clean article text on most news sites.
    for block in re.findall(r'<script[^>]+ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            body = find_key(json.loads(block, strict=False), "articleBody")
        except ValueError:
            continue
        if body:
            body = re.sub(r"^((?:\w+ ){0,2}\w+) (?=\1\b)", "", clean(body))  # dateline: "Pune Pune police…"
            return whole_sentences(body)
    page = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", page, flags=re.S | re.I)  # JS can hold "<p" strings
    paras = [clean(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", page, re.S)]
    paras = [p for p in paras if len(p) > 80 and "subscri" not in p.lower() and "cookie" not in p.lower()]
    return whole_sentences(" ".join(paras))


SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z₹\"'‘“(0-9])")


# Page code that slips past the script strip, and inline "Topic | Explained" links.
JUNK = re.compile(r"\s\|\s|[{}<>=]|';|\+ ?'|\w\(\w*\)|\[i\]|\s\d ?\?$")


# Sentences that only make sense after the one before, or that point elsewhere.
FRAGMENT = re.compile(r"^(?:And|But|So|Also|However|He|She|They|It|This|These)\b|https?://|\bAlso Read\b|"
                      r"\bwrites to you\b|\bnewsletter\b|\bsign up\b|\bclick here\b", re.I)


def extract_bullets(item):
    """No API key: pick the most fact-dense sentences (numbers, exam terms) — max 3, short."""
    text = item["desc"] + " " + item.get("body", "")
    text = re.sub(r"\bAlso Read:.*?https?://\S+|https?://\S+", " ", text)  # related links run into the next sentence
    seen, sents = set(), []
    for i, s in enumerate(SENT.split(text)):
        s = s.strip()
        key = s[:60].lower()
        if not 40 <= len(s) <= 260 or key in seen or JUNK.search(s) or FRAGMENT.search(s) \
                or (s.count('"') + s.count("“") + s.count("”")) % 2:  # a quote cut in half
            continue
        seen.add(key)
        facts = len(re.findall(r"\d|₹|%|\bper cent\b|\bcrore\b|\blakh\b", s))
        terms = sum(bool(PATTERNS[k].search(s)) for k in item["topics"])
        sents.append((facts * 0.6 + terms * 2 - i * 0.4, i, s))
    # The lead sentence carries the who/what/how much, so it always stays; the rest by fact density.
    best = sorted(sents[:1] + sorted(sents[1:], reverse=True)[:2], key=lambda x: x[1])
    return [s for *_, s in best] or [item["desc"][:240]]


def claude_bullets(items, key):
    """One batched call; returns {index: {"bullets": [...], "angle": str}} or {} on failure."""
    stories = "\n\n".join(
        f"[{i}] {it['title']}\nTopic: {TOPICS[it['topics'][0]][1]}\n{it['desc']}\n{it.get('body', '')[:1800]}"
        for i, it in enumerate(items))
    prompt = (
        "You write revision notes for candidates of the RBI Grade B, NABARD and SEBI Phase 2 exams "
        "(Economic & Social Issues, Finance & Management, General Awareness).\n"
        "For each story give 2–4 bullets in your own words: the key facts an examiner could test "
        "(figures, dates, institutions, schemes, the rule that changed). Each bullet under 25 words. "
        "Then one 'angle' line (under 20 words) naming the concept or static topic it links to. "
        "Use only facts present in the text. No filler, no hype.\n"
        'Reply with JSON only: {"0": {"bullets": [...], "angle": "..."}, ...}\n\n' + stories)
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps({"model": os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5"), "max_tokens": 8000,
                         "messages": [{"role": "user", "content": prompt}]}).encode(),
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            text = json.load(r)["content"][0]["text"]
        return {int(k): v for k, v in json.loads(text[text.index("{"):text.rindex("}") + 1]).items()}
    except Exception as e:
        print("summariser failed, using extracts:", e, file=sys.stderr)
        return {}


def build(now=None):
    now = now or datetime.now(IST)
    history = json.loads((ROOT / "scripts/history.json").read_text())
    w = weights(history)

    def fetch(feed):
        try:
            return parse_feed(feed[0], get(feed[1]), now)
        except Exception as e:
            print("feed failed:", feed[1], e, file=sys.stderr)
            return None

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(fetch, FEEDS))
    ok = [r for r in results if r is not None]
    if len(ok) < 3:
        sys.exit(f"only {len(ok)} feeds answered; keeping the previous page")

    DATA.mkdir(exist_ok=True)
    past = load_days(now)
    seen = {it["link"] for _, day in past for it in day}  # a story belongs to the first day it ranked
    items = []
    for it in (x for r in ok for x in r if x["link"] not in seen):
        it["score"], it["topics"] = score(it, w, now)
        if it["score"] > 0:
            items.append(it)
    items.sort(key=lambda x: -x["score"])
    items = dedupe(items)[:KEEP]

    with ThreadPoolExecutor(8) as pool:
        for it, body in zip(items, pool.map(body_text, [i["link"] for i in items])):
            it["body"] = body
    key = os.environ.get("ANTHROPIC_API_KEY")
    notes = claude_bullets(items, key) if key and items else {}
    for i, it in enumerate(items):
        n = notes.get(i) or {}
        it["bullets"] = [b for b in n.get("bullets", []) if isinstance(b, str)][:4] or extract_bullets(it)
        it["angle"] = n.get("angle", "") if isinstance(n.get("angle"), str) else ""

    sources = sorted({r[0]["source"] for r in ok if r})
    data = [{k: (v.isoformat() if k == "when" else v) for k, v in it.items() if k != "body"} for it in items]
    (DATA / f"{now:%Y-%m-%d}.json").write_text(json.dumps({"updated": now.isoformat(), "items": data}, indent=1))
    page = render([(now.date(), items)] + past[:DAYS - 1], history, w, now, sources, written=bool(notes))
    out = ROOT / "public/index.html"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(page)
    os.replace(tmp, out)
    print(f"{len(items)} stories from {len(sources)} sources -> {out}")


def load_days(now):
    """Earlier days' saved briefs, newest first: [(date, items)]."""
    days = []
    for f in sorted(DATA.glob("20??-??-??.json"), reverse=True):
        d = datetime.strptime(f.stem, "%Y-%m-%d").date()
        if d >= now.date():
            continue
        items = json.loads(f.read_text())["items"]
        for it in items:
            it["when"] = datetime.fromisoformat(it["when"])
        days.append((d, items))
    return days


def ago(when, now):
    h = int((now - when).total_seconds() // 3600)
    return "just now" if h < 1 else f"{h}h ago" if h < 24 else f"{when:%d %b, %H:%M}"


def render(days, history, w, now, sources, written):
    items = days[0][1]
    e = html.escape
    totals = {k: sum(map(sum, p.values())) for k, p in history.items()}
    top_topics = sorted(w, key=lambda k: -w[k])[:8]
    bars = "".join(
        f'<li><span>{e(TOPICS[k][1])}</span><i style="--w:{w[k]}%"></i><b>{totals[k]}</b></li>' for k in top_topics)
    chips = "".join(
        f'<input type="radio" name="p" id="p-{p}" value="{p}"><label for="p-{p}">{p}</label>' for p in PAPER_NAME)
    day_chips = "".join(
        f'<input type="radio" name="d" id="d-{i}"{" checked" if i == 0 else ""}><label for="d-{i}">'
        f'{d:%a %d} <small>{len(its)}</small></label>' for i, (d, its) in enumerate(days))
    cards = []
    for di, (_, day_items) in enumerate(days):
        cards += render_cards(di, day_items, totals, now)
        if not day_items:
            cards.append(f'<p class="empty" data-d="{di}">No new exam-relevant stories this day.</p>')
    note = "Notes written by Claude from each story." if written else "Key lines picked from each story."
    return PAGE.format(**locals(), src=e(", ".join(sources)), n=len(items), all_cards="".join(cards))


def render_cards(di, items, totals, now):
    e = html.escape
    shown_concepts, cards = set(), []
    for rank, it in enumerate(items, 1):
        k = it["topics"][0]
        paper, name, _, q, a = TOPICS[k]
        also = f' <span class="also">+ {e(", ".join(it["also"]))}</span>' if it["also"] else ""
        bullets = "".join(f"<li>{e(b)}</li>" for b in it["bullets"])
        angle = f'<p class="angle"><b>Exam angle</b> {e(it["angle"])}</p>' if it["angle"] else ""
        concept = ""
        if k not in shown_concepts:
            shown_concepts.add(k)
            concept = f'<details><summary>Revise: {e(q)}</summary><p>{e(a)}</p></details>'
        others = "".join(f'<span class="tag">{e(TOPICS[t][1])}</span>' for t in it["topics"][1:3])
        cards.append(f"""<article class="card" data-p="{paper}" data-d="{di}">
<div class="rank">{rank:02d}</div>
<div class="body">
<p class="meta"><span class="paper {paper}" title="{PAPER_NAME[paper]}">{paper}</span><span class="tag main">{e(name)}</span>{others}<span class="pyq" title="Question-stem matches for this topic, RBI Grade B 2021–25">{totals[k]} PYQs</span></p>
<h2><a href="{e(it['link'])}" target="_blank" rel="noopener">{e(it['title'])}</a></h2>
<ul class="pts">{bullets}</ul>{angle}{concept}
<p class="src">{e(it['source'])}{also} · {ago(it['when'], now)}</p>
</div></article>""")
    return cards


PAGE = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Exam Brief · {now:%d %b %Y}</title>
<meta name="description" content="Daily current affairs for RBI Grade B, NABARD and SEBI Phase 2, ranked by past-paper patterns.">
<link rel="stylesheet" href="style.css">
</head><body>
<header>
<div class="wrap">
<p class="kicker">RBI Grade B · NABARD · SEBI — Phase 2</p>
<h1>Exam Brief</h1>
<p class="date">{now:%A, %d %B %Y} <span>· updated {now:%H:%M} IST · {n} new stories · {src}</span></p>
</div></header>
<main class="wrap">
<section class="how">
<details><summary>How stories are ranked</summary>
<p>Each story is tagged with exam topics, then scored by how often that topic appeared in RBI Grade B question papers from 2021 to 2025, with recent years counting more. RBI press releases get a boost, and older stories slide down. {note}</p>
<ul class="bars">{bars}</ul>
<p class="fine">Numbers are question-stem matches across ESI, FM and GA papers, 2021–25.</p>
</details>
</section>
<form class="filter" aria-label="Filter by day and paper">
<div class="row">{day_chips}</div>
<div class="row"><input type="radio" name="p" id="p-all" value="all" checked><label for="p-all">All papers</label>{chips}</div>
</form>
<div class="list">
{all_cards}
</div>
<footer>Headlines link to the original publishers. Refreshed every morning; each day keeps the stories that first ranked that day.</footer>
</main>
</body></html>
"""


if __name__ == "__main__":
    build()
