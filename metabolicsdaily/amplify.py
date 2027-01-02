"""Share new articles on X and Telegram (LinkedIn runs after deploy: linkedin_share.run), and send a run report to your private Telegram chat.

X posting uses OAuth 2.0 user context (x_oauth2.py: X_CLIENT_ID, X_TOKEN_KEY, X_REFRESH_TOKEN), or the
older OAuth 1.0a keys X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_SECRET (apps made before Dec 2026). Telegram: TELEGRAM_BOT_TOKEN, TELEGRAM_CHANNEL (e.g. @metabolicsdaily),
TELEGRAM_ADMIN_CHAT_ID (your user id, for reports).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import os
import secrets
import time
import urllib.parse

import requests

from .util import DATA, POSTS, log, read_json, settings, write_json

AMPLIFY_QUEUE = DATA / "amplify_queue.json"
HELD = DATA / "held.json"
TWEET_URL = "https://api.x.com/2/tweets"


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _oauth1_header(method: str, url: str) -> str:
    q = urllib.parse.quote
    params = {
        "oauth_consumer_key": _env("X_API_KEY"),
        "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_token": _env("X_ACCESS_TOKEN"),
        "oauth_version": "1.0",
    }
    base_params = "&".join(f"{q(k, safe='')}={q(v, safe='')}" for k, v in sorted(params.items()))
    base = "&".join([method.upper(), q(url, safe=""), q(base_params, safe="")])
    key = f"{q(_env("X_API_SECRET"), safe='')}&{q(_env("X_ACCESS_SECRET"), safe='')}"
    sig = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    params["oauth_signature"] = sig
    return "OAuth " + ", ".join(f'{q(k, safe="")}="{q(v, safe="")}"' for k, v in sorted(params.items()))


HASHTAGS = {
    "diabetes": "#Diabetes", "type-1": "#T1D", "type-2": "#T2D", "obesity": "#Obesity", "glp-1": "#GLP1",
    "kidney": "#KidneyHealth", "ckd": "#CKD", "dialysis": "#Dialysis", "transplant": "#Transplant",
    "liver": "#LiverHealth", "masld": "#MASLD", "cirrhosis": "#Cirrhosis", "hepatitis": "#Hepatitis",
    "liver-cancer": "#LiverCancer", "cardiometabolic": "#Cardiometabolic", "nutrition": "#Nutrition",
    "food-policy": "#FoodPolicy", "technology": "#DiabetesTech", "screening": "#Screening", "ai": "#AIinHealth", "digital-health": "#DigitalHealth", "lifestyle": "#LifestyleMedicine",
    "who": "#WHO", "guidelines": "#Guidelines", "global-health": "#GlobalHealth", "ncds": "#NCDs",
    "paediatrics": "#Paediatrics", "primary-care": "#PrimaryCare",
}


def mentions_for(rec: dict, cfg: dict, site: dict) -> list[str]:
    """Accounts to tag: the source author, accounts they tagged, and followed voices named in the article."""
    import re
    from .util import load_yaml
    if not cfg.get("x_mention_authors"):
        return []
    own = (site.get("x_handle") or "").lower()
    blocked = {h.lower().lstrip("@") for h in (load_yaml("optout.yaml").get("x_handles") or [])}
    out: list[str] = []

    def add(h):
        h = (h or "").lstrip("@")
        if h and h.lower() not in blocked and h.lower() != own and h.lower() not in {x.lower() for x in out}:
            out.append(h)

    src = rec.get("source") or {}
    if src.get("source") == "x":
        add(src.get("author_handle"))
    for h in rec.get("mentions") or []:
        add(h)
    text = " ".join([rec.get("headline", ""), rec.get("body", ""), " ".join(rec.get("people") or [])])
    for v in load_yaml("voices.yaml").get("voices", []):
        if not v.get("x"):
            continue
        for name in [v.get("name", "")] + list(v.get("aliases") or []):
            if name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text):
                add(v["x"])
                break
    return out[: int(cfg.get("x_max_mentions", 3))]


def x_text(rec: dict, url: str, cfg: dict, site: dict | None = None) -> str:
    """Headline, tags, hashtags and link, fitted to 280 characters (links count as 23).
    With amplify.x_links false: no article link and no sign-up line (X charges far more for posts with a URL)."""
    site = site or {}
    with_links = cfg.get("x_links", True)
    tags = " ".join(f"@{h}" for h in mentions_for(rec, cfg, site))
    from .awareness import hashtags_for
    hashtags = hashtags_for(rec)[:1]   # awareness day hashtag first (e.g. #WorldDiabetesDay)
    for t in rec.get("tags") or []:
        if t in HASHTAGS and HASHTAGS[t] not in hashtags:
            hashtags.append(HASHTAGS[t])
    hashtags = hashtags[: int(cfg.get("x_hashtags", 2))]
    if rec.get("kind") == "review" and not with_links:   # The Week in Review: numbered story list
        from .week_review import x_text as review_x_text
        return review_x_text(rec, [tags] + hashtags if tags else hashtags)

    from .util import signup_line
    signup = signup_line("x") if with_links else ""   # "Free weekly digest: <link>"; the article link stays last (it makes the card)

    def compose(head, hs):
        parts = [head]
        if tags:
            parts.append(tags)
        if hs:
            parts.append(" ".join(hs))
        text = "\n\n".join(parts) + "\n\n"
        if signup:   # X counts every link as 23 characters
            label, link = signup.split("https://", 1)
            return text + label + "x" * 23 + "\n\n", text + signup + "\n\n" + url
        return text, text + url

    if not with_links:
        head = rec["headline"]
        while True:
            parts = [head] + ([tags] if tags else []) + ([" ".join(hashtags)] if hashtags else [])
            text = "\n\n".join(parts)
            if len(text) <= 280:
                return text
            if hashtags:
                hashtags = hashtags[:-1]
                continue
            head = head[: max(20, len(head) - (len(text) - 280) - 1)].rstrip() + "…"

    head = rec["headline"]
    while True:
        prefix, full = compose(head, hashtags)
        if len(prefix) + 23 <= 280:
            return full
        if hashtags:
            hashtags = hashtags[:-1]
            continue
        if signup:      # never cut the headline for the sign-up line: drop the line instead
            signup = ""
            continue
        head = head[: max(20, len(head) - (len(prefix) + 23 - 280) - 1)].rstrip() + "…"


def x_configured() -> bool:
    from . import x_oauth2
    return x_oauth2.configured() or all(os.environ.get(k) for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"))


def _x_auth() -> str | None:
    """OAuth 2.0 user token (X_CLIENT_ID + X_TOKEN_KEY + refresh token) if set up, else OAuth 1.0a keys."""
    from . import x_oauth2
    if x_oauth2.configured():
        return x_oauth2.auth_header()
    if all(os.environ.get(k) for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")):
        return _oauth1_header("POST", TWEET_URL)
    return None


def post_x(rec: dict, url: str, cfg: dict) -> str | None:
    if not x_configured():
        log.info("X posting: credentials missing, skipping")
        return None
    body = {"text": x_text(rec, url, cfg, settings()["site"])}
    if cfg["x_quote_source_tweet"] and rec["embed"].get("type") == "x" and rec["embed"].get("tweet_id"):
        body["quote_tweet_id"] = rec["embed"]["tweet_id"]
    auth = _x_auth()
    if not auth:
        return None
    r = requests.post(TWEET_URL, json=body, headers={"Authorization": auth}, timeout=30)
    if r.status_code == 402:
        log.error("X posting: 402 — credits exhausted")
        return None
    if r.status_code >= 400 and "quote_tweet_id" in body:
        body.pop("quote_tweet_id")  # quoted post may be protected/deleted — retry as a plain post
        r = requests.post(TWEET_URL, json=body, headers={"Authorization": _x_auth() or ""}, timeout=30)
    if r.status_code >= 400:
        detail = " ".join(r.text.split())[:400]
        hint = (" — check that the Access Token/Secret were generated AFTER setting the app to Read and write, "
                "and that the X_* secrets come from the @MetabolicsDaily app (OAuth 2.0: re-authorise if the token was revoked)") if r.status_code in (401, 403) else ""
        log.warning("X posting failed: %s %s%s", r.status_code, detail, hint)
        return None
    return r.json().get("data", {}).get("id")


def tg_send(chat: str, text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token or not chat:
        return False
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json={
        "chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": False}, timeout=30)
    if r.status_code >= 400:
        log.warning("Telegram send failed: %s", r.text[:200])
    return r.ok


def write_github_summary(done: list, stats: dict | None, base: str) -> None:
    """Run report shown on the GitHub Actions run page (Summary)."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    held = read_json(HELD, [])
    lines = ["## Metabolics Daily run report", ""]
    if stats:
        lines.append(f"Triaged **{stats.get('triaged', 0)}** · candidates **{stats.get('candidates', 0)}** · "
                     f"published **{stats.get('published', 0)}** · held **{stats.get('held', 0)}**")
        lines.append("")
    if done:
        lines.append("### Published")
        for slug in done:
            rec = read_json(POSTS / f"{slug}.json", None)
            if rec:
                lines.append(f"- [{rec['headline']}]({base}/news/{slug}/)")
        lines.append("")
    if held:
        lines.append("### Held for review")
        lines.append("Release: Actions → Pipeline → Run workflow → `release` + slug. Drop: `discard` + slug.")
        lines.append("")
        for h in held:
            issues = "; ".join(h["checker"]["issues"]) or "awaiting review"
            lines.append(f"- **{h['headline']}**  \n  slug: `{h['slug']}` — {issues}")
    sug = sorted(read_json(DATA / "suggested_voices.json", {}).values(), key=lambda e: (-e["hits"], -e.get("followers", 0)))
    if sug:
        lines += ["", "### Suggested voices (high-scoring posts, not yet followed)",
                  "Add the ones you trust to `config/voices.yaml`.", ""]
        for e in sug[:10]:
            lines.append(f"- **{e.get('name')}** @{e['handle']} — {e['hits']} strong post(s), "
                         f"{e.get('followers', 0):,} followers — {e.get('bio', '')} ([example]({e['example']}))")
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def run(stats: dict | None = None) -> None:
    cfg = settings()
    acfg, base = cfg["amplify"], cfg["site"]["base_url"].rstrip("/")
    queue = read_json(AMPLIFY_QUEUE, [])
    done = []
    # X pay-per-use: a post with a link costs about $0.20, so cap posts over any 24 hours.
    x_cap = int(acfg.get("x_max_per_day", 0) or 0)   # 0 = no cap
    x_24h = 0
    if x_cap:
        import datetime as dt
        from .util import now, parse_date
        day_ago = now() - dt.timedelta(hours=24)
        for p in POSTS.glob("*.json"):
            at = parse_date(((read_json(p, {}) or {}).get("shared") or {}).get("x_at"))
            if at and at > day_ago:
                x_24h += 1
    for slug in queue:
        path = POSTS / f"{slug}.json"
        rec = read_json(path, None)
        if not rec:
            done.append(slug)
            continue
        url = f"{base}/news/{slug}/"
        shared = rec.setdefault("shared", {})
        retry = False
        if acfg["x_post"] and "x" not in shared and x_cap and x_24h >= x_cap:
            log.info("X: daily cap of %d reached, %s is not posted on X", x_cap, slug)
        elif acfg["x_post"] and "x" not in shared:
            tid = post_x(rec, url, acfg)
            if tid:
                shared["x"] = tid
                from .util import now as _now
                shared["x_at"] = _now().isoformat(timespec="seconds")
                x_24h += 1
            elif x_configured():
                attempts = rec.get("x_attempts", 0) + 1
                rec["x_attempts"] = attempts
                retry = attempts < 4  # try again on the next runs, then give up
        channel = os.environ.get("TELEGRAM_CHANNEL") or cfg["site"].get("telegram_channel")
        if acfg["telegram_post"] and "telegram" not in shared and channel:
            msg = f"<b>{html.escape(rec['headline'])}</b>\n\n{html.escape(rec['dek'])}\n\n{url}"
            if tg_send(channel, msg):
                shared["telegram"] = True
        write_json(path, rec)
        if not retry:
            done.append(slug)
    write_json(AMPLIFY_QUEUE, [s for s in queue if s not in done])

    write_github_summary(done, stats, base)

    if acfg["telegram_admin_report"] and os.environ.get("TELEGRAM_ADMIN_CHAT_ID"):
        held = read_json(HELD, [])
        lines = ["<b>Metabolics Daily — run report</b>"]
        if stats:
            lines.append(f"Triaged {stats.get('triaged', 0)} · candidates {stats.get('candidates', 0)} · "
                         f"published {stats.get('published', 0)} · held {stats.get('held', 0)}")
        for slug in done:
            rec = read_json(POSTS / f"{slug}.json", None)
            if rec:
                lines.append(f"✅ <a href=\"{base}/news/{slug}/\">{html.escape(rec['headline'])}</a>")
        for h in held[-10:]:
            issues = "; ".join(h["checker"]["issues"])[:200] or "awaiting review"
            lines.append(f"⏸ {html.escape(h['headline'])}\n   <code>{h['slug']}</code> — {html.escape(issues)}")
        if held:
            lines.append("Release a held article: Actions → Pipeline → Run workflow → release = slug")
        if len(lines) > 1 and (done or held or stats):
            tg_send(os.environ["TELEGRAM_ADMIN_CHAT_ID"], "\n".join(lines)[:4000])


def x_thread(name: str) -> bool:
    """Post content/social/<name>.x.txt on X as a chain (posts separated by a line '---'). Once only."""
    import re
    from .util import now
    path = POSTS.parent / "social" / f"{name}.x.txt"
    done = read_json(DATA / "social_posted.json", {})
    key = f"{name}.x"
    if not re.fullmatch(r"[0-9a-z-]+", name or "") or not path.exists() or key in done or not x_configured():
        log.warning("X thread: text not found, already posted, or X not set up")
        return False
    posts = [p.strip() for p in path.read_text(encoding="utf-8").split("\n---\n") if p.strip()]
    if any(len(p) > 280 for p in posts):
        log.warning("X thread: a post is longer than 280 characters")
        return False
    ids, reply_to = [], None
    for p in posts:
        body = {"text": p, **({"reply": {"in_reply_to_tweet_id": reply_to}} if reply_to else {})}
        r = requests.post(TWEET_URL, json=body, headers={"Authorization": _x_auth() or ""}, timeout=30)
        if r.status_code >= 400:
            log.warning("X thread: post %d failed: %s %s", len(ids) + 1, r.status_code, " ".join(r.text.split())[:300])
            break
        reply_to = r.json().get("data", {}).get("id")
        ids.append(reply_to)
    if ids:
        done[key] = {"at": now().isoformat(timespec="seconds"), "ids": ids}
        write_json(DATA / "social_posted.json", done)
    log.info("X thread: %d of %d posts sent, first id %s", len(ids), len(posts), ids[0] if ids else "-")
    return len(ids) == len(posts)
