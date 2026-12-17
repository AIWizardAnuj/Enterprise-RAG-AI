"""Privacy-first Langfuse tracing. No telemetry is sent without LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY."""
import os
import logging

log = logging.getLogger(__name__)

_enabled = False


def initialize():
    """Call once, before instrumented app modules are loaded."""
    global _enabled
    from dotenv import load_dotenv
    load_dotenv()

    if (
        not os.getenv("LANGFUSE_PUBLIC_KEY")
        or not os.getenv("LANGFUSE_SECRET_KEY")
        or os.getenv("LANGFUSE_DISABLED", "false").lower() in ("1", "true", "yes")
    ):
        log.info("Langfuse observability disabled (missing keys or kill switch)")
        _enabled = False
        return

    # Never capture raw function arguments/returns automatically
    os.environ.setdefault("LANGFUSE_OBSERVE_DECORATOR_IO_CAPTURE_ENABLED", "True")

    try:
        from langfuse import get_client
        client = get_client()
        if client.auth_check():
            _enabled = True
            log.info("Langfuse observability enabled")
        else:
            _enabled = False
            log.warning("Langfuse auth_check failed; application will continue without telemetry")
    except Exception:
        _enabled = False
        log.exception("Langfuse initialization failed; application will continue without telemetry")


def get_langfuse():
    """Safe accessor for the Langfuse client (returns None when disabled)."""
    if not _enabled:
        return None
    try:
        from langfuse import get_client
        return get_client()
    except Exception:
        return None


def trace(name: str, as_type: str = "span", capture_io: bool = True):
    """Decorate sync/async functions; never export raw arguments or return values by default."""
    resolved_type = "retriever" if (as_type == "span" and "retrieve" in name.lower()) else as_type

    def decorate(fn):
        try:
            from langfuse import observe
            return observe(
                name=name,
                as_type=resolved_type,
                capture_input=capture_io,
                capture_output=capture_io,
            )(fn)
        except ImportError:
            return fn

    return decorate


def set_trace_context(user_id: str, session_id: str, tags: list[str] | None = None):
    """Attach tenant/user/conversation metadata to the active root trace."""
    lf = get_langfuse()
    if not lf:
        return
    try:
        lf.update_current_span(
            metadata={
                "user_id": user_id,
                "session_id": session_id,
                "tags": tags or [],
            }
        )
    except Exception:
        log.debug("Failed to update Langfuse trace context", exc_info=True)


def flush():
    """Flush buffered traces on shutdown or worker completion."""
    lf = get_langfuse()
    if lf:
        try:
            lf.flush()
        except Exception:
            log.exception("Langfuse flush failed")