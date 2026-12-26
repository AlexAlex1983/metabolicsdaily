"""Monthly dashboard: newsletter (beehiiv) + site (GoatCounter), for the month that just ended.

  * subscribers: total active, new in the month, by area (sign-up field "Areas"), by role and specialty
  * email: open rate and click rate (posts sent in the month, plus beehiiv's all-time average)
  * sign-ups by source (utm_source from the sign-up: x, linkedin, site, newsletter forwards, referrals...)
  * site: pageviews, visits to /newsletter/, top referrers, clicks from the emails (utm campaigns)

Started by .github/workflows/dashboard.yml (1st of each month, or by hand). Written to the run summary
and emailed to the editor (SMTP_* secrets). Nothing is committed: the repository is public.
`dashboard week` instead emails the editor the visits of the last 7 days (GoatCounter only). The run page and
log of a public repository are public, so that report goes by email alone: no numbers are printed or saved.
Secrets: BEEHIIV_API_KEY + BEEHIIV_PUBLICATION_ID, GOATCOUNTER_TOKEN (GoatCounter -> Settings -> API, read).
"""
from __future__ import annotations

import datetime as dt
import html
import os
from collections import Counter

import requests

from .util import ROOT, log, now, settings

BEEHIIV = "https://api.beehiiv.com/v2"


def month_bounds(month: str | None = None) -> tuple[dt.date, dt.date, str]:
    """(first day, first day of next month, label) — default: the month that just ended."""
    if month:
        y, m = (int(x) for x in month.split("-"))
        start = dt.date(y, m, 1)
    else:
        first = now().date().replace(day=1)
        start = (first - dt.timedelta(days=1)).replace(day=1)
    end = (start + dt.timedelta(days=32)).replace(day=1)
    return start, end, start.strftime("%B %Y")


# ---------------------------------------------------------------- beehiiv

def _bh(path: str, params=None) -> dict:
    r = requests.get(f"{BEEHIIV}/publications/{os.environ['BEEHIIV_PUBLICATION_ID']}{path}", params=params, timeout=60,
                     headers={"Authorization": f"Bearer {os.environ['BEEHIIV_API_KEY']}"})
    r.raise_for_status()
    return r.json()


def _field(sub: dict, name: str):
    for f in sub.get("custom_fields") or []:
        if (f.get("name") or "").strip().lower() == name.lower():
            return f.get("value")
    return None


def source_of(sub: dict, base_host: str) -> str:
    utm = (sub.get("utm_source") or "").strip().lower()
    ref = (sub.get("referring_site") or "").lower()
    if sub.get("referral_code") or utm in ("referral", "referral_program"):
        return "Reader referrals"
    if utm in ("x", "twitter", "t.co") or "t.co/" in ref or "x.com" in ref or "twitter.com" in ref:
        return "X"
    if utm == "linkedin" or "linkedin" in ref or "lnkd.in" in ref:
        return "LinkedIn"
    if utm == "newsletter":
        return "Forwarded email"
    if utm == "invite":
        return "Personal invitations"
    if "recommend" in utm or "boost" in utm or "beehiiv" in utm:
        return "beehiiv recommendations / boosts"
    if utm in ("site", base_host) or base_host in ref:
        return "Website sign-up box"
    if utm:
        return utm
    return "Direct / other"


def beehiiv_numbers(start: dt.date, end: dt.date, base_host: str, dcfg: dict) -> dict:
    pub = _bh("", {"expand[]": "stats"}).get("data") or {}
    stats = pub.get("stats") or {}
    subs, cursor = [], None
    for _ in range(200):   # up to 20,000 subscribers
        params = {"limit": 100, "expand[]": "custom_fields", "status": "active"}
        if cursor:
            params["cursor"] = cursor
        res = _bh("/subscriptions", params)
        subs += res.get("data") or []
        cursor = res.get("next_cursor")
        if not (res.get("has_more") and cursor):
            break
    t0 = dt.datetime.combine(start, dt.time(), dt.timezone.utc).timestamp()
    t1 = dt.datetime.combine(end, dt.time(), dt.timezone.utc).timestamp()
    new = [s for s in subs if t0 <= float(s.get("created") or 0) < t1]
    area_field, role_field = dcfg.get("area_field", "Areas"), dcfg.get("role_field", "Role and specialty")
    by_area: Counter = Counter()
    for s in subs:
        v = _field(s, area_field)
        vals = v if isinstance(v, list) else [x.strip() for x in str(v or "").split(",") if x.strip()]
        for x in vals or ["No area chosen (weekly digest only)"]:
            by_area[x] += 1
    by_role = Counter(str(_field(s, role_field) or "Not answered") for s in subs)
    by_source = Counter(source_of(s, base_host) for s in new)
    posts = []
    try:
        res = _bh("/posts", {"expand[]": "stats", "status": "confirmed", "limit": 50,
                             "order_by": "publish_date", "direction": "desc"})
        for p in res.get("data") or []:
            ts = float(p.get("publish_date") or 0)
            em = ((p.get("stats") or {}).get("email") or {})
            if t0 <= ts < t1 and em.get("recipients"):
                posts.append({"title": p.get("title", ""), "recipients": em.get("recipients", 0),
                              "open_rate": float(em.get("open_rate") or 0), "click_rate": float(em.get("click_rate") or 0)})
    except requests.RequestException as e:
        log.warning("Dashboard: beehiiv post stats unavailable: %s", e)
    sent = sum(p["recipients"] for p in posts)
    wavg = lambda k: (sum(p[k] * p["recipients"] for p in posts) / sent) if sent else None
    return {"active": stats.get("active_subscriptions", len(subs)), "new": len(new), "by_area": by_area,
            "by_role": by_role, "by_source": by_source, "posts": posts, "open_rate": wavg("open_rate"),
            "click_rate": wavg("click_rate"), "open_rate_all": stats.get("average_open_rate"),
            "click_rate_all": stats.get("average_click_rate")}


# ---------------------------------------------------------------- GoatCounter

def _gc(code: str, path: str, start: dt.date, end: dt.date, **params) -> dict:
    r = requests.get(f"https://{code}.goatcounter.com/api/v0{path}", timeout=60,
                     params={"start": start.isoformat(), "end": (end - dt.timedelta(days=1)).isoformat(), **params},
                     headers={"Authorization": f"Bearer {os.environ['GOATCOUNTER_TOKEN']}", "Content-Type": "application/json"})
    r.raise_for_status()
    return r.json()


def site_numbers(code: str, start: dt.date, end: dt.date) -> dict:
    prev_start = (start - dt.timedelta(days=1)).replace(day=1)
    total = _gc(code, "/stats/total", start, end).get("total", 0)
    prev = _gc(code, "/stats/total", prev_start, start).get("total", 0)
    hits = _gc(code, "/stats/hits", start, end, limit=100).get("hits") or []
    nl = sum(h.get("count", 0) for h in hits if (h.get("path") or "").startswith("/newsletter"))
    refs = [(s.get("name") or "(direct)", s.get("count", 0)) for s in _gc(code, "/stats/toprefs", start, end, limit=10).get("stats") or []]
    camps = [(s.get("name") or "", s.get("count", 0)) for s in _gc(code, "/stats/campaigns", start, end, limit=20).get("stats") or []]
    return {"views": total, "views_prev": prev, "newsletter_views": nl, "top_pages": hits[:5], "refs": refs,
            "email_clicks": sum(c for n, c in camps if n.startswith("20") or n.startswith("patients")), "campaigns": camps}


# ---------------------------------------------------------------- report

def _pct(v) -> str:
    if v is None:
        return "–"
    v = float(v)
    return f"{v:.1f}%" if v > 1 else f"{v * 100:.1f}%"   # beehiiv gives percentages; accept fractions too


def compose(label: str, bh: dict | None, gc: dict | None, notes: list[str]) -> str:
    L = [f"# {settings()['site']['name']}: monthly dashboard, {label}", ""]
    if bh:
        L += ["## Newsletter (beehiiv)", "",
              "| | |", "|---|---|",
              f"| Active subscribers | **{bh['active']}** |",
              f"| New this month | {bh['new']} |",
              f"| Open rate (this month's sends) | {_pct(bh['open_rate'])} (all-time {_pct(bh['open_rate_all'])}) |",
              f"| Click rate (this month's sends) | {_pct(bh['click_rate'])} (all-time {_pct(bh['click_rate_all'])}) |", "",
              "### Subscribers by area", "", "| Area | Subscribers |", "|---|---|"]
        L += [f"| {k} | {v} |" for k, v in bh["by_area"].most_common()] + [""]
        L += ["### Sign-ups this month by source", "", "| Source | Sign-ups |", "|---|---|"]
        L += [f"| {k} | {v} |" for k, v in bh["by_source"].most_common()] or ["| (none yet) | 0 |"]
        L += ["", "### Subscribers by role and specialty", "", "| Role and specialty | Subscribers |", "|---|---|"]
        L += [f"| {k} | {v} |" for k, v in bh["by_role"].most_common(15)] + [""]
        if bh["posts"]:
            L += ["### Emails sent", "", "| Email | Recipients | Opens | Clicks |", "|---|---|---|---|"]
            L += [f"| {p['title']} | {p['recipients']} | {_pct(p['open_rate'])} | {_pct(p['click_rate'])} |" for p in bh["posts"]] + [""]
    if gc:
        ch = (f" ({(gc['views'] - gc['views_prev']) / gc['views_prev'] * 100:+.0f}% on the month before)"
              if gc["views_prev"] else "")
        L += ["## Website (GoatCounter)", "", "| | |", "|---|---|",
              f"| Pageviews | **{gc['views']}**{ch} |",
              f"| Views of the newsletter page | {gc['newsletter_views']} |",
              f"| Visits from newsletter links | {gc['email_clicks']} |", "",
              "### Where visitors came from", "", "| Referrer | Visits |", "|---|---|"]
        L += [f"| {n} | {c} |" for n, c in gc["refs"]] + [""]
        L += ["### Most read pages", "", "| Page | Views |", "|---|---|"]
        L += [f"| {h.get('title') or h.get('path')} | {h.get('count', 0)} |" for h in gc["top_pages"]] + [""]
    if notes:
        L += ["## Notes", ""] + [f"- {n}" for n in notes]
    return "\n".join(L)


def run(month: str | None = None) -> str:
    cfg = settings()
    site = cfg["site"]
    dcfg = cfg.get("dashboard") or {}
    start, end, label = month_bounds(month)
    base_host = site["base_url"].split("//", 1)[-1].strip("/")
    notes, bh, gc = [], None, None
    if os.environ.get("BEEHIIV_API_KEY") and os.environ.get("BEEHIIV_PUBLICATION_ID"):
        try:
            bh = beehiiv_numbers(start, end, base_host, dcfg)
        except Exception as e:
            notes.append(f"beehiiv numbers unavailable: {e}")
    else:
        notes.append("beehiiv not connected yet (secrets BEEHIIV_API_KEY and BEEHIIV_PUBLICATION_ID).")
    if site.get("goatcounter") and os.environ.get("GOATCOUNTER_TOKEN"):
        try:
            gc = site_numbers(site["goatcounter"], start, end)
        except Exception as e:
            notes.append(f"GoatCounter numbers unavailable: {e}")
    else:
        notes.append("GoatCounter not connected yet (secret GOATCOUNTER_TOKEN).")
    md = compose(label, bh, gc, notes)
    out = ROOT / "dashboard"
    out.mkdir(exist_ok=True)
    import markdown
    page = ("<!DOCTYPE html><html><head><meta charset='utf-8'><title>" + html.escape(label) + "</title><style>"
            "body{font:15px/1.5 system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px;color:#10242B}"
            "h1,h2{color:#5B2A5E}table{border-collapse:collapse;margin:8px 0 18px}td,th{border-bottom:1px solid #ddd;"
            "padding:5px 14px 5px 0;text-align:left}</style></head><body>"
            + markdown.markdown(md, extensions=["tables"]) + "</body></html>")
    (out / f"dashboard-{start:%Y-%m}.html").write_text(page, encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(md + "\n")
    from . import featured
    fe = cfg.get("featured_email") or {}
    if featured.smtp_ready(fe):
        to = dcfg.get("to") or fe.get("from_address") or "editor@metabolicsdaily.com"
        featured.send(to, f"{site['name']} dashboard, {label}", md, page, dict(fe, bcc=""))
        log.info("Dashboard emailed to %s", to)
    log.info("Dashboard %s done", label)
    return md


# ---------------------------------------------------------------- last 7 days, by email only

def week_numbers(code: str, end: dt.datetime) -> dict:
    """Visits in the 7 x 24 hours up to `end` (UTC, whole hour), and in the 7 days before that."""
    def get(path: str, a: dt.datetime, b: dt.datetime, **params) -> dict:
        r = requests.get(f"https://{code}.goatcounter.com/api/v0{path}", timeout=60,
                         params={"start": a.strftime("%Y-%m-%dT%H:00:00Z"), "end": b.strftime("%Y-%m-%dT%H:00:00Z"), **params},
                         headers={"Authorization": f"Bearer {os.environ['GOATCOUNTER_TOKEN']}", "Content-Type": "application/json"})
        r.raise_for_status()
        return r.json()
    start, before = end - dt.timedelta(days=7), end - dt.timedelta(days=14)
    total = get("/stats/total", start, end)
    return {"start": start, "end": end, "visits": total.get("total", 0),
            "visits_prev": get("/stats/total", before, start).get("total", 0),
            "days": [(d.get("day", ""), d.get("daily", 0)) for d in total.get("stats") or []],
            "pages": [(h.get("title") or h.get("path") or "", h.get("count", 0))
                      for h in get("/stats/hits", start, end, limit=10).get("hits") or []],
            "refs": [(s.get("name") or "(direct)", s.get("count", 0))
                     for s in get("/stats/toprefs", start, end, limit=10).get("stats") or []]}


def compose_week(w: dict) -> str:
    L = [f"# Website visits, {w['start']:%d %b %H:%M} to {w['end']:%d %b %Y %H:%M} UTC", "",
         f"Visits: **{w['visits']}** (the 7 days before: {w['visits_prev']})", ""]
    for title, col, rows in (("By day", "Day", w["days"]), ("Where visitors came from", "Referrer", w["refs"]),
                             ("Most read pages", "Page", w["pages"])):
        L += [f"## {title}", "", f"| {col} | Visits |", "|---|---|"]
        L += [f"| {str(n).replace('|', '/')} | {c} |" for n, c in rows] + [""]
    return "\n".join(L)


def run_week() -> bool:
    """Email the editor the last 7 days of visits. Returns False (with the reason in the log) if it could not."""
    import markdown
    from . import featured
    cfg = settings()
    site, fe = cfg["site"], cfg.get("featured_email") or {}
    if not (site.get("goatcounter") and os.environ.get("GOATCOUNTER_TOKEN")):
        log.error("Weekly visits: GoatCounter not connected (secret GOATCOUNTER_TOKEN is missing)")
        return False
    if not featured.smtp_ready(fe):
        log.error("Weekly visits: SMTP_USER / SMTP_PASSWORD secrets missing")
        return False
    end = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    try:
        w = week_numbers(site["goatcounter"], end)
    except requests.RequestException as e:
        status = getattr(e.response, "status_code", None)
        log.error("Weekly visits: GoatCounter request failed (%s)", status or type(e).__name__)
        return False
    md = compose_week(w)
    to = (cfg.get("dashboard") or {}).get("to") or fe.get("from_address") or "editor@metabolicsdaily.com"
    ok = featured.send(to, f"{site['name']}: website visits, last 7 days", md,
                       markdown.markdown(md, extensions=["tables"]), dict(fe, bcc=""))
    log.info("Weekly visits emailed: %s", ok)
    return ok
