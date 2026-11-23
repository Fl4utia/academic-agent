# 📚 Academic Agent: preguntas y respuestas sobre un survey Q1

Agente RAG que responde preguntas **solo con base en un artículo survey** (texto, tablas y figuras), con citas de página, UI de chat en React y un panel `/admin` con estadísticas de uso.

## Arquitectura

```mermaid
flowchart LR
    U[Usuario] -->|HTTPS| NG[ngrok]
    NG --> FE[React + nginx :8080]
    FE -->|/api| BE[FastAPI + Pydantic AI]
    BE <-->|caché respuestas, embeddings, historial| R[(Redis)]
    BE -->|log preguntas, tokens, latencia| PG[(PostgreSQL)]
    BE -->|tool: buscar_en_paper| OS[(OpenSearch BM25 + kNN)]
    BE -->|LLM de respuesta| OL[Ollama · nemotron-3-nano]
    BE -->|embedding de la consulta| VE[vLLM · Nemotron-3-Embed]
    BE -.->|opcional| VR[vLLM · nemotron-rerank]

    subgraph Ingesta [Ingesta offline]
      PDF[PDF del survey] --> DL[Docling: layout, tablas, figuras]
      DL -->|imágenes de figuras| VLM[vLLM · Qwen2.5-VL-7B]
      DL -->|chunks| VE2[vLLM · embeddings]
      VLM --> VE2 --> OS
    end
```

### ¿Dónde se usa cada pieza del stack?

| Tecnología | Uso en el proyecto | Archivo |
|---|---|---|
| **Docling** | Convierte el PDF: estructura, tablas, figuras, *chunking* jerárquico (`HybridChunker`) | `backend/app/ingest.py` |
| **Hugging Face** | Descarga de modelos (embeddings, VLM, reranker, modelos de layout de Docling) y del tokenizer | `docker-compose.yml`, `ingest.py` |
| **vLLM** | Sirve 3 modelos con API OpenAI: embeddings, Qwen2.5-VL (describe figuras) y reranker opcional | `docker-compose.yml` |
| **Ollama** | Sirve `nemotron-3-nano`, el LLM que razona y redacta la respuesta | `backend/app/agent.py` |
| **Pydantic AI** | El agente: instrucciones, herramienta `buscar_en_paper`, historial y conteo de tokens | `backend/app/agent.py` |
| **OpenSearch** | Base de conocimiento: búsqueda híbrida BM25 + vectorial (HNSW) con fusión RRF | `backend/app/retrieval.py` |
| **Redis** | Caché de respuestas, caché de embeddings de consultas e historial por sesión | `backend/app/cache.py` |
| **PostgreSQL** | Guarda cada interacción: pregunta, respuesta, tokens in/out, latencia, fuentes, feedback | `backend/app/db.py` |
| **React** | Chat con citas y fuentes (incluye miniaturas de figuras) + `/admin` con KPIs y gráficas | `frontend/src` |
| **Docker** | Todo se levanta con `docker compose` y perfiles (`ingest`, `rerank`, `public`, `tools`) | `docker-compose.yml` |
| **ngrok** | Expone la app a internet con una URL pública | servicio `ngrok` |

### Flujo de una pregunta
1. React manda `POST /api/chat` con la pregunta y el `session_id`.
2. Si es la primera pregunta de la sesión y ya está en **Redis**, se responde desde caché.
3. Si no, el **agente de Pydantic AI** recibe la pregunta y el historial (Redis). El LLM decide llamar a `buscar_en_paper` una o varias veces.
4. La herramienta genera el embedding con **vLLM** (también se cachea), busca en **OpenSearch** por BM25 y kNN, fusiona los resultados con RRF y, si está activado, aplica el *rerank*.
5. El LLM responde citando páginas `[p. N]`. Se guardan los tokens, la latencia y las fuentes en **PostgreSQL**.

## Requisitos

- Docker + Docker Compose v2, **GPU NVIDIA** con [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html).
- Cuenta de Hugging Face (token) y de ngrok (authtoken).
- VRAM orientativa:
  | Componente | VRAM aprox. | ¿Cuándo corre? |
  |---|---|---|
  | nemotron-3-nano (Ollama, cuantizado) | ~20–25 GB | siempre |
  | Nemotron-3-Embed-1B | ~3–4 GB | siempre |
  | Qwen2.5-VL-7B (BF16) | ~18–20 GB | **solo en la ingesta** |
  | rerank-1b | ~3–4 GB | opcional |

  **Con menos VRAM:** primero hagan la ingesta (VLM), apáguenla y luego levanten el LLM; en la ingesta usen `Qwen/Qwen2.5-VL-3B-Instruct` o `--no-vlm`, o cambien `LLM_MODEL` por un modelo más chico de Ollama (p. ej. `qwen3:8b`). Si no tienen GPU, pueden correr el stack en Colab/Kaggle/una VM con GPU y exponerlo con ngrok.

## Puesta en marcha

```bash
cp .env.example .env            # pongan HF_TOKEN, NGROK_AUTHTOKEN, ADMIN_TOKEN
cp ~/Descargas/mi_survey.pdf data/papers/

# 1) Infraestructura + modelos base
docker compose up -d postgres redis opensearch ollama vllm-embed
docker compose up ollama-pull   # descarga nemotron-3-nano (una sola vez)

# 2) Ingesta del paper (levanta Qwen2.5-VL solo para esto)
docker compose --profile ingest run --rm ingest \
    python -m app.ingest /data/papers/mi_survey.pdf --recreate
docker compose stop vllm-vlm    # libera la VRAM del VLM

# 3) App
docker compose up -d backend frontend
#   UI:     http://localhost:8080
#   Admin:  http://localhost:8080/admin   (pide ADMIN_TOKEN)
#   API:    http://localhost:8000/docs

# 4) URL pública con ngrok
docker compose --profile public up -d ngrok
docker compose logs ngrok | grep url=     # o abran http://localhost:4040
```

Extras:
- **Reranker:** `RERANK_ENABLED=true` en `.env`, luego `docker compose --profile rerank up -d vllm-rerank` y `docker compose restart backend`.
- **OpenSearch Dashboards** (para mostrar el índice): `docker compose --profile tools up -d opensearch-dashboards` → http://localhost:5601
- La ingesta deja en `data/processed/` el Markdown completo del paper, los chunks en JSON y las figuras en PNG, útil para revisar qué entendió Docling.
- **Desarrollo del front con hot-reload:** `cd frontend && npm install && npm run dev` (hace proxy de `/api` a `localhost:8000`).

## Correr en Mac Apple Silicon (8 GB)

> MacBook Pro / Air M1 · M2 · M3 con 8 GB de RAM unificada.
> No hay GPU NVIDIA → no hay vLLM.  Ollama corre **nativo** con Metal y sirve tanto el LLM como los embeddings.

### Diferencias respecto al stack original

| Componente | Stack NVIDIA | Stack Mac (8 GB) |
|---|---|---|
| LLM | Ollama `nemotron-3-nano` | Ollama `qwen2.5:3b` (~2 GB) |
| Embeddings | vLLM `Nemotron-3-Embed-1B-BF16` | Ollama `nomic-embed-text` (768 dim, ~274 MB) |
| VLM (ingesta) | vLLM `Qwen2.5-VL-7B` | `--no-vlm` (recomendado con 8 GB) |
| Orquestación | `docker-compose.yml` | `docker-compose.mac.yml` |
| Env file | `.env` | `.env.mac` |
| OpenSearch heap | 1 GB | 512 MB |

### 1 — Instalar herramientas (una sola vez)

```bash
# Homebrew (si aún no lo tienes)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# Ollama  — corre nativo con Metal, sin Docker
brew install ollama
brew services start ollama      # inicia el demonio en background

# ngrok
brew install ngrok/ngrok/ngrok
ngrok config add-authtoken <TU_AUTHTOKEN>   # de https://dashboard.ngrok.com

# Docker Desktop para Mac (si no lo tienes)
# Descarga desde https://www.docker.com/products/docker-desktop/
```

### 2 — Descargar modelos en Ollama

```bash
ollama pull nomic-embed-text   # embeddings 768-dim · 274 MB
ollama pull qwen2.5:3b         # LLM con tool-calling · 2.0 GB
# Verificar:
ollama list
```

### 3 — Configurar el entorno

```bash
cd academic-agent
cp .env.mac .env.mac.local     # (opcional) para no pisar el ejemplo
# Edita .env.mac y pon tus tokens reales:
#   HF_TOKEN      — opcional en Mac (Docling descarga sin token)
#   NGROK_AUTHTOKEN — tu authtoken de ngrok
#   ADMIN_TOKEN   — contraseña del panel /admin
```

### 4 — Copiar el PDF del survey

```bash
cp ~/Descargas/mi_survey.pdf data/papers/survey.pdf
```

### 5 — Levantar la infraestructura

```bash
# Levanta postgres, redis, opensearch (sin vLLM, sin Ollama en Docker)
docker compose -f docker-compose.mac.yml --env-file .env.mac \
    up -d postgres redis opensearch

# Espera ~30 s y verifica que todo esté healthy:
docker compose -f docker-compose.mac.yml ps
```

### 6 — Ingerir el paper

```bash
# --no-vlm omite la descripción de figuras (recomendado con 8 GB)
# Si quieres figuras: ollama pull llava:7b  y quita --no-vlm
docker compose -f docker-compose.mac.yml --env-file .env.mac \
    --profile ingest run --rm ingest \
    python -m app.ingest /data/papers/survey.pdf --recreate --no-vlm
```

> La primera vez Docling descarga sus modelos de layout (~1 GB). Tarda unos minutos.

### 7 — Levantar la app

```bash
docker compose -f docker-compose.mac.yml --env-file .env.mac \
    up -d backend frontend

# Verificar salud:
curl http://localhost:8000/api/health | python3 -m json.tool

# UI:    http://localhost:8080
# Admin: http://localhost:8080/admin   (pide ADMIN_TOKEN)
# API:   http://localhost:8000/docs
```

### 8 — Exponer con ngrok (opcional)

```bash
docker compose -f docker-compose.mac.yml --env-file .env.mac \
    --profile public up -d ngrok

docker compose -f docker-compose.mac.yml logs ngrok | grep url=
# o abre  http://localhost:4040
```

### Solución de problemas Mac

| Síntoma | Causa probable | Solución |
|---|---|---|
| `vllm_embed: error` en `/api/health` | Ollama no corre o el modelo no está descargado | `brew services start ollama` y `ollama pull nomic-embed-text` |
| `ollama: error` en `/api/health` | Backend no alcanza `host.docker.internal:11434` | Verifica que Ollama esté corriendo: `ollama list` |
| Ingesta lenta | Docling descarga modelos la primera vez | Espera; los modelos se cachean en `hf_cache` |
| OpenSearch se cae por OOM | Poco RAM libre | Cierra otras apps; reinicia: `docker compose -f docker-compose.mac.yml --env-file .env.mac restart opensearch` |
| Respuestas pobres sin figuras | Se usó `--no-vlm` | Instala `llava:7b` y vuelve a ingerir sin `--no-vlm` |
| El LLM no llama la herramienta | Modelo muy pequeño | Cambia `LLM_MODEL=qwen2.5:7b` en `.env.mac` y `ollama pull qwen2.5:7b` |

---

## Pruebas: ¿responde lo que dice el paper?

1. Copien `eval/questions.example.json` a `eval/questions.json` y escriban de 15 a 30 preguntas reales sobre **su** paper, con las páginas donde está la respuesta (`expected_pages`) y palabras clave que deben aparecer (`keywords`). Incluyan:
   - preguntas de texto (definiciones, taxonomía, conclusiones),
   - preguntas sobre **tablas** y **figuras** (así prueban Docling + Qwen2.5-VL),
   - 2 o 3 preguntas **fuera del tema**, en las que el agente debe decir que el paper no lo menciona.
2. Ejecuten:
   ```bash
   pip install httpx
   python backend/scripts/eval.py --url http://localhost:8080 --file eval/questions.json
   ```
3. El script reporta el **page hit rate** (recuperación), el **keyword recall** (respuesta), el % de respuestas con cita y la latencia, y guarda `eval/results.csv`. Es buena evidencia para la entrega; pueden comparar con y sin reranker.

## Endpoints

| Método | Ruta | Descripción |
|---|---|---|
| POST | `/api/chat` | `{question, session_id?}` → respuesta, fuentes, tokens, latencia |
| POST | `/api/interactions/{id}/feedback` | `{value: 1 \| -1}` |
| GET | `/api/health` | estado de Redis, Postgres, OpenSearch, Ollama, vLLM |
| GET | `/api/admin/stats` | KPIs + serie diaria *(header `X-Admin-Token`)* |
| GET | `/api/admin/interactions?limit&offset&q` | historial paginado con búsqueda |
| GET | `/api/admin/documents` | papers indexados |

## Sugerencia de reparto para 2 personas

| Persona A: datos y modelos | Persona B: app |
|---|---|
| Elegir el survey Q1 y validar el cuartil (SJR/JCR) | Frontend: chat y `/admin` |
| Docker de vLLM/Ollama y ajuste de VRAM | Backend FastAPI, Redis y Postgres |
| Ingesta con Docling + descripciones de figuras | Agente Pydantic AI (prompt, herramienta) |
| OpenSearch: mapping, búsqueda híbrida, reranker | ngrok, despliegue y demo |
| Set de evaluación + `eval.py` | Métricas del admin + feedback |

> Para elegir el paper: revistas como *ACM Computing Surveys*, *Artificial Intelligence Review* o *IEEE Communications Surveys & Tutorials* publican surveys y suelen estar en Q1. Verifiquen el cuartil del año correspondiente en SCImago o JCR. Si el PDF es escaneado, Docling hace OCR, pero tarda más.

## Solución de problemas

- **vLLM no reconoce `--runner pooling`:** su imagen es anterior a v0.10. Usen `--task embed` (o `--task score` para el reranker), o fijen `VLLM_VERSION` en `.env`.
- **vLLM no soporta un modelo (arquitectura nueva):** actualicen la imagen (`VLLM_VERSION=nightly`) o cambien `EMBED_MODEL` por otro modelo de embeddings soportado (p. ej. `BAAI/bge-m3` o `Qwen/Qwen3-Embedding-0.6B`) y vuelvan a ingerir con `--recreate`, porque cambia la dimensión.
- **Respuestas pobres:** revisen la model card del modelo de embeddings por si pide prefijos (`EMBED_QUERY_PREFIX`/`EMBED_DOC_PREFIX`); suban `TOP_K`; activen el reranker; cambien `TEXT_ANALYZER=spanish` si el paper está en español.
- **El LLM no llama a la herramienta:** verifiquen que el modelo de Ollama soporte *tool calling* (`nemotron-3-nano` sí) y que `OLLAMA_CONTEXT_LENGTH` sea ≥ 8192.
- **`--limit-mm-per-prompt` falla:** en versiones viejas de vLLM la sintaxis es `image=1`.
- **ngrok muestra una página de advertencia:** es normal en el plan gratuito; el front ya manda el header `ngrok-skip-browser-warning` en las llamadas a la API.
- **Seguridad:** cambien `ADMIN_TOKEN` antes de exponer con ngrok; el panel `/admin` lo exige.

## Estructura

```
academic-agent/
├── docker-compose.yml
├── .env.example
├── backend/
│   ├── Dockerfile            # API (ligera)
│   ├── Dockerfile.ingest     # ingesta con Docling (pesada)
│   ├── app/
│   │   ├── main.py           # FastAPI: chat + admin
│   │   ├── agent.py          # Pydantic AI + herramienta buscar_en_paper
│   │   ├── retrieval.py      # OpenSearch híbrido + RRF + rerank
│   │   ├── cache.py          # Redis
│   │   ├── db.py             # PostgreSQL
│   │   ├── ingest.py         # Docling + Qwen2.5-VL + embeddings
│   │   └── config.py / schemas.py
│   └── scripts/eval.py
├── frontend/                 # React + Vite, servido con nginx
├── eval/questions.example.json
└── data/papers/              # aquí va su PDF
```
