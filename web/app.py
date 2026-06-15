"""
Job Hub — Dashboard Web
Flask app que sirve el dashboard y expone una API JSON para el frontend.
"""

import os
import sqlite3
from datetime import datetime, timedelta
from flask import Flask, jsonify, render_template, request

app = Flask(__name__)
DB_PATH = os.environ.get("DB_PATH", "/data/jobs.db")


def get_db():
    # Crea la DB y tabla mínima si no existe todavía (scraper puede no haber corrido)
    import os
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id           TEXT PRIMARY KEY,
            title        TEXT NOT NULL,
            url          TEXT NOT NULL,
            source       TEXT NOT NULL,
            description  TEXT DEFAULT \'\',
            found_at     TEXT NOT NULL,
            status       TEXT DEFAULT \'new\',
            score        INTEGER DEFAULT NULL,
            score_reason TEXT DEFAULT \'\'
        )
    """)
    con.commit()
    return con


# ── API ───────────────────────────────────────────────────────────────────────

@app.get("/api/jobs")
def api_jobs():
    source  = request.args.get("source", "")
    status  = request.args.get("status", "")
    q       = request.args.get("q", "").lower()
    limit   = int(request.args.get("limit", 100))
    offset  = int(request.args.get("offset", 0))

    sql    = "SELECT * FROM jobs WHERE 1=1"
    params = []

    if source:
        sql += " AND source=?"
        params.append(source)
    if status:
        sql += " AND status=?"
        params.append(status)
    if q:
        sql += " AND (LOWER(title) LIKE ? OR LOWER(description) LIKE ?)"
        params += [f"%{q}%", f"%{q}%"]

    # Total count
    con       = get_db()
    total     = con.execute(f"SELECT COUNT(*) FROM ({sql})", params).fetchone()[0]
    sql      += " ORDER BY found_at DESC LIMIT ? OFFSET ?"
    params   += [limit, offset]
    rows      = con.execute(sql, params).fetchall()
    con.close()

    return jsonify({
        "total": total,
        "jobs": [dict(r) for r in rows],
    })


@app.patch("/api/jobs/<job_id>")
def api_update_job(job_id):
    data   = request.get_json()
    status = data.get("status")
    if status not in ("new", "interesting", "applied", "discarded"):
        return jsonify({"error": "invalid status"}), 400
    con = get_db()
    con.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
    con.commit()
    con.close()
    return jsonify({"ok": True})


@app.get("/api/stats")
def api_stats():
    con = get_db()

    # Totales por status
    by_status = {
        r["status"]: r["cnt"]
        for r in con.execute(
            "SELECT status, COUNT(*) as cnt FROM jobs GROUP BY status"
        ).fetchall()
    }

    # Totales por fuente
    by_source = {
        r["source"]: r["cnt"]
        for r in con.execute(
            "SELECT source, COUNT(*) as cnt FROM jobs GROUP BY source ORDER BY cnt DESC"
        ).fetchall()
    }

    # Ofertas por día (últimos 14 días)
    by_day = {
        r["day"]: r["cnt"]
        for r in con.execute("""
            SELECT SUBSTR(found_at,1,10) as day, COUNT(*) as cnt
            FROM jobs
            WHERE found_at >= date('now','-14 days')
            GROUP BY day ORDER BY day
        """).fetchall()
    }

    # Últimas 24h
    last_24h = con.execute(
        "SELECT COUNT(*) FROM jobs WHERE found_at >= datetime('now','-1 day')"
    ).fetchone()[0]

    con.close()
    return jsonify({
        "by_status": by_status,
        "by_source": by_source,
        "by_day":    by_day,
        "last_24h":  last_24h,
        "total":     sum(by_status.values()),
    })


@app.get("/api/sources")
def api_sources():
    con  = get_db()
    rows = con.execute(
        "SELECT DISTINCT source FROM jobs ORDER BY source"
    ).fetchall()
    con.close()
    return jsonify([r["source"] for r in rows])


@app.get("/api/jobs/apply-guide")
def api_apply_guide():
    """
    Para cada oferta interesante, analiza con Ollama qué se necesita para aplicar.
    Usa la descripción ya guardada en la DB — no hace scraping externo.
    """
    import urllib.request, json as jsonlib, os

    OLLAMA_URL   = os.environ.get("OLLAMA_URL",   "http://host.docker.internal:11434")
    OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2")

    con  = get_db()
    jobs = con.execute(
        "SELECT * FROM jobs WHERE status='interesting' ORDER BY score DESC, found_at DESC"
    ).fetchall()
    con.close()

    results = []
    for job in jobs:
        j = dict(job)

        prompt = f"""Analiza esta oferta de trabajo y extrae la información de forma concisa.
Responde SOLO con JSON válido, sin texto extra:
{{
  "apply_url": "<URL directa de aplicación si la hay en la descripción, sino null>",
  "requirements": ["req 1", "req 2", "req 3"],
  "nice_to_have": ["item 1", "item 2"],
  "company_notes": "<una línea sobre la empresa/equipo si hay info>",
  "estimated_effort": "bajo|medio|alto"
}}

Oferta:
Título: {j['title']}
URL: {j['url']}
Descripción: {j.get('description', '')[:600]}
Razón del score: {j.get('score_reason', '')}
"""
        analysis = {
            "apply_url": None,
            "requirements": [],
            "nice_to_have": [],
            "company_notes": "",
            "estimated_effort": "medio",
            "error": None,
        }
        try:
            payload = jsonlib.dumps({
                "model": OLLAMA_MODEL,
                "prompt": prompt,
                "stream": False,
                "format": "json",
            }).encode()
            req  = urllib.request.Request(
                f"{OLLAMA_URL}/api/generate",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                raw  = jsonlib.loads(resp.read())["response"]
                raw  = raw.replace("```json","").replace("```","").strip()
                parsed = jsonlib.loads(raw)
                analysis.update({k: v for k, v in parsed.items() if k in analysis})
        except Exception as e:
            analysis["error"] = str(e)

        results.append({**j, "analysis": analysis})

    return jsonify(results)


@app.get("/")
def index():
    return render_template("index.html")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
