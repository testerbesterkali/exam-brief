"""Run: python3 tests/test_daily.py"""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import daily as d

NOW = datetime(2026, 12, 20, 9, 0, tzinfo=d.IST)
RSS = """<rss><channel>
<item><title>RBI tightens KYC norms for NBFCs</title><link>https://x/1</link>
<description>&lt;p&gt;The RBI issued norms.&lt;/p&gt;</description><pubDate>Sat, 19 Dec 2026 17:25:00</pubDate></item>
<item><title>Auction of 91-Day Treasury Bills</title><link>https://x/2</link><pubDate>Sat, 19 Dec 2026 17:25:00</pubDate></item>
<item><title>Old news</title><link>https://x/3</link><pubDate>Mon, 01 Dec 2026 10:00:00 +0530</pubDate></item>
</channel></rss>"""


def item(title, desc="", source="Mint", hours=1):
    return {"title": title, "desc": desc, "source": source, "when": NOW.replace(hour=NOW.hour - hours)}


def test():
    items = d.parse_feed("RBI", RSS, NOW)
    assert [i["link"] for i in items] == ["https://x/1"], items  # routine auction and stale item dropped
    assert items[0]["when"].utcoffset() == d.IST.utcoffset(None)  # zone-less RBI date read as IST
    assert items[0]["desc"] == "The RBI issued norms."

    w = d.weights({"a": {"ESI": [0, 0, 0, 0, 4]}, "b": {"ESI": [1, 0, 0, 0, 0]}})
    assert w["a"] == 100 and w["b"] == 22.4  # sqrt(1/20); recent years weigh more

    assert d.classify(item("Axis Bank to add 22 branches next fiscal")) == []  # "next fiscal" is a year
    assert ("budget", True) in d.classify(item("Fiscal deficit narrows to 4.4% of GDP"))

    w = d.weights(d.json.loads((d.ROOT / "scripts/history.json").read_text()))
    s_rbi, _ = d.score(item("MPC holds repo rate", source="RBI"), w, NOW)
    s_mint, _ = d.score(item("MPC holds repo rate"), w, NOW)
    assert s_rbi > s_mint > 0
    assert d.score(item("Cricket team wins series"), w, NOW)[0] == 0

    a = item("India's trade deals could boost exports by $162 bn: CII")
    b = item("India's FTAs with developed economies could add $162 billion to exports: CII")
    c = item("SBI raises ₹10,000 crore via infrastructure bonds")
    assert d.same_story(a, b) and not d.same_story(a, c)

    it = {"desc": "Short. The government cut GST on cement to 18% from 28%, saving ₹40,000 crore a year for builders.",
          "topics": ["budget"]}
    assert d.extract_bullets(it)[0].startswith("The government cut GST")
    junk = {"desc": "Prices fell sharply this week across most mandis in the state. "
                    "'text-green' : 'text-red') + '\">'; htmlElements += (tickerData[i].Pricediff > 0 ? "
                    "DRC outbreak | Explained Why is the outbreak causing concern?", "topics": ["agri"]}
    assert d.extract_bullets(junk) == ["Prices fell sharply this week across most mandis in the state."]
    assert d.find_key([{"@graph": [{"x": 1}, {"articleBody": "Text"}]}], "articleBody") == "Text"
    story = {"desc": "", "topics": ["digital"], "body": (
        "Police have questioned 30 people in the ₹92-crore cyber fraud probe, an official said. "
        "And the number may increase as the investigation progresses, he said. "
        "Health Matters Ramya Kannan writes to you on getting to good health, and staying there. "
        "Also Read: Could the bank have thwarted it? https://x/y "
        "Teams have examined nearly 60,000 accounts across 4 States so far this month.")}
    assert d.extract_bullets(story) == [
        "Police have questioned 30 people in the ₹92-crore cyber fraud probe, an official said.",
        "Teams have examined nearly 60,000 accounts across 4 States so far this month."], d.extract_bullets(story)
    assert d.whole_sentences("One two. Three four. Five", 22) == "One two. Three four."
    for raw, want in [("New Delhi Chartered accountants said", "Chartered accountants said"),
                      ("Bengaluru The Karnataka government", "The Karnataka government"),
                      ("Pune Pune police have", "Pune police have"),
                      ("The Gujarat government on Friday", "The Gujarat government on Friday"),
                      ("India and Nepal agreed", "India and Nepal agreed")]:
        assert d.DATELINE.sub("", raw) == want, (raw, d.DATELINE.sub("", raw))
    assert len(d.SENT.split("Chief Minister D.K. Shivakumar said on Friday. The Centre pays ₹2,750.")) == 2
    print("ok")


if __name__ == "__main__":
    test()
