"""
scorer.py — Scoring de ofertas con Ollama (local, gratis)
Requiere Ollama corriendo en el host: https://ollama.com
Modelos recomendados: llama3.2, mistral, qwen2.5

Instalar Ollama y bajar un modelo:
    curl -fsSL https://ollama.com/install.sh | sh
    ollama pull llama3.2
"""

import json
import logging
import os
import time

import requests

log = logging.getLogger(__name__)

OLLAMA_URL   = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2")

CANDIDATE_PROFILE = """
Gabriela Martínez — Senior Backend Engineer
- 10+ años de experiencia en PHP (Symfony, Laravel)
- Bases de datos: MySQL, PostgreSQL, MongoDB, Redis, Elasticsearch
- Infraestructura: Docker, Kubernetes, CI/CD
- REST APIs, GraphQL, WebSockets
- Busca posición remota o híbrida
- Fortalezas: debugging producción, sistemas complejos, colaboración con producto
"""

SYSTEM_PROMPT = """Eres un evaluador de ofertas de trabajo. Puntúa qué tan buena
oportunidad representa la oferta para el candidato.

Responde SOLO con JSON válido, sin texto extra, sin explicaciones, sin backticks:
{"score": <entero 0-10>, "reason": "<una línea corta>"}

Criterios:
10 = Match perfecto: PHP/Symfony/Laravel + remoto + senior
8-9 = Muy bueno: stack compatible, seniority correcto
6-7 = Aceptable: PHP presente, algo menor no encaja
4-5 = Marginal: stack diferente o seniority incorrecto
1-3 = Pobre: tecnología incompatible o presencial obligatorio
0   = Irrelevante: sin relación alguna"""


def score_job(title: str, description: str, model: str = None, retries: int = 2) -> dict:
    model  = model or OLLAMA_MODEL
    prompt = f"""{SYSTEM_PROMPT}

Candidato:
{CANDIDATE_PROFILE}

Oferta:
Título: {title}
Descripción: {description[:400]}

Responde solo con JSON:"""

    for attempt in range(retries + 1):
        try:
            r = requests.post(
                f"{OLLAMA_URL}/api/generate",
                json={"model": model, "prompt": prompt, "stream": False, "format": "json"},
                timeout=60,
            )
            r.raise_for_status()
            raw = r.json().get("response", "").strip()
            raw = raw.replace("```json", "").replace("```", "").strip()
            result = json.loads(raw)
            score = max(0, min(10, int(result.get("score", 5))))
            return {"score": score, "reason": str(result.get("reason", ""))}

        except requests.exceptions.ConnectionError:
            log.warning("Ollama no disponible — ¿está corriendo? ejecuta: ollama serve")
            break
        except json.JSONDecodeError as e:
            log.warning(f"Scorer: JSON inválido (intento {attempt+1}): {e}")
        except Exception as e:
            log.warning(f"Scorer: error (intento {attempt+1}): {e}")
            if attempt < retries:
                time.sleep(2)

    return {"score": 5, "reason": "error de scoring — incluida por precaución"}


def score_and_save_jobs(jobs: list[dict], config: dict, save_fn) -> list[dict]:
    scoring_cfg = config.get("scoring", {})
    if not scoring_cfg.get("enabled", False):
        return save_fn(jobs)

    threshold = scoring_cfg.get("threshold", 7)
    model     = scoring_cfg.get("model", OLLAMA_MODEL)
    total     = len(jobs)

    log.info(f"Scoring {total} ofertas con Ollama ({model}, umbral={threshold})...")

    for i, job in enumerate(jobs, 1):
        result = score_job(job["title"], job.get("description", ""), model=model)
        job["score"]        = result["score"]
        job["score_reason"] = result["reason"]
        icon = "✓" if job["score"] >= threshold else "✗"
        log.info(f"  [{i}/{total}] {job['score']:2d}/10 {icon} — {job['title'][:60]}")

    passing = [j for j in jobs if j["score"] >= threshold]
    log.info(f"Scoring completo: {len(passing)}/{total} pasan el umbral")
    return save_fn(passing) if passing else []
