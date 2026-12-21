"""Newsletter (beehiiv): "The Week in Metabolic Health" + short weekly area posts.

Every Friday (.github/workflows/newsletter.yml):
  * the weekly digest: the week's best stories across the four areas, grouped by area, with a short
    "this week" note written from the stories' own summaries;
  * one short post per area (Diabetes, Obesity, Kidney, Liver): the area's top 3 stories, for
    subscribers who ticked that area at sign-up.
Each issue is saved in content/newsletter/<id>.json; the site build turns it into a web page
(/newsletter/<id>/) and an RSS feed per series (/newsletter/weekly.xml, /newsletter/diabetes.xml ...)
with the full email text. beehiiv sends them in one of three ways (settings.yaml -> newsletter):
  1. beehiiv "RSS to Send" pointed at those feeds (automatic, no API plan needed);
  2. beehiiv API draft (Pro/Enterprise plans only): beehiiv_create_posts: true + secrets
     BEEHIIV_API_KEY and BEEHIIV_PUBLICATION_ID; you review and press Send in beehiiv;
  3. a copy in the editor inbox (needs SMTP_USER / SMTP_PASSWORD) and in the run summary, to paste in.
"""
from __future__ import annotations

import datetime as dt
import json
import os

import markdown
import requests

from .util import DATA, ROOT, log, now, read_json, settings, write_json

STATE = DATA / "newsletter.json"
ISSUES = ROOT / "content" / "newsletter"
BEEHIIV = "https://api.beehiiv.com/v2"


# ---------------------------------------------------------------- picking

def _recent(days: int) -> list[dict]:
    from .build import load_posts   # published articles with their area (diabetes/obesity/kidney/liver/digital)
    since = now() - dt.timedelta(days=days)
    return [r for r in load_posts() if r["date"] >= since and r.get("kind") not in ("review", "roundup")]   # not the Week in Review / our own round-ups


def _author(r: dict) -> str:
    return ((r.get("source") or {}).get("author_name") or "").lower()


def pick(days: int = 7, n: int = 8, min_score: float = 0, area: str | None = None, recs: list[dict] | None = None) -> list[dict]:
    recs = list(recs if recs is not None else _recent(days))
    if area:
        recs = [r for r in recs if r.get("area") == area]
    recs.sort(key=lambda r: (-float(r.get("score") or 0), r.get("published_at", "")))
    every = list(recs)
    good = [r for r in recs if float(r.get("score") or 0) >= min_score]
    if len(good) >= min(5, n):   # quality bar, unless it would leave the issue too thin
        recs = good
    chosen: list[dict] = []
    if not area:                 # first pass: the best story from each area, even below the bar,
        seen = set()             # so no area (e.g. kidney) drops out of the digest
        for r in every:
            if r.get("area") not in seen and _author(r) not in {_author(c) for c in chosen}:
                chosen.append(r)
                seen.add(r.get("area"))
    for r in recs:               # then the next best, max 2 per source
        if len(chosen) >= n:
            break
        if r not in chosen and sum(1 for c in chosen if _author(c) == _author(r)) < 2:
            chosen.append(r)
    chosen = chosen[:n]
    chosen.sort(key=lambda r: -float(r.get("score") or 0))
    return chosen


# ---------------------------------------------------------------- composing

def _date_range() -> str:
    end = now().date()
    start = end - dt.timedelta(days=6)
    if start.month != end.month:
        return f"{start.day} {start.strftime('%B')} – {end.day} {end.strftime('%B %Y')}"
    return f"{start.day}–{end.day} {end.strftime('%B %Y')}"


def _link(base: str, r: dict, campaign: str) -> str:
    return f"{base}/news/{r['slug']}/?utm_source=newsletter&utm_medium=email&utm_campaign={campaign}"


def _item(r: dict, base: str, campaign: str, image: bool = False) -> list[str]:
    url = _link(base, r, campaign)
    src = (r.get("source") or {}).get("author_name")
    out = [f"[![]({base}/cards/{r['slug']}.png)]({url})", ""] if image else []
    out += [f"### [{r['headline']}]({url})",
            f"**{r.get('category_label', '')}**{' · Source: ' + src if src else ''}", "",
            r.get("dek", ""), ""]
    return out


INTRO_SYSTEM = """You write the two- or three-sentence opening note of a weekly email for health professionals
about diabetes, obesity, kidney and liver health, and AI and digital health in these conditions. You get this week's stories (headline + summary).
Say what stood out this week, naming two or three of the stories. Use ONLY facts in the summaries;
no new numbers, no advice, no hype, British spelling, plain and calm. Return ONLY JSON: {"intro": "..."}"""


def intro_for(recs: list[dict]) -> str:
    try:
        from .llm import ask_json
        res = ask_json("writer", INTRO_SYSTEM,
                       json.dumps([{"headline": r["headline"], "summary": r.get("dek", "")} for r in recs], ensure_ascii=False),
                       fake={"intro": ""})
        return (res.get("intro") or "").strip()
    except Exception as e:
        log.warning("Newsletter intro failed (sent without it): %s", e)
        return ""


def _footer(site: dict, base: str, campaign: str) -> list[str]:
    nl = f"{base}/newsletter/?utm_source=newsletter&utm_medium=email&utm_campaign={campaign}-forward"
    return ["---", "",
            f"**Know someone who should read this?** Forward this email; they can subscribe free at "
            f"[{base.replace('https://', '')}/newsletter]({nl}).", "",
            f"Every {site['name']} story links to its original source. Stories are drafted with AI-assisted tools "
            f"under our [editorial standards]({base}/editorial-policy/) and checked against the source before "
            f"publication. Spotted a mistake? [Tell us]({base}/opt-out/) and we will correct it. Not medical advice."]


def compose_weekly(recs: list[dict], site: dict, base: str, campaign: str, intro: str = "") -> tuple[str, str]:
    from . import portal
    area_list, digital = portal.areas()
    subject = f"The Week in Metabolic Health: {recs[0]['headline']}"
    lines = [f"*{_date_range()}*", ""]
    if intro:
        lines += [intro, ""]
    lines += _item(recs[0], base, campaign, image=True)
    rest = recs[1:]
    for a in area_list + [digital]:
        sel = [r for r in rest if r.get("area") == a["slug"]]
        if sel:
            lines += [f"## {a.get('newsletter') or a.get('long') or a['name']}", ""]
            for r in sel:
                lines += _item(r, base, campaign)
    lines += _footer(site, base, campaign)
    return subject[:150], "\n".join(lines)


def compose_area(area: dict, recs: list[dict], site: dict, base: str, campaign: str) -> tuple[str, str]:
    name = area.get("newsletter") or area.get("long") or area["name"]
    subject = f"{area.get('newsletter') or area['name']} this week: {recs[0]['headline']}"
    lines = [f"*{name} · {_date_range()}*", "",
             f"The {len(recs)} {name.lower()} stories worth your time this week.", ""]
    for i, r in enumerate(recs):
        lines += _item(r, base, campaign, image=(i == 0))
    lines += [f"More {name.lower()} news: [{base.replace('https://', '')}/{area['slug']}]({base}/{area['slug']}/"
              f"?utm_source=newsletter&utm_medium=email&utm_campaign={campaign})", ""]
    lines += _footer(site, base, campaign)
    return subject[:150], "\n".join(lines)


# ---------------------------------------------------------------- saving and delivering

def save_issue(issue_id: str, series: str, series_name: str, title: str, subject: str, body: str) -> dict:
    rec = {"id": issue_id, "series": series, "series_name": series_name, "title": title, "subject": subject,
           "body": body, "created_at": now().isoformat(timespec="seconds")}
    ISSUES.mkdir(parents=True, exist_ok=True)
    write_json(ISSUES / f"{issue_id}.json", rec)
    return rec


def load_issues() -> list[dict]:
    out = []
    for p in sorted(ISSUES.glob("*.json")) if ISSUES.exists() else []:
        r = read_json(p, {})
        if r.get("id") and r.get("body"):
            r["html"] = markdown.markdown(r["body"])
            out.append(r)
    out.sort(key=lambda r: r.get("created_at", ""), reverse=True)
    return out


def beehiiv_draft(subject: str, html: str, subtitle: str = "") -> str | None:
    """Create a DRAFT post in beehiiv (Create Post API: Pro/Enterprise plans). Returns the post id."""
    key, pub = os.environ.get("BEEHIIV_API_KEY"), os.environ.get("BEEHIIV_PUBLICATION_ID")
    if not (key and pub):
        return None
    try:
        r = requests.post(f"{BEEHIIV}/publications/{pub}/posts", timeout=60,
                          headers={"Authorization": f"Bearer {key}"},
                          json={"title": subject, "subtitle": subtitle, "body_content": html, "status": "draft"})
    except requests.RequestException as e:
        log.warning("beehiiv draft failed: %s", e)
        return None
    if r.status_code >= 400:
        log.warning("beehiiv refused the draft (%s): %s — the Create Post API needs a Pro or Enterprise plan; "
                    "use RSS to Send or paste from the editor copy instead", r.status_code, " ".join(r.text.split())[:300])
        return None
    return ((r.json() or {}).get("data") or {}).get("id") or "ok"


def deliver(rec: dict, ncfg: dict) -> None:
    html = markdown.markdown(rec["body"])
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(f"## {rec['subject']}\n\n{rec['body']}\n\n")
    if ncfg.get("beehiiv_create_posts"):
        pid = beehiiv_draft(rec["subject"], html)
        if pid:
            log.info("beehiiv draft created: %s (%s)", rec["subject"], pid)
            return
    if ncfg.get("email_editor_copy", True):
        from . import featured
        fe = settings().get("featured_email") or {}
        to = ncfg.get("editor_copy_to") or fe.get("from_address") or "editor@metabolicsdaily.com"
        if featured.smtp_ready(fe):
            note = ("<p style='background:#F1EAF1;padding:10px'><b>Ready to send.</b> In beehiiv: Start writing → "
                    "paste everything below the line → set the audience → Send. (Also at the web address "
                    f"/newsletter/{rec['id']}/)</p><hr>")
            featured.send(to, f"[Newsletter draft] {rec['subject']}", rec["body"], note + html, dict(fe, bcc=""))
            log.info("Newsletter copy emailed to %s: %s", to, rec["subject"])
        else:
            log.info("Newsletter: SMTP secrets missing — copy is in the run summary and on the site")


def run(force: bool = False) -> bool:
    cfg = settings()
    ncfg, site = cfg.get("newsletter") or {}, cfg["site"]
    base = site["base_url"].rstrip("/")
    if not ncfg.get("enabled"):
        log.info("Newsletter: off (settings.yaml -> newsletter.enabled)")
        return False
    week = now().strftime("%G-W%V")
    state = read_json(STATE, {})
    if state.get("last_week") == week and not force:
        log.info("Newsletter: already created for %s", week)
        return False
    week_recs = _recent(7)
    recs = pick(n=int(ncfg.get("top_n", 8)), min_score=float(ncfg.get("min_score", 8)), recs=week_recs)
    if len(recs) < 3:
        log.info("Newsletter: only %d articles this week, skipping", len(recs))
        return False
    wid = week.lower()
    subject, body = compose_weekly(recs, site, base, wid, intro_for(recs) if ncfg.get("intro", True) else "")
    title = f"The Week in Metabolic Health, {_date_range()}"
    deliver(save_issue(wid, "weekly", ncfg.get("name") or "The Week in Metabolic Health", title, subject, body), ncfg)
    made = [wid]
    if ncfg.get("area_posts", True) and not ncfg.get("area_days"):   # with area_days they go out Mon-Thu instead
        from . import portal
        for a in portal.areas()[0]:
            sel = pick(n=int(ncfg.get("area_top_n", 3)), min_score=float(ncfg.get("area_min_score", 7)),
                       area=a["slug"], recs=week_recs)
            if len(sel) < 2:
                log.info("Area post %s: only %d stories this week, skipped", a["slug"], len(sel))
                continue
            aid = f"{wid}-{a['slug']}"
            s, b = compose_area(a, sel, site, base, aid)
            deliver(save_issue(aid, a["slug"], f"{a['name']} this week", f"{a['name']} this week, {_date_range()}", s, b), ncfg)
            made.append(aid)
    state.update({"last_week": week, "issues": made, "at": now().isoformat(timespec="seconds")})
    write_json(STATE, state)
    log.info("Newsletter %s: %s", week, ", ".join(made))
    return True


# ---------------------------------------------------------------- area newsletters, Monday to Thursday

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _berlin():
    import zoneinfo
    return now().astimezone(zoneinfo.ZoneInfo("Europe/Berlin"))


def roundup_article(area: dict, recs: list[dict], issue_id: str, base: str) -> dict:
    """The area newsletter as a site article (kind "roundup"): it waits in the ready queue with a top
    score, so it goes out at the next publishing slot and is shared on X and LinkedIn like any article."""
    from . import images, process
    from .util import slugify
    label = area.get("newsletter") or area["name"]
    made = now()
    parts = [f"The {len(recs)} {label.lower()} stories worth your time this week, from our "
             f"[{label} newsletter]({base}/newsletter/{issue_id}/)."]
    tags: list[str] = []
    for r in recs:
        via = images.source_label(r)
        parts.append(f"**[{r['headline']}]({base}/news/{r['slug']}/)**")
        parts.append((r.get("dek") or "") + (f" · via {via}" if via else ""))
        tags += [t for t in r.get("tags") or [] if t not in tags]
    parts.append(f"*Get it by email: [subscribe free]({base}/newsletter/). {label} every week, plus "
                 f"The Week in Metabolic Health on Fridays.*")
    lead = recs[0]["headline"]
    return {
        "slug": process._unique_slug(f"{made.date().isoformat()}-{slugify(label + ' this week ' + lead, 60)}"),
        "headline": f"{label} this week: {lead}",
        "seo_title": f"{label} this week, {_date_range()}",
        "dek": f"Our pick of the week's {label.lower()} news: " + "; ".join(r["headline"] for r in recs[1:3])
               if len(recs) > 1 else recs[0].get("dek", ""),
        "body": "\n\n".join(parts),
        "key_quote": "", "tags": tags[:5], "people": [],
        "category": "this-week", "kind": "roundup", "area_slug": area["slug"],
        "score": 9.8,                        # goes out at the next publishing slot
        "created_at": made.isoformat(timespec="seconds"),
        "checker": {"pass": True, "issues": [], "note": "Round-up of our own published articles"},
        "embed": {}, "mentions": [],
        "source": {"id": f"roundup:{issue_id}", "source": "roundup", "url": f"{base}/newsletter/{issue_id}/",
                   "title": f"{label} this week", "author_name": "", "author_handle": "", "author_url": "",
                   "published_at": made.isoformat(timespec="seconds"), "extra": {"feed": "Newsletter"}},
    }


def area_daily(force: bool = False, area_slug: str | None = None) -> bool:
    """Monday to Thursday (settings newsletter.area_days): today's area newsletter (best stories of the
    last 7 days in that area), saved as an issue + editor copy, and as a round-up article on the site."""
    cfg = settings()
    ncfg, site = cfg.get("newsletter") or {}, cfg["site"]
    days = ncfg.get("area_days") or {}
    if not ncfg.get("enabled") or not days:
        return False
    today = WEEKDAYS[_berlin().weekday()]
    slug = area_slug or next((a for a, d in days.items() if d == today), None)
    if not slug:
        log.info("Area newsletter: none due on %s", today)
        return False
    from . import portal, process
    area = next((a for a in portal.areas()[0] if a["slug"] == slug), None)
    if not area:
        log.warning("Area newsletter: unknown area %s", slug)
        return False
    aid = f"{now().strftime('%G-W%V').lower()}-{slug}"
    state = read_json(STATE, {})
    if aid in (state.get("areas_done") or []) and not force:
        log.info("Area newsletter %s: already made", aid)
        return False
    base = site["base_url"].rstrip("/")
    sel = pick(n=int(ncfg.get("area_top_n", 3)), min_score=float(ncfg.get("area_min_score", 7)),
               area=slug, recs=_recent(7))
    if len(sel) < 2:
        log.info("Area newsletter %s: only %d stories this week, skipped", slug, len(sel))
        return False
    label = area.get("newsletter") or area["name"]
    s, b = compose_area(area, sel, site, base, aid)
    deliver(save_issue(aid, slug, f"{label} this week", f"{label} this week, {_date_range()}", s, b), ncfg)
    if ncfg.get("area_articles", True):
        rec = roundup_article(area, sel, aid, base)
        process.save_ready(rec)
        log.info("Area round-up ready for the next slot: %s", rec["headline"])
    state["areas_done"] = ((state.get("areas_done") or []) + [aid])[-20:]
    write_json(STATE, state)
    log.info("Area newsletter %s made (%d stories)", aid, len(sel))
    return True


# ---------------------------------------------------------------- patients & families monthly

def patients_monthly(force: bool = False) -> bool:
    """First Friday of the month: "Living with metabolic conditions" — the month's plain-language summaries."""
    cfg = settings()
    ncfg, site = cfg.get("newsletter") or {}, cfg["site"]
    base = site["base_url"].rstrip("/")
    if not ncfg.get("patients_monthly"):
        return False
    month = now().strftime("%Y-%m")
    state = read_json(STATE, {})
    if not force and (now().day > 7 or state.get("patients_month") == month):
        log.info("Patients monthly: not due (first Friday only; last %s)", state.get("patients_month"))
        return False
    recs = [r for r in _recent(31) if r.get("for_patients") or r.get("kind") == "story"]
    recs.sort(key=lambda r: (r.get("kind") != "story", -float(r.get("score") or 0)))
    out, per = [], {}
    for r in recs:
        if per.get(_author(r), 0) < 2:
            out.append(r)
            per[_author(r)] = per.get(_author(r), 0) + 1
    recs = out[: int(ncfg.get("patients_top_n", 8))]
    if len(recs) < 3:
        log.info("Patients monthly: only %d plain-language stories this month, skipping", len(recs))
        return False
    label = now().strftime("%B %Y")
    pid = f"patients-{month}"
    subject = f"Living with metabolic conditions, {label}: {recs[0]['headline']}"[:150]
    lines = [f"*{label}*", "",
             f"The month's metabolic-health news that matters to patients and families, in plain words.", ""]
    for i, r in enumerate(recs):
        url = _link(base, r, pid)
        if i == 0:
            lines += [f"[![]({base}/cards/{r['slug']}.png)]({url})", ""]
        lines += [f"### [{r['headline']}]({url})", "", r.get("for_patients") or r.get("dek", ""), ""]
    lines += [f"**Looking for people who understand?** Support communities run by diabetes, kidney and liver "
              f"organisations: [{base.replace('https://', '')}/living-with]({base}/living-with/)", "",
              "This email is not medical advice: don't change any treatment without talking to your doctor, "
              "nurse or pharmacist.", ""] + _footer(site, base, pid)
    deliver(save_issue(pid, "patients", "Living with metabolic conditions", f"Living with metabolic conditions, {label}",
                       subject, "\n".join(lines)), ncfg)
    state.update({"patients_month": month})
    write_json(STATE, state)
    return True


# ---------------------------------------------------------------- congress daily

def congress_daily(force: bool = False) -> bool:
    """On each congress day (config/awareness.yaml -> congresses): the day's congress stories."""
    from . import awareness
    cfg = settings()
    ncfg, site = cfg.get("newsletter") or {}, cfg["site"]
    base = site["base_url"].rstrip("/")
    if not (ncfg.get("enabled") and ncfg.get("congress_daily", True)):
        return False
    live = [d for d in awareness.active() if d.get("until") and d.get("is_today")]
    if not live:
        log.info("Congress daily: no congress on today")
        return False
    state = read_json(STATE, {})
    today = now().date().isoformat()
    made = False
    recent = _recent(2)
    for day in live:
        k = f"congress:{day['slug']}:{today}"
        if state.get(k) and not force:
            continue
        since = now() - dt.timedelta(hours=26)
        recs = [r for r in recent if r["date"] >= since and awareness.matches(day, awareness.item_text(r))]
        recs.sort(key=lambda r: -float(r.get("score") or 0))
        if len(recs) < 2:
            log.info("Congress daily %s: only %d stories today, skipped", day["name"], len(recs))
            continue
        n = (now().date() - day["date"]).days + 1
        cid = f"{day['slug']}-{today}"
        subject = f"{day['name']} Daily, day {n}: {recs[0]['headline']}"[:150]
        lines = [f"*{day['name']}{', ' + day['city'] if day.get('city') else ''} · day {n}*", ""]
        for i, r in enumerate(recs[:8]):
            lines += _item(r, base, cid, image=(i == 0))
        lines += _footer(site, base, cid)
        deliver(save_issue(cid, "congress", f"{day['name']} Daily", f"{day['name']} Daily, day {n}", subject, "\n".join(lines)), ncfg)
        state[k] = now().isoformat(timespec="seconds")
        made = True
    write_json(STATE, state)
    return made
