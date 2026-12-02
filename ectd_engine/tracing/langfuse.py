"""Talks to a local Langfuse: health check, send spans over OTLP/HTTP, fetch a trace back (standard library for the plain calls)."""
import base64
import json
import time
import urllib.error
import urllib.request

from ectd_engine.db import config as dbconfig

DEFAULT_HOST = "http://localhost:3000"
OTEL_PATH = "/api/public/otel/v1/traces"


class LangfuseConfig:
    """Host + project keys (from LANGFUSE_INIT_* in the environment or .env). `ok` is False when no keys are set."""

    def __init__(self, host, public_key, secret_key):
        self.host = (host or DEFAULT_HOST).rstrip("/")
        self.public_key, self.secret_key = public_key or "", secret_key or ""

    @property
    def ok(self):
        return bool(self.public_key and self.secret_key)

    @property
    def auth(self):
        return "Basic " + base64.b64encode(f"{self.public_key}:{self.secret_key}".encode("utf-8")).decode("ascii")


def from_env(env=None):
    """Read the settings; env defaults to os.environ overlaid on .env."""
    env = env if env is not None else dbconfig.load_env()
    return LangfuseConfig(env.get("LANGFUSE_HOST"), env.get("LANGFUSE_INIT_PROJECT_PUBLIC_KEY"), env.get("LANGFUSE_INIT_PROJECT_SECRET_KEY"))


def healthy(cfg, timeout=2):
    """True if Langfuse answers its health URL with 200 within `timeout` seconds."""
    try:
        with urllib.request.urlopen(cfg.host + "/api/public/health", timeout=timeout) as r:
            return r.status == 200
    except (OSError, ValueError):
        return False


def send(cfg, spans, timeout=10):
    """Send finished spans to Langfuse. Returns (True, 'sent N spans') or (False, plain reason). Never raises."""
    if not cfg or not cfg.ok:
        return False, "langfuse: not configured (no LANGFUSE_INIT_PROJECT_* keys in .env)"
    if not healthy(cfg):
        return False, f"langfuse: not reachable at {cfg.host}"
    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace.export import SpanExportResult
    except ImportError:
        return False, "langfuse: not reachable (package opentelemetry-exporter-otlp-proto-http is not installed)"
    try:
        exporter = OTLPSpanExporter(endpoint=cfg.host + OTEL_PATH, headers={"Authorization": cfg.auth}, timeout=timeout)
        result = exporter.export(spans)
    except Exception as e:  # any network or encoding problem: say so, never crash the run
        return False, f"langfuse: not reachable ({type(e).__name__})"
    if result != SpanExportResult.SUCCESS:
        return False, "langfuse: not reachable (the server refused the spans)"
    return True, f"langfuse: sent {len(spans)} spans to {cfg.host}"


def fetch_trace(cfg, trace_id, wait=60, step=2):
    """Read a trace back from Langfuse (it ingests in the background, so poll up to `wait` seconds). Returns the dict or None."""
    req = urllib.request.Request(f"{cfg.host}/api/public/traces/{trace_id}", headers={"Authorization": cfg.auth})
    end = time.monotonic() + wait
    while True:
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode("utf-8"))
            if data.get("observations"):
                return data
        except (OSError, ValueError):
            pass
        if time.monotonic() >= end:
            return None
        time.sleep(step)
