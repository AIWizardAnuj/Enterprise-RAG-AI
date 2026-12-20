import hashlib
import json
import logging
import os
import redis

log = logging.getLogger(__name__)

_client = None


def get_redis():
    global _client
    url = os.getenv("REDIS_URL")
    if not url:
        return None
    if _client is None:
        try:
            _client = _client = redis.from_url(url, decode_responses=True, socket_connect_timeout=5)
            _client.ping()
        except Exception:
            log.warning("Redis unavailable; continuing without cache")
            _client = None
    return _client


def _tenant_version(r, tenant: str) -> str:
    return r.get(f"rag:ver:{tenant}") or "1"


def bump_tenant_version(tenant: str):
    """Call in /api/documents/complete after a new document finishes ingesting."""
    r = get_redis()
    if r:
        try:
            r.incr(f"rag:ver:{tenant}")
        except Exception:
            log.debug("Failed to bump Redis cache version", exc_info=True)


def make_cache_key(tenant: str, groups: list[str], question: str, model_id: str, ver: str) -> str:
    payload = json.dumps(
        {
            "tenant": tenant,
            "groups": sorted(groups),
            "q": question.strip().lower(),
            "model": model_id,
            "ver": ver,
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(payload.encode()).hexdigest()[:24]
    return f"rag:exact:{tenant}:{digest}"


def get_cached_answer(tenant: str, groups: list[str], question: str, model_id: str) -> dict | None:
    r = get_redis()
    if not r:
        return None
    try:
        key = make_cache_key(tenant, groups, question, model_id, _tenant_version(r, tenant))
        raw = r.get(key)
        return json.loads(raw) if raw else None
    except Exception:
        return None


def set_cached_answer(tenant: str, groups: list[str], question: str, model_id: str, response: dict, ttl_seconds: int = 3600):
    r = get_redis()
    if not r:
        return
    try:
        key = make_cache_key(tenant, groups, question, model_id, _tenant_version(r, tenant))
        r.set(key, json.dumps(response), ex=ttl_seconds)
    except Exception:
        log.debug("Failed to write Redis cache", exc_info=True)