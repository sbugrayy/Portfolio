# BUĞRA.AI — Digital Clone Portfolio

> "You won't read a portfolio — you'll talk to me."

A futuristic, RAG-powered AI avatar portfolio. Instead of scrolling through a static page, visitors have a real conversation with my digital clone, backed by a knowledge base built from my actual experience.

**Live:** [bugrayildirim.tr](https://bugrayildirim.tr)

---

## Features

| Feature | Description |
|---|---|
| **AI Avatar** | RAG pipeline answers questions as me, in first person |
| **3D Sphere** | Three.js vertex displacement, reacts to audio FFT |
| **Procedural Music** | Tone.js 4-stem ambient soundtrack, state-driven |
| **Source Cards** | Real project cards surfaced from RAG metadata |
| **Typing Effect** | 28ms/char character-by-character animation |
| **Multilingual** | Responds in Turkish or English based on input |
| **Mobile Fallback** | Graceful warning screen below 768px |

---

## Architecture

```
https://bugrayildirim.tr
        │  Caddy (HTTPS)
┌───────▼─────────────────────────────┐
│  web — nginx (Docker)               │
│  React + Vite + Three.js + Tone.js  │
└───────┬─────────────────────────────┘
        │ /api/*
┌───────▼─────────────────────────────┐
│  api — FastAPI (Docker)             │
│  LangChain + ChromaDB + embeddings  │
└───────┬─────────────────────────────┘
        │ OpenAI-compatible API
     Evren (gemma-4-31b)
```

**RAG Pipeline:**
`knowledge.json` → record-level documents + always-on profile digest → entity / intent pinning + hybrid retrieval (multilingual embeddings in ChromaDB + BM25, fused with RRF) → LLM (Evren, gemma-4-31b with fallback models) → grounded first-person answer + source cards

- **Never stale:** the index stores a fingerprint of the compiled documents and the embedding model; when `knowledge.json` changes, the backend rebuilds it on the next request.
- **No orphan chunks:** every project / role / degree is one self-contained document, so details are never separated from the record they belong to.
- **Complete list answers:** a compact profile digest (all projects, roles, education, contact) is part of every prompt, so "what projects have you built?" never depends on top-k luck.
- **Follow-ups:** "and which models did you use there?" carries the previous turn's project or company into retrieval.
- **Honest unknowns:** a technology → usage map and an off-topic gate keep the clone from inventing projects or experience.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Frontend | React 18, Vite, JavaScript, CSS Modules |
| 3D / WebGL | Three.js, @react-three/fiber, @react-three/drei |
| Animation | Framer Motion |
| Audio | Tone.js (procedural 4-stem music) |
| State | Zustand |
| Backend | Python, FastAPI, Uvicorn |
| AI / RAG | LangChain, ChromaDB + BM25 hybrid retrieval, any OpenAI-compatible LLM API (default: Evren, gemma-4-31b) |
| Embeddings | sentence-transformers (multilingual, configurable via `LOCAL_EMBEDDING_MODEL`) |
| Deployment | Docker Compose on a single server, behind Caddy |

---

## Local Development

### Prerequisites
- Node.js 18+
- Python 3.11+
- API key for an OpenAI-compatible LLM service (default: Evren; set `LLM_BASE_URL` for another)

### 1. Clone & configure

```bash
git clone https://github.com/sbugrayy/Portfolio.git
cd Portfolio
```

Create `.env` in the root:
```env
LLM_API_KEY=your_key_here
```

### 2. Backend

```bash
cd backend
python -m venv venv
venv\Scripts\activate        # Windows
# source venv/bin/activate   # macOS/Linux

pip install -r requirements.txt
python build_knowledge_base.py   # builds ChromaDB from knowledge.json
uvicorn main:app --reload        # http://localhost:8000
```

### 3. Frontend

```bash
cd frontend
npm install
npm run dev   # http://localhost:5173
```

---

## Self-hosted deployment (Docker)

`docker-compose.yml` runs the whole site on one server: nginx serves the built frontend and forwards `/api/*` to the backend, so no CORS setup is needed.

```bash
cp .env.example .env            # set LLM_API_KEY
docker compose up -d --build    # http://127.0.0.1:4100
```

It listens on `127.0.0.1` only; put an HTTPS reverse proxy (e.g. Caddy) in front of it. To update: `git pull --ff-only && docker compose up -d --build`.

---

## API

```
GET  /health  →  { "status": "ok", "vectorstore": true }
POST /chat         →  { "answer": string, "sources": [...], "stem_hint": string }
POST /chat/stream  →  Server-Sent Events: delta* → done (used by the site; 429 when a visitor asks too much)
```

**Request body:**
```json
{
  "query": "What projects have you built?",
  "history": [
    { "role": "user", "content": "..." },
    { "role": "assistant", "content": "..." }
  ]
}
```

---

## Knowledge Base

Edit `backend/data/knowledge.json` — it is the single source for both the clone and the website (`site` fields hold the TR/EN card texts; `npm run dev`/`build` regenerates `frontend/src/data/content.generated.json`, commit it too). The running backend picks up the change and rebuilds the index automatically. Optional `aliases` on projects, roles and schools let visitors refer to them by nickname ("textile defect project" → SFDDS).

```bash
cd backend
python build_knowledge_base.py --show   # inspect the compiled documents and profile digest
python eval/run_eval.py                 # retrieval regression check (offline, free)
python eval/run_eval.py --e2e           # + real LLM answers checked against rules (uses LLM quota)
```

---

## License

MIT
