<h1 align="center">content-brief-builder</h1>

<p align="center">
  <strong>Turn the pages already ranking into a brief — what everyone covers, and what nobody does.</strong>
</p>

<p align="center">
  <img alt="Python 3.8+" src="https://img.shields.io/badge/python-3.8%2B-blue">
  <img alt="Zero dependencies" src="https://img.shields.io/badge/dependencies-0-brightgreen">
  <img alt="No API key" src="https://img.shields.io/badge/API%20key-none-orange">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-black">
</p>

---

A content brief is only useful if it tells you two different things: the sections you cannot leave out, and the ones nobody has bothered to write. Most brief generators flatten both into one undifferentiated list of "topics to include", which is how you end up with the eleventh identical article on a subject.

This reads the pages competing for your topic and splits their coverage in half:

- **Table stakes** — sections most competitors treat as mandatory. Skipping one is how a page reads incomplete.
- **Coverage gaps** — sections exactly one competitor covers. The cheapest available route to being the most complete page on the topic.

It also extracts the questions the field answers (headings, prose, and `FAQPage` schema), the vocabulary that recurs across competitors rather than within one page, and structural targets — word count, subheadings, images, tables — taken from the competitors themselves.

There is **no SERP API here**, which is why there is no key to configure: you supply the URLs. Three to eight competitors is the useful range.

```
Content Brief — hiking water filter
============================================================================
  built from 4 competing pages
  word target: 1,850–2,400   (competitors range 1,120–2,900)
  structure:   7 headings · 4 images · 2 tables · 11 list items
  schema seen: FAQPage (3), Article (2)

  TABLE STAKES — covered by most competitors, skip at your peril
    4/4  Flow rate and how it degrades
    3/4  Filter types explained
    2/4  Viruses and purifiers

  ONLY ONE COMPETITOR COVERS THESE — cheapest way to be more complete
    · Maintenance and freezing
    · Field repair and spares
    · Regulations for treated water

  QUESTIONS TO ANSWER
    3/4   Do water filters remove viruses?
    2/4   How often should you backflush a filter?

  VOCABULARY — terms used across the field (pages/mentions)
    hollow fibre (4/4) · flow rate (4/4) · backflush (4/4)
```

## Usage

```bash
python3 content_brief_builder.py URL1 URL2 URL3 --topic "hiking water filter"
python3 content_brief_builder.py --urls competitors.txt --topic "..." --out brief.md
python3 content_brief_builder.py --urls competitors.txt --json > brief.json
```

`--out` writes a markdown brief you can hand straight to a writer — targets table, must-cover list, gaps, questions, vocabulary and sources.

Try it instantly on the bundled fixture — four synthetic competitor pages with deliberately overlapping and diverging coverage:

```bash
python3 content_brief_builder.py "fixtures/*.html" --topic "hiking water filter" --delay 0
```

Verify the internals — heading clustering, stemming, consensus rules and the two clustering regressions described below:

```bash
python3 content_brief_builder.py --selftest
```

## How the clustering works

Grouping headings across sites is the whole game, and the naive version fails in three specific ways. All three are fixed here and pinned by tests:

**Morphology.** "Cleaning the filter" and "How to clean the filter" share one token out of three and score 0.33 on plain overlap — they never merge. A crude suffix stemmer is applied before comparison.

**The head term drowns everything.** On a page set about water filters, the word "filter" appears in nearly every heading, so raw token overlap decides "Filter types" and "Filters versus purifiers" are the same section. Tokens are IDF-weighted, so the topic's own name carries almost no weight and the distinguishing words carry it all.

**Groups must not get harder to join as they grow.** Comparing a candidate against the union of a group's tokens means every heading absorbed adds high-weight tokens that push the next candidate below threshold — one topic fragments into two, each looking like a minority position. Matching is single-link: a heading joins if it matches *any* member.

## Reading the output honestly

**Template headings are dropped.** A heading whose wording is byte-identical across nearly every page — "Subscribe to our newsletter!", "About us" — is furniture, not a topic. Genuine consensus varies in phrasing, which is why the clustering is fuzzy in the first place.


**Chrome is detected by class, not just by tag.** Most CMS themes build menus, related-post rails and share bars out of plain `<div>`s rather than `<nav>`. Tested against a live WordPress site, tag-only detection counted **341 "content" links and 261 list items on every page** — identical figures across pages, which is the signature of template markup. Class/id/role detection brings that to 37 links and 3–12 list items. `entry-header` and `post-header` are deliberately *not* treated as chrome, because that is where most themes put the H1.


**It matches words, not meaning.** "Maintenance and freezing" and "Storage and winter care" are the same section to a human and unrelated to this tool. Expect some genuine topics to appear twice in the gaps list — skim it before treating an entry as whitespace.

**Consensus needs a real corpus.** A topic on a single page is never table stakes regardless of how few competitors you supply, but with two or three competitors "most of them" is a weak claim. Four to eight gives the split meaning.

**Word targets describe the field, not the ideal.** If every competitor is padded, the target inherits the padding. Use it as a floor for completeness, not a quota to fill.

**You choose the competitors, so you choose the answer.** Feeding it the pages you wish you competed with produces a brief for a topic you do not rank for. Take the actual top results for the query.

**Pages are read as served.** Client-rendered content is invisible here — and often to crawlers too.

## License

MIT © [SEO Pro Check](https://seoprocheck.com) · built by [@seoprocheck](https://github.com/seoprocheck).
