"""
Walmart LLM Gateway integration for tau2-bench.

Bridges tau2's LiteLLM-based LLM calls to the Walmart internal LLM Gateway
(Element / wmtllmgateway). Supports two auth modes:

1. **API Key mode** (recommended): Set WMT_LLM_GATEWAY_API_KEY env var.
   Gateway accepts it as an ``X-Api-Key`` header.

2. **SR3 mode**: Set WMT_CONSUMER_ID + provide an RSA private key at
   ``WMT_SR3_PRIVATE_KEY_PATH``. Each request is signed with the key.

Common env vars (both modes):
    WMT_LLM_GATEWAY_URL   – Gateway base URL.
                             Default: https://wmtllmgateway.stage.walmart.com/wmtllmgateway
    WMT_AZURE_API_VERSION  – Azure API version string.
                             Default: 2025-04-01-preview
    WMT_CA_BUNDLE_PATH     – Path to Walmart CA bundle for TLS verification.
                             Falls back to system certs if unset.

Usage:
    If any ``WMT_*`` env var is detected, the module auto-configures LiteLLM's
    httpx client on first import of ``tau2.utils.llm_utils``.
"""

from __future__ import annotations

import os
import re
import ssl
import time
from base64 import b64encode
from pathlib import Path
from typing import Any

import httpx
from loguru import logger


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_DEFAULT_GATEWAY_URL = (
    "https://wmtllmgateway.stage.walmart.com/wmtllmgateway"
)
_DEFAULT_API_VERSION = "2025-04-01-preview"

# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------

def is_gateway_configured() -> bool:
    """Return True when any WMT gateway env var is present."""
    return bool(
        os.getenv("WMT_LLM_GATEWAY_API_KEY")
        or os.getenv("WMT_CONSUMER_ID")
    )


def get_gateway_url() -> str:
    return os.getenv("WMT_LLM_GATEWAY_URL", _DEFAULT_GATEWAY_URL)


def get_api_version() -> str:
    return os.getenv("WMT_AZURE_API_VERSION", _DEFAULT_API_VERSION)


# ---------------------------------------------------------------------------
# SR3 Auth (signing)
# ---------------------------------------------------------------------------

def _sr3_sign(data: str, private_key_path: str) -> bytes:
    """Sign *data* with the RSA private key using PKCS#1 v1.5 + SHA-256."""
    try:
        from Crypto.Hash import SHA256
        from Crypto.PublicKey import RSA
        from Crypto.Signature import PKCS1_v1_5
    except ImportError as exc:
        raise ImportError(
            "pycryptodome is required for SR3 auth. "
            "Install with: uv pip install pycryptodome"
        ) from exc

    with open(private_key_path, "r") as fp:
        rsa_key = RSA.importKey(fp.read())
    signer = PKCS1_v1_5.new(rsa_key)
    digest = SHA256.new(data.encode("utf-8"))
    return b64encode(signer.sign(digest))


def _build_sr3_headers(consumer_id: str, key_version: str = "1") -> dict[str, str]:
    """Generate time-stamped SR3 auth headers."""
    private_key_path = os.getenv(
        "WMT_SR3_PRIVATE_KEY_PATH",
        str(Path(__file__).resolve().parents[3] / "secrets" / "argo_pvt.key"),
    )
    epoch_ms = int(time.time()) * 1000
    sign_data = f"{consumer_id}\n{epoch_ms}\n{key_version}\n"
    auth_sig = _sr3_sign(sign_data, private_key_path)

    return {
        "WM_CONSUMER.ID": consumer_id,
        "WM_CONSUMER.INTIMESTAMP": str(epoch_ms),
        "WM_SEC.KEY_VERSION": key_version,
        "WM_SEC.AUTH_SIGNATURE": auth_sig.decode(),
        "WM_SVC.NAME": "WMTLLMGATEWAY",
        "WM_SVC.ENV": os.getenv("WMT_SVC_ENV", "stage"),
        "WM_LLM_GW.USER_TYPE": os.getenv("WMT_USER_TYPE", "ASSOCIATE"),
        "WM_LLM_GW.USER_NAME": os.getenv("WMT_USER_NAME", os.getenv("USER", "unknown")),
        "WM_LLM_GW.USER_AGENT": os.getenv(
            "WMT_USER_AGENT",
            "tau2-bench/1.0",
        ),
        "WM_LLM_GW.USER_IP": os.getenv("WMT_USER_IP", "10.1.1.1"),
        "Content-Type": "application/json",
    }


# ---------------------------------------------------------------------------
# Header builder (picks mode automatically)
# ---------------------------------------------------------------------------

def _build_auth_headers() -> dict[str, str]:
    """Build gateway auth headers using the best available method."""
    api_key = os.getenv("WMT_LLM_GATEWAY_API_KEY")
    if api_key:
        return {"X-Api-Key": api_key, "Content-Type": "application/json"}

    consumer_id = os.getenv("WMT_CONSUMER_ID")
    if consumer_id:
        key_version = os.getenv("WMT_CONSUMER_KEY_VERSION", "1")
        return _build_sr3_headers(consumer_id, key_version)

    raise RuntimeError(
        "No WMT gateway credentials found. "
        "Set WMT_LLM_GATEWAY_API_KEY or WMT_CONSUMER_ID."
    )


# ---------------------------------------------------------------------------
# SSL context
# ---------------------------------------------------------------------------

def _build_ssl_context() -> ssl.SSLContext | bool:
    """Return an SSL context with Walmart CAs, or True for system defaults."""
    ca_path = os.getenv("WMT_CA_BUNDLE_PATH")
    if not ca_path:
        # Also check the secrets dir next to the repo root.
        repo_ca = Path(__file__).resolve().parents[3] / "secrets" / "ca-bundle.crt"
        if repo_ca.exists():
            ca_path = str(repo_ca)

    if ca_path and Path(ca_path).exists():
        ctx = ssl.create_default_context()
        ctx.load_verify_locations(ca_path)
        logger.info(f"WMT Gateway: using CA bundle at {ca_path}")
        return ctx

    logger.info("WMT Gateway: using system default CAs")
    return True


# ---------------------------------------------------------------------------
# httpx client factory
# ---------------------------------------------------------------------------

def build_gateway_httpx_client(
    *,
    limits: httpx.Limits | None = None,
) -> httpx.Client:
    """Create an httpx.Client pre-configured for the WMT LLM Gateway.

    For API-key mode the headers are static.
    For SR3 mode a *request* event-hook regenerates signed headers per call.
    """
    if limits is None:
        limits = httpx.Limits(max_keepalive_connections=5, max_connections=10)

    ssl_ctx = _build_ssl_context()
    uses_sr3 = bool(os.getenv("WMT_CONSUMER_ID")) and not os.getenv(
        "WMT_LLM_GATEWAY_API_KEY"
    )

    if uses_sr3:
        # SR3 headers contain a timestamp — must be regenerated per request.
        def _inject_sr3_headers(request: httpx.Request) -> None:
            fresh = _build_auth_headers()
            for key, value in fresh.items():
                request.headers[key] = value

        client = httpx.Client(
            verify=ssl_ctx,
            limits=limits,
            event_hooks={"request": [_inject_sr3_headers]},
        )
    else:
        # API-key mode: static headers are fine.
        static_headers = _build_auth_headers()
        client = httpx.Client(
            verify=ssl_ctx,
            limits=limits,
            headers=static_headers,
        )

    return client


def build_gateway_async_httpx_client(
    *,
    limits: httpx.Limits | None = None,
) -> httpx.AsyncClient:
    """Async counterpart of :func:`build_gateway_httpx_client`."""
    if limits is None:
        limits = httpx.Limits(max_keepalive_connections=5, max_connections=10)

    ssl_ctx = _build_ssl_context()
    uses_sr3 = bool(os.getenv("WMT_CONSUMER_ID")) and not os.getenv(
        "WMT_LLM_GATEWAY_API_KEY"
    )

    if uses_sr3:
        async def _inject_sr3_headers(request: httpx.Request) -> None:
            fresh = _build_auth_headers()
            for key, value in fresh.items():
                request.headers[key] = value

        client = httpx.AsyncClient(
            verify=ssl_ctx,
            limits=limits,
            event_hooks={"request": [_inject_sr3_headers]},
        )
    else:
        static_headers = _build_auth_headers()
        client = httpx.AsyncClient(
            verify=ssl_ctx,
            limits=limits,
            headers=static_headers,
        )

    return client


# ---------------------------------------------------------------------------
# LiteLLM auto-configuration
# ---------------------------------------------------------------------------

def configure_litellm_for_gateway() -> None:
    """Inject WMT gateway settings into LiteLLM globals.

    Called once at module-load time from ``tau2.utils.llm_utils`` when
    :func:`is_gateway_configured` returns True.

    Sets:
    - ``AZURE_API_BASE``  → gateway URL
    - ``AZURE_API_KEY``   → consumer ID or gateway API key
    - ``AZURE_API_VERSION`` → API version
    - ``litellm.client_session``  → custom httpx client with auth + TLS
    - ``litellm.aclient_session`` → async counterpart
    """
    import litellm

    gateway_url = get_gateway_url()
    api_version = get_api_version()

    # LiteLLM reads these env vars for Azure routing.
    os.environ["AZURE_API_BASE"] = gateway_url
    os.environ["AZURE_API_VERSION"] = api_version

    # The "API key" LiteLLM sends in the Authorization header.
    # For API-key mode the gateway ignores it (uses X-Api-Key header),
    # but LiteLLM requires *something* to be set.
    api_key = os.getenv("WMT_LLM_GATEWAY_API_KEY") or os.getenv(
        "WMT_CONSUMER_ID", "wmt-gateway"
    )
    os.environ["AZURE_API_KEY"] = api_key

    httpx_limits = httpx.Limits(max_keepalive_connections=5, max_connections=10)
    litellm.client_session = build_gateway_httpx_client(limits=httpx_limits)
    litellm.aclient_session = build_gateway_async_httpx_client(limits=httpx_limits)

    logger.info(
        f"WMT Gateway configured for LiteLLM | "
        f"url={gateway_url} | api_version={api_version}"
    )


# ---------------------------------------------------------------------------
# Model name remapping
# ---------------------------------------------------------------------------

# Regex matching an OpenAI date-version suffix like "-2025-04-14" at end of name.
_DATE_SUFFIX_RE = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def _strip_date_suffix(model: str) -> str:
    """Strip trailing date suffix from model names.

    The WMT gateway uses base deployment names (``gpt-4o``, ``gpt-5.2``)
    rather than date-pinned versions (``gpt-4o-2024-08-06``).

    Examples::

        "gpt-4.1-2025-04-14"       → "gpt-4.1"
        "gpt-4.1-mini-2025-04-14"  → "gpt-4.1-mini"
        "gpt-4o"                   → "gpt-4o"          (no-op)
        "o4-mini-2025-04-16"       → "o4-mini"
    """
    return _DATE_SUFFIX_RE.sub("", model)


def remap_model_for_gateway(model: str) -> str:
    """Normalize and prefix a model name with ``azure/`` for the gateway.

    LiteLLM uses the ``azure/`` prefix to route calls through the Azure
    OpenAI endpoint (which the WMT gateway emulates).  Date suffixes are
    stripped because the gateway uses base deployment names.

    Examples::

        "gpt-4.1-2025-04-14"       → "azure/gpt-4.1"
        "openai/gpt-4.1-mini"      → "azure/gpt-4.1-mini"
        "azure/gpt-4o"             → "azure/gpt-4o"          (no-op)
        "claude-opus-4-5"          → "claude-opus-4-5"       (non-OpenAI, skip)
    """
    if model.startswith("azure/"):
        return model

    # Strip an existing "openai/" prefix before re-prefixing.
    if model.startswith("openai/"):
        model = model[len("openai/"):]

    # Only remap models that look like OpenAI / GPT deployments.
    openai_prefixes = ("gpt-", "o1-", "o3-", "o4-", "ft:", "text-")
    if any(model.startswith(p) for p in openai_prefixes):
        model = _strip_date_suffix(model)
        return f"azure/{model}"

    return model
