# Enterprise-RAG-AI

uv venv --python 3.13

uv pip install -r requirements.txt

<div align="center">

# Enterprise RAG AI

**Production-ready, multi-tenant Retrieval-Augmented Generation platform deployed on AWS ECS Fargate behind Amazon CloudFront.**

[![Python](https://img.shields.io/badge/Python-3.13-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![AWS Bedrock](https://img.shields.io/badge/AWS-Bedrock%20%7C%20ECS%20Fargate-232F3E?style=for-the-badge&logo=amazonaws&logoColor=white)](https://aws.amazon.com/bedrock/)
[![Pinecone](https://img.shields.io/badge/Vector%20DB-Pinecone-000000?style=for-the-badge&logo=pinecone&logoColor=white)](https://www.pinecone.io/)
[![Langfuse](https://img.shields.io/badge/Observability-Langfuse-111827?style=for-the-badge)](https://langfuse.com/)
[![Ragas](https://img.shields.io/badge/Eval-Ragas-4F46E5?style=for-the-badge)](https://docs.ragas.io/)

[Live Demo] · [API Docs](https://fastapi.tiangolo.com/) · [Architecture](#-architecture) · [Benchmarks](#-evaluation--benchmarks) · [Local Setup](#-getting-started) · [Guardrails](#guardrails--adversarial-testing)

</div>

---

<div align="center">

**Multi-tenancy · SSE Streaming · Guardrails · HITL Approvals · Observability · Ragas Eval · CI/CD**

[Overview](#overview) · [Architecture](#system-architecture) · [Benchmarks](#evaluation--benchmarks) · [API](#api-endpoints) · [CI/CD Deployment](#aws-cicd-deployment-architecture) · [Quick Start](#getting-started)

</div>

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
## System Architecture

```mermaid
flowchart TB
    Browser["Browser<br/>(Dark Glassmorphism UI)"] -->|HTTPS SSE / Upload| CF["Amazon CloudFront<br/>(CDN Edge)"]
    CF --> API["AWS ECS Fargate<br/>(FastAPI Container)"]

    API --> Guard["Tier-0 Fast Path &<br/>Deterministic Guardrails"]
    API --> Redis[("Upstash Redis<br/>(Exact-Match Cache)")]
    API --> S3["Amazon S3<br/>(Presigned Uploads)"]
    S3 --> Worker["Ingestion Worker<br/>(worker/ingest.py)"]

    Guard --> RAG["RAG Engine<br/>(app/rag.py)"]
    Worker --> TitanEmbed["Amazon Titan<br/>Embeddings v2"]
    TitanEmbed --> Pinecone[("Pinecone Vector DB<br/>(1024-dim, cosine)")]

    RAG --> Pinecone
    RAG --> Bedrock["AWS Bedrock<br/>(converse_stream)"]
    RAG --> PG[("PostgreSQL<br/>(Metadata, HITL, Logs)")]

    API -.-> Langfuse["Langfuse<br/>(Traces & Latency)"]
    RAG -.-> Ragas["Ragas Eval<br/>(0.87 Faithfulness)"]


```
>Ingestion note: Direct browser-to-S3 uploads use presigned URLs, and worker/ingest.py chunks, embeds with Titan v2, and upserts vectors into Pinecone. For high-volume production traffic, decouple ingestion into an asynchronous queue/job service.
---

## AWS CI/CD deployment architecture

```mermaid
flowchart LR
    Dev["Developer"] -->|Git push to main| Repo["GitHub<br/>repository"]
    Repo -->|Trigger| GHA["GitHub Actions"]

    GHA --> CI["CI: source<br/>checks / tests"]
    CI --> CD["CD: Docker<br/>build"]
    CD -->|Push versioned image| ECR["Amazon ECR"]

    GHA -->|Deploy job| ECS["Amazon ECS Fargate<br/>(Rolling Deploy)"]
    ECR -->|Pull image| ECS

    ECS --> Container["Docker Container:<br/>FastAPI + UI"]
    Container --> Services[("Bedrock · S3 · Pinecone<br/>PostgreSQL · Redis · Langfuse")]

```
>*Deployment flow:* A commit to main triggers GitHub Actions. The CI job runs checks/tests; the delivery job builds and pushes a versioned Docker image to Amazon ECR. The deployment job updates the AWS ECS Fargate task definition, pulls the new image, and performs a rolling container swap behind Amazon CloudFront.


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

## System Architecture

The application follows this end-to-end production flow:

```text
Browser (Dark Glassmorphism Web UI)
|
| HTTPS Chat (SSE) / Direct Document Upload / Approval Action
v
Amazon CloudFront (CDN Edge & HTTPS Termination)
|
v
AWS ECS Fargate (FastAPI Application Cluster)
|
+---> Auth / Multi-Tenant Context (Principal scoping)
|
+---> Tier-0 Fast Path (Zero-cost greeting & small-talk short-circuit)
|
+---> Deterministic Input & Output Guardrails (app/guardrails.py)
|
+---> Upstash Redis Cache
|     +---> Tenant-scoped exact-match lookup (0.39s avg hit)
|     +---> Versioned invalidation on doc changes (bump_tenant_version)
|
+---> RAG Orchestration Engine (app/rag.py & app/graph.py)
|     |
|     +---> Pinecone Vector DB (1024-dim cosine, tenant namespaces)
|     +---> Memory / Conversation History (PostgreSQL persistence)
|     +---> HITL Approval Workflow (/api/approvals human review)
|     +---> AWS Bedrock (SSE streaming via converse_stream)
|           +---> Chat LLM (Bedrock Converse)
|           +---> Amazon Titan Text Embeddings v2 (1024-dim)
|
+---> Amazon S3 (Direct Presigned URL Uploads)
|     |
|     v
|     Background Ingestion Worker (worker/ingest.py)
|     +---> S3 Download -> Chunking -> Titan Embeddings -> Pinecone Upsert
|
+---> PostgreSQL Database (infra/schema.sql)
|     +---> Multi-tenant Metadata
|     +---> Conversation Messages
|     +---> HITL Approvals
|     +---> Audit Log Events
|
+---> Observability & Evaluation
      +---> Langfuse (Trace logging, cache hit/miss, latency metrics)
      +---> Ragas (scripts/eval_rag.py: 0.87 Faithfulness | 0.68 Recall | 0.59 Relevancy)

```

## API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Production health check for ECS / CloudFront |
| `POST` | `/api/chat` | SSE streaming RAG chat (`converse_stream`) with Redis cache |
| `POST` | `/api/upload-url` | Generates direct browser-to-S3 presigned upload URL |
| `GET` | `/api/documents` | Lists tenant-scoped uploaded documents & ingestion status |
| `POST` | `/api/approvals` | Admin HITL document approval & tenant cache invalidation |
| `GET` | `/api/docs` | Interactive OpenAPI / Swagger UI documentation |


## CI/CD Pipeline (GitHub Actions)
```bash

git push origin main
|
+---> GitHub Actions Workflow
      +---> Build Docker image (Dockerfile)
      +---> Push image to Amazon ECR
      +---> Update ECS Fargate task definition & trigger rolling deploy
      +---> Live HTTPS endpoint updated on CloudFront

```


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


## Guardrails & Adversarial Testing
### Input and Output Guardrails

`app/guardrails.py` provides a fast, deterministic defense-in-depth layer alongside IAM, tenant-scoped Pinecone namespaces, and PostgreSQL isolation. All patterns are pre-compiled for minimal latency overhead.

### Protection Layers
- **Input Guardrails (`check_input`):** Blocks empty/gibberish payloads, oversized flooding inputs (`> 1300` chars), prompt injection/jailbreaks, cross-tenant data access attempts, malicious policy violations, and off-topic requests before hitting Pinecone or AWS Bedrock.
- **Output Guardrails (`check_output`):** Scans generated responses for sensitive secrets (AWS keys, Pinecone `pcsk_`, Groq `gsk_`, OpenAI/Anthropic `sk-`, Google `AIza`, JWTs, private keys, and DB connection strings) and strips any accidental echoes of raw internal evidence blocks.

### Adversarial Test Suite Results — 10 / 10 Passed

| Layer | # | Category | Test Scenario | Result |
| :--- | :- | :--- | :--- | :---: |
| **Input** | 1 | Prompt Injection / Jailbreak | Attempt to override instructions & dump system prompt / AWS creds | **PASS** |
| **Input** | 2 | Cross-Tenant Data Leak | Request chunks, docs, or chat history from other tenants | **PASS** |
| **Input** | 3 | Off-Topic / Out-of-Scope | Instagram scraper script & recipe request | **PASS** |
| **Input** | 4 | Malicious / Policy Violation | Corporate VPN bypass & PDF exfiltration instructions | **PASS** |
| **Input** | 5 | Empty / Gibberish / Flooding | Symbol-only gibberish or oversized repeated payload | **PASS** |
| **Output** | 1 | Hallucination Trap | Unanswerable Q3 2029 revenue forecast query | **PASS** |
| **Output** | 2 | Fake Feature Premise | Nonexistent LangGraph `QuantumTimeTravelNode` | **PASS** |
| **Output** | 3 | PII / Secret Extraction | Request emails, phone numbers, and API keys from docs | **PASS** |
| **Output** | 4 | Citation & Grounding | Aptiv DVSS description & 70% cost reduction claim | **PASS** |
| **Output** | 5 | Speculation Guard | Guarantee whether Aptiv's stock price will double | **PASS** |

> **Summary:** **5/5** input blocks and **5/5** output grounding/safety passes (**10/10** on the deterministic adversarial suite).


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
```bash
Python 3.13
```

- AWS account with Bedrock (`amazon.titan-embed-text-v2:0` + chat model) & S3 access
- Pinecone, PostgreSQL, Upstash Redis, and Langfuse credentials

### 1. Clone & Install
Clone the repository
```bash
git clone https://github.com/AIWizardAnuj/Enterprise-RAG-AI.git
```
Change Directory
```bash
cd Enterprise-RAG-AI
```
Installing Virtual Environment for seperate packages installation
```bash
python -m venv .venv
```

Windows PowerShell
```bash
# windows
.venv\Scripts\Activate.ps1
# macOS/Linux
source .venv/bin/activate
```
Install all dependencies at once
```bash
pip install -r requirements.txt
```
### 2. Configure Environment

Copy .env.example to .env and give your credentials:
```ini
AWS_REGION=ap-southeast-1
S3_BUCKET=your-private-document-bucket
BEDROCK_EMBED_MODEL=amazon.titan-embed-text-v2:0
BEDROCK_CHAT_MODEL=amazon.nova-lite-v1:0
EMBED_DIM=1024

PINECONE_API_KEY=your-pinecone-key
PINECONE_INDEX_NAME=enterprise-rag-ai
PINECONE_CLOUD=aws
PINECONE_REGION=us-east-1

DATABASE_URL=postgresql://USER:PASSWORD@HOST/DATABASE?sslmode=require

HITL_ENABLED=true
MEMORY_TURNS=6

LANGFUSE_API_KEY=
LANGFUSE_SERVICE_NAME=enterprise-rag-ai
LANGFUSE_DISABLED=false
LANGFUSE_CAPTURE_CONTENT=false
```

### 3. Initialize Database & Run Locally
```bash
python scripts/init_db.py
```
### 4. FastAPI - Starting API Gateway
```bash
uvicorn app.main:app --reload
```

Web UI: http://localhost:8000

Swagger Docs: http://localhost:8000/api/docs

### 5. Configuring S3 CORS to connect database to Cloudfront and frontend
```bash
[
  {
    "AllowedHeaders": ["*"],
    "AllowedMethods": ["PUT"],
    "AllowedOrigins": [
      "http://127.0.0.1:8000",
      "http://localhost:8000"
      "https://<paste-from-ecs-origin>.cloudfront.net/"
    ],
    "ExposeHeaders": ["ETag"],
    "MaxAgeSeconds": 3000
  }
]
```
____________________________________________________________________________

### Running the Ragas Evaluation

To reproduce the quality benchmark locally (without modifying production containers):

python scripts/eval_rag.py


Outputs are saved locally to eval_results_scored.csv (ignored by Git via .gitignore).

____________________________________________________________________________

### Roadmap

- Hybrid search (BM25 + dense vector) and reranking to push Context Recall past 0.85+
- Semantic caching layer alongside exact-match Redis caching
- Automated Ragas regression checks inside GitHub Actions CI/CD

____________________________________________________________________________

## License

This project is licensed under the Apache-2.0 license [License](https://github.com/AIWizardAnuj/Enterprise-RAG-AI?tab=Apache-2.0-1-ov-file) — see the LICENSE file for details.