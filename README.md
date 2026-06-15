# Job Hub

Scraper de ofertas de trabajo remotas con scoring por IA. Busca en 10 fuentes,
puntúa cada oferta contra el perfil del candidato con Claude, y envía un email
solo con las más relevantes.

## Estructura

```
job_hub/
├── scraper/
│   ├── scraper.py        # Loop principal + todos los scrapers
│   ├── scorer.py         # Scoring con Claude API
│   ├── config.json       # Configuración (editar antes de correr)
│   ├── requirements.txt
│   └── Dockerfile
├── web/
│   ├── app.py            # Dashboard Flask
│   ├── templates/
│   │   └── index.html
│   ├── requirements.txt
│   └── Dockerfile
├── data/                 # SQLite (generado automáticamente)
└── docker-compose.yml
```

## Setup

### 1. Configurar credenciales

Editar `scraper/config.json`:
```json
"email": {
    "from_email": "tu@gmail.com",
    "password":   "xxxx xxxx xxxx xxxx",   ← App Password de Google
    "to_email":   "tu@gmail.com"
}
```

Para generar un App Password de Gmail:
→ myaccount.google.com → Seguridad → Verificación en 2 pasos → Contraseñas de aplicación

### 2. Obtener API key de Anthropic (para el scoring)

→ console.anthropic.com → API Keys → Create Key

### 3. Levantar

```bash
# Exportar el API key (o ponerlo en un archivo .env)
export ANTHROPIC_API_KEY=sk-ant-...

# Construir y levantar
docker compose up --build -d

# Ver logs del scraper
docker compose logs -f scraper
```

### 4. Ver el dashboard

→ http://localhost:5001

## Scoring

El scraper usa `claude-haiku-4-5-20251001` para puntuar cada oferta del 0 al 10.
Solo pasan al email las que superan el umbral (default: 7).

Configurar en `config.json`:
```json
"scoring": {
    "enabled": true,
    "threshold": 7,
    "model": "claude-haiku-4-5-20251001"
}
```

Para deshabilitar el scoring: `"enabled": false`

## Comandos útiles

```bash
# Levantar todo
docker compose up --build -d

# Detener
docker compose down

# Ver logs en vivo
docker compose logs -f scraper
docker compose logs -f web

# Reiniciar solo el scraper (tras cambiar config.json)
docker compose restart scraper

# Acceder a la DB directamente
sqlite3 data/jobs.db "SELECT score, title FROM jobs ORDER BY score DESC LIMIT 20;"

# Forzar una ronda de scraping ahora (sin esperar el intervalo)
docker compose exec scraper python -c "
import json, scraper, scorer
cfg = json.load(open('/app/config.json'))
scraper.init_db()
new = scraper.run_once(cfg)
print(f'{len(new)} nuevas ofertas')
"

# Probar el scorer de forma aislada
docker compose exec scraper python scorer.py
```

## Variables de entorno

| Variable | Descripción |
|---|---|
| `ANTHROPIC_API_KEY` | API key de Anthropic (requerida para scoring) |
| `DB_PATH` | Ruta a la base SQLite (default: `/data/jobs.db`) |

## Fuentes soportadas

- We Work Remotely
- LaraJobs
- Working Nomads
- RemoteOK
- Himalayas
- Remotive
- Jobicy
- Jobsfor.dev
- Reddit (r/forhire, r/freelance, etc.)
- LinkedIn (guest API, puede dar 429 desde Docker)
