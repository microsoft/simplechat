# gunicorn.conf.py
import logging
import os


def _env_int(name, default):
    value = os.environ.get(name)
    if value is None or value == '':
        return default

    try:
        return int(value)
    except ValueError:
        return default


def _env_bool(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in ('0', 'false', 'no', 'off')


bind = os.environ.get('GUNICORN_BIND', f"0.0.0.0:{os.environ.get('PORT', '5000')}")
worker_class = os.environ.get('GUNICORN_WORKER_CLASS', 'gthread')
workers = _env_int('GUNICORN_WORKERS', 2)
threads = _env_int('GUNICORN_THREADS', 16)
timeout = _env_int('GUNICORN_TIMEOUT', 900)
background_tasks_enabled = _env_bool('SIMPLECHAT_RUN_BACKGROUND_TASKS', True)
graceful_timeout = _env_int('GUNICORN_GRACEFUL_TIMEOUT', 300 if background_tasks_enabled else 60)
keepalive = _env_int('GUNICORN_KEEPALIVE', 75)
# Request-count recycling can terminate in-process background exports mid-batch.
max_requests = _env_int('GUNICORN_MAX_REQUESTS', 0 if background_tasks_enabled else 500)
max_requests_jitter = _env_int('GUNICORN_MAX_REQUESTS_JITTER', 0 if max_requests == 0 else 50)
# Azure AD auth callback query strings can exceed Gunicorn's default (4094).
# Use the Gunicorn maximum by default, while still allowing override via env var.
limit_request_line = _env_int('GUNICORN_LIMIT_REQUEST_LINE', 8190)
accesslog = '-'
errorlog = '-'
capture_output = True
preload_app = False


def worker_exit(server, worker):
    """Let live dictation sessions finish before a worker goes (recycling or shutdown).

    They run on a hub thread rather than a request, so gunicorn would not wait for them.
    Each open session delivers the words in flight and tells the browser it is done.
    """
    try:
        # Imported here, in the worker that is exiting: the app and its logging are loaded.
        from functions_appinsights import log_event
        from functions_live_dictation import drain_live_dictation_sessions
    except Exception:
        # Not the SimpleChat app (or it never loaded), so there are no sessions to drain.
        return
    try:
        drain_live_dictation_sessions()
    except Exception as drain_error:
        # The worker exits regardless; browsers keep the words they have.
        log_event(
            "[SPEECH] Live dictation sessions were not drained before the worker exited.",
            extra={"error_type": type(drain_error).__name__},
            level=logging.WARNING,
        )
