# Enterprise-RAG-AI

uv venv --python 3.13

uv pip install -r requirements.txt

<div align="center">

# Enterprise RAG AI

**Production-ready, multi-tenant Retrieval-Augmented Generation platform deployed on AWS ECS Fargate behind Amazon CloudFront.**

[![Live Demo](https://img.shields.io/badge/Live%20Demo-CloudFront%20HTTPS-FF9900?style=for-the-badge&logo=amazonaws&logoColor=white)]
[![Python](https://img.shields.io/badge/Python-3.13-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![AWS Bedrock](https://img.shields.io/badge/AWS-Bedrock%20%7C%20ECS%20Fargate-232F3E?style=for-the-badge&logo=amazonaws&logoColor=white)](https://aws.amazon.com/bedrock/)
[![Pinecone](https://img.shields.io/badge/Vector%20DB-Pinecone-000000?style=for-the-badge&logo=pinecone&logoColor=white)](https://www.pinecone.io/)
[![Langfuse](https://img.shields.io/badge/Observability-Langfuse-111827?style=for-the-badge)](https://langfuse.com/)
[![Ragas](https://img.shields.io/badge/Eval-Ragas-4F46E5?style=for-the-badge)](https://docs.ragas.io/)

[Live Demo] · [API Docs](https://fastapi.tiangolo.com/) · [Architecture](#-architecture) · [Benchmarks](#-evaluation--benchmarks) · [Local Setup](#-getting-started)

</div>

---

## Overview

**Enterprise RAG AI** is a full-stack, multi-tenant RAG platform engineered for real-world enterprise constraints: tenant isolation, low-latency streaming, deterministic guardrails, human-in-the-loop document approvals, full observability, and automated quality benchmarking.

Rather than a basic local prototype, the entire system runs containerized on **AWS ECS Fargate**, serves HTTPS traffic through **Amazon CloudFront**, handles direct browser-to-**S3** uploads via presigned URLs, indexes embeddings into **Pinecone**, tracks state in **PostgreSQL**, caches repeated queries in **Upstash Redis**, and streams grounded answers via **SSE (`converse_stream`)** from **AWS Bedrock**.

---

## Key Features

- **Multi-Tenant Isolation:** Scoped principal context (`Principal`) enforces tenant separation across Pinecone namespaces, PostgreSQL schemas, and Redis cache keys.
- **Direct S3 Ingestion Pipeline:** Browser uploads documents directly via **S3 presigned URLs**, triggering a background ingestion worker (`worker/ingest.py`) that chunks, embeds (`amazon.titan-embed-text-v2:0`, 1024-dim cosine), and upserts vectors to **Pinecone**.
- **Human-in-the-Loop (HITL) Governance:** Admin approval workflow (`/api/approvals`) in PostgreSQL ensures uploaded knowledge bases can be reviewed before exposure.
- **Low-Latency Streaming & Tier-0 Caching:** Combines **SSE streaming (`converse_stream`)**, a zero-cost greeting/small-talk short-circuit, and tenant-scoped **Upstash Redis** exact-match caching with versioned invalidation (`bump_tenant_version`) — reducing repeated query latency by **~85%** (`~2.2–3.5s → 0.39s`).
- **Deterministic Input & Output Guardrails:** `app/guardrails.py` validates and classifies queries before and after LLM generation to prevent unsafe or ungrounded responses.
- **Full Observability & Tracing:** Integrated with **Langfuse** for end-to-end trace logging, cache hit/miss tracking, token usage, and latency breakdowns.
- **Reproducible Ragas Benchmarking:** Automated evaluation suite (`scripts/eval_rag.py`) measuring faithfulness, context recall, and answer relevancy across 20 domain-specific Q&A pairs.
- **Modern Dark Glassmorphism UI:** Wide, ChatGPT-style conversational interface with real-time token streaming and upload history tracking.

---

## Architecture

![Enterprise RAG AI Architecture](docs/architecture.png)

### Request & Data Flow
1. **Client & Edge:** User chats via **SSE** or uploads documents directly to **Amazon S3** using presigned URLs, routed through **Amazon CloudFront (HTTPS)**.
2. **Compute (AWS ECS Fargate):** Dockerized **FastAPI** cluster resolves tenant context, runs **Tier-0** greeting short-circuits, and executes deterministic input guardrails.
3. **State & Caching:** **Upstash Redis** checks for tenant-scoped exact-match cache hits (`0.39s` avg); **PostgreSQL** persists multi-tenant metadata, audit logs, and HITL approvals.
4. **Retrieval & Generation:** On cache miss, queries retrieve top-k chunks from **Pinecone** (Amazon Titan Text v2 embeddings) and stream grounded answers from **AWS Bedrock** (`converse_stream`).
5. **Observability & Evaluation:** Every request logs structured traces to **Langfuse**; offline quality is benchmarked using **Ragas**.
6. **CI/CD:** **GitHub Actions** builds the Docker image, pushes to ECR, and deploys updated tasks to **ECS Fargate**.

---

## Evaluation & Benchmarks

### 1. RAG Quality (Ragas — 20/20 Complete Evaluation)
Evaluated across 20 domain-specific Q&A pairs grounded in uploaded Aptiv and LangGraph documentation using **Amazon Titan Text Embeddings v2** and **LLM-as-a-Judge** (Groq `openai/gpt-oss-120b` + Gemini `3.5-flash-lite` for zero-NaN completion).

| Metric | Score | Coverage | Interpretation |
| :--- | :---: | :---: | :--- |
| **Faithfulness** | **`0.8738`** | 20 / 20 | Strong grounding in retrieved context with low hallucination |
| **Context Recall** | **`0.6750`** | 20 / 20 | Solid retrieval coverage; clear headroom via chunking/top-k tuning |
| **Answer Relevancy** | **`0.5927`** | 20 / 20 | Concise prompting can further tighten directness (`strictness=1`) |

### 2. Latency Optimization (Verified in Langfuse)

| Path | Latency | Reduction |
| :--- | :---: | :---: |
| Standard RAG (Cache Miss) | `~2.2 – 3.5s` | — |
| **Upstash Redis Exact-Match (Cache Hit)** | **`0.39s`** | **~85% faster** |

---

## Tech Stack

| Layer | Technology |
| :--- | :--- |
| **Backend & API** | Python 3.13, FastAPI (`0.115.12`), Uvicorn, Pydantic |
| **LLM & Embeddings** | AWS Bedrock (`converse_stream`), Amazon Titan Text Embeddings v2 (1024-dim) |
| **Vector Database** | Pinecone (`aws` / `us-east-1`, cosine similarity) |
| **Storage & Database** | Amazon S3 (Presigned URLs), PostgreSQL |
| **Caching** | Upstash Redis (tenant-scoped exact-match + versioned invalidation) |
| **Cloud & Infra** | AWS ECS Fargate, Amazon CloudFront, Docker, GitHub Actions CI/CD |
| **Observability & Eval** | Langfuse, Ragas |
| **Frontend** | Vanilla JS, HTML5, CSS3 (Dark Glassmorphism, SSE Streaming) |

---

## Project Structure

```text
Enterprise-RAG-AI/
├── app/
│   ├── main.py             # FastAPI routes, SSE streaming, /api/docs
│   ├── rag.py              # Retrieval + Bedrock generation orchestration
│   ├── vector.py           # Shared Pinecone client (1024-dim cosine)
│   ├── guardrails.py       # Deterministic input/output safety guardrails
│   ├── memory.py           # Conversation history & PostgreSQL persistence
│   ├── observability.py    # Langfuse tracing hooks
│   ├── graph.py            # Workflow orchestration
│   └── demo_context.py     # Multi-tenant Principal context
├── worker/
│   └── ingest.py           # S3 download → chunking → Titan embed → Pinecone upsert
├── infra/
│   └── schema.sql          # Multi-tenant PostgreSQL schema & audit logs
├── scripts/
│   ├── init_db.py          # Database initialization helper
│   └── eval_rag.py         # Automated 20-question Ragas evaluation pipeline
├── docs/                   # Architecture diagrams & sample markdown docs
├── Dockerfile              # Production container image for ECS Fargate
├── requirements.txt
└── .env.example

```

## Getting Started

### Prerequisites
- Python `3.13+`
- AWS account with Bedrock (`amazon.titan-embed-text-v2:0` + chat model) & S3 access
- Pinecone, PostgreSQL, Upstash Redis, and Langfuse credentials

### 1. Clone & Install
```bash
git clone https://github.com/<your-username>/Enterprise-RAG-AI.git
cd Enterprise-RAG-AI

python -m venv .venv
# Windows PowerShell
.venv\Scripts\Activate.ps1
# macOS/Linux
source .venv/bin/activate

pip install -r requirements.txt

```
### 2. Configure Environment
```bash
Copy .env.example to .env and populate your credentials:

cp .env.example .env


Key variables include AWS_REGION, S3_BUCKET, BEDROCK_CHAT_MODEL, PINECONE_API_KEY, PINECONE_CLOUD=aws, PINECONE_REGION=us-east-1, DATABASE_URL, UPSTASH_REDIS_REST_URL, LANGFUSE_PUBLIC_KEY, and LANGFUSE_SECRET_KEY.
```
### 3. Initialize Database & Run Locally
```bash
python scripts/init_db.py
uvicorn app.main:app --reload

```

Web UI: http://localhost:8000

Swagger Docs: http://localhost:8000/api/docs

### Running the Ragas Evaluation

To reproduce the quality benchmark locally (without modifying production containers):

python scripts/eval_rag.py


Outputs are saved locally to eval_results_scored.csv (ignored by Git via .gitignore).

### Roadmap

[ ] Hybrid search (BM25 + dense vector) and reranking to push Context Recall past 0.85+

[ ] Semantic caching layer alongside exact-match Redis caching

[ ] Automated Ragas regression checks inside GitHub Actions CI/CD

### License

This project is licensed under the MIT License — see the LICENSE file for details.