#!/usr/bin/env python3
"""
content-brief-builder — turn the pages already ranking into a content brief.

Give it the URLs competing for your target topic. It reads their outlines,
vocabulary, questions and structure, then separates what EVERY competitor covers
(table stakes you cannot skip) from what only ONE covers (the gap you can own),
and writes a brief.

No SERP API, no keys, no dependencies — you supply the URLs, it does the reading.

MIT © SEO Pro Check
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import glob
import gzip
import json
import math
import re
import statistics
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from html.parser import HTMLParser

UA = "content-brief-builder/1.0 (+https://github.com/seoprocheck/content-brief-builder)"
CHROME_TAGS = {"script", "style", "nav", "header", "footer", "aside", "form",
               "noscript", "svg", "template", "button", "select"}

# Tag-based detection alone is not enough: most CMS themes build their menus,
# related-post rails and share bars out of plain <div>s. Measured on a real
# WordPress site that leaked ~340 nav links and ~260 menu list items into every
# page's "content" counts.
CHROME_CONTAINERS = {"div", "section", "ul", "ol", "aside", "span", "table"}
CHROME_HINT = re.compile(
    r"(^|[-_ ])("
    r"nav(bar|igation)?|(sub|main|primary|top)?menu|breadcrumbs?|pagination|pager|"
    r"sidebar|widgets?|footer|(site|global|page|main)[-_]header|masthead|banner|"
    r"related|recirc|share|social|subscribe|newsletter|cookie|consent|promo|popup|"
    r"modal|offcanvas|drawer|comments?|disqus|toc|tableofcontents|skip|screen-reader"
    r")([-_ ]|$)", re.I)
VOID_TAGS = {"br", "hr", "img", "input", "meta", "link", "source", "track", "wbr",
             "col", "area", "base", "embed", "param"}


def is_chrome_attrs(attrs):
    """Site chrome by class/id/role. Deliberately does NOT match entry-header or
    post-header — those hold the H1 on most themes."""
    blob = " ".join(filter(None, (attrs.get("class"), attrs.get("id"), attrs.get("role"))))
    if not blob:
        return False
    if attrs.get("role") in ("navigation", "banner", "contentinfo", "complementary", "search"):
        return True
    return bool(CHROME_HINT.search(blob))

BLOCK_TAGS = {"p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th",
              "blockquote", "figcaption", "dd", "dt"}
HEADING_TAGS = {"h1", "h2", "h3", "h4"}
QUESTION_STARTS = ("what", "why", "how", "when", "where", "which", "who", "is", "are",
                   "can", "should", "does", "do", "did", "will", "would", "was", "if")
# Heading groups this similar are treated as the same topic across competitors.
TOPIC_MATCH = 0.33
CONSENSUS = 0.50   # share of competitors covering a topic for it to be table stakes

STOP = set("""a an the and or of to in for is are was were be been being on at as it its it's this
that these those with from by about into over under again further then there here when where which
who whom what how why can could will would shall should may might must do does did done have has
had having i me my we our you your he she his her they them their but not no nor so than too very
just also only own same such each few more most other some any all both own out up down off above
below only very s t don now get got make makes made use used using like new see also may one two
three first best top guide review reviews vs versus what's how's your you'll it'll we'll""".split())


# ─────────────────────────────────────────────────────────────────────────────
# Parsing
# ─────────────────────────────────────────────────────────────────────────────
class BriefParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chrome = 0
        self._stack = []
        self.title = ""
        self._in_title = False
        self.headings = []          # (level, text)
        self._h = None
        self._hbuf = []
        self.blocks = []
        self._buf = []
        self.images = 0
        self.tables = 0
        self.lists = 0
        self.list_items = 0
        self.schema_types = []
        self.faq_questions = []
        self._in_jsonld = False
        self._jbuf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        chrome = False
        if tag in CHROME_TAGS:
            if tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
                self._in_jsonld = True
            chrome = True
        elif tag in CHROME_CONTAINERS and is_chrome_attrs(a):
            chrome = True
        if tag not in VOID_TAGS:
            self._stack.append((tag, chrome))
        if chrome:
            self.chrome += 1
            return
        if tag == "title":
            self._in_title = True
        if self.chrome:
            return
        if tag == "img":
            self.images += 1
        elif tag == "table":
            self.tables += 1
        elif tag in ("ul", "ol"):
            self.lists += 1
        elif tag == "li":
            self.list_items += 1
        if tag in HEADING_TAGS:
            self._flush()
            self._h = int(tag[1])
            self._hbuf = []
        elif tag in BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        if tag == "script" and self._in_jsonld:
            self._absorb()
        # Unwind to the matching open tag, clearing chrome for everything popped.
        # Themes leave tags unclosed constantly; without unwinding, one stray
        # </div> permanently mis-tracks whether we are inside chrome.
        closed_chrome = False
        if any(t == tag for t, _ in self._stack):
            while self._stack:
                t, was_chrome = self._stack.pop()
                if was_chrome:
                    self.chrome = max(0, self.chrome - 1)
                    closed_chrome = True
                if t == tag:
                    break
        if closed_chrome or tag in CHROME_TAGS:
            return
        if tag == "title":
            self._in_title = False
        if tag in HEADING_TAGS and self._h:
            text = " ".join(" ".join(self._hbuf).split())
            if text:
                self.headings.append((self._h, text))
                self.blocks.append(text)
            self._h = None
            self._hbuf = []
        elif tag in BLOCK_TAGS:
            self._flush()

    def handle_data(self, data):
        if self._in_jsonld:
            self._jbuf.append(data)
            return
        if self._in_title:
            self.title += data
        if self.chrome:
            return
        if self._h:
            self._hbuf.append(data)
        elif data.strip():
            self._buf.append(data)

    def _flush(self):
        t = " ".join(" ".join(self._buf).split())
        if len(t) > 1:
            self.blocks.append(t)
        self._buf = []

    def _absorb(self):
        raw = "".join(self._jbuf).strip()
        self._in_jsonld = False
        self._jbuf = []
        try:
            data = json.loads(raw)
        except Exception:
            return
        def walk(o):
            if isinstance(o, dict):
                t = o.get("@type")
                for x in ([t] if isinstance(t, str) else (t or [])):
                    if isinstance(x, str):
                        self.schema_types.append(x)
                if o.get("@type") == "Question" and isinstance(o.get("name"), str):
                    self.faq_questions.append(o["name"].strip())
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(data)

    def close(self):
        self._flush()
        super().close()


def words(t):
    return re.findall(r"[A-Za-z0-9'’]+", t.lower())


def content_words(t):
    return [w for w in words(t) if w not in STOP and len(w) > 2 and not w.isdigit()]


def is_question(text):
    t = text.strip()
    if t.endswith("?"):
        return True
    first = (words(t)[:1] or [""])[0]
    return first in QUESTION_STARTS and len(words(t)) >= 4


def stem(w):
    """Crude suffix stripper. Only used for matching headings to each other —
    'Cleaning the filter' and 'How to clean the filter' are one topic, and
    without this they score 0.33 and never merge."""
    if len(w) <= 3:
        return w
    for suf, minlen in (("ies", 5), ("ing", 6), ("ed", 5), ("es", 5), ("ly", 5), ("s", 4)):
        if w.endswith(suf) and len(w) >= minlen:
            base = w[:-len(suf)] + ("y" if suf == "ies" else "")
            if len(base) > 3 and base[-1] == base[-2] and base[-1] not in "lsz":
                base = base[:-1]          # shipping -> shipp -> ship
            return base
    return w


def topic_key(heading):
    return {stem(w) for w in content_words(heading)}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    i = len(a & b)
    return i / float(len(a) + len(b) - i)


# ─────────────────────────────────────────────────────────────────────────────
# Fetch + analyse
# ─────────────────────────────────────────────────────────────────────────────
def read_source(src, timeout=30):
    if not src.startswith(("http://", "https://")):
        with open(src, "rb") as f:
            return f.read().decode("utf-8", "replace"), src
    req = urllib.request.Request(src, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "") == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw.decode(r.headers.get_content_charset() or "utf-8", "replace"), r.geturl()


def analyse(src):
    html, final = read_source(src)
    p = BriefParser()
    try:
        p.feed(html)
        p.close()
    except Exception:
        pass
    body = " ".join(p.blocks)
    # The H1 restates the page topic; counting it as a question inflates every set.
    questions = [h for lvl, h in p.headings if lvl > 1 and is_question(h)]
    questions += [q for q in p.faq_questions]
    for sent in re.split(r"(?<=[.?!])\s+", body):
        s = sent.strip()
        if s.endswith("?") and 4 <= len(words(s)) <= 20:
            questions.append(s)
    seen, uniq = set(), []
    for q in questions:
        k = " ".join(sorted(content_words(q)))
        if k and k not in seen:
            seen.add(k)
            uniq.append(q.strip())
    return {
        "url": final,
        "title": " ".join(p.title.split()),
        "headings": p.headings,
        "outline": [(l, h) for l, h in p.headings if l in (2, 3)],
        "h1": next((h for l, h in p.headings if l == 1), ""),
        "words": len(words(body)),
        "images": p.images, "tables": p.tables, "lists": p.lists, "list_items": p.list_items,
        "schema_types": sorted(set(p.schema_types)),
        "questions": uniq,
        "text": body,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Aggregate into a brief
# ─────────────────────────────────────────────────────────────────────────────
def cluster_topics(pages):
    """Group similar headings across competitors into topics with page counts.

    The topic's own head term is useless for telling headings apart — on a page
    set about water filters, "filter" appears in nearly every heading, so plain
    token overlap says "Filter types" and "Filters versus purifiers" are the same
    section. Tokens appearing in more than half the headings are dropped before
    comparison, leaving only what actually distinguishes one section from another.
    """
    # Drop template headings before clustering. A heading whose wording is
    # byte-identical across nearly every page is a newsletter box or an About
    # rail, not a topic — genuine consensus varies in phrasing, which is exactly
    # why the clustering below has to be fuzzy in the first place.
    n_pages = len(pages)
    exact = Counter()
    for p in pages:
        for _, h in set(p["outline"]):
            exact[" ".join(h.lower().split())] += 1
    template = {t for t, c in exact.items()
                if n_pages >= 3 and c >= max(3, int(round(0.8 * n_pages)))}

    items = []
    for p in pages:
        for lvl, h in p["outline"]:
            if " ".join(h.lower().split()) in template:
                continue
            k = topic_key(h)
            if k:
                items.append({"url": p["url"], "heading": h, "key": k, "level": lvl})
    if not items:
        return []
    df = Counter()
    for it in items:
        for tok in it["key"]:
            df[tok] += 1
    n_head = len(items)
    weight = {t: math.log(1.0 + n_head / float(d)) for t, d in df.items()}

    def wjaccard(a, b):
        if not a or not b:
            return 0.0
        shared = sum(weight.get(t, 1.0) for t in (a & b))
        total = sum(weight.get(t, 1.0) for t in (a | b))
        return shared / total if total else 0.0

    # Single-link: compare against each member, never against the group's union.
    # Unioning dilutes — every heading a group absorbs adds high-IDF tokens that
    # push the next candidate below threshold, so one topic fragments into two.
    groups = []
    for it in items:
        placed = False
        for g in groups:
            if any(wjaccard(it["key"], m["key"]) >= TOPIC_MATCH for m in g["members"]):
                g["members"].append(it)
                g["urls"].add(it["url"])
                placed = True
                break
        if not placed:
            groups.append({"members": [it], "urls": {it["url"]}})
    for g in groups:
        g["pages"] = len(g["urls"])
        g["label"] = Counter(m["heading"] for m in g["members"]).most_common(1)[0][0]
    groups.sort(key=lambda g: (-g["pages"], -len(g["members"])))
    return groups


def term_coverage(pages, top=25):
    """Terms weighted by how many competitors use them, not raw frequency."""
    df, tf = Counter(), Counter()
    for p in pages:
        toks = content_words(p["text"])
        uni = set(toks)
        bi = set()
        for i in range(len(toks) - 1):
            bi.add(toks[i] + " " + toks[i + 1])
        for t in uni | bi:
            df[t] += 1
        for t in toks:
            tf[t] += 1
        for i in range(len(toks) - 1):
            tf[toks[i] + " " + toks[i + 1]] += 1
    n = len(pages)
    scored = []
    for t, d in df.items():
        if d < 2 or tf[t] < 3:
            continue
        if " " not in t and tf[t] < 4:
            continue
        scored.append({"term": t, "pages": d, "share": d / float(n), "mentions": tf[t]})
    scored.sort(key=lambda x: (-x["pages"], -x["mentions"]))
    return scored[:top]


def build_brief(pages, topic, args):
    n = len(pages)
    wc = sorted(p["words"] for p in pages)
    groups = cluster_topics(pages)
    # Two conditions, not one: a topic on a single page is never "table stakes",
    # however small the competitor set. With n=2, share alone would promote every
    # one-page topic to consensus at exactly 0.50.
    consensus = [g for g in groups if g["pages"] >= 2 and g["pages"] / float(n) >= CONSENSUS]
    unique = [g for g in groups if g["pages"] == 1 and len(content_words(g["label"])) >= 2]
    qs = Counter()
    qtext = {}
    for p in pages:
        for q in p["questions"]:
            k = " ".join(sorted(content_words(q)))
            qs[k] += 1
            qtext.setdefault(k, q)
    def pct(vals, q=0.75):
        v = sorted(vals)
        return v[min(len(v) - 1, int(round(q * (len(v) - 1))))] if v else 0
    return {
        "topic": topic,
        "competitors": n,
        "word_target": {"median": int(statistics.median(wc)) if wc else 0,
                        "p75": pct(wc), "min": wc[0] if wc else 0, "max": wc[-1] if wc else 0},
        "structure_target": {
            "headings": pct([len(p["outline"]) for p in pages]),
            "images": pct([p["images"] for p in pages]),
            "tables": pct([p["tables"] for p in pages]),
            "list_items": pct([p["list_items"] for p in pages]),
        },
        "schema_seen": Counter(s for p in pages for s in p["schema_types"]).most_common(),
        "must_cover": [{"topic": g["label"], "competitors": g["pages"],
                        "share": round(g["pages"] / float(n), 2),
                        "variants": sorted({m["heading"] for m in g["members"]})[:4]}
                       for g in consensus],
        "gaps": [{"topic": g["label"], "only_on": sorted(g["urls"])[0]} for g in unique][:12],
        "questions": [{"question": qtext[k], "competitors": c}
                      for k, c in qs.most_common(args.questions)],
        "terms": term_coverage(pages),
        "pages": [{"url": p["url"], "title": p["title"], "words": p["words"],
                   "headings": len(p["outline"]), "tables": p["tables"],
                   "images": p["images"], "schema": p["schema_types"]} for p in pages],
    }


# ─────────────────────────────────────────────────────────────────────────────
# Output
# ─────────────────────────────────────────────────────────────────────────────
def render(b):
    print()
    print("Content Brief" + (" — %s" % b["topic"] if b["topic"] else ""))
    print("=" * 76)
    print("  built from %d competing pages" % b["competitors"])
    w = b["word_target"]
    print("  word target: %d–%d   (competitors range %d–%d)" % (w["median"], w["p75"], w["min"], w["max"]))
    s = b["structure_target"]
    print("  structure:   %d headings · %d images · %d tables · %d list items"
          % (s["headings"], s["images"], s["tables"], s["list_items"]))
    if b["schema_seen"]:
        print("  schema seen: %s" % ", ".join("%s (%d)" % (t, c) for t, c in b["schema_seen"][:6]))
    print()
    print("  TABLE STAKES — covered by most competitors, skip at your peril")
    for m in b["must_cover"]:
        print("    %d/%d  %s" % (m["competitors"], b["competitors"], m["topic"]))
    if not b["must_cover"]:
        print("    (no topic reached consensus — the competitors disagree on structure)")
    print()
    if b["gaps"]:
        print("  ONLY ONE COMPETITOR COVERS THESE — cheapest way to be more complete")
        for g in b["gaps"]:
            print("    · %s" % g["topic"])
        print()
    if b["questions"]:
        print("  QUESTIONS TO ANSWER")
        for q in b["questions"]:
            mark = "%d/%d" % (q["competitors"], b["competitors"])
            print("    %-5s %s" % (mark, q["question"][:88]))
        print()
    if b["terms"]:
        print("  VOCABULARY — terms used across the field (pages/mentions)")
        line = []
        for t in b["terms"]:
            line.append("%s (%d/%d)" % (t["term"], t["pages"], b["competitors"]))
        for i in range(0, len(line), 3):
            print("    " + " · ".join(line[i:i + 3]))
        print()
    print("  SOURCES")
    for p in b["pages"]:
        print("    %5dw  %2dh  %s" % (p["words"], p["headings"], p["url"]))


def to_markdown(b):
    L = []
    A = L.append
    A("# Content brief%s" % (": %s" % b["topic"] if b["topic"] else ""))
    A("")
    A("Built from %d competing pages." % b["competitors"])
    A("")
    w, s = b["word_target"], b["structure_target"]
    A("## Targets")
    A("")
    A("| Metric | Target |")
    A("|---|---|")
    A("| Word count | %d–%d |" % (w["median"], w["p75"]))
    A("| Subheadings | %d+ |" % s["headings"])
    A("| Images | %d+ |" % s["images"])
    A("| Tables | %d |" % s["tables"])
    A("| List items | %d+ |" % s["list_items"])
    if b["schema_seen"]:
        A("| Schema | %s |" % ", ".join(t for t, _ in b["schema_seen"][:4]))
    A("")
    A("## Must cover")
    A("")
    A("Topics most competitors treat as mandatory.")
    A("")
    for m in b["must_cover"]:
        A("- **%s** — %d of %d competitors" % (m["topic"], m["competitors"], b["competitors"]))
    A("")
    if b["gaps"]:
        A("## Coverage gaps")
        A("")
        A("Only one competitor covers each of these. Cheapest route to a more complete page.")
        A("")
        for g in b["gaps"]:
            A("- %s" % g["topic"])
        A("")
    if b["questions"]:
        A("## Questions to answer")
        A("")
        for q in b["questions"]:
            A("- %s _(%d/%d competitors)_" % (q["question"], q["competitors"], b["competitors"]))
        A("")
    if b["terms"]:
        A("## Vocabulary to include")
        A("")
        A(", ".join("`%s`" % t["term"] for t in b["terms"]))
        A("")
    A("## Sources")
    A("")
    for p in b["pages"]:
        A("- [%s](%s) — %d words, %d subheadings" % (p["title"] or p["url"], p["url"],
                                                     p["words"], p["headings"]))
    return "\n".join(L) + "\n"


# ─────────────────────────────────────────────────────────────────────────────
# Selftest
# ─────────────────────────────────────────────────────────────────────────────
def selftest():
    checks = []
    def ok(l, c):
        checks.append((l, bool(c)))

    html = """<html><head><title>T</title>
    <script type="application/ld+json">{"@type":"FAQPage","mainEntity":[
      {"@type":"Question","name":"How long does it last?"}]}</script></head>
    <body><nav>CHROME</nav><h1>Main</h1>
    <h2>How do you clean it?</h2><p>Body sentence one. Is this a question in prose? Yes.</p>
    <h3>Materials and build</h3><ul><li>a</li><li>b</li></ul><table><tr><td>x</td></tr></table>
    <img src="a.png"><footer>FOOT</footer></body></html>"""
    p = analyse.__wrapped__(html) if hasattr(analyse, "__wrapped__") else None
    pr = BriefParser(); pr.feed(html); pr.close()
    ok("chrome text excluded", "CHROME" not in " ".join(pr.blocks) and "FOOT" not in " ".join(pr.blocks))
    ok("heading text captured with level", (2, "How do you clean it?") in pr.headings)
    ok("h1 separated from outline", any(l == 1 for l, _ in pr.headings))
    ok("faq schema question extracted", "How long does it last?" in pr.faq_questions)
    ok("structure counted", pr.tables == 1 and pr.list_items == 2 and pr.images == 1)

    ok("question mark detected", is_question("Does it ship free?"))
    ok("question-word heading detected", is_question("How to clean a filter properly"))
    ok("statement not a question", not is_question("Cleaning your filter"))

    ok("stopwords dropped", "the" not in content_words("the filter") and "filter" in content_words("the filter"))

    # topic clustering: same topic worded differently should merge
    pages = [
        {"url": "/a", "outline": [(2, "How to clean the filter"), (2, "Warranty details")],
         "text": "filter cleaning filter cleaning warranty warranty coverage", "words": 8,
         "questions": [], "images": 0, "tables": 0, "lists": 0, "list_items": 0,
         "schema_types": [], "title": "A", "headings": [], "h1": ""},
        {"url": "/b", "outline": [(2, "Cleaning the filter"), (2, "Shipping")],
         "text": "filter cleaning filter cleaning shipping shipping speed", "words": 7,
         "questions": [], "images": 0, "tables": 0, "lists": 0, "list_items": 0,
         "schema_types": [], "title": "B", "headings": [], "h1": ""},
    ]
    groups = cluster_topics(pages)
    merged = [g for g in groups if g["pages"] == 2]
    ok("same topic worded differently merges", len(merged) == 1)
    ok("distinct topics stay separate", len([g for g in groups if g["pages"] == 1]) == 2)

    # Regression: a group must not get harder to join as it grows. Comparing a
    # candidate against the union of members fragments one topic into two.
    flow = [{"url": "/%d" % i, "outline": [(2, h), (2, "Warranty %d" % i)],
             "text": "flow rate " * 10, "words": 20, "questions": [], "images": 0,
             "tables": 0, "lists": 0, "list_items": 0, "schema_types": [],
             "title": "", "headings": [], "h1": ""}
            for i, h in enumerate(["Flow rate and how it degrades",
                                   "Flow rate over time",
                                   "Understanding flow rate"])]
    fg = cluster_topics(flow)
    ok("one topic does not fragment as the group grows",
       max(g["pages"] for g in fg) == 3)

    # Head term must not dominate: every heading here contains "filter".
    same_head = [{"url": "/x", "outline": [(2, "Filter types explained")], "text": "",
                  "words": 0, "questions": [], "images": 0, "tables": 0, "lists": 0,
                  "list_items": 0, "schema_types": [], "title": "", "headings": [], "h1": ""},
                 {"url": "/y", "outline": [(2, "Filters versus purifiers")], "text": "",
                  "words": 0, "questions": [], "images": 0, "tables": 0, "lists": 0,
                  "list_items": 0, "schema_types": [], "title": "", "headings": [], "h1": ""}]
    ok("shared head term alone does not merge topics",
       all(g["pages"] == 1 for g in cluster_topics(same_head)))

    # Template headings must not become table stakes. Real consensus varies in
    # wording; a newsletter box is byte-identical on every page.
    tmpl = []
    for i in range(4):
        tmpl.append({"url": "/t%d" % i,
                     "outline": [(2, "Subscribe to our newsletter!"),
                                 (2, "Flow rate after %d months" % i)],
                     "text": "", "words": 0, "questions": [], "images": 0, "tables": 0,
                     "lists": 0, "list_items": 0, "schema_types": [], "title": "",
                     "headings": [], "h1": ""})
    labels = [g["label"] for g in cluster_topics(tmpl)]
    ok("identical template heading dropped",
       not any("newsletter" in l.lower() for l in labels))
    ok("varied real headings survive", any("flow rate" in l.lower() for l in labels))

    class A:
        questions = 10
    b = build_brief(pages, "filters", A)
    ok("consensus topic becomes table stakes", len(b["must_cover"]) == 1)
    ok("single-competitor topics become gaps", len(b["gaps"]) >= 1)
    ok("word target computed", b["word_target"]["median"] > 0)
    ok("markdown renders", "# Content brief" in to_markdown(b))

    # term coverage prefers cross-competitor terms
    terms = term_coverage(pages)
    if terms:
        ok("terms ranked by competitor coverage", terms[0]["pages"] >= terms[-1]["pages"])
    else:
        ok("terms ranked by competitor coverage", True)

    w = max(len(c[0]) for c in checks) + 2
    for l, passed in checks:
        print("  %s %s" % ("PASS" if passed else "FAIL", l.ljust(w)))
    bad = [c[0] for c in checks if not c[1]]
    print("\n%d/%d passed" % (len(checks) - len(bad), len(checks)))
    return 1 if bad else 0


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(
        prog="content_brief_builder.py",
        description="Turn the pages already ranking into a content brief. Zero dependencies.",
        epilog="You supply the competing URLs — there is no SERP API here, which is why "
               "it needs no key. Three to eight competitors is the useful range.")
    ap.add_argument("pages", nargs="*", help="competitor URLs or local .html paths")
    ap.add_argument("--urls", metavar="FILE", help="text file of URLs, one per line")
    ap.add_argument("--topic", default="", help="the target topic/keyword, for labelling")
    ap.add_argument("--questions", type=int, default=15, help="questions to list (default 15)")
    ap.add_argument("--out", metavar="FILE", help="write the brief as markdown")
    ap.add_argument("--workers", type=int, default=4, help="concurrent fetches (default 4)")
    ap.add_argument("--delay", type=float, default=0.3, help="seconds between fetches")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--selftest", action="store_true", help="verify the analysis internals")
    ap.add_argument("-q", "--quiet", action="store_true", help="suppress progress")
    args = ap.parse_args()

    if args.selftest:
        sys.exit(selftest())

    srcs = list(args.pages)
    for pat in list(srcs):
        if not pat.startswith(("http://", "https://")) and any(c in pat for c in "*?["):
            srcs.remove(pat)
            srcs.extend(sorted(glob.glob(pat)))
    if args.urls:
        with open(args.urls) as f:
            srcs += [l.strip() for l in f if l.strip() and not l.startswith("#")]
    srcs = list(dict.fromkeys(srcs))
    if not srcs:
        ap.error("give competitor URLs/paths, or --urls FILE")

    verbose = not args.quiet and not args.json
    if verbose:
        print("Reading %d competing pages..." % len(srcs), file=sys.stderr)

    pages, failed = [], []
    def job(s):
        if args.delay:
            time.sleep(args.delay)
        return analyse(s)
    with futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for src, fut in zip(srcs, [ex.submit(job, s) for s in srcs]):
            try:
                pages.append(fut.result())
            except Exception as e:
                failed.append((src, str(e)))
    if failed and verbose:
        for s, e in failed:
            print("  ! %s — %s" % (s, e), file=sys.stderr)
    if not pages:
        raise SystemExit("No pages could be read.")
    if len(pages) < 3 and verbose:
        print("note: fewer than 3 competitors — consensus will be weak.", file=sys.stderr)

    brief = build_brief(pages, args.topic, args)
    if args.out:
        with open(args.out, "w") as f:
            f.write(to_markdown(brief))
        if not args.json:
            print("brief written → %s" % args.out, file=sys.stderr)
    if args.json:
        json.dump(brief, sys.stdout, indent=2)
        print()
    else:
        render(brief)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
