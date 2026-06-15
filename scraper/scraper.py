"""
Job Hub — Scraper
Corre en loop, guarda ofertas en SQLite, envía email con nuevas.
Soporta: WeWorkRemotely, LaraJobs, WorkingNomads, RemoteOK, Himalayas,
         Remotive, Jobicy, Jobsfor.dev, Reddit (forhire/freelance/etc.), LinkedIn
"""

import hashlib
import json
import logging
import os
import random
import smtplib
import sqlite3
import time
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from scorer import score_and_save_jobs

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

# ── Paths ─────────────────────────────────────────────────────────────────────
CONFIG_FILE = Path("/app/config.json")
DB_PATH     = Path(os.environ.get("DB_PATH", "/data/jobs.db"))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

# ── Database ──────────────────────────────────────────────────────────────────

def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id           TEXT PRIMARY KEY,
            title        TEXT NOT NULL,
            url          TEXT NOT NULL,
            source       TEXT NOT NULL,
            description  TEXT DEFAULT '',
            found_at     TEXT NOT NULL,
            status       TEXT DEFAULT 'new',
            score        INTEGER DEFAULT NULL,
            score_reason TEXT DEFAULT ''
        )
    """)
    # Migración no destructiva para DBs existentes
    for col, typedef in [("score", "INTEGER"), ("score_reason", "TEXT DEFAULT ''")]:
        try:
            con.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typedef}")
        except Exception:
            pass
    con.execute("CREATE INDEX IF NOT EXISTS idx_found_at ON jobs(found_at)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_status   ON jobs(status)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_source   ON jobs(source)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_score    ON jobs(score)")
    con.commit()
    con.close()


def job_exists(jid: str) -> bool:
    con = sqlite3.connect(DB_PATH)
    row = con.execute("SELECT 1 FROM jobs WHERE id=?", (jid,)).fetchone()
    con.close()
    return row is not None


def save_jobs(jobs: list[dict]) -> list[dict]:
    """Inserta trabajos nuevos, devuelve solo los que no existían."""
    new = []
    con = sqlite3.connect(DB_PATH)
    for j in jobs:
        try:
            con.execute(
                """INSERT INTO jobs
                   (id, title, url, source, description, found_at, status, score, score_reason)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    j["id"], j["title"], j["url"], j["source"],
                    j.get("description", ""), j["found_at"], "new",
                    j.get("score"), j.get("score_reason", ""),
                ),
            )
            new.append(j)
        except sqlite3.IntegrityError:
            pass  # ya existe
    con.commit()
    con.close()
    return new


def make_id(title: str, url: str) -> str:
    return hashlib.md5(f"{title}{url}".encode()).hexdigest()


# ── Config ────────────────────────────────────────────────────────────────────

def load_config() -> dict:
    with open(CONFIG_FILE, encoding="utf-8") as f:
        return json.load(f)


# ── Utilidades scraping ───────────────────────────────────────────────────────

# Frases que indican que no ofrecen visa/sponsorship — descarte global
NO_VISA_PHRASES = [
    "will not provide visa sponsorship",
    "no visa sponsorship",
    "not able to sponsor",
    "unable to sponsor",
    "cannot sponsor",
    "no sponsorship available",
    "sponsorship is not available",
    "must be authorized to work",
    "must be eligible to work",
    "citizen or permanent resident",
    "must already be authorized",
    "no relocation assistance",
]

# Ubicaciones de India — descarte global (sueldos bajos, requisitos excesivos)
INDIA_LOCATIONS = [
    "india",
    "bangalore", "bengaluru",
    "mumbai", "bombay",
    "pune",
    "hyderabad",
    "chennai", "madras",
    "delhi", "new delhi",
    "noida",
    "gurugram", "gurgaon",
    "kolkata", "calcutta",
    "ahmedabad",
    "jaipur",
    "india-based",
    "india only",
    "based in india",
    "located in india",
    "work from india",
    "candidates from india",
]


def is_relevant(title: str, description: str, cfg: dict) -> bool:
    text    = (title + " " + description).lower()
    include = [kw.lower() for kw in cfg.get("keywords_include", [])]
    exclude = [kw.lower() for kw in cfg.get("keywords_exclude", [])]
    if include and not any(kw in text for kw in include):
        return False
    if any(kw in text for kw in exclude):
        return False
    if any(phrase in text for phrase in NO_VISA_PHRASES):
        return False
    # Filtro India: descartar ofertas dirigidas a candidatos en India
    words = text.split()
    for loc in INDIA_LOCATIONS:
        # Coincidencia exacta de palabra para evitar falsos positivos ("indiana", etc.)
        loc_words = loc.split()
        if len(loc_words) == 1:
            if loc in words:
                return False
        else:
            if loc in text:
                return False
    return True


def rss_link(item) -> str:
    link_el = item.find("link")
    if link_el:
        c = str(link_el.next_sibling or "").strip()
        if c.startswith("http"):
            return c
        c = link_el.get_text(strip=True)
        if c.startswith("http"):
            return c
    guid = item.find("guid")
    if guid:
        g = guid.get_text(strip=True)
        if g.startswith("http"):
            return g
    return ""


def fetch_rss(url: str) -> BeautifulSoup | None:
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        r.raise_for_status()
        try:
            return BeautifulSoup(r.text, "lxml-xml")
        except Exception:
            return BeautifulSoup(r.text, "html.parser")
    except Exception as e:
        log.warning(f"RSS error {url}: {e}")
        return None


def now() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M")


# ── Scrapers ──────────────────────────────────────────────────────────────────

def scrape_weworkremotely(cfg: dict) -> list[dict]:
    jobs = []
    soup = fetch_rss("https://weworkremotely.com/remote-jobs.rss")
    if not soup:
        return jobs
    for item in soup.find_all("item"):
        t_el = item.find("title")
        d_el = item.find("description")
        if not t_el:
            continue
        title = t_el.get_text(strip=True)
        url   = rss_link(item)
        desc  = d_el.get_text(strip=True) if d_el else ""
        if is_relevant(title, desc, cfg):
            jobs.append({"id": make_id(title, url), "title": title, "url": url,
                         "source": "We Work Remotely", "description": desc, "found_at": now()})
    log.info(f"WeWorkRemotely: {len(jobs)}")
    return jobs


def scrape_larajobs(cfg: dict) -> list[dict]:
    jobs = []
    soup = fetch_rss("https://larajobs.com/feed")
    if not soup:
        return jobs
    for item in soup.find_all("item"):
        t_el = item.find("title")
        d_el = item.find("description")
        if not t_el:
            continue
        title = t_el.get_text(strip=True)
        url   = rss_link(item)
        desc  = d_el.get_text(strip=True) if d_el else ""
        if is_relevant(title, desc, cfg):
            jobs.append({"id": make_id(title, url), "title": title, "url": url,
                         "source": "LaraJobs", "description": desc, "found_at": now()})
    log.info(f"LaraJobs: {len(jobs)}")
    return jobs


def scrape_workingnomads(cfg: dict) -> list[dict]:
    jobs = []
    try:
        r = requests.get(
            "https://www.workingnomads.com/api/exposed_jobs/?category=development",
            headers={**HEADERS, "Accept": "application/json"}, timeout=20,
        )
        r.raise_for_status()
        for item in r.json():
            title = item.get("title", "")
            url   = item.get("url", "") or f"https://www.workingnomads.com/jobs/{item.get('slug','')}"
            desc  = item.get("description", "")
            if is_relevant(title, desc, cfg):
                jobs.append({"id": make_id(title, url), "title": title, "url": url,
                             "source": "Working Nomads", "description": desc[:500], "found_at": now()})
    except Exception as e:
        log.warning(f"WorkingNomads error: {e}")
    log.info(f"WorkingNomads: {len(jobs)}")
    return jobs


def scrape_remoteok(cfg: dict) -> list[dict]:
    jobs = []
    try:
        r = requests.get(
            "https://remoteok.com/api",
            headers={**HEADERS, "Accept": "application/json", "Referer": "https://remoteok.com/"},
            timeout=20,
        )
        r.raise_for_status()
        for item in r.json():
            if not isinstance(item, dict):
                continue
            title = item.get("position", "")
            tags  = " ".join(item.get("tags", []))
            desc  = item.get("description", "")
            url   = item.get("url", "") or f"https://remoteok.com/remote-jobs/{item.get('id','')}"
            if is_relevant(title, f"{tags} {desc}", cfg):
                jobs.append({"id": make_id(title, url), "title": title, "url": url,
                             "source": "RemoteOK", "description": f"{tags}", "found_at": now()})
    except Exception as e:
        log.warning(f"RemoteOK error: {e}")
    log.info(f"RemoteOK: {len(jobs)}")
    return jobs


def scrape_himalayas(cfg: dict) -> list[dict]:
    jobs  = []
    query = cfg.get("query", "php laravel").replace(" ", ",")
    soup  = fetch_rss(f"https://himalayas.app/jobs/rss?skills={query}")
    if not soup:
        return jobs
    for item in soup.find_all("item"):
        t_el = item.find("title")
        d_el = item.find("description")
        if not t_el:
            continue
        title = t_el.get_text(strip=True)
        url   = rss_link(item)
        desc  = d_el.get_text(strip=True) if d_el else ""
        if is_relevant(title, desc, cfg):
            jobs.append({"id": make_id(title, url), "title": title, "url": url,
                         "source": "Himalayas", "description": desc[:500], "found_at": now()})
    log.info(f"Himalayas: {len(jobs)}")
    return jobs


def scrape_remotive(cfg: dict) -> list[dict]:
    jobs = []
    soup = fetch_rss("https://remotive.com/remote-jobs/feed/software-development")
    if not soup:
        return jobs
    for item in soup.find_all("item"):
        t_el = item.find("title")
        d_el = item.find("description")
        if not t_el:
            continue
        title = t_el.get_text(strip=True)
        url   = rss_link(item)
        desc  = d_el.get_text(strip=True) if d_el else ""
        if is_relevant(title, desc, cfg):
            jobs.append({"id": make_id(title, url), "title": title, "url": url,
                         "source": "Remotive", "description": desc[:500], "found_at": now()})
    log.info(f"Remotive: {len(jobs)}")
    return jobs


def scrape_jobicy(cfg: dict) -> list[dict]:
    jobs     = []
    seen_ids: set = set()
    keywords = cfg.get("keywords_include", ["php", "laravel"])
    for kw in keywords[:3]:
        try:
            r = requests.get(
                f"https://jobicy.com/api/v2/remote-jobs?count=50&tag={kw}",
                headers={**HEADERS, "Accept": "application/json"}, timeout=20,
            )
            r.raise_for_status()
            data = r.json()
            if "jobs" not in data:
                continue
            for item in data["jobs"]:
                jid   = str(item.get("id", ""))
                if jid in seen_ids:
                    continue
                title = item.get("jobTitle", "")
                url   = item.get("url", "")
                desc  = item.get("jobExcerpt", "")
                if is_relevant(title, desc, cfg):
                    seen_ids.add(jid)
                    jobs.append({"id": make_id(title, url), "title": title, "url": url,
                                 "source": "Jobicy", "description": desc, "found_at": now()})
        except Exception as e:
            log.warning(f"Jobicy error (tag={kw}): {e}")
    log.info(f"Jobicy: {len(jobs)}")
    return jobs


def scrape_jobsfordev(cfg: dict) -> list[dict]:
    jobs = []
    soup = fetch_rss("https://jobsfor.dev/feed")
    if not soup:
        return jobs
    for item in soup.find_all("item"):
        t_el = item.find("title")
        d_el = item.find("description")
        if not t_el:
            continue
        title = t_el.get_text(strip=True)
        url   = rss_link(item)
        desc  = d_el.get_text(strip=True) if d_el else ""
        if is_relevant(title, desc, cfg):
            jobs.append({"id": make_id(title, url), "title": title, "url": url,
                         "source": "Jobsfor.dev", "description": desc[:500], "found_at": now()})
    log.info(f"Jobsfor.dev: {len(jobs)}")
    return jobs


def scrape_reddit(cfg: dict) -> list[dict]:
    jobs       = []
    subreddits = cfg.get("subreddits", ["forhire", "freelance"])
    flairs     = [f.lower() for f in cfg.get("flair_filter", [])]

    rss_headers = {
        "User-Agent": "Mozilla/5.0 (compatible; JobHubBot/1.0; +https://github.com/jobhub)",
        "Accept": "application/rss+xml, application/xml, text/xml",
    }

    for sub in subreddits:
        try:
            r = requests.get(
                f"https://www.reddit.com/r/{sub}/new/.rss?limit=50",
                headers=rss_headers, timeout=20,
            )
            r.raise_for_status()

            try:
                soup = BeautifulSoup(r.text, "lxml-xml")
            except Exception:
                soup = BeautifulSoup(r.text, "html.parser")

            entries = soup.find_all("entry")
            if not entries:
                entries = soup.find_all("item")

            for entry in entries:
                t_el  = entry.find("title")
                title = t_el.get_text(strip=True) if t_el else ""
                if not title:
                    continue

                url = ""
                link_el = entry.find("link")
                if link_el:
                    url = link_el.get("href", "") or link_el.get_text(strip=True)
                if not url:
                    url = rss_link(entry)
                if not url:
                    continue

                content_el = entry.find("content") or entry.find("description") or entry.find("summary")
                raw_body   = content_el.get_text(strip=True) if content_el else ""
                body_soup  = BeautifulSoup(raw_body, "html.parser")
                body       = body_soup.get_text(" ", strip=True)[:400]

                title_lower = title.lower()
                if flairs:
                    flair_ok = any(f.strip("[]") in title_lower for f in flairs)
                    if not flair_ok and sub in ("forhire", "freelance"):
                        hiring_words = ["hiring", "for hire", "[h]", "[fh]", "looking for dev",
                                        "need a dev", "need developer", "need backend"]
                        if not any(w in title_lower for w in hiring_words):
                            continue

                if is_relevant(title, body, cfg):
                    jobs.append({
                        "id":          make_id(title, url),
                        "title":       f"[r/{sub}] {title}",
                        "url":         url,
                        "source":      f"Reddit r/{sub}",
                        "description": body,
                        "found_at":    now(),
                    })

        except Exception as e:
            log.warning(f"Reddit r/{sub} error: {e}")

    log.info(f"Reddit: {len(jobs)}")
    return jobs


def scrape_linkedin(cfg: dict) -> list[dict]:
    if cfg.get("run_locally_only", False):
        log.info("LinkedIn: configurado como run_locally_only — saltando")
        return []

    jobs     = []
    seen_ids: set = set()
    queries  = cfg.get("queries", ["php laravel backend", "symfony backend developer"])

    li_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept":          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer":         "https://www.google.com/",
    }

    for query in queries:
        try:
            search_url = (
                "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
                f"?keywords={requests.utils.quote(query)}"
                "&location=Worldwide&f_WT=2&sortBy=DD&start=0"
            )
            r = requests.get(search_url, headers=li_headers, timeout=25)

            if r.status_code == 429:
                log.warning("LinkedIn: rate limit (429)")
                break
            if r.status_code != 200:
                log.warning(f"LinkedIn: status {r.status_code} para query '{query}'")
                continue

            soup  = BeautifulSoup(r.text, "html.parser")
            cards = soup.find_all("li")

            for card in cards:
                base_card = card.find("div", {"data-entity-urn": True})
                if not base_card:
                    base_card = card.find(attrs={"data-job-id": True})
                if not base_card:
                    continue

                urn = base_card.get("data-entity-urn", "") or base_card.get("data-job-id", "")
                jid = urn.split(":")[-1] if ":" in urn else urn
                if not jid or jid in seen_ids:
                    continue
                seen_ids.add(jid)

                title_el = card.find("h3") or card.find(class_=lambda c: c and "title" in c.lower())
                title = title_el.get_text(strip=True) if title_el else ""
                if not title:
                    continue

                company_el = card.find("h4") or card.find(class_=lambda c: c and "company" in c.lower())
                company = company_el.get_text(strip=True) if company_el else ""

                link_el = card.find("a", href=True)
                url = ""
                if link_el:
                    href = link_el["href"]
                    url  = href if href.startswith("http") else f"https://www.linkedin.com{href}"
                    url  = url.split("?")[0] if "?" in url else url
                if not url:
                    url = f"https://www.linkedin.com/jobs/view/{jid}"

                loc_el   = card.find(class_=lambda c: c and "location" in c.lower())
                location = loc_el.get_text(strip=True) if loc_el else ""
                full_title = f"{title}{' — ' + company if company else ''}"

                if is_relevant(title, location, cfg):
                    jobs.append({
                        "id":          make_id(title, url),
                        "title":       full_title,
                        "url":         url,
                        "source":      "LinkedIn",
                        "description": location,
                        "found_at":    now(),
                    })

            time.sleep(random.uniform(3, 6))

        except Exception as e:
            log.warning(f"LinkedIn error (query='{query}'): {e}")

    log.info(f"LinkedIn: {len(jobs)}")
    return jobs


SCRAPER_MAP = {
    "weworkremotely": scrape_weworkremotely,
    "larajobs":       scrape_larajobs,
    "workingnomads":  scrape_workingnomads,
    "remoteok":       scrape_remoteok,
    "himalayas":      scrape_himalayas,
    "remotive":       scrape_remotive,
    "jobicy":         scrape_jobicy,
    "jobsfordev":     scrape_jobsfordev,
    "reddit":         scrape_reddit,
    "linkedin":       scrape_linkedin,
}


# ── Email ─────────────────────────────────────────────────────────────────────

def send_email(new_jobs: list[dict], config: dict):
    cfg   = config["email"]
    total = len(new_jobs)
    by_source: dict[str, list] = {}
    for job in new_jobs:
        by_source.setdefault(job["source"], []).append(job)

    sections = ""
    for source, items in by_source.items():
        rows = ""
        for j in items:
            score = j.get("score")
            if score is not None:
                color = "#16a34a" if score >= 8 else "#ca8a04" if score >= 6 else "#dc2626"
                badge = f'<span style="color:{color};font-weight:600;font-size:11px;">★ {score}/10</span> · '
            else:
                badge = ""
            reason_line = ""
            if j.get("score_reason"):
                reason_line = f'<br><span style="color:#6b7280;font-size:11px;font-style:italic;">{j["score_reason"]}</span>'
            rows += f"""<tr><td style="padding:10px 12px;border-bottom:1px solid #f0f0f0;">
              <a href="{j['url']}" style="color:#2563eb;font-weight:600;text-decoration:none;font-size:15px;">{j['title']}</a><br>
              <span style="color:#6b7280;font-size:12px;">{j.get('description','')[:120]}</span><br>
              {badge}<span style="color:#9ca3af;font-size:11px;">{j['found_at']}</span>{reason_line}
            </td></tr>"""

        sections += f"""
        <div style="margin-bottom:28px;">
          <h3 style="margin:0 0 10px;color:#111827;font-size:16px;border-left:4px solid #2563eb;padding-left:10px;">
            {source} <span style="color:#6b7280;font-weight:400;font-size:13px;">({len(items)})</span>
          </h3>
          <table width="100%" cellpadding="0" cellspacing="0"
            style="background:#fff;border:1px solid #e5e7eb;border-radius:8px;overflow:hidden;">{rows}</table>
        </div>"""

    html = f"""<!DOCTYPE html><html><body style="margin:0;padding:0;background:#f9fafb;font-family:system-ui,sans-serif;">
    <div style="max-width:660px;margin:32px auto;padding:24px;">
      <div style="background:#2563eb;border-radius:10px 10px 0 0;padding:20px 24px;">
        <h1 style="margin:0;color:#fff;font-size:20px;">🔔 {total} nueva{"s ofertas" if total>1 else " oferta"}</h1>
        <p style="margin:6px 0 0;color:#bfdbfe;font-size:13px;">{datetime.utcnow().strftime("%d %b %Y, %H:%M")} UTC · <a href="http://localhost:5001" style="color:#bfdbfe;">Ver dashboard →</a></p>
      </div>
      <div style="background:#fff;border:1px solid #e5e7eb;border-top:none;border-radius:0 0 10px 10px;padding:24px;">
        {sections}
      </div>
    </div></body></html>"""

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"[Job Hub] {total} nueva{'s' if total>1 else ''} oferta{'s' if total>1 else ''} — {datetime.utcnow().strftime('%d %b %H:%M')}"
    msg["From"]    = cfg["from_email"]
    msg["To"]      = cfg["to_email"]
    msg.attach(MIMEText(html, "html"))

    with smtplib.SMTP_SSL(cfg["smtp_host"], cfg["smtp_port"]) as server:
        server.login(cfg["from_email"], cfg["password"])
        server.sendmail(cfg["from_email"], cfg["to_email"], msg.as_string())
    log.info(f"Email enviado — {total} ofertas")


# ── Main loop ─────────────────────────────────────────────────────────────────

def run_once(config: dict) -> list[dict]:
    all_jobs = []
    for platform, fn in SCRAPER_MAP.items():
        pcfg = config.get("searches", {}).get(platform, {})
        if not pcfg.get("enabled", True):
            continue
        try:
            all_jobs.extend(fn(pcfg))
        except Exception as e:
            log.error(f"Error en {platform}: {e}")
    return score_and_save_jobs(all_jobs, config, save_jobs)


def main():
    init_db()
    config   = load_config()
    interval = config.get("check_interval_minutes", 720) * 60

    log.info("=" * 50)
    log.info("Job Hub Scraper — iniciado")
    log.info(f"DB: {DB_PATH}")
    log.info(f"Intervalo: cada {config.get('check_interval_minutes', 720)} min")
    log.info("=" * 50)

    while True:
        log.info("── Revisando fuentes ──")
        config   = load_config()
        new_jobs = run_once(config)
        if new_jobs:
            log.info(f"✅ {len(new_jobs)} nuevas — enviando email")
            try:
                send_email(new_jobs, config)
            except Exception as e:
                log.error(f"Email error: {e}")
        else:
            log.info("Sin novedades.")
        log.info(f"Próxima revisión en {config.get('check_interval_minutes', 720)} min\n")
        time.sleep(interval)


if __name__ == "__main__":
    main()
