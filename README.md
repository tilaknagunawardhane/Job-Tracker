# Job Radar

Self-refreshing list of entry-level Software Engineering and DevOps roles in Sri Lanka, plus remote roles open to Sri Lanka.
It shows experience required, tech stack and salary (when the posting mentions it), with filters and a personal Save / Applied list.

## How it updates

```
GitHub Actions (every 6 h)  ->  python job_radar.py  ->  commits public/jobs.json  ->  Vercel redeploys
```

- Workflow: [.github/workflows/refresh-jobs.yml](.github/workflows/refresh-jobs.yml). It runs at 05:45, 11:45, 17:45 and 23:45 Sri Lanka time.
- Refresh now: on GitHub, open **Actions → Refresh jobs → Run workflow**.
- Run locally: `python -I job_radar.py`, then open `public/index.html` through a local server (`python -m http.server --directory public`).

## Hosting (Vercel)

`vercel.json` serves the `public/` folder as a static site with no build step. Import this repo in Vercel and keep the defaults.

## Sources

| Source | What it covers |
|---|---|
| VacancyFinder data | ~55 Sri Lankan employers' own careers pages (Workday, BambooHR, Teamtailor, custom sites) |
| itpro.lk | Many small Sri Lankan companies; detail pages read for experience, tech stack and salary |
| TopJobs + XpressJobs | via a daily public tracker repo |
| Greenhouse / Lever / Ashby / SmartRecruiters | Company job boards (IFS, WSO2, Canonical, GitLab and more). Edit the lists in `job_radar.py` |
| web3.career | Web3/crypto companies: all Sri Lanka listings, plus remote entry-level and DevOps entry-level listings (salaries marked "estimate" are web3.career's estimates) |
| Himalayas, Remotive, Remote OK, Jobicy | Remote jobs, kept only when junior-level and open to Sri Lanka / worldwide / APAC |

LinkedIn isn't scraped because its terms forbid it. The page has ready-made LinkedIn search links instead.

## Files

| Path | Purpose |
|---|---|
| `job_radar.py` | The scraper. Writes `site/jobs.json` and builds `public/` |
| `site/index.html` | Page source (edit this one) |
| `public/` | Generated site that Vercel serves (`index.html` + `jobs.json`) |
| `data/seen.json` | When each role was first found (powers the "New" badge) |
| `data/itpro_cache.json` | Cached itpro.lk detail pages, so only new postings are fetched |
