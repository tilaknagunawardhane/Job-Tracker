"""Job Radar: collects entry-level Software Engineering and DevOps roles for Sri Lanka
and remote roles open to Sri Lanka, from many sources, into site/jobs.json.

Run:  python -I job_radar.py
Output:
  site/jobs.json      the list the page loads
  data/seen.json      first-seen dates, so new roles can be flagged
  data/itpro_cache.json  cached itpro.lk detail pages (only new ones are fetched)
Input: data/companies.json, the company websites to check (built by find_companies.py)
"""
import concurrent.futures as cf
import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SITE = ROOT / "site"
DATA = ROOT / "data"
SITE.mkdir(exist_ok=True)
DATA.mkdir(exist_ok=True)

UA = {"User-Agent": "Mozilla/5.0 (personal job-radar script)"}
NOW = datetime.now(timezone.utc)
TODAY = NOW.date().isoformat()
MAX_AGE_DAYS = 60  # ignore postings older than this
LOG = []


def log(msg):
    LOG.append(msg)
    print(msg, flush=True)


def fetch(url, as_json=False, timeout=30):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
            body = r.read().decode("utf-8", "ignore")
        return json.loads(body) if as_json else body
    except Exception as e:  # noqa: BLE001
        return None


def text_of(s):
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s or "", flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


# ---------------------------------------------------------------- classification
SENIOR = re.compile(r"\b(senior|sr\.?|lead|principal|staff|architect|manager|head of|director|vp|chief)\b", re.I)
ENTRY_WORD = re.compile(r"\bassociate\b(?! (director|manager|architect|lead|principal|tech|technical|vice|partner|consultant|product))|junior|jr\.?\b|graduate|grad\b|entry|intern|trainee|apprentice|fresher|engineer i\b|developer i\b", re.I)
ROLE = re.compile(r"software|developer|devops|dev ops|\bsre\b|site reliability|platform engineer|cloud|infrastructure|backend|back-end|full ?stack|front ?end|frontend|"
                  r"programmer|\.net|java\b|python|react|node|flutter|mobile app|web developer|kubernetes|techops|systems engineer|linux|engineer", re.I)
NOT_ROLE = re.compile(r"sales|marketing|account(ant|ing)?\b|finance|human resource|\bhr\b|legal|civil|mechanical|electrical|electronic|\bqa\b|quality|test|business analyst|"
                      r"data analyst|designer|ui/ux|\bux\b|graphic|cyber|security analyst|data engineer|data scien|machine learning|\bml\b|manufactur|production|maintenance|"
                      r"\bsap\b|erp|consultant|hardware|biomedical|chemical|process engineer|site engineer|service engineer|sales engineer|project engineer|planning|"
                      r"customer|support specialist|recruit|content|writer|procurement|executive - (?!server)|coordinator|specialist - ", re.I)
DEVOPS = re.compile(r"devops|dev ops|\bsre\b|site reliability|platform|cloud|infrastructure|kubernetes|techops|systems engineer|linux", re.I)
SUPPORT = re.compile(r"it support|first level|systems support|system administrator|systems administrator|server infrastructure|linux support|help ?desk|infrastructure services", re.I)
REMOTE_OK = re.compile(r"worldwide|anywhere|global|sri lanka|asia|apac|south asia|emea.*apac|international", re.I)

TECH = ["Java", "Spring Boot", "Python", "Django", "FastAPI", "JavaScript", "TypeScript", "React", "Next.js", "Angular", "Vue", "Node.js", "NestJS", "PHP",
        "Laravel", "WordPress", ".NET", "C#", "C++", "Go", "Rust", "Flutter", "React Native", "Kotlin", "Swift", "Android", "iOS", "AWS", "Azure", "GCP",
        "Docker", "Kubernetes", "Terraform", "Ansible", "Jenkins", "GitHub Actions", "CI/CD", "Linux", "SQL", "PostgreSQL", "MongoDB", "GraphQL", "AI"]
EXP = re.compile(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:(?:-|–|to)\s*(\d+)\s*)?\+?\s*(?:years?|yrs?)", re.I)
FRESH = re.compile(r"fresh graduates?|fresh grads?|recent graduates?|new grads?|no (prior )?experience (is )?required|undergraduates?", re.I)
FOREIGN_SITE = re.compile(r"\.(us|qa|uk|au|ca|de|nl|sg)/?$|\.co\.uk|\.com\.au", re.I)


def analyse(desc):
    desc = desc or ""
    exps = []
    for m in EXP.finditer(desc):
        ctx = desc[max(0, m.start() - 60): m.end() + 40].lower()
        if "exp" in ctx and float(m.group(1)) <= 15:
            exps.append(f"{m.group(1)}-{m.group(2)} yrs" if m.group(2) else f"{m.group(1)}+ yrs")
    exp = ", ".join(dict.fromkeys(exps[:2]))
    if FRESH.search(desc):
        exp = "Fresh grads OK" + (f" ({exp})" if exp else "")
    tech = [t for t in TECH if re.search(r"(?<![A-Za-z])" + re.escape(t) + r"(?![A-Za-z#+])", desc)]
    return exp or "Not stated", ", ".join(tech[:7])


CUR_MAP = {"lkr": "LKR", "rs": "LKR", "rs.": "LKR", "රු": "LKR", "usd": "USD", "us$": "USD", "$": "USD", "gbp": "GBP", "£": "GBP", "eur": "EUR",
           "€": "EUR", "aud": "AUD", "a$": "AUD", "inr": "INR", "₹": "INR", "sgd": "SGD", "cad": "CAD"}
_CUR = r"(LKR|Rs\.?|රු|USD|US\$|A\$|\$|GBP|£|EUR|€|AUD|INR|₹|SGD|CAD)"
_NUM = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?\s?[kKmM]\b|\d{4,7}(?:\.\d+)?)"
_SEP = r"\s*(?:-|–|—|to)\s*"
_PER = r"(?:\s*(?:/|per|a)\s*(month|mo|year|yr|annum|hour|hr)|\s*(monthly|annually|yearly|hourly|p\.?a\.?|p\.?m\.?))?"
SAL_RE = [
    re.compile(_CUR + r"\s?" + _NUM + r"(?:" + _SEP + _CUR + r"?\s?" + _NUM + r")?" + _PER, re.I),    # LKR 80,000 - 120,000 per month
    re.compile(_NUM + r"(?:" + _SEP + _NUM + r")?\s?" + _CUR + _PER, re.I),                           # 80,000 - 120,000 LKR monthly
]
SAL_CTX = re.compile(r"salary|compensation|pay\b|stipend|allowance|remuneration|package|ctc|per month|monthly|per annum|annual", re.I)


def _num(s):
    s = s.replace(",", "").strip()
    mult = 1000 if s[-1:] in "kK" else 1_000_000 if s[-1:] in "mM" else 1
    try:
        return float(s.rstrip("kKmM ").strip()) * mult
    except ValueError:
        return None


def fmt_salary(lo, hi, cur, period=""):
    cur = CUR_MAP.get((cur or "").lower().strip(), (cur or "").upper().strip())
    p = (period or "").lower()
    per = " / month" if p.startswith(("mo", "month", "p.m", "pm")) else " / year" if p.startswith(("y", "an", "p.a", "pa")) else " / hour" if p.startswith(("h",)) else ""
    try:
        lo = float(lo) if lo not in (None, "") else None
        hi = float(hi) if hi not in (None, "") else None
    except (TypeError, ValueError):
        return ""
    if not lo and not hi:
        return ""
    f = lambda v: f"{v:,.0f}"
    rng = f(lo) if lo and (not hi or hi == lo) else f(hi) if not lo else f"{f(lo)} – {f(hi)}"
    return f"{cur} {rng}{per}".strip()


def extract_salary(desc):
    desc = desc or ""
    for rx in SAL_RE:
        for m in rx.finditer(desc):
            g = m.groups()
            if rx is SAL_RE[0]:
                cur, a, cur2, b, per1, per2 = g
            else:
                a, b, cur, per1, per2 = g
            lo, hi = _num(a), _num(b) if b else None
            if lo is None:
                continue
            c = CUR_MAP.get(cur.lower(), cur.upper())
            ctx = desc[max(0, m.start() - 90): m.end() + 40]
            # avoid funding rounds, prices etc: need a pay word nearby (LKR amounts are almost always pay in these posts)
            if not SAL_CTX.search(ctx) and c != "LKR":
                continue
            if re.search(r"funding|raised|revenue|valuation|series [a-d]|million users|budget", ctx, re.I):
                continue
            period = per1 or per2 or ""
            big = max(lo, hi or 0)
            if big < 100 or (c == "LKR" and big < 10000) or (c != "LKR" and big < 1000 and not period.lower().startswith("h")):
                continue
            if not period and c == "LKR":
                period = "month" if big < 2_000_000 else "year"
            return fmt_salary(lo, hi, c, period)
    return ""


def too_senior_exp(exp):
    return bool(re.search(r"(?:^|, |\()(0?[5-9]|1\d)(?:\+| ?-\d+) ?yrs", exp or ""))


def level_of(title, hint=""):
    t = title.lower()
    if re.search(r"intern|trainee|apprentice", t):
        return "Intern / Trainee"
    if ENTRY_WORD.search(t) or re.search(r"entry|junior|associate|intern", hint or "", re.I):
        return "Associate / Junior"
    return "SE (check level)"


def track_of(title):
    if SUPPORT.search(title):
        return "Infra / IT support"
    return "DevOps / Cloud" if DEVOPS.search(title) else "Software Eng"


JOBS = []


def add(title, company, location, mode, posted, url, source, desc="", region="Sri Lanka", foreign=False, level_hint="", exp=None, tech=None,
        require_entry=False, check_age=True, salary=""):
    title = re.sub(r"\s+", " ", (title or "")).strip()
    if not title or not url or not url.startswith("http"):
        return
    if not ROLE.search(title) or NOT_ROLE.search(title):
        return
    if SENIOR.search(title) and not ENTRY_WORD.search(title):
        return
    if require_entry and not (ENTRY_WORD.search(title) or re.search(r"entry|junior|intern|associate", level_hint or "", re.I)):
        return
    if posted and check_age:
        try:
            if (NOW.date() - datetime.fromisoformat(posted[:10]).date()).days > MAX_AGE_DAYS:
                return
        except ValueError:
            posted = ""
    e2, t2 = analyse(desc)
    exp = exp or e2
    tech = tech or t2
    if too_senior_exp(exp):
        return
    m = (mode or "").lower()
    mode = "Remote" if ("remote" in m or region == "Remote abroad") else ("Hybrid" if "hybrid" in m else "On-site / not stated")
    JOBS.append(dict(title=title, company=(company or "").strip() or "Company not named", location=(location or "").strip(), mode=mode,
                     posted=(posted or "")[:10], url=url, source=source, exp=exp, tech=tech, level=level_of(title, level_hint),
                     track=track_of(title), region=region, foreign=bool(foreign), salary=salary or extract_salary(desc)))


def safe(name):
    def deco(fn):
        def run():
            t = time.time()
            try:
                fn()
                log(f"[ok] {name} ({time.time() - t:.0f}s)")
            except Exception as e:  # noqa: BLE001
                log(f"[fail] {name}: {e!r}")
        run.__name__ = name
        return run
    return deco


# ---------------------------------------------------------------- sources
NICE = {"sysco-labs": "Sysco LABS", "ifs": "IFS", "orysys": "Orysys", "millenniumit-esp": "MillenniumIT ESP", "axiata-digital-labs": "Axiata Digital Labs",
        "digiratina-technology-solution": "Digiratina", "digiratina-technology-solutions": "Digiratina", "codimite": "Codimite", "vitalhub": "VitalHub",
        "senzmate": "SenzMate", "tekgeeks": "TekGeeks", "amazoft": "Amazoft", "beespoint": "Beespoint", "rootcode": "Rootcode", "keells": "John Keells IT",
        "surge-global": "Surge Global", "platned": "Platned", "kaleris": "Kaleris", "cambio-software-engineering": "Cambio", "99x": "99x", "pearson": "Pearson",
        "hayleys-group": "Hayleys", "dialog": "Dialog Axiata", "dialog-axiata": "Dialog Axiata", "lseg": "LSEG", "wso2": "WSO2", "creative-software": "Creative Software",
        "insighture": "Insighture", "codegen": "CodeGen", "creately": "Creately", "mas-holdings": "MAS Holdings"}


@safe("Company career pages (VacancyFinder)")
def src_vacancyfinder():
    d = fetch("https://raw.githubusercontent.com/VacancyFinder/VacancyFinder.github.io/main/data/jobs.json", as_json=True, timeout=90)
    for j in d or []:
        if j.get("status") != "open" or not ({"software-engineering", "cloud-devops"} & set(j.get("fields") or [])):
            continue
        if j.get("seniority") in ("senior", "lead", "principal", "manager"):
            continue
        co = NICE.get(j["company"], j["company"].replace("-", " ").title())
        add(j["title"], co, j.get("location") or "Sri Lanka", j.get("workMode", ""), j.get("postedAt") or (j.get("firstSeenAt") or "")[:10],
            j["url"], "Company careers page", j.get("snippet", ""), level_hint=j.get("seniority", ""))


@safe("TopJobs + XpressJobs (daily tracker)")
def src_tracker():
    d = fetch("https://raw.githubusercontent.com/Senadeera-NK/sri-lanka-software-jobs/main/jobs.json", as_json=True, timeout=60)
    for j in d or []:
        if j.get("level") == "Senior":
            continue
        dp = j.get("datePosted") or []
        posted = "%04d-%02d-%02d" % tuple(dp[:3]) if len(dp) >= 3 else ""
        add(j["title"], j.get("company"), "Sri Lanka", "", posted, j.get("link"), j.get("source", "Job board"), j.get("description", ""), level_hint=j.get("level", ""))


@safe("itpro.lk")
def src_itpro():
    cache_f = DATA / "itpro_cache.json"
    cache = json.loads(cache_f.read_text(encoding="utf-8")) if cache_f.exists() else {}
    card = re.compile(r'<article class="job-card" id="(\d+)"><a href="([^"]+)".*?<h2 class="jc-title">\s*(.*?)\s*</h2>.*?<span class="jc-company">\s*(.*?)\s*</span>'
                      r'<br/><span class="la">\s*(.*?)\s*</span>.*?datetime="([0-9-]{10})', re.S)
    found = {}
    for cat in ["software-engineering", "devops-cloud", "web-development", "mobile-development", "information-technology"]:
        for p in range(1, 6):
            u = f"https://itpro.lk/jobs/{cat}/" + (f"page/{p}/" if p > 1 else "")
            s = fetch(u)
            if not s:
                break
            n0 = len(found)
            for m in card.finditer(s):
                jid, url, t, co, loc, d = m.groups()
                found.setdefault(jid, dict(url=url, title=html.unescape(t), company=html.unescape(co), location=html.unescape(loc), posted=d))
            if len(found) == n0:
                break
    todo = [k for k, v in found.items() if k not in cache and v["posted"] >= (NOW - timedelta(days=MAX_AGE_DAYS)).date().isoformat()]

    def detail(k):
        s = fetch(found[k]["url"]) or ""
        t = text_of(s)
        i = t.find("Job Description")
        j = t.find("Share Report", i)
        desc = t[i + 15:j] if i > 0 else ""
        site = [h for h in re.findall(r'href="(https?://[^"]+)"', s) if not re.search(r"itpro\.lk|cdnjs|google|facebook|linkedin|twitter|x\.com|instagram", h)]
        return k, {"desc": desc[:4000], "site": site[0] if site else ""}

    with cf.ThreadPoolExecutor(8) as ex:
        for k, v in ex.map(detail, todo):
            cache[k] = v
    cache = {k: v for k, v in cache.items() if k in found}
    cache_f.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    for k, v in found.items():
        c = cache.get(k, {})
        remote = "remote" if re.search(r"remote", v["location"] + " " + c.get("desc", "")[:500], re.I) else ""
        add(v["title"], v["company"], v["location"], remote, v["posted"], v["url"], "itpro.lk", c.get("desc", ""),
            foreign=bool(FOREIGN_SITE.search(c.get("site", ""))))


# Company job boards. Sri Lanka offices + remote-first companies that hire worldwide.
GREENHOUSE = ["canonical", "gitlab", "grafanalabs", "elastic", "mattermost", "wikimedia", "mongodb", "cloudflare", "twilio", "vercel", "netlify",
              "circleci", "cockroachlabs", "jfrog", "neo4j", "consensys", "bitpanda", "okx", "remotecom", "automatticcareers", "doist", "sourcegraph"]
LEVER = ["wso2", "insighture", "creativesoftware", "rootcode", "enactor", "yaalalabs", "palantir", "binance", "kraken", "ledger"]
ASHBY = ["posthog", "supabase", "deel", "linear", "sentry", "replit", "airbyte", "temporal", "render", "zapier", "oyster", "clickhouse"]
SMARTR = ["IFS1", "Virtusa", "SyscoLABS", "Pearson"]
SL_LOC = re.compile(r"sri lanka|colombo|malabe|kandy|galle|port city", re.I)


def board_add(title, company, loc, url, desc="", posted=""):
    if SL_LOC.search(loc or ""):
        add(title, company, loc, loc, posted, url, "Company careers page", desc, check_age=False)
    elif re.search(r"remote|home based|anywhere|worldwide", loc or "", re.I) and (not loc or REMOTE_OK.search(loc)):
        add(title, company, loc, "remote", posted, url, "Company careers page", desc, region="Remote abroad", foreign=True, require_entry=True,
            check_age=False)


@safe("Company job boards (Greenhouse, Lever, Ashby, SmartRecruiters)")
def src_boards():
    def gh(s):
        d = fetch(f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs?content=true", as_json=True, timeout=60) or {}
        for j in d.get("jobs", []):
            board_add(j["title"], s.replace("careers", "").title() if s != "canonical" else "Canonical (Ubuntu)", (j.get("location") or {}).get("name", ""),
                      j["absolute_url"], text_of(html.unescape(j.get("content", ""))), (j.get("updated_at") or "")[:10])

    def lv(s):
        d = fetch(f"https://api.lever.co/v0/postings/{s}?mode=json", as_json=True)
        for j in d if isinstance(d, list) else []:
            loc = (j.get("categories") or {}).get("location", "") + " " + (j.get("workplaceType") or "")
            posted = datetime.fromtimestamp(j.get("createdAt", 0) / 1000, timezone.utc).date().isoformat() if j.get("createdAt") else ""
            board_add(j["text"], s.title(), loc, j["hostedUrl"], j.get("descriptionPlain", "") + " " + text_of(str(j.get("lists", ""))), posted)

    def ab(s):
        d = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{s}", as_json=True) or {}
        for j in d.get("jobs", []):
            loc = (j.get("location") or "") + (" remote" if j.get("isRemote") else "")
            board_add(j["title"], s.title(), loc, j.get("jobUrl", ""), j.get("descriptionPlain", ""), (j.get("publishedAt") or "")[:10])

    def sr(s):
        d = fetch(f"https://api.smartrecruiters.com/v1/companies/{s}/postings?limit=100&country=lk", as_json=True) or {}
        for j in d.get("content", []):
            loc = j.get("location", {})
            board_add(j["name"], (j.get("company") or {}).get("name", s), f'{loc.get("city", "")}, Sri Lanka', f'https://jobs.smartrecruiters.com/{s}/{j["id"]}',
                      "", (j.get("releasedDate") or "")[:10])

    tasks = [(gh, s) for s in GREENHOUSE] + [(lv, s) for s in LEVER] + [(ab, s) for s in ASHBY] + [(sr, s) for s in SMARTR]
    with cf.ThreadPoolExecutor(12) as ex:
        list(ex.map(lambda t: t[0](t[1]), tasks))


@safe("Himalayas (remote, Sri Lanka eligible)")
def src_himalayas():
    seen = set()
    for q in ["junior software engineer", "associate software engineer", "junior developer", "graduate software engineer", "junior devops",
              "devops engineer", "cloud engineer", "intern software", "entry level developer", "site reliability engineer"]:
        for page in (1, 2):
            d = fetch(f"https://himalayas.app/jobs/api/search?q={urllib.parse.quote(q)}&country=LK&page={page}", as_json=True) or {}
            for j in d.get("jobs", []):
                if j.get("guid") in seen:
                    continue
                seen.add(j.get("guid"))
                sen = " ".join(j.get("seniority") or [])
                posted = datetime.fromtimestamp(int(j.get("pubDate") or 0), timezone.utc).date().isoformat() if j.get("pubDate") else ""
                locs = ", ".join(j.get("locationRestrictions") or []) or "Worldwide"
                add(j["title"], j.get("companyName"), locs, "remote", posted, j.get("applicationLink") or j.get("guid"), "Himalayas",
                    text_of(j.get("description", "")), region="Remote abroad", foreign=True, level_hint=sen, require_entry=True,
                    salary=fmt_salary(j.get("minSalary"), j.get("maxSalary"), j.get("currency") or "USD", j.get("salaryPeriod") or ""))


@safe("Remotive (remote)")
def src_remotive():
    for cat in ["software-dev", "devops", "devops-sysadmin"]:
        d = fetch(f"https://remotive.com/api/remote-jobs?category={cat}", as_json=True, timeout=60) or {}
        for j in d.get("jobs", []):
            loc = j.get("candidate_required_location", "")
            if loc and not REMOTE_OK.search(loc):
                continue
            add(j["title"], j.get("company_name"), loc or "Worldwide", "remote", (j.get("publication_date") or "")[:10], j["url"], "Remotive",
                text_of(j.get("description", "")), region="Remote abroad", foreign=True, require_entry=True,
                salary=extract_salary("salary " + (j.get("salary") or "")) or (j.get("salary") or "").strip()[:40])


@safe("Remote OK (remote)")
def src_remoteok():
    d = fetch("https://remoteok.com/api", as_json=True, timeout=60) or []
    for j in d[1:]:
        loc = j.get("location", "")
        if loc and not REMOTE_OK.search(loc):
            continue
        add(j.get("position"), j.get("company"), loc or "Worldwide", "remote", (j.get("date") or "")[:10], j.get("url"), "Remote OK",
            text_of(j.get("description", "")), region="Remote abroad", foreign=True, require_entry=True,
            salary=fmt_salary(j.get("salary_min"), j.get("salary_max"), "USD", "year"))


@safe("Jobicy (remote, APAC)")
def src_jobicy():
    for ind in ["dev", "engineering", "admin"]:
        for geo in ["apac", "anywhere"]:
            d = fetch(f"https://jobicy.com/api/v2/remote-jobs?count=50&geo={geo}&industry={ind}", as_json=True) or {}
            for j in d.get("jobs", []):
                add(j.get("jobTitle"), j.get("companyName"), j.get("jobGeo") or geo.upper(), "remote", (j.get("pubDate") or "")[:10], j.get("url"),
                    "Jobicy", text_of(j.get("jobDescription", "")), region="Remote abroad", foreign=True, level_hint=j.get("jobLevel", ""), require_entry=True,
                    salary=fmt_salary(j.get("salaryMin"), j.get("salaryMax"), j.get("salaryCurrency") or "USD", j.get("salaryPeriod") or ""))


@safe("web3.career")
def src_web3career():
    # robots.txt allows these listing and job pages. Sri Lanka pages keep all non-senior roles;
    # entry-level pages keep only roles that are remote or in Sri Lanka.
    row_re = re.compile(r'<tr data-jobid=(\d+)[^>]*class="job-row-grid table_row">(.*?)</tr>', re.S)
    lists = [("web3-jobs-sri-lanka", 5, ""), ("entry-level+remote-jobs", 3, "entry"), ("devops+entry-level-jobs", 2, "entry")]
    found = {}
    for path, pages, hint in lists:
        for p in range(1, pages + 1):
            s = fetch(f"https://web3.career/{path}" + (f"?page={p}" if p > 1 else ""))
            if not s:
                break
            n0 = len(found)
            for jid, row in row_re.findall(s):
                if jid in found:
                    continue
                href = re.search(r'href="(/[^"]+/' + jid + r')"', row)
                title = re.search(r"<h2[^>]*>\s*(.*?)\s*</h2>", row, re.S)
                comp = re.search(r"<h3[^>]*>\s*(.*?)\s*</h3>", row, re.S)
                locs = [html.unescape(x).strip() for x in re.findall(r'href="/web3-jobs-[^"]*">([^<]+)</a>', row)]
                remote = bool(re.search(r">\s*Remote\s*<", row)) or "Remote" in locs
                when = re.search(r'datetime="([0-9-]{10})', row)
                sal = re.search(r'class="ps-0 mb-0 text-salary"[^>]*>\s*([^<]+?)\s*<(span class=estimated_star)?', row)
                if not (href and title):
                    continue
                found[jid] = dict(url="https://web3.career" + href.group(1), title=text_of(title.group(1)), company=text_of(comp.group(1)) if comp else "",
                                  location=", ".join(dict.fromkeys(locs)) or ("Remote" if remote else ""), remote=remote,
                                  posted=when.group(1) if when else "", hint=hint,
                                  salary=(sal.group(1).strip() + (" (est.)" if sal.group(2) else "")) if sal and "$" in sal.group(1) else "")
            if len(found) == n0:
                break

    keep = {k: v for k, v in found.items() if SL_LOC.search(v["location"]) or v["remote"]}

    def detail(k):
        s = fetch(keep[k]["url"]) or ""
        desc = ""
        for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', s, re.S):
            try:
                d = json.loads(block)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("@type") == "JobPosting":
                desc = text_of(html.unescape(d.get("description", "")))
                break
        return k, desc or text_of(s)[:6000]

    with cf.ThreadPoolExecutor(6) as ex:
        descs = dict(ex.map(detail, list(keep)))
    for k, v in keep.items():
        in_sl = bool(SL_LOC.search(v["location"]))
        sal = ""
        nums = [_num(x) for x in re.findall(r"\$\s?(\d+(?:\.\d+)?\s?[kK]?)", v["salary"])]
        if nums and all(nums):
            sal = fmt_salary(nums[0], nums[1] if len(nums) > 1 else None, "USD", "year") + (" (estimate)" if "(est.)" in v["salary"] else "")
        add(v["title"], v["company"], v["location"] or "Remote", "remote" if v["remote"] else "", v["posted"], v["url"], "web3.career",
            descs.get(k, ""), region="Sri Lanka" if in_sl else "Remote abroad", foreign=True, level_hint=v["hint"],
            require_entry=not in_sl and not v["hint"], salary=sal, check_age=not in_sl)


# ---------------------------------------------------------------- companies' own careers pages (list built by find_companies.py)
CRAWL_AGENT = "job-radar-script"
CAREER_URL = re.compile(r"career|vacanc|join|work-?with|hiring|jobs?\b|opening|position|role|opportunit", re.I)
NOT_CAREER_URL = re.compile(r"login|signin|solutions?/|services?/|/blog|guidance|//\d+\.\d+\.\d+\.\d+", re.I)
JOB_NOUN = re.compile(r"\b(engineers?|developers?|programmers?|interns?|internship|trainees?|sre)\b", re.I)
SW_WORD = re.compile(r"software|developer|devops|\bsre\b|reliability|cloud|platform|full.?stack|back.?end|front.?end|programmer|\bweb\b|mobile|android|\bios\b|flutter|react|"
                     r"node|\.net|java|python|php|laravel|wordpress|infrastructure|systems? engineer|\bai\b|\bse\b", re.I)
NOT_SW = re.compile(r"curriculum|business develop|training|property|course|bootcamp|dedicated|^hire |^application for|^meet |^our |^(collaborate|work|lead|mentor|build|partner|support) |interns? program|opportunities|^\d+[+%]", re.I)
OPEN_SIGN = re.compile(r"\bapply|view (role|details?|job|position)|(more|job|view|see) (details|info)|read more|learn more|full.?time|part.?time|internship|contract\b|hybrid|remote|on.?site|"
                       r"we.{1,4}re looking|we are (looking|seeking|hiring)|is (looking|seeking|hiring)|opportunity is|responsibilit|requirements|years?.{0,4} experience|send your cv|"
                       r"colombo|sri lanka|kandy|malabe|jaffna|galle", re.I)
BADGE = re.compile(r"^(\W|\d|-|months?|paid|unpaid|remote|hybrid|on.?site|full.?time|part.?time|all|our|&|and|or|/|colombo|internships?|interns?|trainees?|engineers?|developers?|programs?|programmes?)*$", re.I)
CARD_END = re.compile(r"apply|view |learn more|read more|more details|see details", re.I)
TESTIMONIAL = re.compile(r"^\W*[“\"‘]|\b(I|I've|I’ve|my|me)\b(?!\w)")
SL_PLACE = re.compile(r"sri lanka|colombo|malabe|kandy|galle|jaffna|nugegoda|dehiwala|rajagiriya|battaramulla|moratuwa|maharagama|kurunegala|negombo|matara|katugastota|pannipitiya|kottawa|wattala", re.I)
ABROAD = re.compile(r"\bindia\b|bangalore|bengaluru|chennai|hyderabad|mumbai|pune|malaysia|kuala lumpur|singapore|australia|melbourne|sydney|brisbane|perth|london|united kingdom|"
                    r"united states|california|new york|texas|canada|toronto|dubai|\buae\b|qatar|doha|saudi|philippines|manila|vietnam|pakistan|bangladesh|dhaka|nepal|germany|berlin|"
                    r"netherlands|amsterdam|sweden|norway|oslo|poland|maldives|japan|tokyo|new zealand|auckland", re.I)
CLOSED = re.compile(r"(position|role|vacancy|job|applications?) (is |are |has been |have been )?(now )?(closed|filled|expired)|no longer accepting|closed for submissions", re.I)
DATE_WORDS = r"(\d{4}-\d\d-\d\d|\d{1,2}(?:st|nd|rd|th)? [A-Z][a-z]{2,8},? 20\d\d|[A-Z][a-z]{2,8} \d{1,2}(?:st|nd|rd|th)?,? 20\d\d|\d{1,2}/\d{1,2}/20\d\d)"
CLOSES = re.compile(r"(?i:clos(?:es|ing)|apply by|apply before|deadline|expires?|valid (?:until|till))[^.\d]{0,25}?" + DATE_WORDS)
ANY_DATE = re.compile(DATE_WORDS)
_ROBOTS, _DOM_LOCK = {}, threading.Semaphore(4)


def parse_date(t):
    t = re.sub(r"(?<=\d)(st|nd|rd|th)\b|,", "", t)
    for f in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(t, f).date()
        except ValueError:
            pass
    return None


def crawl_ok(url):
    """robots.txt check, cached per site."""
    u = urllib.parse.urlsplit(url)
    host = f"{u.scheme}://{u.netloc}"
    if host not in _ROBOTS:
        rp = urllib.robotparser.RobotFileParser()
        try:
            with urllib.request.urlopen(urllib.request.Request(host + "/robots.txt", headers={"User-Agent": CRAWL_AGENT}), timeout=10) as r:
                txt = r.read(200_000).decode("utf-8", "ignore")
            rp.parse([] if "<html" in txt[:500].lower() else txt.splitlines())
        except urllib.error.HTTPError as e:
            rp.parse(["User-agent: *", "Disallow: /"] if e.code in (401, 403, 429) else [])
        except Exception:  # noqa: BLE001
            rp.parse([])
        _ROBOTS[host] = rp
    return _ROBOTS[host].can_fetch(CRAWL_AGENT, url)


def find_browser():
    for b in ("google-chrome", "chromium", "chrome", "msedge"):
        if shutil.which(b):
            return shutil.which(b)
    for b in (r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if Path(b).exists():
            return b
    return None


BROWSER = find_browser()


def clean_html(s):
    s = re.sub(r"<!--.*?-->", " ", s or "", flags=re.S)
    return re.sub(r"<(script|style|noscript|svg|nav|footer|select|template)\b.*?</\1>", " ", s, flags=re.S | re.I)


def crawl(url):
    """Page HTML. Pages that are empty until JavaScript runs are opened in headless Chrome, when there is one."""
    if not crawl_ok(url):
        return ""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": CRAWL_AGENT}), timeout=20) as r:
            s = r.read(3_000_000).decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return ""
    if BROWSER and len(text_of(clean_html(s))) < 300:
        with _DOM_LOCK, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            try:
                out = subprocess.run([BROWSER, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={tmp}", f"--user-agent={CRAWL_AGENT}",
                                      "--virtual-time-budget=10000", "--dump-dom", url], capture_output=True, timeout=40).stdout.decode("utf-8", "ignore")
                return out or s
            except Exception:  # noqa: BLE001
                return s
    return s


def job_postings(s):
    """schema.org JobPosting entries embedded in a page."""
    out = []

    def walk(d):
        if isinstance(d, list):
            for x in d:
                walk(x)
        elif isinstance(d, dict):
            if d.get("@type") == "JobPosting":
                out.append(d)
            else:
                for x in d.values():
                    walk(x)
    for block in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', s or "", re.S):
        try:
            walk(json.loads(block))
        except ValueError:
            pass
    return out


def page_jobs(url, s):
    """(title, link or '', text after the title) for each opening listed on a careers page."""
    s = clean_html(s)
    hits = []
    for m in re.finditer(r"<(h[1-6])\b[^>]*>(.*?)</\1>|>([^<>]{5,100})(?=<)", s, re.S | re.I):
        t = text_of(m.group(2) or m.group(3))
        # a heading can also hold badges ("New", "Hybrid"), so prefer its first piece of text when that is a full title
        first = next((x.strip() for x in re.findall(r"[^<>]+(?=<|$)", re.sub(r"<[^>]*>", "<>", m.group(2) or "")) if JOB_NOUN.search(x) and len(x.split()) > 1), "")
        if first:
            t = text_of(first)
        t = re.sub(r"^(title:|vacancy for|we.re hiring:?|\d\d )\s*|\s+(new|open)$", "", t, flags=re.I).strip(" -–|:")
        if 6 <= len(t) <= 80 and len(t.split()) <= 11 and JOB_NOUN.search(t) and not re.search(r"[.!?…]$|^[a-z]", t) and not BADGE.search(t):
            hits.append((m.start(), m.end(), t, m.group(1) or ""))
    for i, (a, b, t, head) in enumerate(hits):
        if not SW_WORD.search(t) or NOT_SW.search(t):
            continue
        if head:  # up to the next heading of the same size or bigger
            nxt = re.compile(rf"<h[1-{head[1]}]\b", re.I).search(s, b)
            end = nxt.start() if nxt else len(s)
        else:
            end = next((h[0] for h in hits[i + 1:] if h[2] != t), len(s))
        seg = s[b: min(end, b + 12000)]
        txt = text_of(re.sub(r"<[^>]*$", "", re.sub(r"^[^<>]*>", "", seg)))
        if TESTIMONIAL.search(txt[:130]) or re.search(r"hiring wait|save ~", txt[:400], re.I):
            continue
        # link: a card or title wrapped in <a>, else the first "apply / view" link after the title
        before = s[max(0, a - 1500): b]
        link = ""
        k = before.rfind("<a ")
        if k >= 0 and "</a>" not in before[k:].rsplit(t[:12], 1)[0]:
            link = (re.search(r'href\s*=\s*["\']([^"\']+)', before[k:].split(">")[0]) or [0, ""])[1]
        if not link:
            inner = re.search(r'<a\b[^>]*href\s*=\s*["\']([^"\']+)', s[a:b])
            link = inner.group(1) if inner else ""
        if not link:
            for h, lt in re.findall(r'<a\b[^>]*?href\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>', seg, re.S | re.I):
                if re.search(r"apply|view|details|more|info", text_of(lt), re.I):
                    link = h
                    break
        try:
            link = urllib.parse.urljoin(url, html.unescape(link)) if link and not re.match(r"mailto:|tel:|javascript:|#", link, re.I) else ""
        except ValueError:
            link = ""
        slug = re.sub(r"[^a-z]+", "-", t.lower()).strip("-")[:14]
        here = urllib.parse.urlsplit(url).netloc
        lu = urllib.parse.urlsplit(link)
        about_job = slug in link.lower() or (bool(re.search(r"career|vacanc|jobs?\b|position|opening", lu.path, re.I)) and link.rstrip("/") != url.rstrip("/"))
        if lu.netloc == here and not about_job:  # contact page and similar
            link = ""
        # it must look like an opening: apply / job type / place after it, a job page link, or job markup around it
        if not (OPEN_SIGN.search(txt[:260 if head else 45]) or (link and about_job) or head and (re.search(r"apply now|view (role|details|job)", txt[:2500], re.I) or re.search(r'class="[^"]*(job|vacanc|opening|position-)', s[max(0, a - 300): b], re.I))):
            continue
        yield t, link if link.startswith("http") else "", txt[:5000]


@safe("Small company websites")
def src_company_sites():
    f = DATA / "companies.json"
    if not f.exists():
        return
    comps = [c for c in json.loads(f.read_text(encoding="utf-8"))["companies"] if c["status"] == "ok"]
    host = lambda u: re.sub(r"^www\.", "", urllib.parse.urlsplit(u).netloc)
    done = set()

    def one(c):
        found = {}
        for page in c["pages"]:
            path = urllib.parse.urlsplit(page)
            if NOT_CAREER_URL.search(page) or not CAREER_URL.search(path.netloc.split(".")[0] + path.path):
                continue
            if page.rstrip("/") in done:
                continue
            done.add(page.rstrip("/"))
            s = crawl(page)
            CAREERS.setdefault(c["name"], page)
            for j in job_postings(s):
                found.setdefault(norm_title(j.get("title")), (str(j.get("title") or ""), str(j.get("url") or page), text_of(html.unescape(str(j.get("description") or ""))), j, page))
            sl_page = bool(SL_PLACE.search(text_of(s))) or host(page).endswith(".lk")
            for t, link, txt in page_jobs(page, s):
                found.setdefault(norm_title(t), (t, link, txt, None, page))
            for k, v in list(found.items()):
                if len(v) == 5:
                    found[k] = v + (sl_page,)
        for t, link, txt, ld, page, sl_page in list(found.values())[:40]:
            if (SENIOR.search(t) and not ENTRY_WORD.search(t)) or NOT_ROLE.search(t) or not SW_WORD.search(t) or NOT_SW.search(t):
                continue
            old = re.search(r"/uploads/(20\d\d)/", link)
            if old and int(old.group(1)) < NOW.year - 1:
                continue
            desc = txt
            card = txt[:260] if ld else CARD_END.split(txt[:260])[0]
            if link and not ld and host(link) == host(page) and link.split("#")[0].rstrip("/") != page.rstrip("/"):
                d = crawl(link)
                lds = job_postings(d)
                ld = lds[0] if len(lds) == 1 else None
                dt = text_of(clean_html(d))
                # only trust the detail page when it is about this job
                if t.lower()[:15] in dt.lower():
                    desc = txt[:400] + " " + dt[:6000]
            elif link and not ld and host(link) != host(page) and re.search(r"forms|linkedin|facebook|wa\.me|whatsapp|google|play\.", link):
                link = ""
            ld = ld or {}
            place = text_of(json.dumps(ld.get("jobLocation") or "", ensure_ascii=False)) + " " + t + " " + card
            if ABROAD.search(place) and not SL_PLACE.search(place):
                continue
            near = txt[:600]
            ends = [parse_date(x) for x in CLOSES.findall(desc[:6000])] + ([parse_date(str(ld["validThrough"])[:10])] if ld.get("validThrough") else [])
            if CLOSED.search(near) or any(e and e < NOW.date() for e in ends):
                continue
            posted = parse_date(str(ld.get("datePosted") or "")[:10])
            if not posted:
                m = ANY_DATE.search(CLOSES.sub("", txt[:160]))
                posted = parse_date(m.group(1)) if m else None
            if posted and (posted > NOW.date() or (NOW.date() - posted).days > 365):
                if posted <= NOW.date():
                    continue
                posted = None
            where = SL_PLACE.search(place)
            loc = where.group(0).title() if where else ("Sri Lanka" if sl_page else "Location not stated")
            mode = re.search(r"remote|hybrid", place, re.I)
            add(t, c["name"], loc, mode.group(0) if mode else "", posted.isoformat() if posted else "", link or page, "Company careers page", desc, check_age=False,
                # "5+ years" on an intern or junior role was picked up from another role on the page
                exp="Not stated" if ENTRY_WORD.search(t) and too_senior_exp(analyse(desc)[0]) else None)

    with cf.ThreadPoolExecutor(20) as ex:
        for e in ex.map(lambda c: _try(one, c), comps):
            if e:
                log(f"  careers page skipped: {e}")


def _try(fn, c):
    try:
        fn(c)
    except Exception as e:  # noqa: BLE001
        return f"{c['name']}: {e!r}"


CAREERS = {}  # company name -> careers page, shown on the site so every company can be checked by hand


def norm_title(t):
    return re.sub(r"[^a-z+#.]", "", str(t or "").lower())


def manual():
    add("Engineering/Tech Graduate Programme (Sept 2027 start)", "LSEG", "Colombo", "", "", "https://www.lseg.com/en/careers/graduate-internship-programmes/graduate-programmes",
        "Company careers page", exp="Fresh grads OK (2026/27 grads)", tech="Cloud, DevOps, QA, Data rotations")


# ---------------------------------------------------------------- merge + write
def norm_key(r):
    c = re.sub(r"[^a-z]", "", r["company"].lower())[:6]
    t = re.sub(r"[^a-z]", "", r["title"].lower().replace("engineers", "engineer"))[:20]
    return c + "|" + t


SRC_RANK = {"Company careers page": 0, "itpro.lk": 1, "Himalayas": 2, "TopJobs.lk": 3, "XpressJobs": 4}


RESET = (':root{color-scheme:light;padding-top:env(safe-area-inset-top,0px);padding-bottom:env(safe-area-inset-bottom,0px)}'
         'body{margin:0;font:14px system-ui,-apple-system,"Segoe UI",sans-serif}img{max-width:100%}[hidden]{display:none!important}')


def build_public(out):
    """Write public/ (served by Vercel): site/index.html wrapped as a full HTML document, plus jobs.json."""
    pub = ROOT / "public"
    pub.mkdir(exist_ok=True)
    page = (SITE / "index.html").read_text(encoding="utf-8")
    i = page.find('<div class="wrap">')
    head, body = (page[:i], page[i:]) if i > 0 else ("", page)
    doc = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
           '<meta name="description" content="Entry-level software engineering and DevOps jobs in Sri Lanka and remote roles open to Sri Lanka, refreshed every 6 hours.">'
           f'<style>{RESET}</style>\n{head}</head><body>\n{body}\n</body></html>\n')
    (pub / "index.html").write_text(doc, encoding="utf-8")
    (pub / "jobs.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def main():
    sources = [src_vacancyfinder, src_tracker, src_itpro, src_boards, src_himalayas, src_remotive, src_remoteok, src_jobicy, src_web3career,
               src_company_sites]
    with cf.ThreadPoolExecutor(len(sources)) as ex:
        list(ex.map(lambda f: f(), sources))
    manual()

    best = {}
    for r in JOBS:
        k = norm_key(r)
        o = best.get(k)
        if o is None or SRC_RANK.get(r["source"], 9) < SRC_RANK.get(o["source"], 9):
            if o:
                r["exp"] = r["exp"] if r["exp"] != "Not stated" else o["exp"]
                r["tech"] = r["tech"] or o["tech"]
                r["salary"] = r["salary"] or o["salary"]
            best[k] = r
        elif o:
            if o["exp"] == "Not stated" and r["exp"] != "Not stated":
                o["exp"] = r["exp"]
            o["salary"] = o["salary"] or r["salary"]

    seen_f = DATA / "seen.json"
    seen = json.loads(seen_f.read_text(encoding="utf-8")) if seen_f.exists() else {}
    first_run = not seen
    rows = []
    for k, r in best.items():
        r["id"] = k
        # "" = part of the first (baseline) run, so not flagged as new
        r["firstSeen"] = seen[k] if k in seen else ("" if first_run else TODAY)
        seen[k] = r["firstSeen"]
        rows.append(r)
    rows.sort(key=lambda r: (r["firstSeen"], r["posted"]), reverse=True)
    seen_f.write_text(json.dumps(seen, indent=0), encoding="utf-8")

    out = {"generatedAt": NOW.isoformat(timespec="minutes"), "count": len(rows), "log": LOG, "jobs": rows,
           "companies": sorted(CAREERS.items(), key=lambda x: x[0].lower())}
    (SITE / "jobs.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    build_public(out)
    new = sum(1 for r in rows if r["firstSeen"] == TODAY)
    log(f"Wrote {len(rows)} roles ({new} new today) to {SITE / 'jobs.json'}")


if __name__ == "__main__":
    sys.exit(main())
