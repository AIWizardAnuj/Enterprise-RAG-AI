import logging
import time
from functools import lru_cache
from pinecone import Pinecone, ServerlessSpec
from pinecone.exceptions import PineconeApiException
from app.config import settings
from app.observability import trace

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _client() -> Pinecone:
    s = settings()
    if not s.pinecone_api_key:
        raise RuntimeError("PINECONE_API_KEY is missing from .env")
    return Pinecone(api_key=s.pinecone_api_key)


@lru_cache(maxsize=1)
def index():
    """Return a cached Pinecone data-plane Index client.
    
    Fast path: if PINECONE_HOST is set in settings/.env, skips control-plane
    describe_index() and describe_index_stats() calls on cold start.
    """
    s = settings()
    pc = _client()

    # Fast path: connect directly to the known data-plane host
    direct_host = getattr(s, "pinecone_host", None)
    if direct_host:
        log.info("Pinecone index connected directly via host (%s)", direct_host)
        return pc.Index(host=direct_host)

    name = s.pinecone_index_name
    if not name:
        raise RuntimeError("PINECONE_INDEX_NAME is missing from .env")

    # Single describe_index call to verify existence & schema
    try:
        info = pc.describe_index(name)
    except Exception as exc:
        if getattr(exc, "status", None) != 404:
            raise
        log.info("Creating Pinecone index %s (dimension=%d, metric=cosine)", name, s.embed_dim)
        try:
            pc.create_index(
                name=name,
                dimension=s.embed_dim,
                metric="cosine",
                spec=ServerlessSpec(cloud=s.pinecone_cloud, region=s.pinecone_region),
            )
        except Exception as create_exc:
            if getattr(create_exc, "status", None) != 409:
                raise
        info = pc.describe_index(name)

    if int(info.dimension) != s.embed_dim:
        raise ValueError(
            f"Pinecone index {name} dimension={info.dimension}, expected {s.embed_dim}. "
            "Use a different index name or matching EMBED_DIM."
        )
    if str(info.metric).lower() != "cosine":
        raise ValueError(f"Pinecone index {name} must use cosine metric, got {info.metric}")

    # Reuse `info` from above instead of calling describe_index() a second time immediately
    desc = info
    deadline = time.monotonic() + s.pinecone_ready_timeout
    while True:
        if desc.status.get("ready") and getattr(desc, "host", None):
            idx = pc.Index(host=desc.host)
            log.info("Pinecone index %s data plane ready (%s)", name, desc.host)
            return idx
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Pinecone index {name} was not ready within {s.pinecone_ready_timeout}s")
        time.sleep(2)
        desc = pc.describe_index(name)


def namespace(tenant: str) -> str:
    return "tenant-" + tenant


@trace("upsert")
def upsert(tenant: str, records):
    idx = index()
    for attempt in range(5):
        try:
            return idx.upsert(vectors=records, namespace=namespace(tenant))
        except PineconeApiException as api_exc:
            if api_exc.status == 401 and "Not ready" in str(api_exc.body) and attempt < 4:
                time.sleep(2)
                continue
            raise


@trace("search")
def search(tenant: str, vector, groups, owner, limit: int = 5):
    acl = {
        "$or": [
            {"allowed_groups": {"$in": list(groups)}},
            {"owner_sub": {"$eq": owner}},
        ]
    }
    result = index().query(
        vector=vector,
        top_k=limit,
        include_metadata=True,
        namespace=namespace(tenant),
        filter=acl,
    )
    return [{"id": m.id, "score": m.score, "metadata": m.metadata or {}} for m in result.matches]


def delete_document(tenant: str, ids):
    if ids:
        index().delete(ids=ids, namespace=namespace(tenant))