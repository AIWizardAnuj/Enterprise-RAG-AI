import json
import re
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

# 1. Initialize observability BEFORE importing instrumented modules
from app.observability import initialize, trace, set_trace_context, get_langfuse, flush
initialize()

# Redis Caching
from app.cache import get_cached_answer, set_cached_answer, bump_tenant_version

# Rate Limiting
from app.rate_limit import limiter, rate_limit_exceeded_handler

from app.demo_context import Principal
from app.auth import cognito_principal as principal
from app.aws import client, embed, answer_stream
from app.config import settings
from app.db import connection, audit
from app.rag import chat
from app.vector import search
from app.guardrails import check_input, check_output, classify_input
from app.memory import history, save_turn, list_messages
from worker.ingest import process_s3_key


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    flush()


BASE = Path(__file__).resolve().parent
app = FastAPI(title='Enterprise RAG AI', docs_url='/api/docs', lifespan=lifespan)

# Register rate limiter state, custom 429 handler, and middleware
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

app.mount('/static', StaticFiles(directory=BASE / 'static'), name='static')
templates = Jinja2Templates(directory=BASE / 'templates')


class Upload(BaseModel):
    filename: str = Field(min_length=1, max_length=180)


class Ask(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    conversation_id: uuid.UUID | None = None


class Feedback(BaseModel):
    document_id: str | None = None
    rating: int = Field(ge=-1, le=1)
    note: str = Field(default='', max_length=500)


class CompleteUpload(BaseModel):
    document_id: uuid.UUID


class ApprovalDecision(BaseModel):
    approve: bool


# Greeting / small-talk fast path (zero Redis / Pinecone / Bedrock calls)
_SMALL_TALK_RE = re.compile(
    r"^(hi+|hello+|hey+|hii+|yo|hola|namaste|"
    r"good\s+(morning|afternoon|evening|night)|"
    r"thanks|thank\s+you(\s+so\s+much)?|thx|ty|"
    r"ok|okay|cool|great|awesome|got\s+it|"
    r"bye|goodbye|see\s+you)[\s!.?]*$",
    re.IGNORECASE,
)


def get_small_talk_reply(query: str) -> Optional[str]:
    text = query.strip()
    if not _SMALL_TALK_RE.match(text):
        return None
    lower = text.lower()
    if any(w in lower for w in ("thank", "thx", "ty")):
        return "You're welcome to Aptiv! Let me know if you have any other questions about aptiv knowledge base."
    if any(w in lower for w in ("bye", "goodbye", "see you")):
        return "Goodbye! Feel free to come back anytime."
    if any(w in lower for w in ("ok", "okay", "cool", "great", "awesome", "got it")):
        return "Glad to help! Ask another question whenever you're ready."
    return "Hi! Ask me anything about Aptiv. I have given limited knowledgebase."


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _persist_turn_bg(tenant: str, conversation_id: uuid.UUID, question: str, answer: str,
                     groups: list[str] | None = None, model_id: str | None = None,
                     cache_payload: dict | None = None):
    """Persist chat turn and populate Redis cache in the background off the SSE critical path."""
    try:
        save_turn(tenant, conversation_id, question, answer)
    except Exception:
        pass
    if cache_payload and model_id and groups is not None:
        try:
            set_cached_answer(tenant, groups, question, model_id, cache_payload)
        except Exception:
            pass


@app.get('/', response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse(
        'index.html',
        {'request': request, 'region': settings().aws_region, 'mode': 'single-workspace demo'},
    )


@app.get('/health/live')
def live():
    return {'status': 'alive'}


@app.get('/health/ready')
def ready():
    try:
        with connection() as conn:
            conn.execute('SELECT 1').fetchone()
        return {'status': 'ready'}
    except Exception as exc:
        raise HTTPException(503, 'Database unavailable') from exc


@app.get('/api/me')
def me(p: Principal = Depends(principal)):
    return {
        'subject': p.subject,
        'tenant': p.tenant,
        'groups': list(p.groups),
        'admin': p.admin,
    }


@app.post('/api/documents/uploads')
@limiter.limit("5/minute")
def create_upload(request: Request, body: Upload, p: Principal = Depends(principal)):
    suffix = Path(body.filename).suffix.lower()
    if suffix not in {'.pdf', '.docx', '.txt', '.md'}:
        raise HTTPException(400, 'Allowed types: PDF, DOCX, TXT, MD')
    doc_id = str(uuid.uuid4())
    key = f'tenants/{p.tenant}/incoming/{doc_id}/v1{suffix}'
    with connection() as conn:
        conn.execute(
            '''INSERT INTO documents(id,tenant_id,title,owner_sub,allowed_groups,s3_key,status,current_version)
               VALUES (%s,%s,%s,%s,%s,%s,'pending',1)''',
            (doc_id, p.tenant, body.filename, p.subject, ["workspace"], key),
        )
        audit(conn, p.subject, p.tenant, 'upload_requested', {'document_id': doc_id})
    url = client('s3').generate_presigned_url(
        'put_object',
        Params={'Bucket': settings().s3_bucket, 'Key': key, 'ContentType': 'application/octet-stream'},
        ExpiresIn=300,
    )
    return {'document_id': doc_id, 'upload_url': url, 'headers': {'Content-Type': 'application/octet-stream'}}


@app.post('/api/documents/complete')
@limiter.limit("5/minute")
@trace('api_ingest')
def complete_upload(request: Request, body: CompleteUpload, p: Principal = Depends(principal)):
    set_trace_context(
        user_id=f'{p.tenant}:{p.subject}',
        session_id=str(body.document_id),
        tags=[f'tenant:{p.tenant}', 'ingest'],
    )
    with connection() as conn:
        row = conn.execute(
            """SELECT s3_key,status FROM documents WHERE id=%s AND tenant_id=%s""",
            (body.document_id, p.tenant),
        ).fetchone()
    if not row:
        raise HTTPException(404, 'Document not found')
    if row['status'] == 'ready':
        return {'status': 'ready'}
    if row['status'] == 'processing':
        raise HTTPException(409, 'Already processing')
    try:
        process_s3_key(row['s3_key'])
        bump_tenant_version(p.tenant)
    except Exception as exc:
        raise HTTPException(502, 'Ingestion failed. Check server logs and document status.') from exc
    return {'status': 'ready'}


@app.get('/api/documents')
def documents(p: Principal = Depends(principal)):
    with connection() as conn:
        rows = conn.execute(
            '''SELECT id,title,status,current_version,created_at,allowed_groups FROM documents
               WHERE tenant_id=%s AND (allowed_groups && %s::text[] OR owner_sub=%s)
               ORDER BY created_at DESC LIMIT 100''',
            (p.tenant, list(p.groups), p.subject),
        ).fetchall()
    return {'documents': rows}


@app.post('/api/chat')
@limiter.limit("10/minute")
@trace('api_chat')
def ask(request: Request, body: Ask, p: Principal = Depends(principal)):
    conversation_id = body.conversation_id or uuid.uuid4()
    set_trace_context(
        user_id=f'{p.tenant}:{p.subject}',
        session_id=str(conversation_id),
        tags=[f'tenant:{p.tenant}', 'chat'],
    )
    lf = get_langfuse()
    if lf:
        lf.update_current_span(input={"question": body.question})

    reason = classify_input(body.question)
    if reason:
        with connection() as conn:
            audit(conn, p.subject, p.tenant, 'guardrail_input_blocked', {'reason': reason})
        raise HTTPException(400, f'Input guardrail blocked this request ({reason}).')

    # Greeting / small-talk fast-path
    quick_reply = get_small_talk_reply(body.question)
    if quick_reply:
        response = {
            'answer': quick_reply,
            'sources': [],
            'status': 'ok',
            'conversation_id': str(conversation_id),
            'cache_tier': 'greeting',
        }
        if lf:
            lf.update_current_span(output=response, metadata={'cache_tier': 'greeting'})
        return response

    if settings().hitl_enabled and any(x in body.question.lower() for x in ('delete', 'export', 'send to', 'update policy')):
        with connection() as conn:
            row = conn.execute(
                'INSERT INTO approvals(tenant_id,requester,question,status) VALUES (%s,%s,%s,%s) RETURNING id',
                (p.tenant, p.subject, body.question, 'pending'),
            ).fetchone()
            audit(conn, p.subject, p.tenant, 'approval_requested', {'id': str(row['id'])})
        return {
            'answer': 'This request requires administrator approval before any action. Open the Approvals tab to review it.',
            'sources': [],
            'status': 'pending_approval',
            'approval_id': str(row['id']),
            'conversation_id': str(conversation_id),
        }

    model_id = settings().bedrock_chat_model
    cached = get_cached_answer(p.tenant, list(p.groups), body.question, model_id)
    if cached:
        response = {**cached, 'conversation_id': str(conversation_id), 'cache_hit': True}
        if lf:
            lf.update_current_span(output=response, metadata={'cache_hit': True})
        return response

    prior = history(p.tenant, conversation_id)
    result = chat(p, body.question, prior)
    if result.get('answer') == 'The response was blocked by the sensitive-data output guardrail.':
        with connection() as conn:
            audit(conn, p.subject, p.tenant, 'guardrail_output_blocked', {'conversation_id': str(conversation_id)})
        result['status'] = 'guardrail_blocked'
        result['sources'] = []

    response = {**result, 'conversation_id': str(conversation_id)}
    if lf:
        lf.update_current_span(output=response)

    cache_payload = result if result.get('status', 'ok') == 'ok' else None
    threading.Thread(
        target=_persist_turn_bg,
        args=(p.tenant, conversation_id, body.question, result['answer'], list(p.groups), model_id, cache_payload),
        daemon=True,
    ).start()
    return response


@app.post('/api/chat/stream')
@limiter.limit("10/minute")
@trace('api_chat_stream')
def ask_stream(request: Request, body: Ask, p: Principal = Depends(principal)):
    """SSE streaming endpoint powered by AWS Bedrock converse_stream."""
    conversation_id = body.conversation_id or uuid.uuid4()
    set_trace_context(
        user_id=f'{p.tenant}:{p.subject}',
        session_id=str(conversation_id),
        tags=[f'tenant:{p.tenant}', 'chat', 'stream'],
    )
    lf = get_langfuse()
    if lf:
        lf.update_current_span(input={"question": body.question})

    reason = classify_input(body.question)
    if reason:
        with connection() as conn:
            audit(conn, p.subject, p.tenant, 'guardrail_input_blocked', {'reason': reason})
        raise HTTPException(400, f'Input guardrail blocked this request ({reason}).')

    # Greeting / small-talk fast-path (skips Redis, Pinecone, and Bedrock)
    quick_reply = get_small_talk_reply(body.question)
    if quick_reply:
        if lf:
            lf.update_current_span(
                output={'answer': quick_reply, 'sources': [], 'status': 'ok', 'cache_tier': 'greeting'},
                metadata={'cache_tier': 'greeting'},
            )

        def greeting_gen():
            yield _sse('meta', {'conversation_id': str(conversation_id), 'sources': [], 'status': 'ok', 'cache_tier': 'greeting'})
            yield _sse('delta', {'text': quick_reply})
            yield _sse('done', {'status': 'ok', 'sources': [], 'conversation_id': str(conversation_id), 'cache_tier': 'greeting'})

        return StreamingResponse(greeting_gen(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    # HITL approval fast-path (non-streamed response)
    if settings().hitl_enabled and any(x in body.question.lower() for x in ('delete', 'export', 'send to', 'update policy')):
        with connection() as conn:
            row = conn.execute(
                'INSERT INTO approvals(tenant_id,requester,question,status) VALUES (%s,%s,%s,%s) RETURNING id',
                (p.tenant, p.subject, body.question, 'pending'),
            ).fetchone()
            audit(conn, p.subject, p.tenant, 'approval_requested', {'id': str(row['id'])})
        msg = 'This request requires administrator approval before any action. Open the Approvals tab to review it.'

        def hitl_gen():
            yield _sse('meta', {'conversation_id': str(conversation_id), 'sources': [], 'status': 'pending_approval', 'approval_id': str(row['id'])})
            yield _sse('delta', {'text': msg})
            yield _sse('done', {'status': 'pending_approval', 'sources': [], 'conversation_id': str(conversation_id)})

        return StreamingResponse(hitl_gen(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    model_id = settings().bedrock_chat_model
    cached = get_cached_answer(p.tenant, list(p.groups), body.question, model_id)
    if cached:
        if lf:
            lf.update_current_span(output={**cached, 'cache_hit': True}, metadata={'cache_hit': True})

        def cache_hit_gen():
            yield _sse('meta', {'conversation_id': str(conversation_id), 'sources': cached.get('sources', []), 'status': 'ok', 'cache_hit': True})
            yield _sse('delta', {'text': cached.get('answer', '')})
            yield _sse('done', {'status': 'ok', 'sources': cached.get('sources', []), 'conversation_id': str(conversation_id), 'cache_hit': True})

        return StreamingResponse(cache_hit_gen(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    cleaned_question = check_input(body.question)
    prior = history(p.tenant, conversation_id)

    def event_generator():
        try:
            yield _sse('status', {'stage': 'Searching approved documents...'})

            prior_questions = [m['content'] for m in prior if m.get('role') == 'user']
            query = (prior_questions[-1] + '\nFollow-up: ' + cleaned_question) if prior_questions else cleaned_question
            raw_hits = search(p.tenant, embed(query), p.groups, p.subject)
            hits = [h for h in raw_hits if h['score'] >= settings().min_relevance]

            sources = [
                {
                    'index': i + 1,
                    'document_id': h['metadata'].get('document_id', ''),
                    'title': h['metadata'].get('title', ''),
                }
                for i, h in enumerate(hits)
            ]

            yield _sse('meta', {'conversation_id': str(conversation_id), 'sources': sources, 'status': 'ok'})

            evidence = '\n\n'.join(
                f"[{i + 1}] {h['metadata'].get('text', h.get('text', ''))}"
                for i, h in enumerate(hits)
            )

            chunks = []
            for token in answer_stream(cleaned_question, evidence, prior):
                chunks.append(token)
                yield _sse('delta', {'text': token})

            raw_answer = ''.join(chunks)
            checked_answer = check_output(raw_answer)
            status = 'ok'
            final_sources = sources

            if checked_answer == 'The response was blocked by the sensitive-data output guardrail.':
                with connection() as conn:
                    audit(conn, p.subject, p.tenant, 'guardrail_output_blocked', {'conversation_id': str(conversation_id)})
                status = 'guardrail_blocked'
                final_sources = []
                yield _sse('replace', {'text': checked_answer})

            cache_payload = (
                {'answer': checked_answer, 'sources': final_sources, 'status': status}
                if status == 'ok'
                else None
            )

            # Save to PostgreSQL and Redis in the background so `done` is sent immediately
            threading.Thread(
                target=_persist_turn_bg,
                args=(p.tenant, conversation_id, body.question, checked_answer, list(p.groups), model_id, cache_payload),
                daemon=True,
            ).start()

            if lf:
                lf.update_current_span(output={'answer': checked_answer, 'sources': final_sources, 'status': status})

            yield _sse('done', {'status': status, 'sources': final_sources, 'conversation_id': str(conversation_id)})
        except Exception as exc:
            yield _sse('error', {'message': str(exc)})

    return StreamingResponse(
        event_generator(),
        media_type='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
    )


@app.get('/api/conversations/{conversation_id}/messages')
def conversation_messages(conversation_id: uuid.UUID, p: Principal = Depends(principal)):
    return {'conversation_id': str(conversation_id), 'messages': list_messages(p.tenant, conversation_id)}


@app.post('/api/feedback')
def feedback(body: Feedback, p: Principal = Depends(principal)):
    with connection() as conn:
        conn.execute(
            'INSERT INTO feedback(tenant_id,actor,rating,note) VALUES (%s,%s,%s,%s)',
            (p.tenant, p.subject, body.rating, body.note),
        )
    return {'saved': True}


@app.get('/api/admin/metrics')
def metrics(p: Principal = Depends(principal)):
    with connection() as conn:
        docs = conn.execute('SELECT status,count(*) AS total FROM documents WHERE tenant_id=%s GROUP BY status', (p.tenant,)).fetchall()
        fb = conn.execute('SELECT rating,count(*) AS total FROM feedback WHERE tenant_id=%s GROUP BY rating', (p.tenant,)).fetchall()
    return {'documents': docs, 'feedback': fb}


@app.get('/api/approvals')
def list_approvals(p: Principal = Depends(principal)):
    if not p.admin:
        raise HTTPException(403, 'Admin only')
    with connection() as conn:
        rows = conn.execute(
            "SELECT id,requester,question,status,reviewer,created_at,reviewed_at FROM approvals WHERE tenant_id=%s ORDER BY created_at DESC LIMIT 100",
            (p.tenant,),
        ).fetchall()
    return {'approvals': rows}


@app.post('/api/approvals/{approval_id}/decision')
def decide(approval_id: uuid.UUID, body: ApprovalDecision, p: Principal = Depends(principal)):
    if not p.admin:
        raise HTTPException(403, 'Admin only')
    with connection() as conn:
        row = conn.execute(
            "UPDATE approvals SET status=%s,reviewer=%s,reviewed_at=now() WHERE id=%s AND tenant_id=%s AND status='pending' RETURNING id",
            ('approved' if body.approve else 'rejected', p.subject, approval_id, p.tenant),
        ).fetchone()
        if not row:
            raise HTTPException(404, 'Pending approval not found')
        audit(conn, p.subject, p.tenant, 'approval_decided', {'id': str(approval_id), 'approved': body.approve})
    return {'status': 'approved' if body.approve else 'rejected', 'executed': False}


@app.get('/api/admin/guardrails')
def guardrail_metrics(p: Principal = Depends(principal)):
    if not p.admin:
        raise HTTPException(403, 'Admin only')
    with connection() as conn:
        rows = conn.execute(
            """SELECT action,count(*) AS total FROM audit_events
               WHERE tenant_id=%s AND action IN ('guardrail_input_blocked','guardrail_output_blocked')
               GROUP BY action ORDER BY action""",
            (p.tenant,),
        ).fetchall()
    return {'events': rows, 'mode': 'deterministic_demo', 'managed_bedrock_guardrails': False}