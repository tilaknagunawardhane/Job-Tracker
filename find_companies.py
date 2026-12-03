"""Finds Sri Lankan tech companies and where each one lists its jobs.

Run:  python -I find_companies.py          (does nothing if the list is under 7 days old)
      python -I find_companies.py --force  (rebuild now)

Companies come from the itpro.lk company directory, the VacancyFinder company list, OpenStreetMap
and data/my_companies.txt (add your own, one website per line). Each site's robots.txt is respected.
Output: data/companies.json, which job_radar.py reads on every run.
"""
import concurrent.futures as cf
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
OUT = DATA / "companies.json"
MINE = DATA / "my_companies.txt"
MAX_AGE = timedelta(days=7)
AGENT = "job-radar-script"
NOW = datetime.now(timezone.utc)

SOCIAL = re.compile(r"itpro\.lk|cdnjs|google\.|facebook|linkedin|twitter|//x\.com|instagram|youtube|whatsapp|wa\.me|schema\.org|w3\.org|//t\.me|tiktok|medium\.com|github\.com", re.I)
CAREER = re.compile(r"career|vacanc|join[-_ ]?(us|our)|work[-_ ]?(with|at|for)[-_ ]?us|we.?re[-_ ]hiring|hiring|job[-_ ]?(opening|opportunit|s\b)|open[-_ ]?(position|role|ing)s?|\bjobs?\b", re.I)
OPENINGS = re.compile(r"(open|current|available|all|view|see|explore)\s+(\w+\s+)?(position|role|opening|vacanc|job|opportunit)|vacancies|job openings", re.I)
NOT_CAREER = re.compile(r"blog|news|article|/post|case-stud|privacy|login|service|product|hire-(a-)?\w*dev|\.(pdf|jpg|png|docx?)($|\?)", re.I)
ATS = [
    ("greenhouse", re.compile(r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([\w-]+)", re.I)),
    ("lever", re.compile(r"jobs\.lever\.co/([\w-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([\w.%-]+)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/(?!api/|j/)([\w-]+)", re.I)),
    ("smartrecruiters", re.compile(r"(?:careers|jobs)\.smartrecruiters\.com/([\w-]+)", re.I)),
    ("bamboohr", re.compile(r"([\w-]+)\.bamboohr\.com", re.I)),
    ("recruitee", re.compile(r"([\w-]+)\.recruitee\.com", re.I)),
]
_ROBOTS = {}


def get(url, data=None, timeout=20):
    """Returns (final url, html) or ('', '')."""
    try:
        req = urllib.request.Request(url, data=data, headers={"User-Agent": AGENT, "Accept": "text/html,*/*"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.geturl(), r.read(3_000_000).decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return "", ""


def allowed(url):
    p = urllib.parse.urlsplit(url)
    host = f"{p.scheme}://{p.netloc}"
    if host not in _ROBOTS:
        rp = urllib.robotparser.RobotFileParser()
        try:
            req = urllib.request.Request(host + "/robots.txt", headers={"User-Agent": AGENT})
            with urllib.request.urlopen(req, timeout=10) as r:
                txt = r.read(200_000).decode("utf-8", "ignore")
            rp.parse([] if "<html" in txt[:500].lower() else txt.splitlines())
        except urllib.error.HTTPError as e:
            rp.parse(["User-agent: *", "Disallow: /"] if e.code in (401, 403, 429) else [])
        except Exception:  # noqa: BLE001
            rp.parse([])
        _ROBOTS[host] = rp
    return _ROBOTS[host].can_fetch(AGENT, url)


def strip(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def domain(u):
    return re.sub(r"^www\.", "", urllib.parse.urlsplit(u if "//" in u else "https://" + u).netloc.lower())


def links(base, page):
    for m in re.finditer(r'<a\b[^>]*?href\s*=\s*["\']?([^"\'\s>]+)[^>]*>(.*?)</a>', page, re.S | re.I):
        try:
            u = urllib.parse.urljoin(base, html.unescape(m.group(1))).split("#")[0]
        except ValueError:
            continue
        if u.startswith("http"):
            yield u, strip(m.group(2))


def find_ats(page):
    for kind, rx in ATS:
        for m in rx.finditer(page):
            slug = m.group(1)
            if slug.lower() not in ("www", "embed", "api", "app", "resources", "static", "assets", "support", "help", "cdn"):
                return {"kind": kind, "slug": slug}
    return None


# ---------------------------------------------------------------- company sources
def from_itpro():
    _, sm = get("https://itpro.lk/sitemap.xml", timeout=40)
    _, idx = get("https://itpro.lk/companies/", timeout=40)
    pages = sorted(set(re.findall(r'https://itpro\.lk/jobs-at/[^<"]+', sm + idx)))

    def one(u):
        _, s = get(u)
        m = re.search(r"<h1[^>]*>(.*?)</h1>", s, re.S)
        ext = [h for h in re.findall(r'href="(https?://[^"]+)"', s) if not SOCIAL.search(h)]
        return (re.sub(r"^Jobs at\s+", "", strip(m.group(1))) if m else "", ext[0] if ext else "")

    with cf.ThreadPoolExecutor(6) as ex:
        return [x + ("itpro.lk directory",) for x in ex.map(one, pages) if x[1]]


def from_vacancyfinder():
    _, s = get("https://raw.githubusercontent.com/VacancyFinder/VacancyFinder.github.io/main/data/companies.json", timeout=60)
    try:
        rows = json.loads(s)
    except ValueError:
        return [], set()
    # "ready" companies are already crawled by VacancyFinder, which job_radar.py reads
    ready = {domain(x["website"]) for x in rows if x.get("website") and x.get("status") == "ready"}
    return [(x["name"], x["website"], "VacancyFinder list") for x in rows
            if x.get("industry") == "technology" and x.get("status") != "ready" and x.get("website")], ready


def from_osm():
    q = '[out:json][timeout:40];nwr["office"~"^(it|software)$"](5.9,79.6,9.9,81.9);out tags;'
    _, s = get("https://overpass-api.de/api/interpreter", data=urllib.parse.urlencode({"data": q}).encode(), timeout=60)
    try:
        tags = [e.get("tags", {}) for e in json.loads(s)["elements"]]
    except (ValueError, KeyError):
        return []
    return [(t.get("name", ""), t.get("website") or t.get("contact:website"), "OpenStreetMap") for t in tags if t.get("website") or t.get("contact:website")]


def from_mine():
    if not MINE.exists():
        MINE.write_text("# Add company websites here, one per line. They are checked at the next company search.\n", encoding="utf-8")
    return [("", x.strip(), "added by you") for x in MINE.read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith("#")]


# ---------------------------------------------------------------- careers page search
def locate(c):
    site = c["site"]
    if not allowed(site):
        return dict(c, status="blocked by robots.txt")
    base, page = get(site)
    if not page:
        return dict(c, status="site did not load")
    home = base.rstrip("/")
    if not c["name"]:
        m = re.search(r'property="og:site_name"\s+content="([^"]+)"', page)
        c["name"] = strip(m.group(1)) if m else domain(site).split(".")[0].title()

    scored = {}
    for u, t in links(base, page):
        if NOT_CAREER.search(u) or SOCIAL.search(u):
            continue
        sc = (3 if CAREER.search(t) and len(t) < 40 else 0) + (2 if CAREER.search(urllib.parse.urlsplit(u).path + urllib.parse.urlsplit(u).netloc) else 0)
        if sc and (domain(u) == domain(base) or sc >= 3):
            scored[u] = max(sc, scored.get(u, 0))
    tries = sorted(scored, key=lambda u: -scored[u])[:2] or [home + "/careers", home + "/career"]

    pages = []
    ats = None
    for u in tries:
        if not allowed(u):
            continue
        final, s = get(u)
        # a redirect back to the home page means there is no careers page
        if not s or final.rstrip("/") == home or re.search(r"log-?in|sign-?in", final, re.I) or not CAREER.search(final + " " + strip(s)[:3000]):
            continue
        pages.append(final)
        ats = ats or find_ats(s)
        for u2, t2 in links(final, s):
            if len(t2) < 45 and OPENINGS.search(t2) and domain(u2) == domain(final) and u2.rstrip("/") not in {p.rstrip("/") for p in pages} and not NOT_CAREER.search(u2):
                if allowed(u2):
                    f2, s2 = get(u2)
                    if s2:
                        pages.append(f2)
                        ats = ats or find_ats(s2)
                break
    ats = ats or find_ats(page)
    return dict(c, pages=list(dict.fromkeys(pages))[:3], ats=ats, status="ok" if pages or ats else "no careers page found")


def main():
    if OUT.exists() and "--force" not in sys.argv:
        old = json.loads(OUT.read_text(encoding="utf-8"))
        if NOW - datetime.fromisoformat(old["generatedAt"]) < MAX_AGE:
            # only check websites newly added to my_companies.txt
            have = {domain(c["site"]) for c in old["companies"]}
            new = [dict(name="", site=u if "//" in u else "https://" + u, source=src) for _, u, src in from_mine() if domain(u) not in have and not SOCIAL.search(u)]
            if new:
                old["companies"] += [locate(c) for c in new]
                OUT.write_text(json.dumps(old, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"Company list is under 7 days old, keeping it ({len(new)} of your own added)")
            return 0
    vf, ready = from_vacancyfinder()
    sources = from_mine() + vf + from_itpro() + from_osm()
    seen = {}
    for name, site, src in sources:
        site = site if "//" in site else "https://" + site
        d = domain(site)
        if d and d not in ready and not SOCIAL.search(site):
            seen.setdefault(d, dict(name=name, site=site, source=src))
    print(f"{len(seen)} companies to check", flush=True)
    with cf.ThreadPoolExecutor(24) as ex:
        rows = list(ex.map(locate, seen.values()))
    ok = [r for r in rows if r["status"] == "ok"]
    if len(ok) < 30 and OUT.exists():
        print(f"Only {len(ok)} careers pages found, keeping the previous list")
        return 0
    rows.sort(key=lambda r: domain(r["site"]))
    OUT.write_text(json.dumps({"generatedAt": NOW.isoformat(timespec="minutes"), "companies": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(counts, "| job boards:", sum(bool(r.get("ats")) for r in ok))
    return 0


if __name__ == "__main__":
    sys.exit(main())
