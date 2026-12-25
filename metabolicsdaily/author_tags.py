"""Find the people behind each article so Metabolics Daily's LinkedIn posts can tag them.

LinkedIn needs a hidden member id (urn:li:person:...) for a person tag. Make's LinkedIn connection
may not look ids up (403 on /rest/vanityUrl, tested 22 Dec 2026), so there are two routes:

* Daily email (always): for articles shared on the page since the last email, look up the first and
  last author (or the people named in a news story) on LinkedIn via Apify, keep only profiles whose
  name AND institution fit, and email them to the editor, who tags each person once in the post.
  linkedin_share.learn_tags() then remembers them for good.
* Zernio (optional, author_tags.zernio_posts): can turn a profile link into an id, but LinkedIn ids
  are specific to each connected app (tested 22 Dec 2026), so its ids work only in posts Zernio sends.
  An article with a new, clearly matched person is therefore posted once through Zernio; the tag
  reader then learns the id that works in Make, and Make tags the person from then on.

This repository and its run logs are public: names, profile links and unconfirmed matches are never
logged or saved. Only confirmed people go to data/linkedin_people.json, with their affiliation.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html as _html
import os
import re
import unicodedata
from urllib.parse import quote

import requests

from .util import DATA, POSTS, load_yaml, log, now, parse_date, read_json, settings, write_json

# The daily job and the pipeline can run at the same time, so each writes only its own files
# (a git conflict could lose the pipeline's "already posted" state).
STATE = DATA / "author_tags.json"            # daily job
AFFILS = DATA / "author_affils.json"         # daily job: {urn: {"affils": [...]}} or {"checked": true}
ZPEOPLE = DATA / "zernio_people.json"       # pipeline: people already tagged through Zernio (ids valid only there)
SISTER = DATA / "author_sister.json"        # daily job: people the sister site can already tag
APPROVED = DATA / "zernio_approved.json"      # one supervised post, see _approved()
AUTO = DATA / "author_tags_auto.json"        # pipeline (Zernio posts)
ACTOR = os.environ.get("APIFY_NAME_ACTOR", "harvestapi~linkedin-profile-search-by-name")
BRAVE = "https://api.search.brave.com/res/v1/web/search"
ZERNIO = "https://zernio.com/api/v1"

_TITLES = {"dr", "prof", "professor", "mr", "mrs", "ms", "mx", "sir", "dame"}
_DEGREES = {"md", "phd", "dsc", "dphil", "pharmd", "bpharm", "mpharm", "msc", "bsc", "mrcp", "frcpc", "facc", "faha", "cde", "rd", "mph", "msc", "mbbs", "mbchb", "frcp", "drph", "mba", "facp", "fccp", "ms", "mha", "rn"}
# words that say nothing about WHICH institution it is
_GENERIC = set("""university universite universitaet universitat universidad universita universidade universitario
universitaria hospital hospitals hospitalier clinic clinics clinical college school faculty institute institut instituto
istituto center centre centro department division section unit group research medical medicine medicina health healthcare
sciences science national international state foundation trust nhs general royal public academic teaching first second
third affiliated people respiratory pulmonary critical care lung chest thoracic endocrinology
endocrine diabetes metabolism metabolic nephrology kidney renal hepatology liver gastroenterology obesity nutrition
cardiology cardiovascular disease diseases internal epidemiology
the of and for de la le du des di da do del der und fuer fur et at in on a an el los las inc ltd llc gmbh
united kingdom states usa america china japan germany france spain italy canada australia india brazil
netherlands sweden denmark norway switzerland austria korea south north east west new""".split())


# --- names and institutions -------------------------------------------------------------------------

def _fold(s: str) -> str:
    s = s.replace("ß", "ss").replace("ø", "o").replace("Ø", "O").replace("ł", "l").replace("Ł", "L")
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def name_parts(full: str) -> list[str]:
    """'Prof. Juan C. Celedón, MD' -> ['juan', 'c', 'celedon']."""
    head = re.sub(r"\b(ph|m|d)\.\s?(d|sc|phil)\b\.?", lambda m: m.group(1) + m.group(2), _fold(full.split(",")[0]))   # Ph.D, M.D
    head = re.sub(r"[(\[|].*$", "", head)          # 'Jane Doe (she/her)', 'Jane Doe | Professor'
    w = re.findall(r"[a-z]+", head.replace("'", "").replace(".", " "))
    while w and w[0] in _TITLES:
        w.pop(0)
    while len(w) > 2 and w[-1] in _DEGREES:
        w.pop()
    return w


def same_name(a: str, b: str) -> bool:
    """Same first and last name; middle names may be missing or shortened, but must not disagree.
    A first name that is only an initial never matches."""
    x, y = name_parts(a), name_parts(b)
    if len(x) < 2 or len(y) < 2 or x[0] != y[0] or x[-1] != y[-1] or len(x[0]) < 2:
        return False
    m, n = sorted((x[1:-1], y[1:-1]), key=len)
    it = iter(n)
    return all(any(p.startswith(q) or q.startswith(p) for q in it) for p in m)


def initials(full: str) -> str:
    """'M Kerr' or 'M. J. Kerr' -> 'm'; '' when the first name is written out."""
    w = [x for x in full.split(",")[0].replace(".", " ").split() if _fold(x) not in _TITLES]
    if len(w) < 2 or not (w[0].isalpha() and w[0].isupper() and len(w[0]) <= 3):
        return ""
    return _fold(w[0])[0]


def initial_name(a: str, b: str) -> bool:
    """'M Kerr' could be 'Mark Kerr' (same surname, the full first name starts with the initial).
    Weak on its own: use only together with a matching institution."""
    i, x, y = initials(a), name_parts(a), name_parts(b)
    return bool(i) and len(x) >= 2 and len(y) >= 2 and x[-1] == y[-1] and len(y[0]) >= 2 and y[0][0] == i


def place_words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", _fold(s)) if len(w) > 2 and w not in _GENERIC}


def same_place(org: str, evidence: str) -> bool:
    """Every telling word of the organisation's name appears in the affiliation (or article) text."""
    w = place_words(org)
    return bool(w) and w <= place_words(evidence)


def affil_overlap(a: str, b: str) -> bool:
    return bool(place_words(a) & place_words(b))


def strong_overlap(affil: str, text: str) -> bool:
    """The institution in the paper shows up in the text: two of its telling words (or its only one)."""
    w = place_words(affil)
    return bool(w) and len(w & place_words(text)) >= min(2, len(w))


def clean_affil(s: str) -> str:
    """Affiliation without e-mail addresses, short enough to keep."""
    s = re.sub(r"(?i)electronic address:?", "", s or "")
    s = re.sub(r"\S+@\S+", "", s)
    return " ".join(s.split()).strip(" .;,")[:220]


# --- who is involved in an article ------------------------------------------------------------------

def paper_authors(rec: dict, fetch: bool = False) -> list[dict]:
    """[{name, affil}] in paper order. Older articles have no list yet: fetch=True asks PubMed again."""
    src = rec.get("source") or {}
    ex = src.get("extra") or {}
    if ex.get("authors"):
        return ex["authors"]
    if fetch and src.get("source") == "pubmed":
        from .sources import pubmed
        pmid = str(src.get("id") or "").split(":")[-1]
        item = pubmed.fetch_one(pmid) if pmid.isdigit() else None
        return ((item or {}).get("extra") or {}).get("authors") or []
    return []


def involved(rec: dict, limit: int = 2, fetch: bool = False, everyone: bool = False) -> list[dict]:
    """People to look up: first and last author of a paper (everyone=True: all authors), else the people a story names.
    [{name, affil, evidence}] — evidence is the text an institution must appear in."""
    authors = paper_authors(rec, fetch)
    if authors:
        picked = authors[:1] + (authors[-1:] if len(authors) > 1 else [])
        if everyone:        # first and last author first, so they win if a limit is reached
            picked += authors[1:-1]
        lead = {id(a) for a in picked[:2]}
        return [{"name": a["name"], "affil": a.get("affil", ""), "evidence": a.get("affil", ""), "lead": id(a) in lead}
                for a in picked][:limit]
    if (rec.get("source") or {}).get("source") == "pubmed":
        return []
    body = " ".join([rec.get("headline", ""), rec.get("dek", ""), rec.get("body", "")])
    return [{"name": p, "affil": "", "evidence": body, "lead": True} for p in rec.get("people") or [] if len(name_parts(p)) > 1][:limit]


# --- LinkedIn search via Apify ----------------------------------------------------------------------

def _s(v) -> str:
    if isinstance(v, dict):
        return str(v.get("name") or v.get("text") or v.get("linkedinText") or "")
    return v if isinstance(v, str) else ""


def _orgs(row: dict) -> list[str]:
    out = []
    for key in ("currentPosition", "currentPositions", "experience"):
        v = row.get(key)
        for e in v if isinstance(v, list) else [v] if isinstance(v, dict) else []:
            if isinstance(e, dict):
                out.append(_s(e.get("companyName")) or _s(e.get("company")))
    return [o for o in dict.fromkeys(out) if o]


def candidate(row: dict) -> dict | None:
    name = " ".join(x for x in (_s(row.get("firstName")), _s(row.get("lastName"))) if x) or _s(row.get("name"))
    url = _s(row.get("linkedinUrl")) or _s(row.get("profileUrl")) or _s(row.get("url"))
    if not name or "linkedin.com/in/" not in url:
        return None
    return {"name": name, "url": url.split("?")[0], "headline": _s(row.get("headline")) or _s(row.get("position")),
            "orgs": _orgs(row)}


def judge(person: dict, rows: list[dict]) -> list[dict]:
    """Profiles whose name and institution both fit the person."""
    out = []
    for c in filter(None, (candidate(r) for r in rows if isinstance(r, dict))):
        if (same_name(person["name"], c["name"]) or initial_name(person["name"], c["name"])) and any(
                same_place(o, person["evidence"]) for o in c["orgs"]):
            if c["url"].lower() not in {o["url"].lower() for o in out}:
                out.append(c)
    return out


def _cfg() -> dict:
    return settings().get("author_tags") or {}


def _budget(state: dict) -> int:
    """Searches left this month (Apify's free credit is shared with reading LinkedIn posts)."""
    month = now().strftime("%Y-%m")
    if state.get("month") != month:
        state["month"], state["searches"] = month, 0
    others = sum(int(s.get("searches", 0)) for s in (read_json(STATE, {}), read_json(AUTO, {}))
                 if s.get("month") == month and s.get("role") != state.get("role"))
    return max(0, int(_cfg().get("max_searches_per_month", 180)) - int(state.get("searches", 0)) - others)


def sister_sync() -> int:
    """Copy the people the sister site (author_tags.sister_repo) can tag. Both sites post through the same Make and
    Zernio connections, so the ids work on both and nobody has to be looked up twice."""
    repo = str(_cfg().get("sister_repo") or "")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return 0
    got = {}
    for name in ("linkedin_people", "author_affils", "zernio_people"):
        try:
            r = requests.get(f"https://raw.githubusercontent.com/{repo}/main/data/{name}.json", timeout=30)
            got[name] = r.json() if r.status_code == 200 else {}
        except (requests.RequestException, ValueError):
            got[name] = {}
    if not isinstance(got["linkedin_people"], dict) or not got["linkedin_people"]:
        return 0        # not reachable: keep the last copy
    people = {u: {"linkedin_name": p["linkedin_name"], "aliases": p.get("aliases") or [],
                  "affils": (p.get("affils") or []) + ((got["author_affils"].get(u) or {}).get("affils") or [])}
              for u, p in got["linkedin_people"].items() if str(u).startswith("urn:li:person:") and p.get("linkedin_name")}
    write_json(SISTER, {"people": people, "zernio": got["zernio_people"]})
    return len(people)


_spend: list = []


def apify_spent() -> float | None:
    """US$ used on Apify in the current billing month (None if unknown)."""
    try:
        r = requests.get("https://api.apify.com/v2/users/me/limits", timeout=30,
                         headers={"Authorization": f"Bearer {os.environ['APIFY_TOKEN']}"})
        r.raise_for_status()
        return float(r.json()["data"]["current"]["monthlyUsageUsd"])
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return None


def _money_left() -> bool:
    """False once the month's Apify spend reaches author_tags.stop_at_usd, so reading LinkedIn posts keeps working."""
    if not _spend or len(_spend) % 5 == 0:
        _spend.append(apify_spent())
    else:
        _spend.append(_spend[-1])
    return _spend[-1] is None or _spend[-1] < float(_cfg().get("stop_at_usd", 4.0))


def search(person: dict, state: dict) -> list[dict] | None:
    """Matching profiles, or None when no search was made (no token, no budget, error).
    With the secret BRAVE_API_KEY the web search is used (free monthly credit), otherwise Apify."""
    if (os.environ.get("BRAVE_API_KEY") or "").strip():
        return brave_search(person, state)
    if not os.environ.get("APIFY_TOKEN") or _budget(state) <= 0 or not _money_left():
        return None
    w = [x for x in person["name"].split(",")[0].split() if _fold(x).strip(".") not in _TITLES]
    if len(w) < 2:
        return []
    state["searches"] = state.get("searches", 0) + 1
    try:
        r = requests.post(f"https://api.apify.com/v2/acts/{ACTOR}/run-sync-get-dataset-items",
                          headers={"Authorization": f"Bearer {os.environ['APIFY_TOKEN']}"},
                          json={"profileScraperMode": "Full", "firstName": w[0], "lastName": w[-1], "strictSearch": True,
                                "maxPages": 1, "maxItems": int(_cfg().get("profiles_per_search", 5))}, timeout=180)
        r.raise_for_status()
        rows = r.json()
    except (requests.RequestException, ValueError) as e:
        log.warning("Author tags: LinkedIn search failed (%s)", getattr(getattr(e, "response", None), "status_code", type(e).__name__))
        return None
    rows = rows if isinstance(rows, list) else []
    log.info("Author tags: search returned %d profile(s), %d with an institution", len(rows),
             sum(bool(c and c["orgs"]) for c in (candidate(x) for x in rows if isinstance(x, dict))))
    return judge(person, rows)


# --- LinkedIn search via Brave's web search (public search results; LinkedIn itself is not touched) --------

def _brave_used(state: dict) -> tuple[int, bool]:
    """(searches made this month by both jobs, paused because the credit ran out)."""
    month = now().strftime("%Y-%m")
    if state.get("brave_month") != month:
        state.update(brave_month=month, brave=0, brave_paused=False)
    others = [s for s in (read_json(STATE, {}), read_json(AUTO, {}))
              if s.get("brave_month") == month and s.get("role") != state.get("role")]
    return (int(state.get("brave", 0)) + sum(int(s.get("brave", 0)) for s in others),
            bool(state.get("brave_paused")) or any(s.get("brave_paused") for s in others))


def _month_part() -> float:
    """Share of the month gone by (0-1), counted in days from the 1st."""
    t = now()
    nxt = (t.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return min(1.0, t.day / (nxt - dt.timedelta(days=1)).day)


def brave_query(person: dict) -> str:
    w = name_parts(person["name"])
    who = f'"{w[-1]}"' if initials(person["name"]) else f'"{w[0]} {w[-1]}"'
    affil = person.get("affil") or ""
    place = " ".join([x for x in dict.fromkeys(re.findall(r"[a-z]+", _fold(affil))) if x in place_words(affil)][:4])
    return " ".join(x for x in (who, place, "site:linkedin.com/in") if x)


def brave_candidate(row: dict) -> dict | None:
    """A search result for a profile: 'Jane Doe - Professor - University of Leeds | LinkedIn'."""
    url = str(row.get("url") or "")
    m = re.match(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/([^/?#]+)", url)
    title = _html.unescape(re.sub(r"<[^>]+>", "", str(row.get("title") or "")))
    if not m or not title:
        return None
    parts = [x.strip() for x in re.split(r"\s+[-–—|·]\s+", title) if x.strip() and x.strip().lower() != "linkedin"]
    if not parts:
        return None
    text = " ".join([title, str(row.get("description") or "")] + [str(x) for x in row.get("extra_snippets") or []])
    return {"name": parts[0], "url": f"https://www.linkedin.com/in/{m.group(1)}/", "headline": " - ".join(parts[1:]),
            "orgs": parts[1:], "text": _html.unescape(re.sub(r"<[^>]+>", "", text))}


def brave_judge(person: dict, rows: list[dict]) -> list[dict]:
    """Profiles whose name fits and whose search result shows the paper's institution
    (for a news story: an organisation in the title that the article also names). Initials need the institution."""
    out = []
    for c in filter(None, (brave_candidate(r) for r in rows if isinstance(r, dict))):
        full, ini = same_name(person["name"], c["name"]), initial_name(person["name"], c["name"])
        if not (full or ini):
            continue
        if person.get("affil"):
            ok = strong_overlap(person["affil"], c["text"])
        else:
            ok = full and any(same_place(o, person["evidence"]) for o in c["orgs"])
        if ok and c["url"].lower() not in {o["url"].lower() for o in out}:
            out.append(c)
    return out


def brave_search(person: dict, state: dict) -> list[dict] | None:
    """Like search(), through Brave. Stops for the month at author_tags.brave_max_per_month or when Brave
    says the credit is used up, so posting simply goes on without new tags."""
    used, paused = _brave_used(state)
    cap = int(_cfg().get("brave_max_per_month", 900))
    if paused or used >= cap:
        return None
    if not person.get("lead", True) and used >= cap * _month_part():
        return None     # other authors only while the month's searches are on pace, so first and last authors never run short
    if len(name_parts(person["name"])) < 2 or (initials(person["name"]) and not place_words(person.get("affil") or "")):
        return []
    state["brave"] = int(state.get("brave", 0)) + 1
    import time
    for attempt in range(2):
        try:
            r = requests.get(BRAVE, params={"q": brave_query(person), "count": 10}, timeout=30,
                             headers={"X-Subscription-Token": os.environ["BRAVE_API_KEY"].strip(), "Accept": "application/json"})
        except requests.RequestException as e:
            log.warning("Author tags: Brave search failed (%s)", type(e).__name__)
            return None
        if r.status_code == 429 and attempt == 0:
            time.sleep(2)       # more than one search a second
            continue
        break
    if r.status_code in (401, 402, 403, 429):
        if r.status_code != 429 or any(w in r.text.lower() for w in ("quota", "credit", "balance")):
            state["brave_paused"] = True        # credit used up (or key refused): no more searches this month
        log.warning("Author tags: Brave search refused (%s), searches paused: %s", r.status_code, bool(state.get("brave_paused")))
        return None
    try:
        r.raise_for_status()
        rows = ((r.json() or {}).get("web") or {}).get("results") or []
    except (requests.RequestException, ValueError, AttributeError) as e:
        log.warning("Author tags: Brave search failed (%s)", getattr(getattr(e, "response", None), "status_code", type(e).__name__))
        return None
    time.sleep(1.1)
    found = brave_judge(person, rows)
    log.info("Author tags: Brave returned %d result(s), %d fitting", len(rows), len(found))
    return found


# --- people already known ---------------------------------------------------------------------------

def _blocked() -> set[str]:
    acfg, opt = settings().get("amplify") or {}, load_yaml("optout.yaml")
    return ({str(x).strip().lower() for x in acfg.get("linkedin_never_tag") or []}
            | {n.lower() for n in opt.get("names") or []}
            | {u.lower().rstrip("/") for u in opt.get("linkedin_urls") or []})


def is_blocked(name: str, url: str = "") -> bool:
    from .linkedin_share import _tag_hash, match_name
    b = _blocked()
    return bool({name.lower(), match_name(name).lower(), url.lower().rstrip("/"), _tag_hash(name), _tag_hash(match_name(name))} & b)


def known(name: str, affil: str = "") -> str:
    """'yes' = will be tagged; 'elsewhere' = same name on file but at another institution; '' = new."""
    from .linkedin_share import learned_voices
    res = ""
    for v in [v for v in load_yaml("voices.yaml").get("voices", []) if v.get("linkedin_person_urn")] + learned_voices():
        if any(same_name(name, n) for n in [v["name"], v.get("linkedin_name", "")] + list(v.get("aliases") or []) if n):
            if fits(v, affil):
                return "yes"
            res = "elsewhere"
        elif any(initial_name(name, n) for n in [v["name"], v.get("linkedin_name", "")] + list(v.get("aliases") or []) if n) \
                and any(strong_overlap(affil, a) for a in v.get("affils") or []):
            return "yes"
    return res


def same_person(name: str, affil: str, other: str, voice: dict) -> bool:
    """A saved person fits an author: same name (no clash of institutions), or initials plus the same institution."""
    return (same_name(name, other) and fits(voice, affil)) or (
        initial_name(name, other) and any(strong_overlap(affil, a) for a in voice.get("affils") or []))


def fits(voice: dict, affil: str) -> bool:
    """False only when both affiliations are known and have nothing in common (a likely namesake)."""
    have = [a for a in voice.get("affils") or [] if place_words(a)]
    return not have or not place_words(affil) or any(affil_overlap(a, affil) for a in have)


def add_affils(recs: list[dict], limit: int = 25) -> int:
    """Give hand-tagged people the affiliation from the paper they were tagged on: the article must
    name them and be published in the 4 days before the tag was learned."""
    from .linkedin_share import PEOPLE_FILE
    people, store = read_json(DATA / PEOPLE_FILE, {}), read_json(AFFILS, {})
    done = 0
    cache: dict[str, list[dict]] = {}
    for urn, p in people.items():
        learned = parse_date(p.get("learned_at"))
        if p.get("affils") or urn in store or not learned:
            continue
        missing = False
        for rec in recs:
            pub = parse_date(rec.get("published_at"))
            if (rec.get("source") or {}).get("source") != "pubmed" or not pub or not (
                    dt.timedelta(0) <= learned - pub <= dt.timedelta(days=4)):
                continue
            if rec["slug"] not in cache:
                if len(cache) >= limit:
                    write_json(AFFILS, store)
                    return done
                cache[rec["slug"]] = paper_authors(rec, fetch=True)
            missing = missing or not cache[rec["slug"]]      # PubMed did not answer: try again tomorrow
            hit = next((a for a in cache[rec["slug"]] if a.get("affil") and same_name(a["name"], p.get("linkedin_name", ""))), None)
            if hit:
                store[urn] = {"affils": [hit["affil"]]}
                done += 1
                break
        else:
            if not missing:
                store[urn] = {"checked": True}
    if store:
        write_json(AFFILS, store)
    return done


# --- optional: first post about a new person via Zernio --------------------------------------------------------------

def _zernio(path: str, **params) -> dict:
    r = requests.get(f"{ZERNIO}{path}", params=params, timeout=60,
                     headers={"Authorization": f"Bearer {os.environ['ZERNIO_API_KEY'].strip()}"})
    r.raise_for_status()
    return r.json()


def zernio_test() -> bool:
    """Log whether the automatic route is usable (no names, ids or profile links in the log)."""
    if not (os.environ.get("ZERNIO_API_KEY") or "").strip():
        log.warning("Zernio test: secret ZERNIO_API_KEY is not set")
        return False
    post_key = (os.environ.get("ZERNIO_POST_KEY") or "").strip()
    if post_key:        # a read only: nothing is posted
        try:
            r = requests.get(f"{ZERNIO}/accounts", timeout=60, headers={"Authorization": f"Bearer {post_key}"})
            log.info("Zernio test: posting key accepted: %s (%s)", r.ok, r.status_code)
        except requests.RequestException as e:
            log.warning("Zernio test: posting key check failed (%s)", type(e).__name__)
    else:
        log.info("Zernio test: secret ZERNIO_POST_KEY is not set")
    if os.environ.get("APIFY_TOKEN"):
        log.info("Zernio test: Apify spend this month $%s", apify_spent())
    try:
        acc = _zernio("/accounts")
    except (requests.RequestException, ValueError) as e:
        log.warning("Zernio test: account list failed (%s)", getattr(getattr(e, "response", None), "status_code", type(e).__name__))
        return False
    rows = acc.get("accounts") or acc.get("data") or [] if isinstance(acc, dict) else acc
    log.info("Zernio test: %d account(s), platforms %s, fields %s", len(rows), sorted({str(a.get("platform")) for a in rows}),
             sorted({k for a in rows for k in a})[:40])
    for v in [v for v in load_yaml("voices.yaml").get("voices", []) if v.get("linkedin_person_urn") and "/in/" in (v.get("linkedin") or "")]:
        for a in [a for a in rows if str(a.get("platform", "")).lower() == "linkedin"]:
            try:
                d = _zernio(f"/accounts/{a.get('_id') or a.get('id')}/linkedin-mentions", url=v["linkedin"])
                log.info("Zernio test: known person: id matches %s, name matches %s, warning %s", d.get("urn") == v["linkedin_person_urn"],
                         d.get("displayName") == v.get("linkedin_name"), bool(d.get("warning")))
            except (requests.RequestException, ValueError) as e:
                r = getattr(e, "response", None)
                code = ""
                try:
                    code = str(r.json().get("code") or "")[:60] if r is not None else ""
                except ValueError:
                    pass
                log.info("Zernio test: known person: lookup failed (%s %s)", getattr(r, "status_code", type(e).__name__), code)
    # no known person with a profile link in voices.yaml: check the lookup itself on a public test profile
    probe = str(_cfg().get("zernio_test_profile") or "")
    aid = next((a.get("_id") or a.get("id") for a in rows if str(a.get("platform", "")).lower() == "linkedin"), None)
    if probe and aid:
        try:
            log.info("Zernio test: lookup works: %s", str(_zernio(f"/accounts/{aid}/linkedin-mentions", url=probe).get("urn") or "").startswith("urn:li:person:"))
        except (requests.RequestException, ValueError) as e:
            log.info("Zernio test: lookup failed (%s)", getattr(getattr(e, "response", None), "status_code", type(e).__name__))
    return True


def _account() -> str | None:
    """Zernio's id for the LinkedIn connection it posts with (one connection serves every page its admin manages;
    publish() names this site's page)."""
    acc = _zernio("/accounts")
    rows = acc.get("accounts") or acc.get("data") or [] if isinstance(acc, dict) else acc
    return next((a.get("_id") or a.get("id") for a in rows if str(a.get("platform", "")).lower() == "linkedin"), None)


def zernio_mention(account: str, url: str, expect: str, author: str = "") -> tuple[str, str] | None:
    """(exact LinkedIn name, Zernio's id) for a profile, or None. Only valid in posts sent by Zernio.
    The profile already fits the author by name and institution, so Zernio's name only has to agree with it
    (titles, degrees and initials allowed); the reason for a miss is logged without names."""
    slug = re.sub(r"^.*/in/", "", url).strip("/")
    d, why = None, ""
    for ref in dict.fromkeys([url, url.rstrip("/"), slug]):      # some profiles answer only to one form
        try:
            d = _zernio(f"/accounts/{account}/linkedin-mentions", url=ref)
            break
        except (requests.RequestException, ValueError) as e:
            why = str(getattr(getattr(e, "response", None), "status_code", "") or type(e).__name__)
            d = None
    if d is None:
        log.info("Author tags: Zernio could not look up the profile (%s)", why)
        return None
    urn, name = str(d.get("urn") or ""), str(d.get("displayName") or "")
    if not urn.startswith("urn:li:person:") or d.get("warning"):
        log.info("Author tags: Zernio gave no person id (warning: %s)", bool(d.get("warning")))
        return None
    if not any(same_name(name, n) or loose_name(n, name) for n in (expect, author) if n):
        log.info("Author tags: Zernio's profile name does not match (%d vs %d words)", len(name_parts(name)), len(name_parts(expect)))
        return None
    return name, urn


def loose_name(author: str, shown: str) -> bool:
    """'Naiyer Shahzad' and 'Dr. Naiyer Shahzad Ph.D' or 'Shahzad Naiyer': same surname and first letter, in any order."""
    x, y = name_parts(author), set(name_parts(shown))
    return len(x) >= 2 and x[-1] in y and len(x[-1]) > 2 and any(w != x[-1] and w[:1] == x[0][:1] for w in y)


def _key(rec: dict, name: str) -> str:
    return hashlib.sha256(f"{rec['slug']}|{_fold(name)}".encode()).hexdigest()[:16]


def _missed(p: dict) -> str:
    """Anonymous mark for 'searched, no sure profile' (this repository is public)."""
    return hashlib.sha256(f"{_fold(p['name'])}|{' '.join(sorted(place_words(p['affil'])))}".encode()).hexdigest()[:16]


def _missed_lately(p: dict, state: dict) -> bool:
    """Searched lately without a sure profile, by this job or the other one (so no name is searched twice)."""
    k = _missed(p)
    d = max(filter(None, (parse_date((s.get("missed") or {}).get(k)) for s in (state, read_json(STATE, {}), read_json(AUTO, {})))),
            default=None)
    return bool(d and now() - d < dt.timedelta(days=float(_cfg().get("search_again_days", 90))))


def _mark_missed(p: dict, state: dict) -> None:
    state["missed"] = dict(list({**(state.get("missed") or {}), _missed(p): now().isoformat(timespec="seconds")}.items())[-3000:])


def remember_zernio(pl: dict) -> None:
    """After the post is out: keep Zernio's ids of the people tagged in it, so they are not searched again."""
    store = read_json(ZPEOPLE, {})
    for name, urn, affil in pl["people"]:
        e = store.setdefault(urn, {"linkedin_name": name, "affils": []})
        if affil and affil not in e["affils"]:
            e["affils"] = (e["affils"] + [affil])[-5:]
    write_json(ZPEOPLE, store)


def plan(rec: dict, url: str, hashtags: list[str], limit: int, state: dict) -> dict | None:
    """The post Zernio should publish because it can tag someone new, or None (then Make posts as usual).
    All authors are looked up. People Make already knows are looked up too, since Zernio needs its own id for
    them; if Zernio could not tag more people than Make, Make posts."""
    from .linkedin_share import learned_voices, linkedin_mentions, plain_text
    people = [p for p in involved(rec, int(_cfg().get("zernio_people_per_article", 20)), fetch=True, everyone=True)
              if not is_blocked(p["name"])]
    fresh = [p for p in people if not known(p["name"], p["affil"])]
    if not [p for p in fresh if _key(rec, p["name"]) not in state.get("tried", []) and not _missed_lately(p, state)]:
        return None
    account = _account()
    if not account:
        return None
    by_make = linkedin_mentions(rec, limit)
    links = [(v, v["linkedin"]) for v in load_yaml("voices.yaml").get("voices", []) + learned_voices()
             if v.get("linkedin_person_urn") and "/in/" in (v.get("linkedin") or "")]
    had = {**(read_json(SISTER, {}).get("zernio") or {}), **read_json(ZPEOPLE, {})}
    new, tags, missed, tagged = [], [], [], []
    for p in people:
        is_new = p in fresh
        link = next((u for v, u in links if not is_new and any(same_person(p["name"], p["affil"], n, v)
                                                                for n in (v["name"], v.get("linkedin_name") or "") if n)), "")
        prof = {"name": p["name"], "url": link, "headline": ""} if link else None
        m = next(((e["linkedin_name"], u) for u, e in had.items() if same_person(p["name"], p["affil"], e["linkedin_name"], e)), None)
        if m:
            prof = {"name": m[0], "url": "", "headline": "tagged before"}
        elif not prof and not _missed_lately(p, state):
            found = search(p, state)
            state["tried"] = (state.get("tried", []) + [_key(rec, p["name"])])[-1000:]
            if found and len(found) == 1 and not is_blocked(found[0]["name"], found[0]["url"]):
                prof = found[0]
            elif found is not None:
                _mark_missed(p, state)
        if prof and not m:
            m = zernio_mention(account, prof["url"], prof["name"], p["name"])
        if m and not is_blocked(m[0]) and m[1] not in {u for _, u in tags}:
            tags.append(m)
            tagged.append((*m, p["affil"]))
            if is_new:
                new.append((*m, prof, p))
        else:
            missed.append(p["name"])
    if not new or len(tags) <= sum(":person:" in m[1] for m in by_make):
        return None
    tags += [(n, u) for n, u, _ in by_make if ":organization:" in u]
    parts = plain_text(rec, url, hashtags).split("\n\n")
    at = next((i for i, x in enumerate(parts) if x.startswith("Read more: ")), len(parts))
    parts.insert(at, "Featuring: " + " ".join(f"@[{n}]({u})" for n, u in tags[:limit]))
    text = "\n\n".join(parts)
    if len(text) > 2900:        # never cut a tag in half
        return None
    return {"account": account, "text": text, "new": new, "missed": missed, "people": tagged}


def publish(pl: dict, image_url: str) -> str:
    """'sent' | 'refused' (certainly not on LinkedIn) | 'unclear' (time-out, still processing)."""
    org = str((settings().get("amplify") or {}).get("linkedin_org_id") or "")
    try:
        r = requests.post(f"{ZERNIO}/posts", timeout=120, headers={"Authorization": f"Bearer {os.environ['ZERNIO_POST_KEY'].strip()}"},
                          json={"content": pl["text"], "publishNow": True, "mediaItems": [{"type": "image", "url": image_url}],
                                "platforms": [{"platform": "linkedin", "accountId": pl["account"],
                                               "platformSpecificData": {"organizationUrn": f"urn:li:organization:{org}"}}]})
    except requests.ConnectTimeout:
        return "refused"
    except requests.RequestException:
        return "unclear"
    if 400 <= r.status_code < 500 and r.status_code not in (408, 409):
        code = ""
        try:
            code = str(r.json().get("code") or "")[:60]
        except (ValueError, AttributeError):
            pass
        log.warning("Zernio refused the post (%s %s)", r.status_code, code)
        return "refused"
    try:
        d = r.json()
        one = ((d.get("post") or d).get("platforms") or [{}])[0]
        status = str(one.get("status") or "").lower()
        if r.ok and status == "published":
            return "sent"
        if r.ok and status == "failed":
            log.warning("Zernio: LinkedIn did not accept the post")
            return "refused"
    except (ValueError, AttributeError, IndexError, TypeError):
        pass
    return "unclear"


def on_page(rec: dict) -> bool | None:
    """Is this article among the page's latest posts? None when the page could not be read."""
    from .linkedin_share import page_posts
    raw = page_posts()
    if not raw or "commentary" not in raw:
        return None
    flat = lambda t: re.sub(r"[^a-z0-9]+", "", _fold(t.replace("\\u2019", "").replace("\\n", " ")))
    return flat(rec["headline"])[:60] in flat(raw)


def _approved(rec: dict, url: str) -> dict | None:
    """A post the editor approved word for word (data/zernio_approved.json), used when that article goes out.
    Only its own link may differ, because a waiting article gets its final address on publication."""
    a = read_json(APPROVED, {})
    if not a.get("text") or a.get("headline") != rec.get("headline"):
        return None
    return {"text": a["text"].replace("{url}", url), "people": a["people"], "new": a["new"]}


def post_new_people(rec: dict, url: str, image_url: str, hashtags: list[str], limit: int) -> str | None:
    """'zernio' = posted there; 'wait' = unclear, look again next run; None = Make should post.
    One post per person is enough: the tag reader then learns the id Make can use."""
    ok = _approved(rec, url)
    if not (_cfg().get("enabled") and (_cfg().get("zernio_posts") or ok or rec.get("zernio_unclear")) and (os.environ.get("ZERNIO_API_KEY") or "").strip()
            and (os.environ.get("ZERNIO_POST_KEY") or "").strip()):
        return None
    if rec.get("zernio_unclear"):
        res = "unclear"
    else:
        state = {**read_json(AUTO, {}), "role": "auto"}
        try:
            pl = {**ok, "account": _account()} if ok else plan(rec, url, hashtags, limit, state)
            if ok and not pl["account"]:
                pl = None
        except Exception as e:      # nothing sent yet, so Make can safely post
            log.warning("Author tags: no Zernio post (%s)", type(e).__name__)
            pl = None
        write_json(AUTO, state)
        if not pl:
            return None
        res = publish(pl, image_url)
        log.info("Author tags: Zernio post with %d new person tag(s): %s", len(pl["new"]), res)
        if res == "sent":
            remember_zernio(pl)
        if res == "unclear":
            import time
            time.sleep(60)
    if res == "unclear":
        seen = on_page(rec)
        rec["zernio_unclear"] = rec.get("zernio_unclear", 0) + 1
        # the page could not be read: never risk a second post, give up after a few runs
        res = "sent" if seen or (seen is None and rec["zernio_unclear"] >= 4) else "wait" if seen is None else "refused"
        if res != "wait":
            rec.pop("zernio_unclear")
    return {"sent": "zernio", "wait": "wait"}.get(res)


# --- one supervised test post ---------------------------------------------------------------------------

def _digest(slug: str, text: str) -> str:
    return hashlib.sha256(f"{slug}|{text}".encode()).hexdigest()[:20]


def _test_plan(rec: dict, cfg_all: dict) -> tuple[dict | None, str]:
    from .amplify import HASHTAGS
    base, acfg = cfg_all["site"]["base_url"].rstrip("/"), cfg_all["amplify"]
    tags = [HASHTAGS[t][1:] for t in rec.get("tags") or [] if t in HASHTAGS][: int(acfg.get("linkedin_hashtags", 3))]
    state = {**read_json(AUTO, {}), "role": "auto", "tried": []}
    pl = plan(rec, f"{base}/news/{rec['slug']}/", tags, int(acfg.get("linkedin_max_mentions", 5)), state)
    write_json(AUTO, {**state, "tried": (read_json(AUTO, {}).get("tried") or [])})
    return pl, f"{base}/cards/{rec['slug']}.png"


def test_prepare(slug: str = "", tries: int = 8) -> bool:
    """Find a paper that was never shared on LinkedIn and has a new author with one clear profile;
    email the exact post to the editor. Nothing is published. The log shows only its approval code."""
    from . import featured
    cfg_all = settings()
    recs = [r for r in (read_json(p, {}) for p in POSTS.glob("*.json")) if r.get("status") == "published"
            and "linkedin" not in (r.get("shared") or {}) and (r.get("source") or {}).get("source") == "pubmed"
            and (parse_date(r.get("published_at")) or now()) < now() - dt.timedelta(hours=40)]
    recs.sort(key=lambda r: r.get("published_at", ""), reverse=True)
    log.info("Zernio test post: %d papers never shared on LinkedIn, Apify spend this month $%s", len(recs), apify_spent())
    if slug:
        recs = [r for r in recs if r["slug"] == slug]
    if not recs:        # everything published is on LinkedIn already: use an article waiting for its slot
        recs = [r for r in (read_json(p, {}) for p in POSTS.glob("*.json")) if r.get("status") == "ready" and (not slug or r["slug"] == slug)]
        recs.sort(key=lambda r: ((r.get("source") or {}).get("source") != "pubmed", r.get("created_at") or ""))
        log.info("Zernio test post: %d article(s) waiting to be published", len(recs))
    for rec in recs[:tries]:
        pl, image = _test_plan(rec, cfg_all)
        if not pl:
            continue
        code = _digest(rec["slug"], pl["text"])
        who = "\n".join(f"- {p['name']} ({p['affil']}) -> {c['name']} | {c['headline']} | {c['url']}" for _, _, c, p in pl["new"])
        body = f"TEST POST FOR APPROVAL. Nothing has been published.\n\nArticle: {rec['slug']}\nCode: {code}\nPicture: {image}\n\nNew people:\n{who}\n\nNo single sure profile:\n{chr(10).join('- ' + n for n in pl['missed']) or '- none'}\n\n===== POST =====\n{pl['text']}\n===== END ====="
        fe = {**(cfg_all.get("featured_email") or {}), "bcc": ""}
        ok = featured.smtp_ready(fe) and featured.send(fe.get("from_address", "editor@metabolicsdaily.com"), "Metabolics Daily: LinkedIn test post for approval",
                                                      body, "<pre style='white-space:pre-wrap'>" + _html.escape(body) + "</pre>", fe)
        log.info("Zernio test post: %s, %d new tag(s), %d without a sure profile, code %s, email sent: %s", rec["slug"], len(pl["new"]), len(pl["missed"]), code, ok)
        log.info("Zernio test post: Apify spend this month now $%s", apify_spent())
        return bool(ok)
    log.info("Zernio test post: no suitable article found")
    return False


def test_send(slug: str, code: str) -> bool:
    """Publish the approved test post, only if it is still word for word what was approved."""
    import time
    from .linkedin_share import image_ready, learn_tags
    path = POSTS / f"{slug}.json"
    rec = read_json(path, {}) if re.fullmatch(r"[0-9a-z-]+", slug) else {}
    if not rec or "linkedin" in (rec.get("shared") or {}):
        log.warning("Zernio test post: article not found or already shared")
        return False
    if not (os.environ.get("ZERNIO_POST_KEY") or "").strip():
        log.warning("Zernio test post: secret ZERNIO_POST_KEY is not set")
        return False
    # A repeated search can return other profiles, so the approved post itself is used when it is on file.
    ok = read_json(DATA / "zernio_approved.json", {})
    if ok.get("slug") == slug and _digest(slug, ok.get("text", "")) == code:
        base = settings()["site"]["base_url"].rstrip("/")
        pl = {"account": _account(), "text": ok["text"], "people": ok["people"], "new": [(n, "", {}, {}) for n in ok["new"]]}
        image = f"{base}/cards/{slug}.png"
    else:
        pl, image = _test_plan(rec, settings())
    if not pl or not pl["account"] or _digest(slug, pl["text"]) != code:
        log.warning("Zernio test post: the text is not the approved one any more, not sent")
        return False
    if not image_ready(image):
        return False
    before = {u for u in read_json(DATA / "linkedin_people.json", {})}
    res = publish(pl, image)
    time.sleep(60)
    seen = on_page(rec)
    log.info("Zernio test post: %s, seen on the page: %s", res, seen)
    if res == "refused":
        return False
    rec.setdefault("shared", {}).update({"linkedin": "zernio", "linkedin_at": now().isoformat(timespec="seconds")})
    write_json(path, rec)
    remember_zernio(pl)
    learn_tags(force=True)
    people = read_json(DATA / "linkedin_people.json", {})
    got = [n for n, _, _, _ in pl["new"] if any(same_name(n, p.get("linkedin_name", "")) for u, p in people.items() if u not in before)]
    log.info("Zernio test post: Make learned %d of %d new people", len(got), len(pl["new"]))
    return True


# --- the daily email --------------------------------------------------------------------------------

def run(force: bool = False) -> bool:
    cfg_all, cfg = settings(), _cfg()
    if not cfg.get("enabled"):
        return False
    state = {**read_json(STATE, {}), "role": "daily"}
    recs = [r for r in (read_json(p, {}) for p in POSTS.glob("*.json")) if r.get("status") == "published"]
    log.info("Author tags: %d people from the sister site", sister_sync())
    log.info("Author tags: affiliation added for %d known people", add_affils(recs))
    since = max(parse_date(state.get("last_at")) or now() - dt.timedelta(hours=26), now() - dt.timedelta(hours=72))
    if force:
        since = now() - dt.timedelta(hours=26)
    shared = [r for r in recs if (parse_date((r.get("shared") or {}).get("linkedin_at")) or since) > since]
    # papers first: their affiliations make the match reliable
    shared.sort(key=lambda r: ((r.get("source") or {}).get("source") != "pubmed", -float(r.get("score") or 0)))
    room = int(cfg.get("max_searches_per_day", 12))
    had = {**(read_json(SISTER, {}).get("zernio") or {}), **read_json(ZPEOPLE, {})}
    blocks, n_found, n_people = [], 0, 0
    for rec in shared:
        rows = []
        for p in involved(rec, int(cfg.get("people_per_article", 2)), fetch=True):
            k = known(p["name"], p["affil"])
            if k == "yes" or is_blocked(p["name"]) or _missed_lately(p, state) or any(
                    same_person(p["name"], p["affil"], e.get("linkedin_name", ""), e) for e in had.values()):
                continue
            found = None
            if room > 0:
                room -= 1
                found = search(p, state)
                if found == [] or (found and len(found) > 1 and p["affil"]):
                    _mark_missed(p, state)
            found = [c for c in found or [] if not is_blocked(c["name"], c["url"])]
            if not found and not p["affil"]:
                continue        # a name from a news story with no fitting profile: nothing useful to say
            rows.append((p, found, k))
            n_people += 1
            n_found += bool(found)
        if rows:
            blocks.append((rec, rows))
    log.info("Author tags: %d article(s) shared, %d new people, %d with a fitting profile, %d searches this month",
             len(shared), n_people, n_found, state.get("brave") or state.get("searches", 0))
    sent = False
    if blocks:
        from . import featured
        fe = {**(cfg_all.get("featured_email") or {}), "bcc": ""}
        if featured.smtp_ready(fe):
            text, html = compose(blocks, cfg_all)
            subject = f"LinkedIn tags: {n_found} author profile{'s' if n_found != 1 else ''} found ({now().strftime('%a %-d %b')})"
            sent = featured.send(cfg.get("to") or fe.get("from_address", "editor@metabolicsdaily.com"), subject, text, html, fe)
            log.info("Author tags: email sent: %s", sent)
        else:
            log.info("Author tags: SMTP secrets missing, no email")
    if sent or not blocks:
        state["last_at"] = now().isoformat(timespec="seconds")
    write_json(STATE, state)
    return sent


def compose(blocks: list, cfg_all: dict) -> tuple[str, str]:
    base = cfg_all["site"]["base_url"].rstrip("/")
    page = f"https://www.linkedin.com/company/{(cfg_all.get('amplify') or {}).get('linkedin_org_id', '')}/admin/page-posts/published/"
    how = ("Open the post on the Metabolics Daily page, choose Edit, type @ and the name, and pick the person from LinkedIn's list. "
           "Use the full name. Once is enough: later articles naming them are tagged automatically.")
    e = _html.escape
    t = [how, f"Page posts: {page}", ""]
    h = [f"<p>{e(how)}</p><p><a href='{e(page)}'>Open the Metabolics Daily page posts</a></p>"]
    for rec, rows in blocks:
        url = f"{base}/news/{rec['slug']}/"
        t += [rec["headline"], url]
        h.append(f"<h3 style='margin:22px 0 6px;font-size:16px'><a href='{e(url)}'>{e(rec['headline'])}</a></h3><ul>")
        for p, found, k in rows:
            t.append(f"- {p['name']}" + (f" ({p['affil']})" if p["affil"] else ""))
            h.append(f"<li><b>{e(p['name'])}</b>" + (f"<br><span style='color:#555'>{e(p['affil'])}</span>" if p["affil"] else ""))
            if k == "elsewhere":
                note = "Someone with this name is on file at another institution, so no automatic tag. Tag by hand if it is the same person."
                t.append(f"    {note}")
                h.append(f"<br>{e(note)}")
            for c in found:
                t.append(f"    Likely: {c['name']} — {c['headline']} — {c['url']}")
                h.append(f"<br>Likely: <a href='{e(c['url'])}'>{e(c['name'])}</a> — {e(c['headline'])}")
            if not found:
                s = f"https://www.linkedin.com/search/results/people/?keywords={quote(p['name'])}"
                t.append(f"    No sure match. Search: {s}")
                h.append(f"<br>No sure match. <a href='{e(s)}'>Search LinkedIn</a>")
            h.append("</li>")
        t.append("")
        h.append("</ul>")
    return "\n".join(t), "<div style='font-family:-apple-system,Segoe UI,Arial,sans-serif;font-size:15px;line-height:1.45'>" + "".join(h) + "</div>"


def week_lookup(slug: str, orgs: str = "") -> bool:
    """Look up the LinkedIn profiles (Zernio ids) of everyone behind the stories a round-up article links to,
    plus the company pages given as comma-separated LinkedIn vanity names (orgs). Same searches and matching
    checks as the pipeline, nothing is published. Names go only to the editor by email (this repo is public)."""
    from . import featured
    rec = {"body": ""} if slug == "-" else read_json(POSTS / f"{slug}.json", {}) if re.fullmatch(r"[0-9a-z-]+", slug or "") else {}
    if not rec:        # slug "-" = organisations only
        log.warning("Week lookup: article not found")
        return False
    account = _account()
    if not account:
        log.warning("Week lookup: no Zernio account")
        return False
    base = settings()["site"]["base_url"].rstrip("/")
    linked = list(dict.fromkeys(re.findall(r"/news/([0-9a-z-]+)/", rec.get("body", ""))))
    state = {**read_json(AUTO, {}), "role": "auto"}
    had = {**(read_json(SISTER, {}).get("zernio") or {}), **read_json(ZPEOPLE, {})}
    lines, found_n, missed_n = [], 0, 0
    for s in linked:
        r = read_json(POSTS / f"{s}.json", {})
        if not r:
            continue
        lines.append(f"\n== {r.get('headline', s)}")
        for p in involved(r, 25, fetch=True, everyone=True):
            if is_blocked(p["name"]):
                continue
            m = next(((e["linkedin_name"], u) for u, e in had.items() if same_person(p["name"], p["affil"], e["linkedin_name"], e)), None)
            how = "tagged before"
            if not m:
                found = None if _missed_lately(p, state) else search(p, state)
                if found and len(found) == 1 and not is_blocked(found[0]["name"], found[0]["url"]):
                    m = zernio_mention(account, found[0]["url"], found[0]["name"], p["name"])
                    how = f"found: {found[0]['url']} | {found[0].get('headline', '')}"
                elif found is not None:
                    _mark_missed(p, state)
                    how = "no single sure profile" if found else "not found"
                else:
                    how = "searched lately without a sure profile" if _missed_lately(p, state) else "search not available (budget)"
            if m:
                found_n += 1
                lines.append(f"TAG  @[{m[0]}]({m[1]})  <- {p['name']} ({p['affil'][:80]}) [{how}]")
            else:
                missed_n += 1
                lines.append(f"MISS {p['name']} ({p['affil'][:80]}) [{how}]")
    write_json(AUTO, state)
    if orgs:
        lines.append("\n== Organisations")
        for o in [x.strip().strip("/") for x in orgs.split(",") if x.strip()]:
            url = f"https://www.linkedin.com/company/{o}/"
            try:
                d = _zernio(f"/accounts/{account}/linkedin-mentions", url=url)
                urn, name = str(d.get("urn") or ""), str(d.get("displayName") or "")
                lines.append(f"{'TAG ' if ':organization:' in urn and not d.get('warning') else 'MISS'} {o}: @[{name}]({urn}) warning={d.get('warning')}")
            except (requests.RequestException, ValueError) as e:
                lines.append(f"MISS {o}: {getattr(getattr(e, 'response', None), 'status_code', '') or type(e).__name__}")
    body = f"WEEK TAG LOOKUP. Nothing has been published.\n\nArticle: {base}/news/{slug}/\nZernio account: {account}\n" + "\n".join(lines)
    fe = {**(settings().get("featured_email") or {}), "bcc": ""}
    ok = featured.smtp_ready(fe) and featured.send(fe.get("from_address", "editor@metabolicsdaily.com"),
                                                   "Metabolics Daily: week tag lookup", body,
                                                   "<pre style='white-space:pre-wrap'>" + _html.escape(body) + "</pre>", fe)
    log.info("Week lookup: %d stories, %d people with a tag, %d without, email sent: %s", len(linked), found_n, missed_n, ok)
    return bool(ok)


def week_post(name: str, slug: str) -> bool:
    """Publish content/social/<name>.txt on the LinkedIn page through Zernio (tags in its @[Name](urn) form,
    Zernio's own ids), with the card picture of article slug. Once only (data/social_posted.json)."""
    from .linkedin_share import image_ready
    path = POSTS.parent / "social" / f"{name}.txt"
    done = read_json(DATA / "social_posted.json", {})
    if not re.fullmatch(r"[0-9a-z-]+", name or "") or not path.exists() or name in done:
        log.warning("Week post: text not found or already posted")
        return False
    account = _account()
    image = f"{settings()['site']['base_url'].rstrip('/')}/cards/{slug}.png"
    if not account or not image_ready(image):
        log.warning("Week post: no Zernio account or picture not live")
        return False
    res = publish({"account": account, "text": path.read_text(encoding="utf-8").strip()}, image)
    log.info("Week post: %s", res)
    if res != "refused":
        done[name] = {"at": now().isoformat(timespec="seconds"), "result": res}
        write_json(DATA / "social_posted.json", done)
    return res == "sent"
