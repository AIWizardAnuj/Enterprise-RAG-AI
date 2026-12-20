import atexit
import json
from contextlib import contextmanager
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from app.config import settings

_pool: ConnectionPool | None = None


def _get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        url = settings().database_url
        if not url:
            raise RuntimeError("DATABASE_URL is missing from .env")
        _pool = ConnectionPool(
            conninfo=url,
            min_size=1,
            max_size=5,
            timeout=10,
            kwargs={"row_factory": dict_row, "connect_timeout": 10},
        )
        # Cleanly close pooled connections when the server exits
        atexit.register(_pool.close)
    return _pool


@contextmanager
def connection():
    with _get_pool().connection() as conn:
        yield conn


def audit(conn, actor, tenant, action, detail):
    conn.execute(
        'INSERT INTO audit_events (actor,tenant_id,action,detail) VALUES (%s,%s,%s,%s)',
        (actor, tenant, action, json.dumps(detail)),
    )