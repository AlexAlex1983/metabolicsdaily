"""Render the static site into ./site (deployed to GitHub Pages)."""
from __future__ import annotations

import html
import json
import shutil
from xml.sax.saxutils import escape

import markdown
from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import awareness, images, portal, source_pics
from .util import POSTS, ROOT, iso, load_yaml, log, now, parse_date, read_json, settings, write_json

OUT = ROOT / "site"
_BASE = {"url": ""}   # set by build(); used by _write to add a canonical link to pages that lack one

CATEGORY_LABELS = {
    "voices": "Voices", "research": "New Paper Alert", "policy": "Policy & Prevention",
    "approvals": "Approvals & Trials", "people": "People", "events": "Events",
    "week-in-review": "Week in Review", "this-week": "This Week",
}
# The Week in Review (every Wednesday, week_review.py) is not news from one area: it gets its own
# "area" so it stays off the area boards, topic hubs and trackers, and lives at /week-in-review/.
REVIEW_AREA = {"slug": "week-in-review", "name": "Week in Review", "long": "The Week in Review",
               "strap": "Every Wednesday: our editor's take on the 3 to 5 stories that mattered most this week",
               "colour": "#E4572E", "deep": "#B83F1C", "ink": "#A63A18", "tint": "#FCEDE7"}


def is_review(p: dict) -> bool:
    return p.get("kind") == "review"


def news_only(posts: list[dict]) -> list[dict]:
    return [p for p in posts if not is_review(p)]


def load_posts() -> list[dict]:
    takedown = set(load_yaml("optout.yaml").get("takedown") or [])
    area_list, digital = portal.areas()
    area_by_slug = {a["slug"]: a for a in portal.sections()}
    life = portal.lifestyle_theme()
    theme_slugs = {t["slug"] for t in portal.themes()}
    hub_by_slug = {h["slug"]: h for h in portal.hubs()}
    posts = []
    for p in POSTS.glob("*.json"):
        rec = read_json(p, {})
        if rec.get("status") != "published" or rec["slug"] in takedown:
            continue
        rec["date"] = parse_date(rec["published_at"])
        rec["html"] = markdown.markdown(html.escape(rec["body"], quote=False))
        rec["category_label"] = CATEGORY_LABELS.get(rec["category"], rec["category"].title())
        rec["has_picture"] = images.custom_image(rec["slug"]) is not None
        rec["picture_credit"] = images.custom_credit(rec["slug"]) if rec["has_picture"] else ""
        rec["source_name"] = images.source_label(rec) if rec.get("kind") not in ("qa", "story", "review", "roundup") else ""
        emb = rec.get("embed") or {}
        rec["x_embed_url"] = emb.get("url") if emb.get("type") == "x" else None
        rec["read_min"] = max(1, round(len(rec["body"].split()) / 200))
        rec["source_type"] = portal.source_type(rec)
        rec["area"] = portal.area_of(rec, area_list, hub_by_slug, digital, life)
        rec["area_info"] = area_by_slug.get(rec["area"], digital)
        # a theme story also shows its condition: "Lifestyle · Kidney"
        rec["condition_info"] = (area_by_slug.get(portal.condition_of(rec, area_list, hub_by_slug))
                                 if rec["area"] in theme_slugs else None)
        if is_review(rec):
            rec["area"], rec["area_info"], rec["category_label"] = REVIEW_AREA["slug"], REVIEW_AREA, "Editor's take"
        posts.append(rec)
    posts.sort(key=lambda r: r["date"], reverse=True)
    return posts


def _write(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.name == "index.html" and _BASE["url"]:
        text = add_canonical(text, path)
    path.write_text(text, encoding="utf-8")


def add_canonical(text: str, path) -> str:
    """Every indexable page gets <link rel="canonical"> pointing at itself, unless its template set one
    (SEO, 10 Dec 2026). noindex pages (search, embeds) are left alone."""
    head_end = text.find("</head>")
    if head_end < 0 or 'rel="canonical"' in text[:head_end] or 'content="noindex' in text[:head_end]:
        return text
    rel = path.parent.relative_to(OUT).as_posix()
    url = _BASE["url"] + "/" + ("" if rel == "." else rel + "/")
    return text[:head_end] + f'<link rel="canonical" href="{html.escape(url)}">\n' + text[head_end:]


def seo_title(p: dict, name: str) -> str:
    """The <title> of an article. Google shows about 60 characters, so long headlines go without the
    site name (Google shows that separately), and new articles carry a shorter writer-made seo_title."""
    t = p.get("seo_title") or p["headline"]
    return f"{t} — {name}" if len(t) <= 44 else t


# search titles and descriptions for section pages (SEO, 10 Dec 2026); the on-page heading stays as it is
CATEGORY_TITLES = {
    "voices": "Expert voices on diabetes, obesity, kidney and liver health",
    "research": "New research in diabetes, obesity, kidney and liver disease",
    "policy": "Metabolic health policy and prevention news",
    "approvals": "Drug approvals and trial results in diabetes, obesity, kidney and liver disease",
    "people": "People in diabetes, obesity, kidney and liver medicine",
    "events": "Metabolic health events and congress news",
    "week-in-review": "The Week in Review: the week's biggest stories in metabolic health",
}
PAGE_DESCRIPTIONS = {
    "voices/": "What clinicians, researchers, patient advocates and health organisations are saying about diabetes, obesity, kidney and liver health, summarised daily with links to the original.",
    "research/": "New studies in diabetes, obesity, chronic kidney disease and liver disease, explained in short articles that link to the journal paper.",
    "policy/": "Health policy, prevention, food policy and public health news on diabetes, obesity, kidney and liver disease.",
    "approvals/": "FDA, EMA and other regulatory decisions, plus clinical trial results, in diabetes, obesity, kidney and liver disease.",
    "people/": "Appointments, awards and people news from diabetes, obesity, nephrology and hepatology.",
    "events/": "News from congresses, meetings and awareness days in diabetes, obesity, kidney and liver health.",
    "week-in-review/": "Every Wednesday, the 3 to 5 stories that mattered most in diabetes, obesity, kidney and liver health, lifestyle & nutrition and AI & digital health, and why they matter.",
    "news/": "Every Metabolics Daily article, newest first: diabetes, obesity, kidney and liver health, lifestyle & nutrition and AI & digital health.",
    "topics/": "Topic pages on diabetes, obesity, kidney and liver disease, GLP-1 drugs, lifestyle and nutrition, children and global health.",
    "directory/": "Organisations and experts featured in Metabolics Daily coverage of diabetes, obesity, kidney and liver health.",
    "trackers/": "Trackers of drug approvals, clinical guidelines, health policies and recruiting trials in metabolic health.",
    "today/": "Today's five most important stories in diabetes, obesity, kidney and liver health.",
    "trials/": "Recruiting clinical trials in diabetes, obesity, kidney and liver disease.",
    "trackers/approvals/": "Tracker of regulatory approvals and pipeline milestones for diabetes, obesity, kidney and liver drugs.",
    "trackers/guidelines/": "Tracker of new clinical guidelines and consensus statements in diabetes, obesity, kidney and liver disease.",
    "about/": "About Metabolics Daily, a daily digest of cardiometabolic health news covering diabetes, obesity, kidney and liver disease.",
    "editorial-policy/": "Metabolics Daily editorial standards: sources, attribution, fact-checking, corrections and AI use.",
    "corrections/": "Corrections and clarifications to Metabolics Daily articles.",
    "opt-out/": "Ask Metabolics Daily to correct or remove an article, quote or picture.",
    "widget/": "Free headlines widget: show the latest diabetes, obesity, kidney or liver news from Metabolics Daily on your website.",
}
ARCHIVE_PER_PAGE = 50


def build() -> int:
    cfg = settings()
    site = cfg["site"]
    base = site["base_url"].rstrip("/")
    _BASE["url"] = base
    posts = load_posts()
    build_id = now().strftime("%Y%m%d%H%M")
    source_pics.backfill(posts)
    for p in posts:   # the publisher's own picture (Techmeme-style) when we have one, else our branded card
        sp = None if p["has_picture"] else source_pics.picture(p["slug"])
        p["source_pic"] = sp
        p["thumb"] = f"source-pics/{sp['file']}" if sp else f"thumbs/{p['slug']}.png?v={build_id}"
        # text description of the main picture (SEO + screen readers, 10 Dec 2026)
        p["hero_alt"] = (f"Picture from {sp.get('credit') or p.get('source_name') or 'the original story'}: {p['headline']}"
                         if sp else f"Illustration: {p['headline']}" if p["has_picture"]
                         else f"{site['name']} {p['category_label']} card: {p['headline']}")

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()
    shutil.copytree(ROOT / "static", OUT / "static")
    if source_pics.PICS.exists():
        shutil.copytree(source_pics.PICS, OUT / "source-pics")
    if (ROOT / "content" / "figures").exists():
        shutil.copytree(ROOT / "content" / "figures", OUT / "figures")
    (OUT / ".nojekyll").write_text("")
    shutil.copy(ROOT / "static" / "favicon.ico", OUT / "favicon.ico")  # search engines look for /favicon.ico
    if site.get("custom_domain"):
        (OUT / "CNAME").write_text(site["custom_domain"] + "\n")

    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=select_autoescape(["html"]))
    env.filters["datefmt"] = lambda d: d.strftime("%d %b %Y, %H:%M UTC") if d else ""
    env.filters["shortdate"] = lambda d: f"{d.day} {d.strftime('%b %Y')}" if d else ""
    env.filters["isodate"] = iso
    ctx = {"site": site, "base": base, "categories": CATEGORY_LABELS, "year": now().year,
           "build_id": build_id, "upcoming_events": upcoming_events()[:4], "all_events": upcoming_events(),
           "today": f"{now().strftime('%A')}, {now().day} {now().strftime('%B %Y')}",
           "awareness_banner": awareness.active(), "newsletter": cfg.get("newsletter") or {},
           "areas": portal.areas()[0], "digital": portal.areas()[1], "themes": portal.themes()}
    t10cfg = cfg.get("top10") or {}
    if t10cfg.get("enabled"):   # monthly Top 10 PDF (lead magnet): banner + /top10/ sign-up page
        from . import top10 as _t10
        ctx["top10"] = dict(t10cfg, latest=_t10.latest())
    else:
        ctx["top10"] = {}

    _write(OUT / "index.html", env.get_template("index.html").render(
        **ctx, root="./", posts=posts[:40], front=front_page(posts),
        title=f"{site['name']}: {site['tagline']}", heading=None))
    # archive: /news/ lists every article (50 a page), so no story drops out of the site's links
    archive_paths = archive_pages(env, ctx, "news", "All stories", posts, site)
    for cat, label in CATEGORY_LABELS.items():
        sel = [p for p in posts if p["category"] == cat]
        _write(OUT / cat / "index.html", env.get_template("index.html").render(
            **ctx, root="../", posts=sel[:60], title=f"{CATEGORY_TITLES.get(cat, label)} — {site['name']}", heading=label,
            active=cat, page_description=PAGE_DESCRIPTIONS.get(f"{cat}/"),
            older=f"{cat}/page/2/" if len(sel) > 60 else None))
        archive_paths += archive_pages(env, ctx, cat, f"{label}: older stories", sel, site, skip=60)
    pics_cfg = cfg.get("pictures") or {}
    lib_index = images.library_index() if pics_cfg.get("library", True) else {}
    lib_state = read_json(images.LIBRARY_STATE, {})
    # assign library pictures oldest-first so the rotation is stable across rebuilds
    lib_pics = {}
    for p in sorted(posts, key=lambda r: r["date"]):
        if not p["has_picture"]:
            try:
                lib_pics[p["slug"]] = images.library_picture(p, lib_state, lib_index, float(pics_cfg.get("library_share", 1.0)))
            except Exception as e:
                log.warning("Library picture failed for %s: %s", p["slug"], e)
    if lib_index:
        write_json(images.LIBRARY_STATE, lib_state)
    import datetime as dt
    featured_window = dt.timedelta(days=14)
    for p in posts:
        try:
            pic = images.custom_image(p["slug"]) or lib_pics.get(p["slug"])
            sp = p.get("source_pic")
            if is_review(p):   # the week's story list, in the area colours
                images.render_review(p, OUT / "cards" / f"{p['slug']}.png")
                images.render_review(p, OUT / "thumbs" / f"{p['slug']}.png")
            elif sp and not pic:   # the publisher's picture is also the share card (LinkedIn, X, link previews)
                # Alex, 9 Dec 2026: the same picture the article page shows, no overlay
                images.render_custom(p, source_pics.PICS / sp["file"], OUT / "cards" / f"{p['slug']}.png",
                                     p["category_label"], variant="thumb")
                images.render(p, OUT / "thumbs" / f"{p['slug']}.png", p["category_label"], variant="thumb")
            elif pic:
                images.render_custom(p, pic, OUT / "cards" / f"{p['slug']}.png", p["category_label"])
                images.render_custom(p, pic, OUT / "thumbs" / f"{p['slug']}.png", p["category_label"], variant="thumb")
            else:
                images.render(p, OUT / "cards" / f"{p['slug']}.png", p["category_label"])
                images.render(p, OUT / "thumbs" / f"{p['slug']}.png", p["category_label"], variant="thumb")
        except Exception as e:  # a broken image must never stop the site build
            log.warning("Card image failed for %s: %s", p["slug"], e)
        if now() - p["date"] <= featured_window:
            try:   # "Featured in Metabolics Daily" version of the card, for the people/orgs we wrote about
                images.render_featured(OUT / "cards" / f"{p['slug']}.png", OUT / "cards" / "featured" / f"{p['slug']}.png")
            except Exception as e:
                log.warning("Featured card failed for %s: %s", p["slug"], e)
        related = [] if is_review(p) else [r for r in news_only(posts) if r is not p and set(r["tags"]) & set(p["tags"])][:4]
        same_cat = [r for r in posts if r is not p and r["area"] == p["area"] and r not in related][:3]   # "More in <area>"
        _write(OUT / "news" / p["slug"] / "index.html", env.get_template("article.html").render(
            **ctx, root="../../", post=p, related=related, more=same_cat,
            latest=[r for r in posts[:9] if r is not p][:8], title=seo_title(p, site["name"]), active=p["area"]))
    page_titles = {"submit-news": "Send us your news", "featured": "Featured in Metabolics Daily",
                   "share-your-story": "Share your story",
                   "newsletter": "The Week in Metabolic Health — newsletter"}
    page_titles["how-we-make-this-digest"] = "How we make this digest"
    for page in ("about", "editorial-policy", "opt-out", "submit-news", "featured", "share-your-story",
                 "how-we-make-this-digest"):
        _write(OUT / page / "index.html", env.get_template(f"{page}.html").render(
            **ctx, root="../", title=f"{page_titles.get(page, page.replace('-', ' ').title())} — {site['name']}",
            page_description=PAGE_DESCRIPTIONS.get(f"{page}/")))
    build_newsletter(env, ctx, site, base, page_titles["newsletter"])

    images.render_badge(OUT / "badges" / "featured-in-metabolicsdaily.png")
    shutil.copy(ROOT / "static" / "featured-badge.svg", OUT / "badges" / "featured-in-metabolicsdaily.svg")

    day_slugs, day_list = [], []
    for day, sel in awareness_pages(news_only(posts)):
        day_slugs.append(day["slug"])
        until = day.get("until")
        when = f"{day['date'].strftime('%A')} {day['date'].day} {day['date'].strftime('%B %Y')}"
        if until:
            when = (f"{day['date'].day} {day['date'].strftime('%B')} to {until.day} "
                    f"{until.strftime('%B %Y')}" + (f" in {day['city']}" if day.get("city") else ""))
        day["when_label"] = (f"{day['date'].day} {day['date'].strftime('%B %Y')}" if not until
                             else f"{day['date'].day}–{until.day} {until.strftime('%B %Y')}")
        upcoming = (until or day["date"]) >= now().date()
        intro = (f"{day['name']} {'runs' if until else 'is on'} {when}" if upcoming
                 else f"{day['name']} {'ran' if until else 'was on'} {when}")
        intro = (intro + (f", led by {day['organiser']}" if day.get("organiser") else "")
                 + f". Our latest coverage{' · ' + day['hashtag'] if day.get('hashtag') else ''}.")
        togo = (day["date"] - now().date()).days
        countdown = ("today" if day["date"] <= now().date() <= (until or day["date"])
                     else (f"in {togo} day{'s' if togo != 1 else ''}" if 0 < togo <= 60 else ""))
        heading = day["name"] if str(day['date'].year) in day["name"] else f"{day['name']} {day['date'].year}"
        page = f"{base}/days/{day['slug']}/"
        kit_text = (f"{heading} — {day['when_label']}" + (f": “{day['theme']}”" if day.get("theme") else "") + ".\n\n"
                    + (f"{day['facts'][0]['figure']} {day['facts'][0]['text']} ({day['facts'][0]['source']}).\n\n" if day.get("facts") else "")
                    + f"News, facts and expert voices in one place: {page}?utm_source=sharekit&utm_campaign={day['slug']}\n\n"
                    + " ".join(h for h in [day.get("hashtag"), "#MetabolicHealth"] if h))
        kit_x = f"{heading}" + (f": “{day['theme']}”" if day.get("theme") else "") + " — news and facts via @" + site.get("x_handle", "MetabolicsDaily")
        if day.get("hashtag"):
            kit_x += f" {day['hashtag']}"
        orgs = coverage_orgs(sel)
        try:
            images.render_day(dict(day, name=heading), OUT / "cards" / "days" / f"{day['slug']}.png")
        except Exception as e:
            log.warning("Day card failed for %s: %s", day["slug"], e)
        _write(OUT / "days" / day["slug"] / "index.html", env.get_template("day.html").render(
            **ctx, root="../../", day=day, posts=sel[:60], title=f"{heading} — {site['name']}", heading=heading,
            intro=intro, when_label=day["when_label"], countdown=countdown, kit_text=kit_text, kit_x=kit_x,
            orgs=orgs, active="days"))
        day_list.append(day)
    day_list.sort(key=lambda d: (d["date"] < now().date() - dt.timedelta(days=7), d["date"]))
    _write(OUT / "days" / "index.html", env.get_template("days.html").render(
        **ctx, root="../", days=day_list, title=f"Awareness days & congresses — {site['name']}", active="days"))

    events = upcoming_events()
    _write(OUT / "calendar" / "index.html", env.get_template("calendar.html").render(
        **ctx, root="../", events=events, months=_by_month(events), title=f"Upcoming events — {site['name']}",
        active="calendar"))
    _write(OUT / "events.ics", ics(events, site, base))

    portal_slugs = build_portal(env, ctx, news_only(posts), site, base, {d["slug"]: d for d in day_list}) + archive_paths
    if ctx["top10"]:
        try:
            eds = _t10.build_files(OUT / "top10")
            _write(OUT / "top10" / "index.html", env.get_template("top10.html").render(
                **ctx, root="../", editions=eds, active="top10", nl_page=True,
                title=f"{t10cfg.get('title', 'Top 10')}: free monthly PDF — {site['name']}"))
            portal_slugs.append("top10/")
        except Exception as e:   # the lead magnet must never stop the site build
            log.warning("Top 10 page failed: %s", e)

    from .reports import build_reports
    reps = build_reports(news_only(posts))
    try:
        from . import tracker_data as _td
        _rows = _td.rows(posts, base)
        for r in reps:
            r["tracker"] = _td.month_rows(_rows, r["key"])
    except Exception as e:
        log.warning("Report tracker rows failed: %s", e)
    for r in reps:
        _write(OUT / "reports" / r["key"] / "index.html", env.get_template("report.html").render(
            **ctx, root="../../", r=r, title=f"{r['title']} — {site['name']}"))
    _write(OUT / "reports" / "index.html", env.get_template("reports.html").render(
        **ctx, root="../", reports=reps, title=f"Monthly reports — {site['name']}"))

    live = {p["slug"] for p in posts}
    for old, new in (load_yaml("optout.yaml").get("redirects") or {}).items():
        if new in live and old not in live:   # taken-down duplicates / renamed slugs -> the live article
            _write(OUT / "news" / old / "index.html", redirect_page(f"{base}/news/{new}/"))
        else:
            log.warning("Redirect %s -> %s skipped (target not live, or old slug still live)", old, new)

    _write(OUT / "rss.xml", rss(posts[:50], site, base))
    _write(OUT / "sitemap.xml", sitemap(posts, base, day_slugs, [r["key"] for r in reps], portal_slugs))
    _write(OUT / "news-sitemap.xml", news_sitemap(posts, site, base))
    _write(OUT / "robots.txt", f"User-agent: *\nAllow: /\n\nSitemap: {base}/sitemap.xml\nSitemap: {base}/news-sitemap.xml\n")
    _write(OUT / "site.webmanifest", json.dumps({
        "name": site["name"], "short_name": site["name"], "description": site.get("description", ""),
        "start_url": "/", "display": "browser", "theme_color": "#5B2A5E", "background_color": "#ffffff",
        "icons": [{"src": f"/static/icons/icon-{s}.png", "sizes": f"{s}x{s}", "type": "image/png"} for s in (192, 512)]}, indent=1))
    log.info("Built site: %d articles -> %s", len(posts), OUT)
    return len(posts)


def build_portal(env, ctx, posts, site, base, days_by_slug) -> list[str]:
    """Topic hubs, voices, trackers, trials, today's top 5, search, caregivers, widget, corrections.
    Returns site paths (relative, with trailing slash) for the sitemap."""
    from . import trials
    name = site["name"]
    paths = []

    def page(path: str, tpl: str, title: str, depth: int, **kw):
        _write(OUT / path / "index.html", env.get_template(tpl).render(
            **ctx, root="../" * depth, title=f"{title} — {name}",
            **{"page_description": PAGE_DESCRIPTIONS.get(f"{path}/"), **kw}))
        paths.append(f"{path}/")

    trial_data = {}
    try:
        trial_data = trials.refresh()
    except Exception as e:
        log.warning("Trials refresh failed: %s", e)
    groups = [g for g in trial_data.get("groups") or [] if g.get("rows")]
    trials_by_hub = {g["slug"]: g["rows"] for g in groups}

    hub_list = portal.hub_pages(posts, days_by_slug)
    for h in hub_list:
        h["trials"] = trials_by_hub.get(h["slug"], [])
        page(f"topics/{h['slug']}", "topic.html", h["name"], 2, hub=h, active="topics")
        _write(OUT / "topics" / h["slug"] / "rss.xml", rss(h["posts"][:30], dict(site, name=f"{name} — {h['name']}"), base))
    page("topics", "topics.html", "Topics", 1, hubs=hub_list, active="topics")
    # the four area sections: /diabetes/, /obesity/, /kidney/, /liver/ + the themes /digital/ and /lifestyle/
    hub_by_slug = {h["slug"]: h for h in hub_list}
    area_list, digital = portal.areas()
    for a in portal.sections():
        own = [p for p in posts if p["area"] == a["slug"]]
        h = hub_by_slug.get(a["slug"]) or {}
        also = [p for p in (h.get("posts") or []) if p["area"] != a["slug"]][:6]
        by_cat = [{"key": k, "label": v, "posts": [p for p in own if p["category"] == k][:4]} for k, v in CATEGORY_LABELS.items()]
        page(a["slug"], "area.html", a.get("long") or a["name"], 1, area=a, hub=h, own=own, also=also,
             by_cat=[c for c in by_cat if c["posts"]], active=a["slug"])
        paths.extend(archive_pages(env, ctx, f"{a['slug']}/all", f"All {(a.get('long') or a['name']).lower()} stories"
                                   if a in area_list else f"All {a.get('long') or a['name']} stories", own, site,
                                   back=(f"{a['slug']}/", a.get("long") or a["name"])))
    # old URLs: "Across metabolism" (/across/) and the AI topic (/topics/ai/) became AI & digital health, 10 Dec 2026
    _write(OUT / "across" / "index.html", redirect_page(f"{base}/{digital['slug']}/"))
    _write(OUT / "topics" / "ai" / "index.html", redirect_page(f"{base}/topics/digital/"))
    # the topic "Food & nutrition policy" (/topics/nutrition/) became Lifestyle & nutrition, January 2027; its feed stays alive
    life_hub = hub_by_slug.get("lifestyle")
    if life_hub and "nutrition" not in hub_by_slug:
        _write(OUT / "topics" / "nutrition" / "index.html", redirect_page(f"{base}/topics/lifestyle/"))
        _write(OUT / "topics" / "nutrition" / "rss.xml",
               rss(life_hub["posts"][:30], dict(site, name=f"{name} — {life_hub['name']}"), base))

    voices = portal.voice_pages(posts)
    for v in voices:
        page(f"directory/{v['slug']}", "voice.html", f"{v['name']} in {name}", 2, v=v, active="directory")
    page("directory", "voices.html", "Directory", 1, voices=voices, active="directory")

    appr = portal.approvals_rows(posts)
    page("trackers/approvals", "approvals.html", "Approvals & pipeline tracker", 2, rows=appr, active="trackers",
         regulators=sorted({r["regulator"] for r in appr if r["regulator"] != "—"}),
         stages=[s for s, _ in portal.STAGES if any(r["stage"] == s for r in appr)] + ["Update"],
         topics=[h["name"] for h in hub_list if any(h["name"] in r["topics"] for r in appr)])
    gl = [{"post": p, "topics": [h["name"] for h in hub_list if p in h["posts"]][:2]} for p in posts if portal.is_guideline(p)]
    page("trackers/guidelines", "guidelines.html", "Guidelines & statements tracker", 2, rows=gl, active="trackers",
         topics=[h["name"] for h in hub_list if any(h["name"] in r["topics"] for r in gl)])
    from . import tracker_data
    trows = tracker_data.rows(posts, base)
    pol = [r for r in trows if r["kind"] in ("policy", "food")]
    page("trackers/policy", "policy.html", "Policy & air-quality tracker", 2, rows=pol, active="trackers",
         kinds=[tracker_data.KIND_LABELS[k] for k in ("policy", "food") if any(r["kind"] == k for r in pol)],
         countries=sorted({r["country"] for r in pol if r["country"]}),
         outcomes=[o for o in tracker_data.OUTCOMES["policy"] if any(r["outcome"] == o for r in pol)])
    tcfg = settings().get("tracker") or {}
    _write(OUT / "data" / "metabolicsdaily-tracker.csv", tracker_data.to_csv(trows))
    _write(OUT / "data" / "metabolicsdaily-tracker.json", tracker_data.to_json(trows, site, base))
    dataset_ld = json.dumps({
        "@context": "https://schema.org", "@type": "Dataset",
        "name": f"{name} metabolic health policy & regulatory tracker",
        "description": "Regulatory decisions, trial readouts, health policies and food policies in diabetes, obesity, "
                       "kidney and liver health reported by Metabolics Daily, one row per fact-checked article.",
        "url": f"{base}/data/", "license": tcfg.get("license_url") or None, "isAccessibleForFree": True,
        "creator": {"@type": "Organization", "name": name, "url": f"{base}/"},
        "dateModified": trows[0]["published"] if trows else None,
        "keywords": ["diabetes", "obesity", "chronic kidney disease", "liver disease", "food policy", "drug approvals", "health policy"],
        "distribution": [{"@type": "DataDownload", "encodingFormat": "text/csv", "contentUrl": f"{base}/data/metabolicsdaily-tracker.csv"},
                         {"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": f"{base}/data/metabolicsdaily-tracker.json"}],
    }, ensure_ascii=False).replace("</", "<\\/")
    page("data", "data.html", "Open data", 1, rows=trows, total=len(trows), active="trackers", dataset_ld=dataset_ld,
         license_name=tcfg.get("license_name", ""), license_url=tcfg.get("license_url", ""),
         counts=[{"label": tracker_data.KIND_LABELS[k], "n": sum(r["kind"] == k for r in trows)} for k in tracker_data.KIND_LABELS])
    page("trials", "trials.html", "Recruiting trials", 1, groups=groups, active="trackers",
         fetched=parse_date(trial_data["fetched_at"]) if trial_data.get("fetched_at") else None)
    page("trackers", "trackers.html", "Trackers", 1, active="trackers", n_approvals=len(appr), n_guidelines=len(gl),
         n_policy=len(pol), n_data=len(trows),
         n_trials=sum(len(g["rows"]) for g in groups))

    top, hours = portal.top_today(posts)
    page("today", "today.html", "Today's top 5", 1, posts=top, hours=hours, active="today")

    _write(OUT / "search.json", json.dumps(portal.search_index(posts, hub_list), ensure_ascii=False, separators=(",", ":")))
    page("search", "search.html", "Search", 1, n=len(posts), active="search")
    paths.remove("search/")   # noindex page

    cg = portal.caregivers()
    if cg.get("sections"):
        page("caregivers", "caregivers.html", "For caregivers", 1, cg=cg, news=portal.caregiver_posts(posts, cg),
             checked=(load_yaml("caregivers.yaml").get("links_checked") or ""), active="caregivers")

    lw = portal.living_with()
    if lw.get("communities"):
        page("living-with", "living-with.html", "Living with a metabolic condition", 1, lw=lw,
             news=portal.plain_posts(posts, int(lw.get("news_limit", 12))), stories=portal.stories(posts),
             checked=(load_yaml("living_with.yaml").get("links_checked") or ""), active="living-with")

    page("corrections", "corrections.html", "Corrections", 1,
         items=load_yaml("corrections.yaml").get("corrections") or [])
    page("widget", "widget.html", "Headlines widget", 1, hubs=hub_list)
    feeds = [("latest", "Latest", posts)] + [(h["slug"], h["name"], h["posts"]) for h in hub_list]
    for slug, label, sel in feeds:
        _write(OUT / "embed" / slug / "index.html", env.get_template("embed.html").render(
            **ctx, posts=sel[:6], label=label, slug=slug))
    return paths


def archive_pages(env, ctx, path: str, heading: str, posts: list[dict], site: dict, skip: int = 0,
                  back: tuple | None = None) -> list[str]:
    """Plain numbered list pages: <path>/ then <path>/page/2/ ... (or only page 2+ when skip > 0, because
    page 1 is a designed section page). Returns site paths for the sitemap."""
    rest, per, out = posts[skip:], ARCHIVE_PER_PAGE, []
    chunks = [rest[i:i + per] for i in range(0, len(rest), per)]
    if not chunks and skip == 0:
        chunks = [[]]
    first = 2 if skip else 1
    last = first + len(chunks) - 1

    def url(n: int) -> str:
        return f"{path}/" if n == 1 else f"{path}/page/{n}/"
    for i, chunk in enumerate(chunks):
        n = first + i
        rel = url(n)
        depth = rel.count("/")
        _write(OUT / rel / "index.html", env.get_template("archive.html").render(
            **ctx, root="../" * depth, posts=chunk, heading=heading, page_no=n, active="archive", last=last,
            prev_url=url(n - 1) if n > 1 else None, next_url=url(n + 1) if n < last else None, back=back,
            title=f"{heading}{f' — page {n}' if n > 1 else ''} — {site['name']}",
            page_description=(PAGE_DESCRIPTIONS.get(rel) if n == 1 else None)
            or f"{heading} from {site['name']}, newest first{f' (page {n})' if n > 1 else ''}."))
        out.append(rel)
    return out


def build_newsletter(env, ctx, site, base, title) -> None:
    """/newsletter/ (sign-up + past issues), one page per issue, and one RSS feed per series with the full
    email (content:encoded) for beehiiv "RSS to Send": /newsletter/weekly.xml, /newsletter/diabetes.xml ..."""
    from .newsletter import load_issues
    issues = load_issues()
    for i in issues:
        d = parse_date(i.get("created_at")) or now()
        i["date"], i["date_label"] = d, f"{d.day} {d.strftime('%B %Y')}"
    _write(OUT / "newsletter" / "index.html", env.get_template("newsletter.html").render(
        **ctx, root="../", nl_page=True, title=f"{title} — {site['name']}",
        issues=[i for i in issues if i.get("series") == "weekly"][:52]))
    for i in issues:
        _write(OUT / "newsletter" / i["id"] / "index.html", env.get_template("newsletter-issue.html").render(
            **ctx, root="../../", issue=dict(i, series=i.get("series_name") or "Newsletter"),
            title=f"{i['title']} — {site['name']}"))
    for series in ["weekly", "patients", "congress"] + [a["slug"] for a in portal.areas()[0]]:
        sel = [i for i in issues if i.get("series") == series][:20]
        name = sel[0].get("series_name") if sel else series.title()
        items = "".join(
            f"<item><title>{escape(i['subject'])}</title><link>{base}/newsletter/{i['id']}/</link>"
            f"<guid isPermaLink=\"true\">{base}/newsletter/{i['id']}/</guid>"
            f"<pubDate>{i['date'].strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>"
            f"<description>{escape(i['title'])}</description>"
            f"<content:encoded><![CDATA[{i['html'].replace(']]>', ']]&gt;')}]]></content:encoded></item>"
            for i in sel)
        _write(OUT / "newsletter" / f"{series}.xml",
               '<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
               f"<channel><title>{escape(site['name'] + ': ' + name)}</title><link>{base}/newsletter/</link>"
               f"<description>{escape(name)}</description><language>en</language>{items}</channel></rss>")


def upcoming_events(months: int = 13) -> list[dict]:
    """Congresses and awareness days from today to about a year ahead (config/awareness.yaml),
    soonest first; one entry per event (the next occurrence)."""
    import datetime as dt
    today = now().date()
    horizon = today + dt.timedelta(days=31 * months)
    area_by_slug = {a["slug"]: a for a in portal.areas()[0]}
    seen, out = set(), []
    for year in (today.year, today.year + 1):
        for d in awareness.all_days(year):
            end = d.get("until") or d["date"]
            if end < today or d["date"] > horizon or d["slug"] in seen:
                continue
            seen.add(d["slug"])
            ev = dict(d)
            ev["kind"] = "congress" if d.get("until") else "day"
            ev["area_info"] = area_by_slug.get(d.get("area") or "")
            ev["is_on"] = d["date"] <= today <= end
            ev["days_to_go"] = (d["date"] - today).days
            if d.get("until"):
                same_month = d["date"].month == d["until"].month
                ev["when"] = (f"{d['date'].day}–{d['until'].day} {d['until'].strftime('%b %Y')}" if same_month else
                              f"{d['date'].day} {d['date'].strftime('%b')} – {d['until'].day} {d['until'].strftime('%b %Y')}")
            else:
                ev["when"] = f"{d['date'].strftime('%a')} {d['date'].day} {d['date'].strftime('%b %Y')}"
            out.append(ev)
    out.sort(key=lambda e: e["date"])
    return out


def _by_month(events: list[dict]) -> list[dict]:
    groups: list[dict] = []
    for e in events:
        label = e["date"].strftime("%B %Y")
        if not groups or groups[-1]["label"] != label:
            groups.append({"label": label, "events": []})
        groups[-1]["events"].append(e)
    return groups


def ics(events: list[dict], site: dict, base: str) -> str:
    """iCalendar feed of the events calendar (subscribe in Google/Apple/Outlook calendars)."""
    import datetime as dt

    def esc(t: str) -> str:
        return str(t).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    stamp = now().strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//{esc(site['name'])}//Events//EN", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{esc(site['name'])} events"]
    for e in events:
        end = (e.get("until") or e["date"]) + dt.timedelta(days=1)
        desc = " · ".join(x for x in [e.get("long_name"), e.get("organiser"), e.get("url")] if x)
        lines += ["BEGIN:VEVENT", f"UID:{e['slug']}-{e['date'].isoformat()}@{site.get('custom_domain') or 'metabolicsdaily'}",
                  f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{e['date'].strftime('%Y%m%d')}",
                  f"DTEND;VALUE=DATE:{end.strftime('%Y%m%d')}", f"SUMMARY:{esc(e['name'])}"]
        if e.get("city"):
            lines.append(f"LOCATION:{esc(e['city'])}")
        if desc:
            lines.append(f"DESCRIPTION:{esc(desc)}")
        lines.append(f"URL:{e.get('url') or base + '/calendar/'}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def redirect_page(url: str) -> str:
    """GitHub Pages can't send 301s; an instant meta refresh + canonical is treated by Google as a permanent redirect."""
    u = html.escape(url)
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Moved</title>'
            f'<link rel="canonical" href="{u}">'
            f'<meta http-equiv="refresh" content="0; url={u}"></head>'
            f'<body><p>This page has moved: <a href="{u}">{u}</a></p></body></html>\n')


def front_page(posts: list[dict]) -> dict:
    """The "four quarters" front page.

    quad = the newest article in each of the four areas (the 2x2 board around the coral sun);
    top = the five best-scored articles of the last 36 hours (the sun); stream = the newest
    articles not on the board; areas = up to 3 more per area; themes = AI & digital health and
    Lifestyle & nutrition (the newest four articles of each, whether or not they are elsewhere on the page).
    """
    import datetime as dt
    import datetime as _d
    review = next((p for p in posts if is_review(p) and now() - p["date"] <= _d.timedelta(days=7)), None)
    posts = news_only(posts)
    area_list = portal.areas()[0]
    quad, shown = [], set()
    for a in area_list:
        p = next((p for p in posts if p["area"] == a["slug"]), None)
        quad.append({"area": a, "post": p})
        if p:
            shown.add(p["slug"])
    recent = [p for p in posts if now() - p["date"] <= dt.timedelta(hours=36)] or posts[:12]
    top = sorted(recent, key=lambda p: -(p.get("score") or 0))[:5]
    stream = [p for p in posts if p["slug"] not in shown][:8]
    sections = []
    for a in area_list:
        sel = [p for p in posts if p["area"] == a["slug"] and p["slug"] not in shown][:3]
        sections.append({"area": a, "posts": sel, "count": sum(1 for p in posts if p["area"] == a["slug"])})
    shown.update(p["slug"] for s_ in sections for p in s_["posts"])
    themes = []
    for t in portal.themes():
        sel = [p for p in posts if p["area"] == t["slug"]]
        themes.append({"area": t, "posts": sel[:4], "count": len(sel)})
    return {"lead": posts[0] if posts else None, "quad": quad, "top": top, "stream": stream, "sections": sections,
            "themes": themes, "review": review}


def rss(posts, site, base) -> str:
    items = "".join(
        f"<item><title>{escape(p['headline'])}</title><link>{base}/news/{p['slug']}/</link>"
        f"<guid isPermaLink=\"true\">{base}/news/{p['slug']}/</guid>"
        f"<pubDate>{p['date'].strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>"
        f"<category>{escape(p['category_label'])}</category>"
        f"<description>{escape(p['dek'])}</description></item>"
        for p in posts)
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            f"<title>{escape(site['name'])}</title><link>{base}/</link>"
            f"<description>{escape(site.get('description') or site['tagline'])}</description><language>en</language>{items}</channel></rss>")


def coverage_orgs(sel: list[dict], limit: int = 16) -> list[str]:
    """Tracked voices (voices.yaml) whose posts/news are in the coverage; never the site's own people
    (settings follow.exclude)."""
    from .featured import source_voice
    skip = {h.lower() for h in (settings().get("follow") or {}).get("exclude") or []}
    out = []
    for p in sel:
        v = source_voice(p)
        if not v or (v.get("x") or "").lower() in skip:
            continue
        if v["name"] not in out:
            out.append(v["name"])
    return out[:limit]


def awareness_pages(posts: list[dict]) -> list[tuple[dict, list[dict]]]:
    """(day, matching posts) for each awareness day / congress: the occurrence that is current or
    next (within a year), else the most recent one that has coverage. One page per slug.

    Coverage = articles about the day published from 14 days before to 7 days after it."""
    import datetime as dt
    today = now().date()
    best: dict = {}
    for year in (today.year - 1, today.year, today.year + 1):
        for day in awareness.all_days(year):
            end = day.get("until") or day["date"]
            lo, hi = day["date"] - dt.timedelta(days=14), end + dt.timedelta(days=7)
            sel = [p for p in posts if lo <= p["date"].date() <= hi and awareness.matches(day, awareness.item_text(p))]
            current = end >= today - dt.timedelta(days=7) and day["date"] <= today + dt.timedelta(days=366)
            if not (current or sel):
                continue
            rank = (0, day["date"]) if current else (1, -day["date"].toordinal())   # nearest upcoming first
            if day["slug"] not in best or rank < best[day["slug"]][0]:
                best[day["slug"]] = (rank, day, sel)
    return [(d, sel) for _, d, sel in sorted(best.values(), key=lambda t: t[0])]


def sitemap(posts, base, day_slugs=(), report_keys=(), extra=()) -> str:
    pages = [(f"{base}/", None)] + [(f"{base}/{c}/", None) for c in CATEGORY_LABELS]
    pages += [(f"{base}/{u}", None) for u in extra]
    pages += [(f"{base}/days/{s}/", None) for s in day_slugs]
    pages += [(f"{base}/days/", None), (f"{base}/reports/", None)] + [(f"{base}/reports/{k}/", None) for k in report_keys]
    pages += [(f"{base}/{pg}/", None) for pg in ("about", "editorial-policy", "opt-out", "submit-news", "newsletter", "featured",
                                                  "share-your-story", "how-we-make-this-digest", "calendar")]
    pages += [(f"{base}/news/{p['slug']}/", p["date"]) for p in posts]
    if posts:
        pages[0] = (pages[0][0], posts[0]["date"])
    body = "".join(f"<url><loc>{u}</loc>" + (f"<lastmod>{iso(d)}</lastmod>" if d else "") + "</url>" for u, d in pages)
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>'


def news_sitemap(posts, site, base) -> str:
    import datetime as dt
    cutoff = now() - dt.timedelta(days=2)
    body = "".join(
        f"<url><loc>{base}/news/{p['slug']}/</loc><news:news><news:publication><news:name>{escape(site['name'])}"
        f"</news:name><news:language>en</news:language></news:publication>"
        f"<news:publication_date>{iso(p['date'])}</news:publication_date><news:title>{escape(p['headline'])}"
        f"</news:title></news:news></url>"
        for p in posts if p["date"] >= cutoff)
    return ('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
            f'xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">{body}</urlset>')
