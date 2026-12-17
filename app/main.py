import re
import uuid
from pathlib import Path
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

# 1. Initialize observability BEFORE importing instrumented modules
from app.observability import initialize, trace, set_trace_context,get_langfuse, flush
initialize()

from app.demo_context import principal, Principal
from app.aws import client
from app.config import settings
from app.db import connection, audit
from app.rag import chat
from app.guardrails import check_input, classify_input
from app.memory import history, save_turn, list_messages
from worker.ingest import process_s3_key
from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Everything before `yield` runs on startup
    yield
    # Everything after `yield` runs on shutdown
    flush()

BASE = Path(__file__).resolve().parent
app = FastAPI(title='Enterprise RAG AI', docs_url='/api/docs', lifespan=lifespan)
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


@app.get('/', response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse('index.html', {'request': request, 'region': settings().aws_region,
        'mode': 'single-workspace demo'})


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


@app.post('/api/documents/uploads')
def create_upload(body: Upload, p: Principal = Depends(principal)):
    suffix = Path(body.filename).suffix.lower()
    if suffix not in {'.pdf', '.docx', '.txt', '.md'}:
        raise HTTPException(400, 'Allowed types: PDF, DOCX, TXT, MD')
    doc_id = str(uuid.uuid4())
    key = f'tenants/{p.tenant}/incoming/{doc_id}/v1{suffix}'
    with connection() as conn:
        conn.execute('''INSERT INTO documents(id,tenant_id,title,owner_sub,allowed_groups,s3_key,status,current_version)
                        VALUES (%s,%s,%s,%s,%s,%s,'pending',1)''',
                        (doc_id, p.tenant, body.filename, p.subject, ["workspace"], key))
        audit(conn, p.subject, p.tenant, 'upload_requested', {'document_id': doc_id})
    # Browser PUTs to S3; a separate completion request triggers synchronous ingestion.
    url = client('s3').generate_presigned_url('put_object', Params={'Bucket': settings().s3_bucket,
        'Key': key, 'ContentType': 'application/octet-stream'}, ExpiresIn=300)
    return {'document_id': doc_id, 'upload_url': url, 'headers': {'Content-Type': 'application/octet-stream'}}


class CompleteUpload(BaseModel):
    document_id: uuid.UUID


@app.post('/api/documents/complete')
@trace('api_ingest')
def complete_upload(body: CompleteUpload, p: Principal = Depends(principal)):
    set_trace_context(
        user_id=f'{p.tenant}:{p.subject}',
        session_id=str(body.document_id),
        tags=[f'tenant:{p.tenant}', 'ingest'],
    )
    with connection() as conn:
        row = conn.execute("""SELECT s3_key,status FROM documents WHERE id=%s AND tenant_id=%s""",
                         (body.document_id, p.tenant)).fetchone()
    if not row:
        raise HTTPException(404, 'Document not found')
    if row['status'] == 'ready':
        return {'status': 'ready'}
    if row['status'] == 'processing':
        raise HTTPException(409, 'Already processing')
    try:
        process_s3_key(row['s3_key'])
    except Exception as exc:
        raise HTTPException(502, 'Ingestion failed. Check server logs and document status.') from exc
    return {'status': 'ready'}


@app.get('/api/documents')
def documents(p: Principal = Depends(principal)):
    with connection() as conn:
        rows = conn.execute('''SELECT id,title,status,current_version,created_at,allowed_groups FROM documents
            WHERE tenant_id=%s AND (allowed_groups && %s::text[] OR owner_sub=%s)
            ORDER BY created_at DESC LIMIT 100''', (p.tenant, list(p.groups), p.subject)).fetchall()
    return {'documents': rows}


@app.post('/api/chat')
@trace('api_chat')
def ask(body: Ask, p: Principal = Depends(principal)):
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
    if settings().hitl_enabled and any(x in body.question.lower() for x in ('delete', 'export', 'send to', 'update policy')):
        with connection() as conn:
            row = conn.execute('INSERT INTO approvals(tenant_id,requester,question,status) VALUES (%s,%s,%s,%s) RETURNING id', (p.tenant, p.subject, body.question, 'pending')).fetchone()
            audit(conn, p.subject, p.tenant, 'approval_requested', {'id': str(row['id'])})
        return {'answer': 'This request requires administrator approval before any action. Open the Approvals tab to review it.', 'sources': [], 'status': 'pending_approval', 'approval_id': str(row['id'])}
    prior = history(p.tenant, conversation_id)
    result = chat(p, body.question, prior)
    save_turn(p.tenant, conversation_id, body.question, result['answer'])
    if result.get('answer') == 'The response was blocked by the sensitive-data output guardrail.':
        with connection() as conn:
            audit(conn, p.subject, p.tenant, 'guardrail_output_blocked', {'conversation_id': str(conversation_id)})
        result['status'] = 'guardrail_blocked'
        result['sources'] = []
    response = {**result, 'conversation_id': str(conversation_id)}
    if lf:
        lf.update_current_span(output=response)
    return response