"""The Week in Review: a weekly editor's take on the 3 to 5 biggest stories, published every Wednesday.

Different on purpose from the Friday newsletter (which lists the best story in each area): the Review
picks only the few stories that mattered most across all sections, says in a few sentences what
happened and why it matters, and ends with the thread that runs through the week.

How it runs: every write run (slot-clock, 6x a day) calls maybe_make(). On the review day
(settings.yaml week_review.day, Europe/Berlin) after week_review.after, if this week's Review is not
made yet, Claude picks the stories from the week's published articles and writes the piece. Every
figure must appear in the article it comes from (else the story is dropped). The Review then waits in
the ready queue with a top score, so it goes out at the next publishing slot and is shared on X and
LinkedIn like any article. It lives at /news/<slug>/ and in the archive at /week-in-review/.
"""
from __future__ import annotations

import datetime as dt
import json
import re

from .util import DATA, log, now, read_json, settings, write_json

STATE = DATA / "week_review.json"
KIND = "review"
CATEGORY = "week-in-review"
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

SYSTEM = """You are the editor of Metabolics Daily, a news digest on diabetes, obesity, chronic kidney disease
and liver disease, plus lifestyle & nutrition and AI & digital health in these conditions. Every Wednesday you write "The Week in Review": an editor's take
on the 3 to 5 stories of the past week that matter most to clinicians, researchers and health policy people.

You get the week's best-scored published articles (slug, area, score, headline, dek, body, source).
1. PICK the 3 to 5 biggest stories. Weigh practice-changing results, large or randomised trials, regulatory
   decisions, guidelines and policy with wide reach. Prefer a spread across areas, but never pick a weak story
   only to fill an area. Never pick two articles about the same news.
2. WRITE, in British English, plain and calm (no hype, no emojis, no exclamation marks):
- "teaser": the part of the headline after "The Week in Review: ", naming the 2 or 3 biggest stories in
  under 85 characters (e.g. "semaglutide in kidney disease, a new MASH drug and AI eye screening").
- "dek": one sentence (max 30 words) saying what ties the week together.
- "intro": 2 sentences opening the piece.
- "stories": in order of importance, each {"slug", "label" (1-4 words, e.g. "GLP-1 and CKD"),
  "what" (2 sentences: what happened, who reported it, how strong the evidence is),
  "why" (1-2 sentences: why it matters, for whom, and the main caveat the article gives)}.
- "closing": 1-2 sentences on the thread that runs through the week, or what to watch next, using only what
  the articles say.
STRICT RULES: use ONLY facts in the articles you are given. Every number you write must appear in that story's
article. Keep hedges ("suggests", "was linked to", "in mice") exactly as strong as the article. No medical
advice. Do not invent quotes, names, dates or context. "why" is your editorial judgement but it must rest on
the article (its limitations, its population, its regulatory step); never claim something is "the first" or
"the biggest" unless the article says so.
Return ONLY JSON: {"teaser": "...", "dek": "...", "intro": "...", "stories": [...], "closing": "..."}"""


def _cfg() -> dict:
    return settings().get("week_review") or {}


def _local(t: dt.datetime | None = None) -> dt.datetime:
    from zoneinfo import ZoneInfo
    tz = (settings().get("publishing") or {}).get("timezone", "Europe/Berlin")
    return (t or now()).astimezone(ZoneInfo(tz))


def _numbers(s: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d+(?:[.,]\d+)*", s or "")}


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 3}


def is_due(local: dt.datetime, state: dict, cfg: dict) -> bool:
    """Review day, after the start time, and not yet made today."""
    day = str(cfg.get("day", "wed")).lower()[:3]
    after = str(cfg.get("after", "06:00"))
    return (WEEKDAYS[local.weekday()] == day and local.strftime("%H:%M") >= after
            and state.get("last_date") != local.date().isoformat())


def candidates(since: dt.datetime, n: int = 15, min_score: float = 0) -> list[dict]:
    """The week's best published articles (no earlier Reviews), one per story, best first."""
    from .build import load_posts   # published, takedowns removed, with area
    recs = [p for p in load_posts() if p.get("kind") not in (KIND, "roundup") and since <= p["date"] <= now()]
    good = [r for r in recs if float(r.get("score") or 0) >= min_score]
    if len(good) >= 5:
        recs = good
    recs.sort(key=lambda r: (-float(r.get("score") or 0), r["date"]))
    out: list[dict] = []
    for r in recs:
        w = _words(r["headline"])
        if any(len(w & _words(c["headline"])) / max(1, len(w | _words(c["headline"]))) >= 0.3 for c in out):
            continue   # the same news told twice: keep the better-scored article
        out.append(r)
        if len(out) >= n:
            break
    return out


def _article_text(r: dict) -> str:
    return " ".join([r.get("headline", ""), r.get("dek", ""), r.get("body", ""),
                     (r.get("source") or {}).get("author_name") or ""])


def _fake(recs: list[dict]) -> dict:
    return {"teaser": " and ".join(r["headline"].split(",")[0][:40] for r in recs[:2]),
            "dek": "The stories that mattered most this week.",
            "intro": "Here are the stories from the past week that matter most. Each one links to our full article.",
            "stories": [{"slug": r["slug"], "label": (r.get("area_info") or {}).get("name", "News"),
                         "what": r.get("dek") or r["headline"], "why": "It adds to the evidence in this area."}
                        for r in recs[:4]],
            "closing": "Each story links to its original source."}


def check(res: dict, recs: list[dict], lo: int = 3, hi: int = 5) -> tuple[dict | None, list[str]]:
    """Keep only stories that exist, are not repeated and add no figure missing from their article.
    Returns (clean result or None if fewer than `lo` stories survive, notes)."""
    by_slug = {r["slug"]: r for r in recs}
    notes, stories, seen = [], [], set()
    for s in (res.get("stories") or []) if isinstance(res, dict) else []:
        if not isinstance(s, dict):
            continue
        slug = s.get("slug")
        r = by_slug.get(slug)
        if not r or slug in seen:
            notes.append(f"dropped unknown or repeated story {slug}")
            continue
        label, what, why = (str(s.get(k) or "").strip() for k in ("label", "what", "why"))
        if not (label and what and why):
            notes.append(f"dropped {slug}: empty text")
            continue
        extra = _numbers(f"{label} {what} {why}") - _numbers(_article_text(r))
        if extra:
            notes.append(f"dropped {slug}: figures not in the article ({', '.join(sorted(extra))})")
            continue
        seen.add(slug)
        stories.append({"slug": slug, "label": label[:40], "what": what, "why": why})
    stories = stories[:hi]
    if len(stories) < lo:
        return None, notes + [f"only {len(stories)} usable stories"]
    allowed = set().union(*(_numbers(_article_text(by_slug[s["slug"]])) for s in stories))
    out = {"stories": stories}
    for k, default in (("teaser", ""), ("dek", "The stories that mattered most this week."),
                       ("intro", ""), ("closing", "")):
        v = " ".join(str(res.get(k) or "").split())
        if _numbers(v) - allowed:
            notes.append(f"{k} dropped: figures not in the articles")
            v = ""
        out[k] = v or default
    if not out["teaser"]:
        out["teaser"] = ", ".join(s["label"] for s in stories[:3])
    out["teaser"] = out["teaser"].rstrip(".")[:110]
    return out, notes


def compose(res: dict, recs: list[dict], period: str, base: str, made: dt.datetime) -> dict:
    """The Review as an article record (status set by process.save_ready)."""
    from . import images, process
    from .util import slugify
    by_slug = {r["slug"]: r for r in recs}
    parts = [res["intro"]] if res.get("intro") else []
    items, tags = [], []
    for i, s in enumerate(res["stories"], 1):
        r = by_slug[s["slug"]]
        via = images.source_label(r)
        parts.append(f"**{i}. {s['label']}**")
        parts.append(f"{s['what']} {s['why']}\n\n[Read the full story]({base}/news/{r['slug']}/)"
                     + (f" · via {via}" if via else ""))
        area = r.get("area_info") or {}
        items.append({"slug": r["slug"], "label": s["label"], "headline": r["headline"],
                      "area": r.get("area"), "area_name": area.get("name", ""), "colour": area.get("colour", ""),
                      "via": via, "source_url": (r.get("source") or {}).get("url", "")})
        tags += [t for t in r.get("tags") or [] if t not in tags]
    if res.get("closing"):
        parts += ["**The bigger picture**", res["closing"]]
    parts.append(f"*Every story of the week is in [All stories]({base}/news/). For the top story in each area, "
                 f"get [our free newsletter]({base}/newsletter/) on Fridays.*")
    headline = f"The Week in Review: {res['teaser']}"
    return {
        "slug": process._unique_slug(f"{made.date().isoformat()}-{slugify('the week in review ' + res['teaser'], 60)}"),
        "headline": headline,
        "seo_title": f"The Week in Review, {period}",
        "dek": res["dek"],
        "body": "\n\n".join(parts),
        "key_quote": "",
        "tags": tags[:5],
        "people": [],
        "category": CATEGORY,
        "kind": KIND,
        "score": 9.9,                       # goes out at the next publishing slot
        "created_at": made.isoformat(timespec="seconds"),
        "checker": {"pass": True, "issues": [], "note": "Week in Review: every figure checked against our articles"},
        "embed": {},
        "mentions": [],
        "review": {"period": period, "items": items},
        "source": {"id": f"review:{made.date().isoformat()}", "source": "review", "url": f"{base}/week-in-review/",
                   "title": f"The Week in Review, {period}", "author_name": "", "author_handle": "", "author_url": "",
                   "published_at": made.isoformat(timespec="seconds"), "extra": {"feed": "Week in Review"}},
    }


def period_label(since: dt.datetime, until: dt.datetime) -> str:
    a, b = _local(since).date(), _local(until).date()
    if a.month == b.month:
        return f"{a.day}–{b.day} {b.strftime('%B %Y')}"
    return f"{a.day} {a.strftime('%B')} – {b.day} {b.strftime('%B %Y')}"


def make(force: bool = False) -> str | None:
    """Write this week's Review into the ready queue. Returns its slug, or None."""
    cfg = _cfg()
    if not cfg.get("enabled"):
        return None
    state = read_json(STATE, {})
    local = _local()
    if not force and not is_due(local, state, cfg):
        return None
    days = int(cfg.get("days", 7))
    since = now() - dt.timedelta(days=days)
    recs = candidates(since, int(cfg.get("candidates", 15)), float(cfg.get("min_score", 6.5)))
    lo, hi = int(cfg.get("min_stories", 3)), int(cfg.get("max_stories", 5))
    if len(recs) < lo:
        log.info("Week in Review: only %d stories this week, skipped", len(recs))
        return None
    from .llm import ask_json
    stories = [{"slug": r["slug"], "area": (r.get("area_info") or {}).get("name", ""), "score": r.get("score"),
                "headline": r["headline"], "dek": r.get("dek", ""), "body": r.get("body", ""),
                "source": (r.get("source") or {}).get("author_name") or ""} for r in recs]
    try:
        res = ask_json("review", SYSTEM, json.dumps(stories, ensure_ascii=False), fake=lambda: _fake(recs))
    except Exception as e:
        log.warning("Week in Review: writer failed (%s), will try again at the next run", e)
        return None
    clean, notes = check(res, recs, lo, hi)
    for n in notes:
        log.info("Week in Review: %s", n)
    if not clean:
        state["last_failed_at"] = now().isoformat(timespec="seconds")
        write_json(STATE, state)
        return None
    base = settings()["site"]["base_url"].rstrip("/")
    rec = compose(clean, recs, period_label(since, now()), base, now())
    from . import process
    process.save_ready(rec)
    state.update({"last_date": local.date().isoformat(), "last_slug": rec["slug"],
                  "stories": [s["slug"] for s in clean["stories"]]})
    write_json(STATE, state)
    log.info("Week in Review ready for the next slot: %s (%d stories)", rec["headline"], len(clean["stories"]))
    return rec["slug"]


def maybe_make() -> None:
    """Called by every write run; never stops it."""
    try:
        make()
    except Exception as e:
        log.error("Week in Review failed: %s", e)


def x_text(rec: dict, hashtags: list[str]) -> str:
    """X post (no links, Alex 9 Dec): title, numbered story labels, hashtags; max 280 characters."""
    items = (rec.get("review") or {}).get("items") or []
    head = "The Week in Review" + (f", {rec['review']['period']}" if (rec.get("review") or {}).get("period") else "")
    lines = [f"{i}. {it['label']}" for i, it in enumerate(items, 1)]
    hs = list(hashtags)
    while True:
        text = "\n\n".join([head, "\n".join(lines)] + ([" ".join(hs)] if hs else []))
        if len(text) <= 280 or not (hs or lines):
            return text[:280]
        if hs:
            hs.pop()
        else:
            lines.pop()


def linkedin_lines(rec: dict) -> list[str]:
    """One "🔹 label: headline" line per story, for the LinkedIn post."""
    return [f"🔹 {it['label']}: {it['headline']}" for it in (rec.get("review") or {}).get("items") or []]


HELD = "held for the editor"


def publish_draft(slug: str) -> dict | None:
    """Put a made Review on the site now, but hold X / LinkedIn / Bluesky until share() (editor checks
    the text first). Writes the post texts to the run summary."""
    import os
    from .util import POSTS
    path = POSTS / f"{slug}.json"
    rec = read_json(path, None)
    if not rec:
        return None
    rec["status"] = "published"
    rec["published_at"] = now().isoformat(timespec="seconds")
    rec["shared"] = {"x": HELD, "linkedin": HELD, "bluesky": HELD}
    write_json(path, rec)
    base = settings()["site"]["base_url"].rstrip("/")
    url = f"{base}/news/{slug}/"
    from . import amplify, linkedin_share
    acfg = settings()["amplify"]
    tags = [amplify.HASHTAGS[t][1:] for t in rec.get("tags") or [] if t in amplify.HASHTAGS][:3]
    text = (f"# {rec['headline']}\n\n{url}\n\nslug: {slug}\n\n## Article\n\n{rec['dek']}\n\n{rec['body']}\n\n"
            f"## X post\n\n```\n{amplify.x_text(rec, url, acfg, settings()['site'])}\n```\n\n"
            f"## LinkedIn post\n\n```\n{linkedin_share.plain_text(rec, url, tags)}\n```\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)
    log.info("Week in Review on the site, social posts held: %s", url)
    return rec


def share(slug: str) -> bool:
    """Release a held Review to X / LinkedIn / Bluesky (they post in this run's social steps)."""
    from .process import AMPLIFY_QUEUE
    from .util import POSTS
    path = POSTS / f"{slug}.json"
    rec = read_json(path, None)
    if not rec or rec.get("kind") != KIND:
        log.warning("Week in Review share: %s not found", slug)
        return False
    rec["shared"] = {k: v for k, v in (rec.get("shared") or {}).items() if v != HELD}
    write_json(path, rec)
    q = read_json(AMPLIFY_QUEUE, [])
    if slug not in q:
        write_json(AMPLIFY_QUEUE, q + [slug])
    log.info("Week in Review released to X and LinkedIn: %s", slug)
    return True
