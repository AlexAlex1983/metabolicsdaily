"""Offline end-to-end test: fixtures -> collect -> process (fake LLM) -> build -> checks.

Runs on a temporary copy of the project, so real data/ and content/ are untouched.
  python tests/test_offline.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent

SCRIPT = r'''
import json
from pathlib import Path
from metabolicsdaily import collect, process, build, amplify
from metabolicsdaily.sources import linkedin, pubmed, rss
from metabolicsdaily.sources import make_item
from metabolicsdaily.util import POSTS, DATA, read_json

fx = Path("tests/fixtures")
# An import inside main() of a module imported at the top makes that name local to all of main(), so every other
# command using it crashes (27 Dec 2026: "from . import amplify" in x-thread stopped write and publish-slot).
from metabolicsdaily import run as _run
_shadowed = set(_run.main.__code__.co_varnames) & set(vars(_run))
assert not _shadowed, f"run.main() re-imports top-level modules: {_shadowed}"
from metabolicsdaily.sources.page import real_url, _gnews_id
# Google News links: old-style ids decode offline to the publisher URL; ids are found in /rss/articles/ links
assert real_url("https://news.google.com/rss/articles/CBMiK2h0dHBzOi8vd3d3LmV4YW1wbGUuY29tL25ld3MvY29wZC1zdHVkeS0yMDI20gEA?oc=5") == "https://www.example.com/news/copd-study-2026", "google news decode"
assert _gnews_id("https://news.google.com/rss/articles/AbC123?oc=5") == "AbC123"
items = [
    make_item("x", "1850000000000000001", url="https://x.com/ERSpublications/status/1850000000000000001",
              text="New ERS statement on COPD case-finding in primary care: spirometry for symptomatic adults over 40 should be routine, say the authors.",
              author_name="European Respiratory Society", author_handle="ERSpublications",
              published_at="2026-11-07T08:00:00+00:00", extra={"tweet_id": "1850000000000000001"}),
    make_item("x", "1850000000000000002", url="https://x.com/blocked/status/2", text="opted out person",
              author_name="Blocked Person", author_handle="blockedperson", published_at="2026-11-07T08:00:00+00:00"),
]
items += [i for i in (linkedin.normalise(r, "profiles") for r in json.loads((fx / "linkedin.json").read_text())) if i]
# HarvestAPI shape: own post kept (URL query stripped, focus match), repost + image-only skipped
_hv = {"type": "post", "id": "752", "linkedinUrl": "https://www.linkedin.com/posts/tonya-winders-7109169_activity-752",
       "content": "COPD update text", "author": {"name": "Tonya Winders", "info": "President of GAAPP",
       "linkedinUrl": "https://www.linkedin.com/in/tonya-winders-7109169?miniProfileUrn=x"},
       "postedAt": {"timestamp": 1794505468595}, "engagement": {"likes": 44, "comments": 1, "shares": 4}, "header": {"text": None}}
_n = linkedin.normalise(_hv, "profiles")
assert _n and _n["author_url"] == "https://www.linkedin.com/in/tonya-winders-7109169" and _n["metrics"]["likes"] == 44
from metabolicsdaily.util import is_focus as _isf
assert _isf({"author_url": _n["author_url"]})
assert linkedin.normalise(dict(_hv, header={"text": "Tonya Winders reposted this"}), "profiles") is None
assert linkedin.normalise(dict(_hv, content=None), "profiles") is None
items += pubmed.parse_efetch((fx / "pubmed.xml").read_text())
items += rss.parse_feed((fx / "rss.xml").read_text(), "Test feed", 10)
print("fixture items:", len(items))
added = collect.add_items(items)
print("added:", added)
assert added == len(items) - 1, added  # opted-out author excluded (LinkedIn repost already dropped by normalise)
assert collect.add_items(items) == 0, "dedupe failed"
# quality gate: headline-only / teaser sources are not written up (default thresholds)
assert process.too_thin({"source": "rss", "text": "WHO releases guidance."})
assert not process.too_thin({"source": "x", "text": "New ERS statement on COPD case-finding in primary care: spirometry for adults over 40."})
_fa = {"headline": "H", "dek": "d", "body": "Novocure won approval. The item gives no further detail. " + "word " * 100, "key_quote": ""}
assert any("thin article" in s for s in process.check({"triage": {"category": "approvals"}, "title": "", "text": "x", "source": "rss"}, _fa)["issues"])
# the fixtures are deliberately short: lower the bar for the rest of the end-to-end test
import yaml as _yq
_cq = _yq.safe_load(open("config/settings.yaml")); _cq["publishing"]["min_source_words"] = {"rss": 5, "pubmed": 5, "x": 5, "linkedin": 5}
_li_slots = _cq["amplify"].pop("linkedin_slots", None)   # slot timing tested separately below
_yq.safe_dump(_cq, open("config/settings.yaml", "w"))
stats = process.run()
# weekly per-account cap (settings selection.max_per_author_per_week)
_wk = {"max_per_author_per_run": 5, "max_per_author_per_day": 9, "max_per_author_per_week": {"ERSpublications": 0}}
_ers_items = [{"author_handle": "ERSpublications", "id": "w1"}, {"author_handle": "someoneelse", "id": "w2"}]
_ch, _rest = process.pick(_ers_items, 5, _wk)
assert [c["id"] for c in _ch] == ["w2"] and [r["id"] for r in _rest] == ["w1"], (_ch, _rest)
print("stats:", stats)
assert stats.get("ready", 0) >= 3 and stats["published"] == 0, stats
# scheduled publishing: one ready article per due slot (10:00 UTC = 11:00 CET -> 5 slots due)
import os as _o
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-07T05:30:00+00:00"   # 06:30 CET: no slot due yet
assert process.publish_slot() is None
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-07T10:00:00+00:00"
_pub = [process.publish_slot() for _ in range(stats["ready"])]
assert all(_pub) and len(set(_pub)) == len(_pub), _pub
assert process.publish_slot() is None          # queue empty
assert read_json(DATA / "slots.json", {})["count"] == len(_pub)
stats["published"] = len(_pub)
n = build.build()
amplify.run(stats)  # no credentials -> no-ops
site = Path("site")
for p in ["index.html", "rss.xml", "sitemap.xml", "news-sitemap.xml", "voices/index.html", "about/index.html"]:
    assert (site / p).exists(), p
arts = list((site / "news").glob("*/index.html"))
assert len(arts) == n and n >= 3
html = arts[0].read_text()
assert "Original source" in html and "application/ld+json" in html
# portal pages: topic hubs (+ RSS), directory, trackers, trials, top 5, search, caregivers, widget, corrections
for p in ["topics/index.html", "topics/copd/index.html", "topics/copd/rss.xml", "directory/index.html",
          "trackers/index.html", "trackers/approvals/index.html", "trackers/guidelines/index.html",
          "trials/index.html", "today/index.html", "search/index.html", "search.json", "caregivers/index.html",
          "corrections/index.html", "widget/index.html", "embed/latest/index.html", "embed/copd/index.html"]:
    assert (site / p).exists(), p
assert "Voices" in (site / "voices" / "index.html").read_text(), "Voices news section must not be overwritten"
assert len(json.loads((site / "search.json").read_text())) == n
assert "Kulikov" not in (site / "directory" / "index.html").read_text(), "owner never gets a directory page"
assert "emergency" in (site / "caregivers" / "index.html").read_text()
from metabolicsdaily import portal, trials
assert portal.source_type({"source": {"source": "pubmed", "url": "https://pubmed.ncbi.nlm.nih.gov/1/"}})["key"] == "paper"
assert portal.source_type({"source": {"source": "rss", "url": "https://www.medrxiv.org/x"}})["key"] == "preprint"
assert portal.source_type({"source": {"source": "rss", "url": "https://www.prnewswire.com/x"}})["key"] == "press"
assert portal.source_type({"source": {"source": "x", "url": "https://x.com/a/status/1"}})["key"] == "social"
_ap = {"headline": "European Commission approves drug X for COPD", "dek": "The FDA approved it last year.", "category": "approvals", "tags": []}
assert portal.regulator(_ap) == "EMA / EC" and portal.stage(_ap) == "Approval"
assert portal.stage({"headline": "FDA issues complete response letter for drug Y", "dek": ""}) == "Rejection"
assert portal.stage({"headline": "Phase 3 trial of Z now recruiting", "dek": ""}) == "Trial start"
assert portal.regulator({"headline": "Cipla wins USFDA approval", "dek": ""}) == "FDA"
_h = {"tags": ["asthma"], "keywords": ["COPD"]}
assert portal.hub_matches(_h, {"tags": [], "headline": "New COPD data", "dek": ""})
assert not portal.hub_matches(_h, {"tags": [], "headline": "Copdx unrelated", "dek": ""})
_tr = trials.parse({"studies": [{"protocolSection": {
    "identificationModule": {"nctId": "NCT01234567", "briefTitle": "A COPD study"},
    "statusModule": {"overallStatus": "RECRUITING", "studyFirstPostDateStruct": {"date": "2026-11-20"}},
    "designModule": {"phases": ["PHASE3"], "enrollmentInfo": {"count": 300}},
    "sponsorCollaboratorsModule": {"leadSponsor": {"name": "Sponsor Inc"}},
    "contactsLocationsModule": {"locations": [{"country": "Spain"}, {"country": "Brazil"}, {"country": "Spain"}]}}}]})
assert _tr[0]["nct"] == "NCT01234567" and _tr[0]["phase"] == "Phase 3" and _tr[0]["countries"] == ["Brazil", "Spain"], _tr
assert _tr[0]["url"] == "https://clinicaltrials.gov/study/NCT01234567"
print("OK portal pages")
# LinkedIn page posting (mocked API, nothing leaves the machine)
from metabolicsdaily import linkedin_share
assert linkedin_share.escape("COPD (GOLD) #1 @x") == "COPD \\(GOLD\\) \\#1 \\@x"
assert linkedin_share.hashtag("#COPD") == "{hashtag|\\#|COPD}"
import os as _os, json as _json
from metabolicsdaily.util import POSTS as _POSTS
calls = []
class _R:
    def __init__(self, code=201, js=None, headers=None):
        self.status_code, self._js, self.headers, self.text = code, js or {}, headers or {}, ""
        self.ok = code < 400
    def json(self): return self._js
def _post(url, **kw):
    calls.append(url)
    if "initializeUpload" in url:
        return _R(200, {"value": {"uploadUrl": "https://upload.example/x", "image": "urn:li:image:1"}})
    body = kw["json"]
    assert body["author"] == "urn:li:organization:123" and body["content"]["article"]["source"].startswith("http")
    assert body["content"]["article"].get("thumbnail") == "urn:li:image:1"
    return _R(201, headers={"x-restli-id": "urn:li:share:999"})
linkedin_share.requests.post = _post
linkedin_share.requests.put = lambda url, **kw: _R(201)
_os.environ.update(LINKEDIN_ORG_ID="123", LINKEDIN_ACCESS_TOKEN="t")
first = sorted(_POSTS.glob("*.json"))[0]
rec = _json.loads(first.read_text())
assert linkedin_share.post(rec, "https://metabolicsdaily.com/news/x/", {}, ["COPD"]) == "urn:li:share:999"
# post-deploy runner, direct API route
assert linkedin_share.run_pending() >= 1
assert _json.loads(first.read_text())["shared"].get("linkedin") == "urn:li:share:999"
# LinkedIn slots: one post per due slot (11:00 CET -> 10:15 and 10:45 due), never two in one run
import yaml as _ys
_cs = _ys.safe_load(open("config/settings.yaml")); _cs["amplify"]["linkedin_slots"] = ["10:15", "10:45", "17:45"]
_ys.safe_dump(_cs, open("config/settings.yaml", "w"))
for _p in _POSTS.glob("*.json"):
    _d = _json.loads(_p.read_text())
    if _d.get("status") == "published":
        _d.setdefault("shared", {}).pop("linkedin", None); _d["shared"].pop("linkedin_at", None)
        _p.write_text(_json.dumps(_d))
assert linkedin_share.run_pending() == 1
assert linkedin_share.run_pending() == 1
assert linkedin_share.run_pending() == 0          # 17:45 not due yet
_cs["amplify"].pop("linkedin_slots"); _ys.safe_dump(_cs, open("config/settings.yaml", "w"))
# LinkedIn-sourced article -> repost of the original
li = dict(rec, source=dict(rec["source"], source="linkedin", extra={"urn": "urn:li:share:42"}))
seen = []
def _post2(url, **kw):
    seen.append(kw.get("json", {}))
    return _R(200, {"value": {"uploadUrl": "https://u", "image": "urn:li:image:1"}}) if "initializeUpload" in url \
        else _R(201, headers={"x-restli-id": "urn:li:share:1000"})
linkedin_share.requests.post = _post2
assert linkedin_share.post(li, "https://metabolicsdaily.com/news/x/", {}, []) == "urn:li:share:1000"
assert seen[-1]["reshareContext"]["parent"] == "urn:li:share:42" and "content" not in seen[-1]
assert "Read on Metabolics Daily: https://metabolicsdaily.com/news/x/" in seen[-1]["commentary"]
# Make.com route: webhook gets text with link + hashtags and the live card image URL
for k in ("LINKEDIN_ORG_ID", "LINKEDIN_ACCESS_TOKEN"):
    _os.environ.pop(k)
_os.environ["MAKE_LINKEDIN_WEBHOOK"] = "https://hook.make.example/abc"
hooks = []
def _post3(url, **kw):
    hooks.append((url, kw["json"]))
    return _R(200)
linkedin_share.requests.post = _post3
for f in _POSTS.glob("*.json"):
    d = _json.loads(f.read_text()); d.pop("shared", None); f.write_text(_json.dumps(d))
n_li = linkedin_share.run_pending()
assert n_li >= 3 and len(hooks) == n_li, (n_li, len(hooks))
u, pl = hooks[0]
assert u == "https://hook.make.example/abc"
assert "Read more: https://" in pl["text"] and pl["image_url"].split("?")[0].endswith(".png")
assert all(_json.loads(f.read_text())["shared"]["linkedin"] == "make" for f in _POSTS.glob("*.json")
           if _json.loads(f.read_text()).get("status") == "published")
assert linkedin_share.run_pending() == 0, "must not post twice"
_os.environ.pop("MAKE_LINKEDIN_WEBHOOK")
for k in ():
    _os.environ.pop(k)

# LinkedIn organisation tags (little text) — uses linkedin_id from voices.yaml
import yaml as _y
_vp = Path("config/voices.yaml"); _vd = _y.safe_load(_vp.read_text())
for _v in _vd["voices"]:
    _v.pop("linkedin_id", None)      # test with its own fake ids only
_vd["voices"].append({"name": "Global Initiative for Asthma", "aliases": ["GINA"], "x": "ginasthma", "linkedin_id": 111})
_vd["voices"].append({"name": "European Respiratory Society", "aliases": ["ERS"], "linkedin_id": 222})
_vp.write_text(_y.safe_dump(_vd))
_r = {"headline": "GINA (2026) report out", "dek": "New report.", "body": "ERS welcomed it.", "people": [],
      "source": {"author_name": "GINA", "author_handle": "ginasthma"}, "slug": "x"}
_m = linkedin_share.linkedin_mentions(_r)
assert _m[0] == ("Global Initiative for Asthma", "urn:li:organization:111", True), _m
assert ("European Respiratory Society", "urn:li:organization:222", False) in _m, _m
_t = linkedin_share.little_text(_r, "https://metabolicsdaily.com/news/x/", ["COPD"], _m)
assert "Source: @[Global Initiative for Asthma](urn:li:organization:111)" in _t, _t
assert "Featuring: @[European Respiratory Society](urn:li:organization:222)" in _t, _t
assert "GINA \\(2026\\)" in _t and "{hashtag|\\#|COPD}" in _t, _t
_r2 = dict(_r, source={"author_name": "Medical Xpress"})
assert "Source: Medical Xpress" in linkedin_share.little_text(_r2, "u", [], linkedin_share.linkedin_mentions(_r2))
# people: tagged only with linkedin_tag_people on, matched by LinkedIn profile URL, exact profile name
_vd["voices"].append({"name": "Jane Roe", "linkedin": "https://www.linkedin.com/in/jane-roe-1/", "linkedin_name": "Jane Roe, MD",
                      "linkedin_person_urn": "urn:li:person:AbC_123"})
_vp.write_text(_y.safe_dump(_vd))
_r3 = dict(_r, headline="Asthma remission", body="x", source={"author_name": "Jane Roe", "author_url": "https://www.linkedin.com/in/jane-roe-1"})
_sp = Path("config/settings.yaml"); _sd = _y.safe_load(_sp.read_text()); _sd["amplify"]["linkedin_tag_people"] = False
_sp.write_text(_y.safe_dump(_sd))
assert linkedin_share.linkedin_mentions(_r3) == []
_sd["amplify"]["linkedin_tag_people"] = True
_sp.write_text(_y.safe_dump(_sd))
assert linkedin_share.linkedin_mentions(_r3) == [("Jane Roe, MD", "urn:li:person:AbC_123", True)], linkedin_share.linkedin_mentions(_r3)
assert "Source: @[Jane Roe, MD](urn:li:person:AbC\\_123)" in linkedin_share.little_text(_r3, "u", [], linkedin_share.linkedin_mentions(_r3))
_sd["amplify"]["linkedin_tag_people"] = False
_sp.write_text(_y.safe_dump(_sd))

# people learned from the editor's hand-tagged "Featured: @name" comments (ids LinkedIn stores in the comment)
_cm = {"elements": [
    {"message": {"text": "Featured: Prof. John Smith, PhD and Ann Lee",
                 "attributes": [{"start": 10, "length": 21, "value": {"person": {"person": "urn:li:person:Js_1"}}},
                                {"start": 36, "length": 7, "value": {"com.linkedin.common.MemberAttributedEntity": {"member": "urn:li:person:AL2"}}}]}},
    {"message": {"text": "Great work @Mia Wong", "attributes": [{"start": 12, "length": 8, "value": {"person": {"person": "urn:li:person:MW3"}}}]}},
    {"message": {"text": "Featured: @Bob", "attributes": [{"start": 11, "length": 3, "value": {"person": {"person": "urn:li:person:B4"}}}]}},
    {"commentary": "Featured: @[Kim Park, MD](urn:li:person:KP\\_5)"}]}
assert ("Mia Wong", "urn:li:person:MW3") in linkedin_share.parse_tags(_cm), "no marker: every tag counts"
_tg = linkedin_share.parse_tags(_cm, "Featured")
assert _tg == [("Prof. John Smith, PhD", "urn:li:person:Js_1"), ("Ann Lee", "urn:li:person:AL2"),
               ("Kim Park, MD", "urn:li:person:KP_5")], _tg   # not other people's comments, not one-word tags
assert linkedin_share.parse_tags(json.dumps(_cm), "Featured") == _tg      # Make may send the JSON as a string
import hashlib as _hl
_sd["amplify"]["linkedin_never_tag"] = [_hl.sha256(b"Ann Lee").hexdigest()[:16]]   # hashed form
_sp.write_text(_y.safe_dump(_sd))
assert linkedin_share.remember_tags(_tg) == 2
assert linkedin_share.remember_tags(_tg) == 0, "no duplicates"
_r4 = dict(_r, headline="Kidney study", body="John Smith and Ann Lee led it.", source={"author_name": "Kim Park"})
assert linkedin_share.linkedin_mentions(_r4) == [], "people tags stay off with linkedin_tag_people false"
_sd["amplify"]["linkedin_tag_people"] = True
_sp.write_text(_y.safe_dump(_sd))
_m4 = linkedin_share.linkedin_mentions(_r4)
assert _m4 == [("Kim Park, MD", "urn:li:person:KP_5", True), ("Prof. John Smith, PhD", "urn:li:person:Js_1", False)], _m4
assert "Featuring: @[Prof. John Smith, PhD](urn:li:person:Js\\_1)" in linkedin_share.little_text(_r4, "u", [], _m4)

# journal pages: authors from citation_author meta tags (journal-feed articles had no author list)
from metabolicsdaily.sources.page import citation_authors as _ca
_html = ('<meta name="citation_title" content="X"><meta name="citation_author" content="Alceste, Daniela">'
         '<meta name="citation_author_institution" content="University Hospital Zurich, Zurich, Switzerland">'
         '<meta name="citation_author_institution" content="Second place">'
         "<meta content='Serra, Michele' name='citation_author'><meta name=\"citation_author\" content=\"WHO Group\">")
assert [a["name"] for a in _ca(_html)] == ["Daniela Alceste", "Michele Serra", "WHO Group"], _ca(_html)
assert "Zurich" in _ca(_html)[0]["affil"] and _ca(_html)[1]["affil"] == "", _ca(_html)
assert _ca("<p>no meta</p>") == []
from metabolicsdaily import process as _pr
from metabolicsdaily.sources import page as _pg
_orig = _pg.fetch_page
_pg.fetch_page = lambda u: (u, _html + "<p>" + "word " * 80 + "</p>")
_it = {"source": "rss", "url": "https://journal.example/a", "title": "T", "text": "x" * 500,
       "author_name": "Journal, Published online", "extra": {"feed": "Journal"}}
_pr.enrich(_it)
assert _it["author_name"] == "Daniela Alceste, Michele Serra, WHO Group" and len(_it["extra"]["authors"]) == 3, _it
assert "ARTICLE PAGE TEXT" not in _it["text"], "long feed text is kept as is"
# The Lancet shows bots no page: the DOI comes from the link and the authors from PubMed
assert _pg.article_doi("https://www.thelancet.com/journals/landia/article/PIIS2213-8587(26)00300-1/fulltext?rss=yes") == "10.1016/S2213-8587(26)00300-1"
assert _pg.article_doi("https://doi.org/10.2337/dc26-1234") == "10.2337/dc26-1234"
assert _pg.article_doi("u", '<meta name="citation_doi" content="10.1/abc">') == "10.1/abc"
from metabolicsdaily.sources import pubmed as _pm
_fp, _fo = _pm.find_pmid, _pm.fetch_one
_asked = []
_pm.find_pmid = lambda doi="", title="": (_asked.append((doi, title)), "43233993")[1]
_pm.fetch_one = lambda pmid: {"extra": {"authors": [{"name": "Róbert Wagner", "affil": "Düsseldorf"}, {"name": "Sabrina Wangler", "affil": ""}]}}
_pg.fetch_page = lambda u: (u, "")
_it = {"source": "rss", "url": "https://www.thelancet.com/journals/landia/article/PIIS2213-8587(26)00300-1/fulltext?rss=yes",
       "title": "[Review] Intrapancreatic fat deposition and human glucose metabolism", "text": "x" * 500,
       "extra": {"feed": "Lancet Diabetes & Endocrinology"}}
_pr.enrich(_it)
assert _asked[0][0] == "10.1016/S2213-8587(26)00300-1" and len(_it["extra"]["authors"]) == 2 and _it["extra"]["pmid"] == "43233993", _it
assert _it["author_name"] == "Róbert Wagner, Sabrina Wangler"
_n = len(_asked)
_pr.enrich({"source": "rss", "url": "https://news.google.com/x", "title": "Some news story about fat", "text": "x" * 500, "extra": {"feed": "Google News — obesity"}})
assert len(_asked) == _n, "news feeds are not looked up in PubMed"
_pm.find_pmid, _pm.fetch_one = _fp, _fo
_pg.fetch_page = _orig
(_pr.POSTS / "zz-paper.json").write_text(json.dumps({"created_at": _pr.now().isoformat(), "source": {"source": "pubmed", "id": "pubmed:43233993",
                                                                     "extra": {"doi": "10.1016/S2213-8587(26)00300-1"}}}))
assert {"43233993", "10.1016/s2213-8587(26)00300-1"} <= _pr._recent_papers(), "the same paper from a journal feed is skipped"
(_pr.POSTS / "zz-paper.json").unlink()

# author tags: names, institutions, namesakes, the daily email and the optional Zernio route
from metabolicsdaily import author_tags as _at, featured as _ft
for _a, _b, _want in [("Guy G Brusselle", "Guy Brusselle", True), ("Juan C. Celedón", "Juan Carlos Celedon, MD, DrPH", True),
                      ("Manuel López-Meseguer", "Manuel López Meseguer, MD, PhD", True), ("Philip W Stone", "Philip John Stone", False),
                      ("J Smith", "John Smith", False), ("Wei Wang", "Wei Zhang", False)]:
    assert _at.same_name(_a, _b) is _want, (_a, _b)
assert _at.same_place("University of Leeds", "School of Medicine, University of Leeds, Leeds, UK.")
assert _at.same_name("Naiyer Shahzad", "Dr. Naiyer Shahzad Ph.D") and _at.same_name("Jane Doe", "Jane Doe (she/her)")
assert _at.loose_name("Naiyer Shahzad", "Shahzad Naiyer") and not _at.loose_name("Naiyer Shahzad", "Ali Shahzad")
assert _at.initial_name("M Kerr", "Mark Kerr") and _at.initial_name("M. J. Kerr", "Mary Kerr") and not _at.initial_name("M Kerr", "Paul Kerr")
assert not _at.initial_name("Mark Kerr", "Mark Kerr") and not _at.initial_name("M Kerr", "Mark Kerrigan")
assert _at.strong_overlap("Karolinska Institutet, Stockholm, Sweden", "Professor at Karolinska Institutet")
assert not _at.strong_overlap("Harvard Medical School, Boston, MA", "Boston University")
# Brave web search: profile results, institution in the snippet, initials only with the institution
_bv = [{"title": "Mark Kerr - Consultant - Leeds Teaching Hospitals | LinkedIn", "url": "https://uk.linkedin.com/in/mark-kerr-1?trk=x",
        "description": "Experience: <strong>University of Leeds</strong> · Location: Leeds"},
       {"title": "Mike Kerr - Engineer | LinkedIn", "url": "https://www.linkedin.com/in/mike-kerr", "description": "Acme Ltd, Glasgow"},
       {"title": "Mark Kerr | Leeds", "url": "https://example.com/mark", "description": "Leeds"}]
_pk = {"name": "M Kerr", "affil": "School of Medicine, University of Leeds, Leeds, UK", "evidence": "School of Medicine, University of Leeds"}
_fk = _at.brave_judge(_pk, _bv)
assert [c["url"] for c in _fk] == ["https://www.linkedin.com/in/mark-kerr-1/"] and _fk[0]["name"] == "Mark Kerr", _fk
assert _at.brave_query(_pk) == '"kerr" leeds site:linkedin.com/in', _at.brave_query(_pk)
assert _at.brave_query({"name": "Ada First", "affil": "Karolinska Institutet, Stockholm"}) == '"ada first" karolinska institutet stockholm site:linkedin.com/in'
assert not _at.brave_judge({"name": "M Kerr", "affil": "", "evidence": "Leeds"}, _bv), "initials need an institution"
assert not _at.same_place("University of Leeds", "University of Oxford, UK")
assert not _at.same_place("University Hospital", "University Hospital, Ghent, Belgium"), "generic words prove nothing"
assert _at.clean_affil("Dept, Leeds, UK. Electronic address: a.b@leeds.ac.uk.") == "Dept, Leeds, UK"
_xml = pubmed.parse_efetch("<S><PubmedArticle><PMID>9</PMID><Article><ArticleTitle>T</ArticleTitle><Abstract><AbstractText>x</AbstractText></Abstract><AuthorList>"
    + "".join(f"<Author><LastName>{l}</LastName><ForeName>{f}</ForeName><AffiliationInfo><Affiliation>{a}</Affiliation></AffiliationInfo></Author>"
              for f, l, a in [("Ada", "First", "University of Leeds, UK. a@b.uk"), ("Bo", "Mid", "X"), ("Cy", "Two", "X"), ("Di", "Three", "X"), ("John Q", "Smith", "Ghent University, Belgium")])
    + "</AuthorList></Article></PubmedArticle></S>")[0]
assert [a["name"] for a in _xml["extra"]["authors"]][::4] == ["Ada First", "John Q Smith"]
assert _xml["extra"]["authors"][0]["affil"] == "University of Leeds, UK"
_r5 = {"slug": "r5", "headline": "Asthma study", "dek": "", "body": "", "people": ["Ada First"], "source": _xml, "status": "published", "score": 8,
       "published_at": _at.now().isoformat(), "shared": {"linkedin": "make", "linkedin_at": _at.now().isoformat()}}
_js = ("Prof. John Smith, PhD", "urn:li:person:Js_1", False)
assert _js in linkedin_share.linkedin_mentions(_r5), "senior author tagged although the text does not name him"
_at.write_json(_at.AFFILS, {"urn:li:person:Js_1": {"affils": ["University of Oxford, UK"]}})
assert _js not in linkedin_share.linkedin_mentions(_r5), "namesake at another institution"
assert _at.known("John Q Smith", "Ghent University, Belgium") == "elsewhere"
_row = {"firstName": "Ada", "lastName": "First", "linkedinUrl": "https://www.linkedin.com/in/ada-first?x=1", "headline": "Pulmonologist",
        "experience": [{"companyName": "University of Leeds"}]}
_other = dict(_row, linkedinUrl="https://www.linkedin.com/in/ada-first-2", experience=[{"companyName": "Acme Bank"}])
_calls = []
class _Resp:
    def __init__(s, d): s.d = d
    def raise_for_status(s): pass
    def json(s): return s.d
_rp0, _rg0, _send0, _rdy0 = _at.requests.post, _at.requests.get, _ft.send, _ft.smtp_ready
_at.requests.post = lambda url, **k: (_calls.append(k["json"]), _Resp([_other, _row]))[1]
_mail = []
_ft.smtp_ready, _ft.send = (lambda c=None: True), (lambda to, subj, text, html, cfg, attachments=None: _mail.append((to, subj, text, html)) or True)
_os.environ["APIFY_TOKEN"] = "t"; _at.apify_spent = lambda: 1.0
_keep = {p: p.read_text() for p in POSTS.glob("*.json")}
for _p in _keep: _p.unlink()
(POSTS / "r5.json").write_text(json.dumps(_r5))
assert _at.run() and len(_mail) == 1, _mail
assert _mail[0][0] == "editor@lungdaily.org" and "in/ada-first " not in _mail[0][2] and "in/ada-first\n" in _mail[0][2] and "ada-first-2" not in _mail[0][2], _mail[0][2]
assert "another institution" in _mail[0][2]
assert "Ada" not in _at.STATE.read_text() and "ada" not in _at.STATE.read_text(), "public repo: no unconfirmed people saved"
assert not _at.run(), "each article is emailed once"
_n = len(_calls)
_st = json.loads(_at.STATE.read_text()); _st["searches"] = 800; _at.write_json(_at.STATE, _st)
assert _at.search({"name": "Ada First", "evidence": "x"}, dict(_st)) is None and len(_calls) == _n, "monthly limit"
_st["searches"] = 0; _at.write_json(_at.STATE, _st)
# Zernio: an article with a new, clearly matched person is posted there once; anything else goes to Make
# people the sister site can tag are used here without a new search
def _sget(url, **k):
    d = {"linkedin_people": {"urn:li:person:Bo_1": {"linkedin_name": "Bo Mid, PhD"}}, "author_affils": {}, "zernio_people": {"urn:li:person:Bo_z": {"linkedin_name": "Bo Mid", "affils": []}}}
    r = _Resp(d[url.split("/")[-1][:-5]]); r.status_code = 200; return r
_at.requests.get = _sget
assert _at.sister_sync() == 1
assert ("Bo Mid, PhD", "urn:li:person:Bo_1", False) in linkedin_share.linkedin_mentions(_r5, 9), linkedin_share.linkedin_mentions(_r5, 9)
_at.requests.get = _rg0; _at.SISTER.unlink()
_os.environ["ZERNIO_API_KEY"] = _os.environ["ZERNIO_POST_KEY"] = "z"
_args = ("https://metabolicsdaily.org/news/r5/", "https://metabolicsdaily.org/cards/r5.png", ["COPD"], 5)
_at.requests.get = lambda url, params=None, **k: _Resp({"accounts": [{"_id": "a1", "platform": "linkedin"}]} if url.endswith("/accounts")
                                                       else {"urn": "urn:li:person:Ada_9", "displayName": "Ada First"})
_zposts, _answer = [], [None]
def _zpost(url, **k):
    if "apify" in url: return _Resp([_other, _row])
    _zposts.append(k["json"])
    if isinstance(_answer[0], Exception): raise _answer[0]
    r = _Resp({"post": {"platforms": [{"status": _answer[0]}]}, "code": "x"}); r.status_code = 422 if _answer[0] == "no" else 201; r.ok = r.status_code < 400
    return r
_at.requests.post = _zpost
import time as _tm; _slp = _tm.sleep; _tm.sleep = lambda s: None
_answer[0] = "published"
_sd["author_tags"]["zernio_posts"] = False; _sp.write_text(_y.safe_dump(_sd))
assert _at.post_new_people(dict(_r5), *_args) is None and not _zposts, "switched off: Make posts"
_at.write_json(_at.APPROVED, {"headline": "Asthma study", "text": "Approved words\\n\\nRead more: {url}", "people": [], "new": []})
assert _at.post_new_people(dict(_r5), *_args) == "zernio" and _zposts.pop()["content"] == "Approved words\\n\\nRead more: " + _args[0]
assert _at.post_new_people(dict(_r5, headline="Other"), *_args) is None, "only the approved article"
_at.APPROVED.unlink()
_sd["author_tags"]["zernio_posts"] = True; _sp.write_text(_y.safe_dump(_sd))
assert _at.post_new_people(dict(_r5), *_args) == "zernio"
_n = len(_calls); _seen = []
_rs = _at.search; _at.search = lambda p, s: (_seen.append(p["name"]), _rs(p, s))[1]
_p2 = _at.plan(dict(_r5, slug="r5b"), *_args[:1], _args[2], 5, {**json.loads(_at.AUTO.read_text())})
assert "Ada First" not in _seen and not _seen, _seen     # tagged before, or searched without a sure match: no new search
_at.search = _rs
assert "Ada" not in _at.AUTO.read_text(), "missed people are kept only as anonymous marks"
_at.ZPEOPLE.unlink()
assert [p["name"] for p in _at.involved(_r5, 20, everyone=True)] == ["Ada First", "John Q Smith", "Bo Mid", "Cy Two", "Di Three"]
assert [p["lead"] for p in _at.involved(_r5, 20, everyone=True)] == [True, True, False, False, False]
_ms = _at.apify_spent; _at.apify_spent = lambda: 4.2; _at._spend.clear()
assert _at.search({"name": "Ada First", "evidence": "University of Leeds"}, {}) is None, "stops at the spending limit"
_at.apify_spent = _ms; _at._spend.clear()
# with BRAVE_API_KEY the search goes to Brave, stops at the monthly cap and pauses when the credit is used up
_os.environ["BRAVE_API_KEY"] = "test"; _rg1 = _at.requests.get; _bq = []
def _brave(url, params=None, **k):
    _bq.append(params["q"]); r = _Resp({"web": {"results": _bv}}); r.status_code = _bcode[0]; r.ok = r.status_code < 400; r.text = "credit balance exhausted"
    return r
_bcode = [200]; _at.requests.get = _brave; _tsl = _tm.sleep; _tm.sleep = lambda s: None
_st = {"role": "auto"}
assert len(_at.search(_pk, _st)) == 1 and _st["brave"] == 1 and len(_bq) == 1
_bcode[0] = 402
assert _at.search(_pk, _st) is None and _st["brave_paused"]
_bcode[0] = 200
assert _at.search(_pk, _st) is None and len(_bq) == 2, "paused for the month"
_st = {"role": "auto", "brave_month": _at.now().strftime("%Y-%m"), "brave": 899}; _sd["author_tags"]["brave_max_per_month"] = 900; _sp.write_text(_y.safe_dump(_sd))
_n = len(_bq); _mp = _at._month_part; _at._month_part = lambda: 0.5
assert _at.search(dict(_pk, lead=False), _st) is None and len(_bq) == _n, "middle authors wait when the month is ahead of pace"
assert _at.search(dict(_pk, lead=True), _st) is not None and len(_bq) == _n + 1, "first and last authors still searched"
_at._month_part = _mp
_st = {"role": "auto"}; _sd["author_tags"]["brave_max_per_month"] = 0; _sp.write_text(_y.safe_dump(_sd))
assert _at.search(_pk, _st) is None and len(_bq) == _n + 1, "monthly cap"
_sd["author_tags"]["brave_max_per_month"] = 900; _sp.write_text(_y.safe_dump(_sd))
_at.requests.get = _rg1; _tm.sleep = _tsl; _os.environ.pop("BRAVE_API_KEY")
# a saved person is found again from initials only with the same institution
_v = {"name": "Mark Kerr", "linkedin_name": "Mark Kerr", "affils": ["Leeds Institute of Medical Research, University of Leeds"]}
assert _at.same_person("M Kerr", _pk["affil"], "Mark Kerr", _v) and not _at.same_person("M Kerr", "University of Oxford", "Mark Kerr", _v)
assert "Featuring: @[Ada First](urn:li:person:Ada_9)" in _zposts[0]["content"] and "Js_1" not in _zposts[0]["content"], _zposts[0]
assert "Ada_9" not in (DATA / "linkedin_people.json").read_text(), "Zernio's ids must never reach Make"
assert _at.post_new_people(dict(_r5), *_args) is None and len(_zposts) == 1, "one try per person and article"
_page = [""]
linkedin_share.page_posts = lambda: _page[0]
def _again(ans, page):
    _at.AUTO.unlink(missing_ok=True); _answer[0], _page[0] = ans, page
    r = dict(_r5); return _at.post_new_people(r, *_args), r
assert _again("no", "")[0] is None, "a clear refusal: Make posts"
_to = _at.requests.ReadTimeout()
assert _again(_to, '{"commentary":"Asthma study\\n\\nx"}')[0] == "zernio", "time-out but it is on the page"
assert _again(_to, '{"commentary":"Something else"}')[0] is None, "time-out and not on the page: Make posts"
_w, _wr = _again(_to, "")
assert _w == "wait" and _wr["zernio_unclear"] == 1, "page unreadable: never risk a second post"
_n = len(_zposts); _page[0] = '{"commentary":"Asthma study"}'
assert _at.post_new_people(_wr, *_args) == "zernio" and len(_zposts) == _n and "zernio_unclear" not in _wr
# the supervised test post: only the approved wording goes out
_old = dict(_r5, slug="r6", published_at="2026-11-01T10:00:00+00:00", shared={})
(POSTS / "r6.json").write_text(json.dumps(_old)); _mail.clear(); _n = len(_zposts)
assert _at.test_prepare() and len(_zposts) == _n and "TEST POST" in _mail[0][2]
import re as _re
_code = _re.search(r"Code: (\w+)", _mail[0][2]).group(1)
assert not _at.test_send("r6", "0" * 20) and len(_zposts) == _n, "wrong approval code"
linkedin_share.image_ready = lambda *a, **k: True
_answer[0] = "published"
assert _at.test_send("r6", _code) and len(_zposts) == _n + 1 and _zposts[-1]["content"] in _mail[0][2]
assert not _at.test_send("r6", _code), "never twice"
(POSTS / "r6.json").unlink(); _tm.sleep = _slp
_sd["author_tags"]["zernio_posts"] = False; _sp.write_text(_y.safe_dump(_sd))
_os.environ.pop("ZERNIO_POST_KEY")
_at.requests.post, _at.requests.get, _ft.send, _ft.smtp_ready = _rp0, _rg0, _send0, _rdy0
_os.environ.pop("ZERNIO_API_KEY"); _os.environ.pop("APIFY_TOKEN")
(POSTS / "r5.json").unlink()
for _p, _tx in _keep.items(): _p.write_text(_tx)
for _p in (_at.STATE, _at.AFFILS, _at.AUTO): _p.unlink(missing_ok=True)
print("OK author tags")
_sd["amplify"]["linkedin_tag_people"] = False
_sp.write_text(_y.safe_dump(_sd))
(DATA / "linkedin_people.json").unlink()

# fair selection: one per author per run, boosts for people/approvals and individuals
def _it(i, h, score, cat="research", at="organisation"):
    return {"id": str(i), "author_handle": h, "source": "x", "metrics": {}, "extra": {},
            "triage": {"score": score, "category": cat, "author_type": at}}
_sel = {"max_per_author_per_run": 1, "max_per_author_per_day": 2, "person_boost": 0.5,
        "category_boost": {"people": 1.0}}
_c = [_it(1, "ERSpublications", 9), _it(2, "ERSpublications", 9), _it(3, "ERSpublications", 8.5),
      _it(4, "drsmith", 8, at="person"), _it(5, "society", 7, cat="people")]
_c.sort(key=lambda i: process.rank(i, _sel), reverse=True)
_ch, _rest = process.pick(_c, 3, _sel)
_ids = [i["id"] for i in _ch]
assert _ids.count("1") + _ids.count("2") + _ids.count("3") == 1, _ids
assert "4" in _ids and "5" in _ids, _ids

# duplicate guard: the recent-headline window reaches back far enough to catch a story we
# covered a week ago, and triage is told to drop repeats inside the same batch too.
import datetime as _dt
from metabolicsdaily.util import now as _now
_dupslug = "zz-dup-window-probe"
_dupfile = POSTS / f"{_dupslug}.json"
_dupfile.write_text(json.dumps({
    "slug": _dupslug, "headline": "FDA issues complete response letter for ivonescimab",
    "status": "published", "published_at": (_now() - _dt.timedelta(days=7)).isoformat()}))
try:
    _heads = process.recent_headlines()
    assert any("ivonescimab" in h for h in _heads), _heads
    assert not any("ivonescimab" in h for h in process.recent_headlines(days=3))
    assert "EARLIER item in the ITEMS list" in process.TRIAGE_SYSTEM
finally:
    _dupfile.unlink()

# carried-over inbox items are re-triaged once an article was written after their triage
# (2026-11-30: GSK's Jideytro item, triaged 08:08, was written at 11:08 after the Yahoo version ran)
_dupfile.write_text(json.dumps({
    "slug": _dupslug, "headline": "FDA accepts filing for probe drug", "status": "published",
    "created_at": _now().isoformat(), "published_at": _now().isoformat()}))
try:
    _old = {"id": "old", "source": "rss", "title": "t", "text": "x", "metrics": {},
            "triage": {"score": 9, "category": "approvals", "duplicate": False, "reason": "r",
                       "at": (_now() - _dt.timedelta(hours=3)).isoformat()}}
    _fresh = {"id": "fresh", "source": "rss", "title": "t", "text": "x", "metrics": {},
              "triage": {"score": 9, "category": "approvals", "duplicate": False, "reason": "r",
                         "at": (_now() + _dt.timedelta(minutes=5)).isoformat()}}
    process.triage([_old, _fresh])
    assert _old["triage"]["reason"] == "test" and _old["triage"].get("at"), _old["triage"]
    assert _fresh["triage"]["reason"] == "r", _fresh["triage"]
finally:
    _dupfile.unlink()

# People section: page text extraction, Bing redirect unwrap, Bing <News:Source>, short-brief length
from metabolicsdaily.sources import page as _pg
assert _pg.real_url("http://www.bing.com/news/apiclick.aspx?ref=FexRss&url=https%3a%2f%2fexample.org%2fa&c=1") == "https://example.org/a"
_html = "<html><nav><p>Menu menu menu menu menu menu menu menu menu menu</p></nav><script>x</script>" \
        "<p>Professor Jane Roe has been elected president of the Example Thoracic Society, the society said.</p><p>short</p></html>"
assert _pg.extract_text(_html) == "Professor Jane Roe has been elected president of the Example Thoracic Society, the society said.", _pg.extract_text(_html)
_bing = ('<rss xmlns:News="https://www.bing.com/news/search?q=x&amp;format=rss"><channel><item><title>Roe elected ETS president</title>'
         '<link>http://www.bing.com/news/apiclick.aspx?url=https%3a%2f%2fexample.org%2fb</link><description>Jane Roe was elected.</description>'
         '<pubDate>Wed, 11 Nov 2026 10:00:00 GMT</pubDate><News:Source>Example News</News:Source></item></channel></rss>')
_bi = rss.parse_feed(_bing, "Bing test", 5)[0]
assert _bi["author_name"] == "Example News", _bi
_p = {"triage": {"category": "people"}, "title": "", "text": "x", "source": "rss"}
_a = {"headline": "Jane Roe: elected president", "body": "word " * 60, "key_quote": ""}
assert not any("length" in s for s in process.check(_p, _a)["issues"])
_p["triage"]["category"] = "research"
assert any("length" in s for s in process.check(_p, _a)["issues"])
from metabolicsdaily.sources.x import build_queries as _bq
assert any(k == "people" for k, _ in _bq())

# editor-supplied picture replaces the branded thumbnail and share card
from PIL import Image as _Img
from metabolicsdaily import images as _images
_images.IMAGES.mkdir(parents=True, exist_ok=True)
_Img.new("RGB", (900, 900), (200, 120, 60)).save(_images.IMAGES / f"{rec['slug']}.jpg")
build.build()
_card = _Img.open(site / "cards" / f"{rec['slug']}.png")
assert _card.size == (1200, 630)
assert _card.getpixel((600, 120))[0] > 150, "custom picture not used"
_page = (site / "news" / rec["slug"] / "index.html").read_text()
assert 'class="hero"' in _page
(_images.IMAGES / f"{rec['slug']}.jpg").unlink()
_home = (site / "index.html").read_text()

# awareness days: date rules, windows, hashtags, ranking boost, banner + day page
import datetime as _dt
from metabolicsdaily import awareness as _aw
assert _aw.date_for("third wednesday of november", 2026) == _dt.date(2026, 11, 18)
assert _aw.date_for("third wednesday of november", 2027) == _dt.date(2027, 11, 17)
assert _aw.date_for("first tuesday of may", 2026) == _dt.date(2026, 5, 5)
assert _aw.date_for("last friday of december", 2026) == _dt.date(2026, 12, 25)
assert _aw.date_for("03-24", 2027) == _dt.date(2027, 3, 24)
_at = _dt.datetime(2026, 11, 16, 9, tzinfo=_dt.timezone.utc)
assert [d["slug"] for d in _aw.active(_at)] == ["world-copd-day"]
assert not any(d["slug"] == "world-copd-day" for d in _aw.active(_dt.datetime(2026, 11, 20, tzinfo=_dt.timezone.utc)))
assert _aw.matches({"match": [" TB "]}, "new TB drug") and not _aw.matches({"match": [" TB "]}, "TBS and HTTP")
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-16T09:00:00+00:00"
assert any(k == "awareness" and "#WorldCOPDDay" in q for k, q in _bq())
assert any("World COPD Day" in f["name"] for f in _aw.rss_feeds())
_copd = {"headline": "GOLD: early COPD diagnosis", "body": "Spirometry matters.", "tags": ["copd"]}
assert amplify.x_text(_copd, "https://metabolicsdaily.com/x", {"x_hashtags": 2}).count("#WorldCOPDDay") == 1
_ai = {"id": "9", "title": "COPD", "text": "COPD case-finding", "triage": {"score": 8, "category": "research"}}
assert process.rank(_ai, {"awareness_boost": 1.0}) == 9.0 and process.rank(_ai, {}) == 8.0
build.build()
_home = (site / "index.html").read_text()
assert 'class="awareness"' in _home and "World COPD Day is on Wednesday 18 November" in _home, "banner missing"
_day = (site / "days" / "world-copd-day" / "index.html").read_text()
assert "World COPD Day 2026" in _day and "news/" in _day, "day page missing coverage"
assert "/days/world-copd-day/" in (site / "sitemap.xml").read_text()
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-07T10:00:00+00:00"
build.build()
_copd = (site / "days" / "world-copd-day" / "index.html").read_text()
assert "Early Diagnosis and Management for a Better Life" in _copd and "3.5 million" in _copd and "in 11 days" in _copd
assert "/days/world-asthma-day/" in (site / "days" / "index.html").read_text()   # whole calendar, not just active days
assert (site / "reports" / "index.html").exists() and (site / "newsletter" / "index.html").exists()
# congress daily: composes on a congress day (no API key -> composed only)
_o.environ["METABOLICSDAILY_NOW"] = "2027-05-16T18:00:00+00:00"
from metabolicsdaily import newsletter as _nlc
assert _nlc.congress_daily() is False
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-07T10:00:00+00:00"
assert 'class="awareness"' not in (site / "index.html").read_text()
_sm = (site / "sitemap.xml").read_text()
assert "<lastmod>" in _sm and "/about/" in _sm
_art = arts[0].read_text()
assert '"author"' in _art and '"dateModified"' in _art

# "Send us your news" page + footer link (newsletter form off while beehiiv isn't set up)
import yaml as _y0
_c0 = _y0.safe_load(open("config/settings.yaml")); _c0["newsletter"].update(beehiiv_url="", beehiiv_embed="")
_y0.safe_dump(_c0, open("config/settings.yaml", "w"))
build.build()
assert (site / "submit-news" / "index.html").exists() and "/submit-news/" in (site / "sitemap.xml").read_text()
assert "Send us news" in (site / "index.html").read_text()
assert 'class="newsletter"' not in (site / "index.html").read_text()     # no beehiiv form yet

# featured emails: source matching, compose, preview mode + weekly cap
from metabolicsdaily import featured as _fe
_ers = next(r for r in (json.loads(x.read_text()) for x in POSTS.glob("*.json"))
            if r.get("status") == "published" and (r.get("source") or {}).get("author_handle") == "ERSpublications")
assert _fe.source_voice(_ers)["press_email"] == "press@ersnet.org"
_subj, _txt, _html = _fe.compose(_ers, _fe.source_voice(_ers), "https://metabolicsdaily.com", {"name": "Metabolics Daily", "tagline": "The Pulse of Respiratory Health", "x_handle": "MetabolicsDaily"})
assert _ers["headline"][:40] in _subj and "/cards/" in _txt and "stop" in _txt and "<img" in _html
# sharing kit: ready-made LinkedIn post, featured card, tracked links, badge, newsletter sign-up
assert "READY TO POST ON LINKEDIN" in _txt and "/cards/featured/" in _txt and "utm_campaign=featured" in _txt
assert "/featured/" in _txt and "/newsletter/" in _txt and "Share on LinkedIn" in _html
assert (site / "cards" / "featured" / f"{_ers['slug']}.png").exists()
assert (site / "badges" / "featured-in-metabolicsdaily.png").exists() and (site / "badges" / "featured-in-metabolicsdaily.svg").exists()
assert "badge code" in (site / "featured" / "index.html").read_text().lower()
# reshare tracking
from metabolicsdaily import reshares as _rs
assert _rs.slugs_in("see https://metabolicsdaily.com/news/2026-11-07-abc/?utm_source=x") == ["2026-11-07-abc"]
_rs.note_featured(_ers["slug"], "European Respiratory Society", "press@ersnet.org")
assert _rs.record(_ers["slug"], "ERS", "ERSpublications", "x", "https://x.com/ERSpublications/status/9")
assert not _rs.record(_ers["slug"], "ERS", "ERSpublications", "x", "https://x.com/ERSpublications/status/9")   # dedupe
assert _rs.from_linkedin_rows([{"content": "Proud to be featured: https://metabolicsdaily.com/news/" + _ers["slug"] + "/",
                                "linkedinUrl": "https://www.linkedin.com/posts/ers_1", "author": {"name": "ERS"}}]) == 1
_rr = _rs.report()
assert _rr["featured"] == 1 and _rr["reshared"] == 1 and _rr["rate"] == 100 and _rr["by_channel"] == {"x": 1, "linkedin": 1}, _rr
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-07T12:00:00+00:00"
_prev = _fe.run()
assert [e["to"] for e in _prev] == ["press@ersnet.org"] and not _prev[0]["sent"], _prev
assert _fe.run() == []                       # already previewed / weekly cap
# Bluesky text + hashtag facets (byte offsets)
from metabolicsdaily import bluesky as _bs
_t, _f = _bs.post_text({"headline": "Lung health ü study"}, ["#COPD", "#WorldCOPDDay"])
assert _t == "Lung health ü study\n\n#COPD #WorldCOPDDay"
_b = _t.encode()
assert [_b[f["index"]["byteStart"]:f["index"]["byteEnd"]].decode() for f in _f] == ["#COPD", "#WorldCOPDDay"]
assert len(_bs.post_text({"headline": "x" * 400}, ["#COPD"])[0]) <= 300
assert _bs.run_pending() == 0                # no credentials -> no-op
# newsletter: weekly digest + area posts saved as issues (no beehiiv key, no SMTP -> issue files + summary)
from metabolicsdaily import newsletter as _nl
_picked = _nl.pick(days=30)
assert len(_picked) >= 3
_fake = [{"area": "obesity", "score": 9, "headline": f"o{i}", "source": {"author_name": f"a{i}"}} for i in range(6)] + \
        [{"area": "kidney", "score": 7, "headline": "k", "source": {"author_name": "k"}}]
assert any(r["area"] == "kidney" for r in _nl.pick(n=8, min_score=8, recs=_fake))   # every area keeps its best story
assert _nl.compose_area({"slug": "liver", "name": "Liver", "newsletter": "Liver health"}, _picked[:1], {"name": "M"}, "https://x", "c")[0].startswith("Liver health this week:")
_s2, _body = _nl.compose_weekly(_picked, {"name": "Metabolics Daily", "tagline": "t", "x_handle": "MetabolicsDaily"}, "https://metabolicsdaily.com", "2026-w45")
assert _s2.startswith("The Week in Metabolic Health") and _body.count("### [") == len(_picked)
assert "/newsletter/" in _body and "utm_campaign=2026-w45" in _body   # forward line + tracked links
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-07T10:00:00+00:00"
_c1 = _y0.safe_load(open("config/settings.yaml")); _c1["newsletter"].update(enabled=True, top_n=8, min_score=0, area_min_score=0)
_y0.safe_dump(_c1, open("config/settings.yaml", "w"))
assert _nl.run(force=True) is True
# area newsletter (Mon-Thu) + its round-up article in the ready queue
_c2 = _y0.safe_load(open("config/settings.yaml")); _c2["newsletter"].update(area_min_score=0, area_days={"diabetes": "mon", "obesity": "tue", "liver": "wed", "kidney": "thu"})
_y0.safe_dump(_c2, open("config/settings.yaml", "w"))
_areas_with = [a for a in ("diabetes", "obesity", "kidney", "liver") if len(_nl.pick(n=3, area=a, recs=_nl._recent(7))) >= 2]
if _areas_with:
    assert _nl.area_daily(force=True, area_slug=_areas_with[0]) is True
    from metabolicsdaily.util import POSTS as _P2
    _rus = [json.load(open(f)) for f in _P2.glob("*.json") if json.load(open(f)).get("kind") == "roundup"]
    assert _rus and _rus[0]["status"] == "ready" and "this week:" in _rus[0]["headline"], _rus
    assert _nl.area_daily(area_slug=_areas_with[0]) is False      # once a week
    for _f in _P2.glob("*.json"):
        if json.load(open(_f)).get("kind") == "roundup":
            _f.unlink()                                               # keep later tests' fixtures as they were
_iss = {i["id"]: i for i in _nl.load_issues()}
assert "2026-w45" in _iss and _iss["2026-w45"]["series"] == "weekly", sorted(_iss)
assert _nl.run() is False                       # once a week
# LinkedIn round-up: a scheduled run GitHub starts after midnight still makes yesterday's round-up
import datetime as _dt
from metabolicsdaily import linkedin_digest as _ld
assert _ld.due_day(_dt.date(2026, 12, 2), ["tue", "fri"], "2026-11-27") == "tue"
assert _ld.due_day(_dt.date(2026, 12, 2), ["tue", "fri"], "2026-12-01") is None
assert _ld.due_day(_dt.date(2026, 12, 4), ["tue", "fri"], "2026-12-01") == "fri"
assert _ld.due_day(_dt.date(2026, 12, 3), ["tue", "fri"], "2026-11-27") is None
# LinkedIn round-up draft: pick, bullets checked against the story, compose (no SMTP -> composed only)
from metabolicsdaily import linkedin_digest as _ld
_lr = _ld.pick(_now() - _dt.timedelta(days=30), set())
assert len(_lr) >= 3
_li, _lb = _ld.bullets(_lr)
_lp = _ld.compose(_lr, _li, _lb, "https://metabolicsdaily.com", friday=False)
assert _lp.startswith("Metabolic Health: The Week So Far") and _lp.count("🔹") == len(_lr) and "#MetabolicHealth" in _lp
assert "Week in Review" in _ld.compose(_lr, _li, _lb, "https://metabolicsdaily.com", friday=True)
_r0 = dict(_lr[0], headline="Drug cuts flare-ups", dek="A trial reports fewer flare-ups.")
import metabolicsdaily.llm as _llm
_orig = _llm.ask_json
_llm.ask_json = lambda *a, **k: {"intro": "x", "bullets": [{"slug": _r0["slug"], "label": "COPD", "text": "Drug cuts flare-ups by 40%, the biggest drop ever.", "orgs": ["Made Up Pharma"]}]}
assert _ld.bullets([_r0])[1][0]["text"] == "Drug cuts flare-ups."    # invented figure -> plain headline
_llm.ask_json = lambda *a, **k: {"intro": "x", "bullets": [{"slug": _r0["slug"], "label": "COPD", "text": "A drug cuts flare-ups.", "orgs": ["Made Up Pharma"]}]}
assert _ld.bullets([_r0])[1][0]["orgs"] == []                        # org not named in the story -> not tagged
# round-up card: chart figures must all be in the article; otherwise the list card is used
_rc = dict(_lr[0], category="research", body="Five-year survival rose from 46% to 61% in COPD and from 61% to 81% in comparators. HR 1.24 in 1983-1993 and 1.91 in 2008-2018.")
_spec = {"slug": _rc["slug"], "title": "Survival rose, gap widened", "subtitle": "", "bars_title": "Five-year survival", "unit": "%",
         "series": ["COPD", "Comparators"], "groups": [{"label": "1983-1993", "values": [46, 61]}, {"label": "2008-2018", "values": [61, 81]}],
         "stats_title": "Adjusted HR", "stats": [{"value": "1.24", "label": "1983-1993"}, {"value": "1.91", "label": "2008-2018"}], "stats_arrows": True}
assert _ld.check_chart(_spec, _rc) is None
assert "not in the article" in _ld.check_chart(dict(_spec, groups=[{"label": "a", "values": [56, 68]}, {"label": "b", "values": [61, 81]}]), _rc)
assert "not in the article" in _ld.check_chart(dict(_spec, stats=[{"value": "2.5", "label": "x"}]), _rc)
import tempfile as _tf
_cd = _tf.mkdtemp()
_llm.ask_json = lambda *a, **k: _spec
_pc, _pn = _ld.card([_rc], [{"label": "COPD"}], True, _dt.date(2026, 12, 4), _cd)
assert _pc and _pc.exists() and "chart from" in _pn, _pn
_llm.ask_json = lambda *a, **k: dict(_spec, groups=[{"label": "a", "values": [99, 61]}, {"label": "b", "values": [61, 81]}])
_pc, _pn = _ld.card([_rc], [{"label": "COPD"}], False, _dt.date(2026, 12, 1), _cd)
assert _pc and _pc.exists() and "list of this round-up" in _pn, _pn
_llm.ask_json = _orig
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-10T07:00:00+00:00"            # a Tuesday
assert _ld.run() is False and not (DATA / "linkedin_digest.json").exists()   # no SMTP: composed only, state untouched
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-07T10:00:00+00:00"
# The Week in Review (Wednesdays): picks, figure check, article record, site pages, X + LinkedIn text
from metabolicsdaily import week_review as _wr
assert _wr.is_due(_dt.datetime(2026, 12, 16, 6, 7), {}, {"day": "wed", "after": "06:00"})
assert not _wr.is_due(_dt.datetime(2026, 12, 16, 5, 59), {}, {"day": "wed", "after": "06:00"})
assert not _wr.is_due(_dt.datetime(2026, 12, 16, 9, 7), {"last_date": "2026-12-16"}, {"day": "wed"})
assert not _wr.is_due(_dt.datetime(2026, 12, 17, 9, 7), {}, {"day": "wed"})
_c2 = _y0.safe_load(open("config/settings.yaml")); _c2["week_review"] = {"enabled": True, "days": 30, "min_score": 0}
_y0.safe_dump(_c2, open("config/settings.yaml", "w"))
_wc = _wr.candidates(_now() - _dt.timedelta(days=30))
assert len(_wc) >= 3 and all(r.get("kind") != "review" for r in _wc)
_bad = {"teaser": "x", "stories": [{"slug": _wc[0]["slug"], "label": "A", "what": "Cuts deaths by 97.3%.", "why": "y"},
                                   {"slug": "nope", "label": "B", "what": "w", "why": "y"}]}
assert _wr.check(_bad, _wc)[0] is None                                   # invented figure + unknown slug -> no review
_ok = {"teaser": "t", "intro": "i", "dek": "A week of 4242 trials.", "closing": "c",
       "stories": [{"slug": r["slug"], "label": "L", "what": "w.", "why": "y."} for r in _wc[:3]]}
_cl, _nt = _wr.check(_ok, _wc)
assert _cl and len(_cl["stories"]) == 3 and "4242" not in _cl["dek"], _cl   # figure not in any article -> default dek
_ws = _wr.make(force=True)
assert _ws, "week review not made"
_wrec = json.loads((POSTS / f"{_ws}.json").read_text())
assert _wrec["status"] == "ready" and _wrec["kind"] == "review" and _wrec["category"] == "week-in-review"
assert _wrec["headline"].startswith("The Week in Review: ") and 3 <= len(_wrec["review"]["items"]) <= 5
assert "/news/" + _wrec["review"]["items"][0]["slug"] + "/" in _wrec["body"] and "newsletter" in _wrec["body"]
assert _wr.make() is None or _wr.make() == None                            # once per day
process.publish_record(_wrec)
build.build()
_wp = (site / "news" / _ws / "index.html").read_text()
assert "The stories in this review" in _wp and "every figure checked against our articles" in _wp
assert (site / "cards" / f"{_ws}.png").exists() and (site / "thumbs" / f"{_ws}.png").exists()
assert _ws in (site / "week-in-review" / "index.html").read_text()
assert "review-band" in (site / "index.html").read_text() and "Week in Review" in (site / "index.html").read_text()
from metabolicsdaily import newsletter as _nl2, linkedin_share as _ls2
assert all(r.get("kind") != "review" for r in _nl2._recent(60))           # Friday newsletter: news only
_wrec = json.loads((POSTS / f"{_ws}.json").read_text())
_xt = amplify.x_text(_wrec, "https://metabolicsdaily.com/news/x/", {"x_links": False}, {})
assert _xt.startswith("The Week in Review") and "1. " in _xt and "http" not in _xt and len(_xt) <= 280, _xt
_lt = _ls2.plain_text(_wrec, "https://metabolicsdaily.com/news/x/", ["Diabetes"])
assert _lt.count("🔹") == len(_wrec["review"]["items"]) and "Read more: https://metabolicsdaily.com/news/x/" in _lt, _lt
(POSTS / f"{_ws}.json").unlink()   # later checks count articles
# draft mode: on the site, X/LinkedIn held until week-review-share
(DATA / "week_review.json").unlink()
_wd = _wr.make(force=True); _wdr = _wr.publish_draft(_wd)
assert _wdr["status"] == "published" and _wdr["shared"]["linkedin"] == _wr.HELD
assert _ls2.run_pending() == 0 or "linkedin" in json.loads((POSTS / f"{_wd}.json").read_text())["shared"]
assert _wr.share(_wd) and "linkedin" not in json.loads((POSTS / f"{_wd}.json").read_text())["shared"]
assert _wd in read_json(DATA / "amplify_queue.json", [])
(POSTS / f"{_wd}.json").unlink()
from metabolicsdaily.process import AMPLIFY_QUEUE as _aq
from metabolicsdaily.util import write_json as _wj
_wj(_aq, [s for s in read_json(_aq, []) if s != _wd])
print("OK week in review")
# monthly report (needs >= 10 articles in a finished month)
from metabolicsdaily.reports import build_reports as _br
import datetime as _dt
_fake = [dict(json.loads(next(POSTS.glob("*.json")).read_text()), slug=f"s{i}", tags=["diabetes"], key_quote="q",
              category="research", score=8, date=_dt.datetime(2026, 10, 3, tzinfo=_dt.timezone.utc)) for i in range(12)]
_rep = _br(_fake)
assert _rep and _rep[0]["key"] == "2026-10" and _rep[0]["sections"][0]["label"] == "Diabetes" and len(_rep[0]["studies"]) == 10
# Q&A: refused without consent, published as given with consent
from metabolicsdaily import submit as _sub
Path("content/qa").mkdir(parents=True, exist_ok=True)
_qa = Path("content/qa/test.md")
_qa.write_text("---\nname: Dr Jane Roe\nrole: Professor\nheadline: 'Q&A: Jane Roe on spirometry'\nlink: https://example.org/roe\ntags: [copd]\nconsent: no\n---\nIntro.\n\n## Why spirometry?\n\nBecause it works.\n")
assert _sub.qa("content/qa/test.md") is None
_qa.write_text(_qa.read_text().replace("consent: no", "consent: yes"))
_qs = _sub.qa("content/qa/test.md")
_qr = json.loads((POSTS / f"{_qs}.json").read_text())
assert _qr["status"] == "ready" and "**Why spirometry?**" in _qr["body"] and "Because it works." in _qr["body"]
# from-url with editor-pasted source text: real link cited, text used as given, no fetch
_fi = _sub.item_from_text("https://www.thelancet.com/journals/lancet/article/X/fulltext",
                          "---\ntitle: COPD as a life-course disorder\npublisher: The Lancet\npublished_at: '2026-11-28'\n---\n" + "COPD word " * 30)
assert _fi and _fi["url"].startswith("https://www.thelancet.com/") and _fi["author_name"] == "The Lancet" and _fi["title"].startswith("COPD as")
assert _fi["extra"]["page_fetched"] and _fi["text"].startswith("COPD word")
assert _sub.item_from_text("https://example.org/x", "too short") is None and _sub.item_from_text("", "COPD word " * 30) is None
# newsletter form + congress banner
import yaml as _y
_cfg = _y.safe_load(open("config/settings.yaml")); _cfg["newsletter"].update(beehiiv_url="https://metabolicsdaily.beehiiv.com", beehiiv_embed="<iframe class='beehiiv-test'></iframe>", social_signup=True)
_y.safe_dump(_cfg, open("config/settings.yaml", "w"))
_o.environ["METABOLICSDAILY_NOW"] = "2027-05-16T09:00:00+00:00"
build.build()
_home = (site / "index.html").read_text()
assert "beehiiv-test" in _home and 'id="nl-f"' in _home                 # sign-up box on every page
assert (site / "newsletter" / "2026-w45" / "index.html").exists()
assert "<content:encoded>" in (site / "newsletter" / "weekly.xml").read_text() and "2026-w45" in (site / "newsletter" / "weekly.xml").read_text()
assert 'id="nl-f"' not in (site / "newsletter" / "index.html").read_text() and "2026-w45" in (site / "newsletter" / "index.html").read_text()
from metabolicsdaily import amplify as _am, linkedin_share as _ls
_xt = _am.x_text({"headline": "Short headline", "tags": [], "slug": "s", "source": {}}, "https://metabolicsdaily.com/news/s/", _cfg["amplify"])
assert "Free weekly digest: " + _cfg["site"]["base_url"].rstrip("/") + "/newsletter/?utm_source=x" in _xt and _xt.endswith("/news/s/"), _xt
_xl = _am.x_text({"headline": "H" * 250, "tags": [], "slug": "s", "source": {}}, "https://metabolicsdaily.com/news/s/", _cfg["amplify"])
assert "Free weekly digest" not in _xl and "H" * 250 in _xl          # never cut the headline for it
_xn = _am.x_text({"headline": "Short headline", "tags": [], "slug": "s", "source": {}}, "https://metabolicsdaily.com/news/s/", dict(_cfg["amplify"], x_links=False))
assert "http" not in _xn and "Free weekly digest" not in _xn and _xn.startswith("Short headline"), _xn   # X without links
_xn = _am.x_text({"headline": "H" * 400, "tags": [], "slug": "s", "source": {}}, "u", dict(_cfg["amplify"], x_links=False))
assert len(_xn) <= 280 and _xn.endswith("…")
assert "utm_source=linkedin" in _ls.plain_text({"headline": "H", "dek": "D", "source": {}}, "https://u", [])
assert "ATS 2027 is on now, until 19 May" in _home and "New Orleans" in _home, "congress banner"
assert (site / "days" / "ats-2027" / "index.html").exists()
_ats = (site / "days" / "ats-2027" / "index.html").read_text()
assert "Share kit" in _ats and "#ATS2027" in _ats and (site / "cards" / "days" / "ats-2027.png").exists()
assert 'id="nl-a"' in next((site / "news").glob("*/index.html")).read_text()   # sign-up box inside every article
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-07T10:00:00+00:00"
build.build()

# web-search scout: only finds with a readable article page are kept; aggregators dropped
from metabolicsdaily.sources import websearch as _ws
_page = " ".join(["word"] * 80)
_found = _ws.search() + [
    {"title": "Agg", "url": "https://news.google.com/x", "summary": "s"},
    {"title": "Thin page", "url": "https://example.org/thin", "summary": "s"},
]
_got = _ws.to_items(_found, fetch=lambda u: (u, "" if "thin" in u else _page))
assert [i["url"] for i in _got] == ["https://example.org/ada-2027"], _got
assert _got[0]["extra"]["feed"] == "Web search" and _got[0]["text"].startswith("ARTICLE PAGE TEXT")
assert "ADA Standards of Care 2027 were published" not in _got[0]["text"]   # model summary is not source text
from metabolicsdaily.util import settings as _st
_cfg = _st(); _cfg["sources"]["web_search_hours"] = [11]
assert _ws._due(_cfg) and not _ws._due(_cfg)                     # once per hour slot
print("OK web search scout")

# digest picks: only Metabolics Daily topics, each file read once
import json as _json
from metabolicsdaily.sources import digest as _dg
_dg.DIGEST.mkdir(parents=True, exist_ok=True)
for _old in _dg.DIGEST.glob("*.json"): _old.unlink()
(_dg.DIGEST / "2026-11-07-0800.json").write_text(_json.dumps({"items": [
    {"title": "GINA update", "url": "https://example.org/gina", "publisher": "ERJ", "topic": "asthma", "summary": "s"},
    {"title": "AI chatbot", "url": "https://example.org/ai", "publisher": "X", "topic": "ai", "summary": "s"}]}))
_fp = lambda u: (u, " ".join(["word"] * 80))
_d = _dg.collect(fetch=_fp)
assert [i["url"] for i in _d] == ["https://example.org/gina"] and _d[0]["extra"]["feed"] == "Editor digest", _d
assert _dg.collect(fetch=_fp) == []
print("OK digest picks")

# source figures: open licence + chart caption only; photos and NC pages skipped
from metabolicsdaily import figures as _fg
from PIL import Image as _Im
import io as _io
_b = _io.BytesIO(); _Im.new("RGB", (900, 500), "white").save(_b, "PNG")
_html = ('<a href="https://creativecommons.org/licenses/by/4.0/">CC</a>'
         '<figure><img src="/p.jpg"><figcaption>Dr Smith pictured at the congress</figcaption></figure>'
         '<figure><img src="/f2.png" alt=""><figcaption>Figure 2. COPD prevalence by country</figcaption></figure>')
_it = {"source": "rss", "url": "https://journal.example/a", "author_name": "Example Journal"}
_f = _fg.grab(_it, "fig-test", fetch=lambda u: (u, _html), download=lambda u: _b.getvalue())
assert _f and _f["licence"] == "CC BY 4.0" and _f["caption"].startswith("Figure 2") and (_fg.FIGURES / "fig-test.jpg").exists(), _f
assert _fg.grab(_it, "fig-nc", fetch=lambda u: (u, _html.replace("/by/4.0", "/by-nc/4.0")), download=lambda u: _b.getvalue()) is None
assert _fg.grab(_it, "fig-none", fetch=lambda u: (u, _html.split("</a>")[1]), download=lambda u: _b.getvalue()) is None
print("OK source figures")

# teaser posts: the linked report page's text is added before writing
from metabolicsdaily import process as _pr
from metabolicsdaily.sources import page as _pg
_orig = _pg.fetch_text
_pg.fetch_text = lambda u: (u, " ".join(["finding"] * 80))
_tz = {"source": "x", "text": "The GOLD 2027 Report is out https://goldcopd.org/2027-report", "extra": {"links": ["https://goldcopd.org/2027-report"]}}
_pr.enrich(_tz)
assert "LINKED PAGE (https://goldcopd.org/2027-report)" in _tz["text"], _tz
_tz2 = {"source": "x", "text": "see https://x.com/abc/status/1", "extra": {}}
_pr.enrich(_tz2); assert "LINKED PAGE" not in _tz2["text"]
_pg.fetch_text = _orig
print("OK linked page for teaser posts")

# digest picks by email: JSON pulled out of a plain or HTML body
from metabolicsdaily.sources.gmail_digest import parse_picks as _pp
assert _pp('Picks below\n{"edition": "x", "items": [{"title": "t", "url": "https://a.org"}]}\nthanks')["items"][0]["url"] == "https://a.org"
assert _pp("<p>{&quot;items&quot;: []}</p>") == {"items": []}
assert _pp("no json here") is None
assert _pp('{"items": [{"url": "https://www.google.com/url?q=https://www.healio.com/a&source=gmail&sa=E"}]}')["items"][0]["url"] == "https://www.healio.com/a"
print("OK gmail digest parsing")

# takedown
slug = arts[0].parent.name
import yaml
cfg = yaml.safe_load(open("config/optout.yaml")); cfg["takedown"] = [slug]
yaml.safe_dump(cfg, open("config/optout.yaml", "w"))
assert build.build() == n - 1
# every category's headline rule in the writer prompt carries a length cap (checker holds >130)
from metabolicsdaily import process as _p
_rules = [l for l in _p.WRITER_SYSTEM.splitlines() if l.startswith("- ") and "headline" in l]
assert _rules and all("max 110 chars" in l for l in _rules), _rules
# open-data tracker: fields kept only if the article states them; event date only if the day+month is in the text
from metabolicsdaily import tracker_data as _td
_art = {"headline": "FDA approves ensifentrine for COPD maintenance", "dek": "The US FDA approved the drug on 18 November.",
        "body": "The Food and Drug Administration (FDA) approved ensifentrine for adults with COPD in the United States.",
        "published_at": "2026-11-20T08:00:00+00:00"}
_v = _td.validate({"kind": "approval", "date": "2026-11-18", "country": "United States", "body": "FDA", "subject": "ensifentrine",
                   "condition": "COPD", "outcome": "approved"}, _art)
assert _v["body"] == "FDA" and _v["subject"] == "ensifentrine" and _v["date"] == "2026-11-18" and _v["date_basis"] == "event", _v
_v = _td.validate({"kind": "approval", "date": "2026-11-12", "country": "Japan", "body": "FDA", "subject": "Ohtuvayre",
                   "condition": "COPD", "outcome": "fast-tracked"}, _art)
assert _v["country"] == "" and _v["subject"] == "" and _v["outcome"] == "other" and _v["date"] == "2026-11-20" and _v["date_basis"] == "reported", _v
assert _td.validate({"kind": "policy", "body": "Ministry of Magic", "subject": "Floo law"}, _art) == {"kind": "none"}
assert _td.validate({"kind": "opinion"}, _art) == {"kind": "none"}
_tp = json.loads(next(POSTS.glob("*.json")).read_text())
_tp.update(slug="2026-11-06-who-adopts-new-air-quality-roadmap", status="published", category="policy",
           headline="WHO adopts new air quality roadmap", dek="The WHO adopted a roadmap.", body="The WHO adopted a roadmap on air quality.",
           published_at=_tp.get("published_at") or "2026-11-06T09:00:00+00:00")
(POSTS / f"{_tp['slug']}.json").write_text(json.dumps(_tp))
assert _td.update() >= 1
_cache = read_json(DATA / "tracker.json", {})
assert _cache[_tp["slug"]]["kind"] == "policy" and _cache[_tp["slug"]]["body"] == "WHO"
assert _td.update() == 0          # cached: not read again
build.build()
_csv = (site / "data" / "metabolicsdaily-tracker.csv").read_text()
assert _csv.startswith("id,kind,kind_label,date") and "WHO adopts new air quality roadmap" in _csv
_dj = json.loads((site / "data" / "metabolicsdaily-tracker.json").read_text())
assert _dj["license"].startswith("https://creativecommons.org/") and any(r["body"] == "WHO" for r in _dj["rows"])
_dh = (site / "data" / "index.html").read_text()
assert '"@type": "Dataset"' in _dh and "metabolicsdaily-tracker.csv" in _dh
assert "WHO adopts new air quality roadmap" in (site / "trackers" / "policy" / "index.html").read_text()
assert "/data/" in (site / "sitemap.xml").read_text() and "trackers/policy/" in (site / "sitemap.xml").read_text()
assert _td._stable_id(_tp["slug"]) == _td._stable_id(_tp["slug"]) and _td._stable_id(_tp["slug"]).startswith("LD-20261106-")
# weekly Q&A invitation draft: people from recent coverage; never the site's own people; once a week
from metabolicsdaily import qa_invite as _qi
_cfg = _y.safe_load(open("config/settings.yaml"))
_cfg["follow"]["exclude"] = ["ownerhandle"]
_y.safe_dump(_cfg, open("config/settings.yaml", "w"))
_o.environ["METABOLICSDAILY_NOW"] = "2026-11-24T08:00:00+00:00"   # a Tuesday
_nowp = {"status": "published", "category": "voices", "tags": ["ckd"], "score": 8, "dek": "d", "body": "b"}
for _i, (_who, _hd) in enumerate([("Jane Expert", "jane"), ("Owner Person", "ownerhandle"), ("Jane Expert", "jane"), ("Owner Person", "ownerhandle")]):
    _r = dict(_tp, **_nowp, slug=f"2026-11-2{_i}-qa-{_i}", headline=f"{_who} on COPD care {_i}", people=[_who, "Owner Person"],
              published_at=f"2026-11-2{_i}T08:00:00+00:00",
              source=dict(_tp["source"], author_name=_who, author_handle=_hd, author_url=f"https://x.com/{_hd}"))
    (POSTS / f"{_r['slug']}.json").write_text(json.dumps(_r))
_c = _qi.candidates(_qi._published(), {}, {"candidates": 3, "lookback_days": 45})
_names = [e["name"] for e in _c]
assert _names and _names[0] == "Jane Expert" and "Owner Person" not in _names, _names
assert not any(_qi.ORG_RX.search(n) for n in _names), _names          # organisations listed as "people" are never invited
assert _qi.is_person("MeiLan Han") and not _qi.is_person("European Respiratory Society") and not _qi.is_person("Pfizer Inc")
_c2 = _qi.candidates(_qi._published(), {"suggested": {"janeexpert": "2026-11-01T00:00:00+00:00"}}, {"lookback_days": 45})
assert "Jane Expert" not in [e["name"] for e in _c2]   # suggested 3 weeks ago: not again yet
_txt = _qi.compose(_c[:1], "https://metabolicsdaily.com", _dt.date(2026, 12, 4))
assert "Dear Jane Expert" in _txt and "4 December 2026" in _txt and "in chronic kidney disease most" in _txt and "https://x.com/jane" in _txt
assert _qi.run() is False         # no SMTP in tests: composed only, state not marked as sent
# the four area sections (config/areas.yaml) and the front-page board
from metabolicsdaily import portal as _pa
import yaml as _ya
_hb = {h["slug"]: h for h in _ya.safe_load(open("tests/fixtures/metabolics-hubs.yaml"))["hubs"]}   # this site's own hubs
_al = _pa.areas()[0]
assert _pa.area_of({"headline": "New CKD drug cuts dialysis need", "dek": "", "tags": ["kidney", "trial"]}, _al, _hb) == "kidney"
assert _pa.area_of({"headline": "Sugar tax adopted", "dek": "", "tags": ["policy"]}, _al, _hb) == "lifestyle"
assert _pa.area_of({"headline": "Minister resigns", "dek": "", "tags": ["policy"]}, _al, _hb) == "diabetes"   # no area: the first
# Lifestyle & nutrition: the headline or the writer's "lifestyle" tag; the loose "nutrition" tag alone is not enough
for _h, _t, _want in (("Strict protein restriction linked to kidney failure in CKD", ["ckd", "nutrition"], "lifestyle"),
                      ("Fruit at dinner linked to steadier overnight glucose", ["obesity", "digital-health"], "lifestyle"),
                      ("Shorter nights and type 2 diabetes risk", ["type-2", "lifestyle"], "lifestyle"),
                      ("Jersey survey: 54% of adults overweight or obese", ["obesity", "nutrition"], "obesity"),
                      ("Review links GLP-1 drugs and ketogenic diets", ["obesity", "nutrition"], "obesity"),
                      ("Orforglipron reduces sleep apnoea severity in obesity", ["obesity"], "obesity"),
                      ("FDA clears insulin: Food and Drug Administration decision", ["diabetes"], "diabetes"),
                      ("Deep-learning model predicts MASLD from lifestyle data", ["masld", "ai"], "digital")):
    assert _pa.area_of({"headline": _h, "dek": "", "tags": _t}, _al, _hb) == _want, (_h, _want)
assert _pa.area_of({"headline": "The Week in Metabolic Health: Strict protein restriction in CKD", "dek": "", "tags": [], "category": "this-week"}, _al, _hb) == "kidney"
assert _pa.condition_of({"headline": "Protein restriction in CKD", "dek": "", "tags": ["ckd"]}, _al, _hb) == "kidney"
assert _pa.condition_of({"headline": "Sugar tax adopted", "dek": "", "tags": []}, _al, _hb) is None
# AI & digital health: a writer tag or a headline keyword wins over the disease area
assert _pa.area_of({"headline": "AI model spots diabetic eye disease", "dek": "", "tags": ["diabetes", "screening"]}, _al, _hb) == "digital"
assert _pa.area_of({"headline": "Wider CGM coverage proposed", "dek": "", "tags": ["type-2", "access"]}, _al, _hb) == "digital"
assert _pa.area_of({"headline": "Kidney risk tool", "dek": "", "tags": ["ckd", "digital-health"]}, _al, _hb) == "digital"
assert _pa.area_of({"headline": "Semaglutide in type 1 diabetes", "dek": "In people on an insulin pump", "tags": ["type-1", "glp-1"]}, _al, _hb) == "diabetes"
assert _pa.area_of({"headline": "Said to maintain HbA1c", "dek": "", "tags": ["diabetes"]}, _al, _hb) == "diabetes"   # "ai" inside words
assert _pa.area_of({"headline": "Tirzepatide and fatty liver", "dek": "", "tags": ["masld", "liver", "glp-1"]}, _al, _hb) == "liver"
build.build()
for _a in ("diabetes", "obesity", "kidney", "liver", "digital", "lifestyle"):
    assert (site / _a / "index.html").exists(), _a
assert "digital/" in (site / "across" / "index.html").read_text()   # old "Across metabolism" URL redirects
assert 'class="area-band theme-band digital-band"' in (site / "index.html").read_text()
assert 'class="board"' in (site / "index.html").read_text() and 'class="rail-area' in (site / "index.html").read_text()
assert 'class="area-band theme-band lifestyle-band"' in (site / "index.html").read_text()
print("OK area sections")
# source pictures (Techmeme-style): og:image of the source page, cover-cropped, credited, skipped for logos/PubMed
import io as _io
from PIL import Image as _Img
from metabolicsdaily import source_pics as _sp
class _Page:
    ok = True; headers = {"content-type": "text/html"}; url = "https://news.example.org/story"
    text = '<html><head><meta property="og:image" content="/img/story-photo.jpg"></head></html>'
def _png(w, h):
    b = _io.BytesIO(); _Img.new("RGB", (w, h), (200, 100, 50)).save(b, "PNG"); return b.getvalue()
_rec = {"slug": "pic-test", "source": {"source": "rss", "url": "https://news.example.org/story", "author_name": "Example News"}}
_got = _sp.grab(_rec, fetch=lambda u: _Page(), download=lambda u: _png(1600, 900))
assert _got and _got["credit"] == "Example News" and _got["url"] == "https://news.example.org/story", _got
assert _Img.open(_sp.PICS / _got["file"]).size == _sp.SIZE
assert _sp.grab(_rec, fetch=lambda u: _Page(), download=lambda u: _png(500, 500)) is None, "square logo kept"
assert _sp.grab(dict(_rec, source={"source": "pubmed", "url": "https://pubmed.ncbi.nlm.nih.gov/1/"})) is None
_AgPage = type("_AgPage", (_Page,), {"text": _Page.text + '<figcaption class="image-credit">Photo: J. Doe/Getty Images</figcaption>'})
assert _sp.grab(_rec, fetch=lambda u: _AgPage(), download=lambda u: _png(1600, 900)) is None, "agency photo kept"
assert _sp.agency_credit("", "https://media.gettyimages.com/photos/x.jpg") and not _sp.agency_credit('<span class="caption">A clinic in Texas</span>', "https://s.com/a.jpg")
_ex = _Img.new("RGB", (1600, 900)); _exif = _ex.getexif(); _exif[0x8298] = "REUTERS/Jane Doe"
_b = _io.BytesIO(); _ex.save(_b, "JPEG", exif=_exif.tobytes())
assert _sp.grab(_rec, fetch=lambda u: _Page(), download=lambda u: _b.getvalue()) is None, "agency credit in EXIF kept"
assert _sp.find_image('<meta property="og:image" content="https://x.org/static/logo.png">', "https://x.org/") == ""
assert _sp.blocked("https://www.ncbi.nlm.nih.gov/pmc/x") and not _sp.blocked("https://statnews.com/a")
# events calendar: page + .ics + front-page box
_ev = Path("site/calendar/index.html").read_text()
assert Path("site/events.ics").read_text().startswith("BEGIN:VCALENDAR")
assert Path("site/how-we-make-this-digest/index.html").exists()
assert "how-we-make-this-digest/" in next(Path("site/news").glob("*/index.html")).read_text()
print("OK source pictures, events, how-we-make page")
# monthly Top 10 PDF (lead magnet): pick, numbers check, review -> approve, PDF, page, social line
import json as _j
from metabolicsdaily import top10 as _t10
from metabolicsdaily.util import POSTS as _P
_base = _j.loads(sorted(_P.glob("*.json"))[0].read_text())
_filler = " ".join(["The trial enrolled adults with moderate disease across several centres."] * 20)
for _i in range(12):
    _P.joinpath(f"t10-{_i}.json").write_text(_j.dumps({**_base,
        "slug": f"t10-{_i}", "status": "published", "category": "research" if _i % 3 else "approvals",
        "published_at": f"2026-10-{_i + 3:02d}T09:00:00+00:00", "score": 9 - _i * 0.1,
        "headline": ("Same story: inhaler cuts flare-ups by 31%" if _i in (0, 1) else ["Biologic", "Inhaler", "Rehab", "Vaccine", "Screening", "Oxygen", "Antifibrotic", "Smoking", "Pollution", "Sleep", "Cough", "Asthma"][_i] + f" finding {_i}"),
        "dek": f"Dek {_i}: 120 patients, 31% fewer flare-ups.", "body": f"In 120 patients flare-ups fell 31%. {_filler}",
        "tags": ["copd" if _i < 6 else f"t{_i}"], "source": {"source": "pubmed", "url": f"https://pubmed.example/{_i}",
        "author_name": f"Team {_i}", "extra": {"journal": "European respiratory journal"}}}))
_P.joinpath("t10-thin.json").write_text(_j.dumps({**_base, "slug": "t10-thin", "status": "published", "category": "research",
    "published_at": "2026-10-20T09:00:00+00:00", "score": 10, "headline": "Thin post", "dek": "d", "body": "Too short.",
    "tags": [], "source": {"source": "rss", "url": "https://example.org/thin", "author_name": "X"}}))
_picks = _t10.pick("2026-10")
assert len(_picks) == 10 and "t10-thin" not in [r["slug"] for r in _picks], "thin article picked"
assert sum(1 for r in _picks if r["headline"].startswith("Same story")) == 1, "same story picked twice"
assert _t10.source_label(_picks[0]) == "European Respiratory Journal"
assert _t10._numbers_ok("fell 31% in 120 patients", "In 120 patients flare-ups fell 31%.")
assert not _t10._numbers_ok("fell 45%", "In 120 patients flare-ups fell 31%.")
_ed = _t10.create("2026-10")
assert _ed["status"] == "review" and len(_ed["items"]) == 10 and _t10.latest() is None
from metabolicsdaily.util import signup_line as _sl
assert _sl("linkedin").startswith("Free weekly digest"), "Top 10 social line before approval"
_pv = _t10.preview("2026-10", Path("top10-preview"))
assert _pv and _pv[0].stat().st_size > 5000
_ed = _t10.approve(None, "Dr Test Reviewer")
assert _ed["status"] == "published" and _ed["reviewed_by"] == "Dr Test Reviewer" and _t10.latest()["month"] == "2026-10"
assert "Free monthly Top 10" in _sl("linkedin") and "/top10/?utm_source=linkedin" in _sl("linkedin")
build.build()
assert (site / "top10" / "latest.pdf").read_bytes()[:4] == b"%PDF" and (site / "top10" / "2026-10.pdf").exists()
_pg = (site / "top10" / "index.html").read_text()
assert "In the October 2026 edition" in _pg and _pg.count("Get it in your inbox") == 1
assert "t10-banner" in (site / "index.html").read_text() and "t10-banner" in (site / "news" / "t10-3" / "index.html").read_text()
assert "/top10/" in (site / "sitemap.xml").read_text()
print("OK monthly Top 10")
print("OK — articles built:", n, "| example:", slug)
'''


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="metabolicsdaily-test-"))
    dst = tmp / "proj"
    shutil.copytree(PROJECT, dst, ignore=shutil.ignore_patterns("site", "__pycache__", ".git"))
    for d in ("data", "content/posts", "content/top10"):
        shutil.rmtree(dst / d, ignore_errors=True)
        (dst / d).mkdir(parents=True)
    # The engine is shared with LungDaily: these end-to-end checks run on LungDaily's own configuration
    # (tests/fixtures/engine-config), so they test the code, not this site's editorial choices.
    shutil.copy(dst / "config" / "hubs.yaml", dst / "tests" / "fixtures" / "metabolics-hubs.yaml")
    for f in (PROJECT / "tests" / "fixtures" / "engine-config").glob("*.yaml"):
        shutil.copy(f, dst / "config" / f.name)
    opt = dst / "config" / "optout.yaml"
    opt.write_text("x_handles: [blockedperson]\nlinkedin_urls: []\nnames: []\ntakedown: []\n")
    env = {**os.environ, "METABOLICSDAILY_FAKE_LLM": "1", "METABOLICSDAILY_NOW": "2026-11-07T10:00:00+00:00", "PYTHONPATH": str(dst)}
    for k in ("X_BEARER_TOKEN", "APIFY_TOKEN", "TELEGRAM_BOT_TOKEN", "X_API_KEY"):
        env.pop(k, None)
    res = subprocess.run([sys.executable, "-c", SCRIPT], cwd=dst, env=env)
    if res.returncode == 0:
        print("Built test site at:", dst / "site")
    return res.returncode


if __name__ == "__main__":
    sys.exit(main())
