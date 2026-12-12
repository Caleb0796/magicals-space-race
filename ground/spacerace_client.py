"""Zero-dependency Python 3.9+ SDK for the Space Race v18.3 True Sandbox Company Plane.

Features:
- HTTP/1.1 (`http.client`) with `Accept-Encoding: gzip` and transparent gunzip of compressed bodies.
- Bearer token sent on every request when configured (public endpoints return `401` behind a
  site-password preview gate without it).
- TLS verification that also works on macOS stdlib/python.org Pythons with an empty default CA
  store (adds `SPACERACE_CA_BUNDLE`, `certifi`, or `/etc/ssl/cert.pem` when the default store is empty).
- Thread-safe `http.client.HTTPConnection` / `HTTPSConnection` Keep-Alive pool (`32` sockets/origin)
  so multi-agent workers reuse TCP/TLS connections without ephemeral SNAT port churn.
- Safe retries: GETs (and POSTs carrying an `idempotency_key`) back off (`0.35s`, `0.8s`, `1.6s`) on
  `HTTP 429/502/503/504` and retry transport/stream resets once. Non-idempotent POSTs — including the
  metered `/v1/company/test-stand/*` runs — are never auto-retried (no double charges / double submits).
- Direct 1:1 wrappers for the v18 Company Plane & Public endpoints:
  `whoami`, `get_telemetry`, `poll_stream`, `mint_ws_ticket`, `submit_actions`,
  `run_flight_qualification`, `run_autonomy_qualification`, `get_catalog`, `get_macro_market`,
  `get_orderbook`, `get_rfps`, `get_p2p_listings`, `get_p2p_contracts`, and `get_leaderboard`.
"""

from __future__ import annotations

import http.client
import json
import os
import random
import socket
import ssl
import threading
import time
import urllib.parse
import zlib
from typing import Any, Optional

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 64 * 1024 * 1024
SDK_VERSION = "18.3"
_MIN_HEALTHY_CA_COUNT = 20
_CA_BUNDLE_CANDIDATES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/opt/homebrew/etc/openssl@3/cert.pem",
    "/usr/local/etc/openssl@3/cert.pem",
    "/usr/local/etc/openssl/cert.pem",
)
RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})
REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Metered stands are never auto-retried: a reset after the request reached the server could
# double-charge a $2,000 / $750 run.
NEVER_RETRY_PATH_PREFIXES = (
    "/v1/register",
    "/v1/company/test-stand/",
    "/v1/company/telemetry",  # metered snapshot GETs (ground: never retried)
    "/v1/company/state",
    "/v1/flight/testbed",
    "/v1/autonomy/testbed",
)
MAX_TRANSPORT_RETRIES = 1
BACKOFF_BASE_SECONDS: tuple[float, ...] = (0.35, 0.8, 1.6)
MAX_POOL_PER_ORIGIN = 32
MAX_REDIRECTS = 4

_TRANSIENT_SOCKET_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    http.client.CannotSendRequest,
    http.client.ResponseNotReady,
    http.client.IncompleteRead,
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
    TimeoutError,
    socket.timeout,
    zlib.error,
)


def _build_ssl_context() -> ssl.SSLContext:
    """Default verifying TLS context with a CA-bundle fallback for macOS / minimal Pythons.

    python.org macOS builds (before running `Install Certificates.command`) and some minimal
    containers ship an empty default CA store, which makes every HTTPS call fail with
    `CERTIFICATE_VERIFY_FAILED`. Certificate verification is never disabled.
    """
    # `SSL_CERT_FILE` / `SSL_CERT_DIR` are already honored by OpenSSL's default verify paths.
    ctx = ssl.create_default_context()
    explicit = (os.getenv("SPACERACE_CA_BUNDLE") or "").strip()
    if explicit and os.path.isfile(explicit):
        try:
            ctx.load_verify_locations(cafile=explicit)
            return ctx
        except (ssl.SSLError, OSError):
            pass
    try:
        loaded_ca = int(ctx.cert_store_stats().get("x509_ca", 0))
    except Exception:
        loaded_ca = _MIN_HEALTHY_CA_COUNT
    if loaded_ca >= _MIN_HEALTHY_CA_COUNT:
        return ctx
    # Empty / near-empty default store: additively load the first existing CA bundle.
    candidates = []
    try:
        import certifi  # type: ignore

        candidates.append(certifi.where())
    except Exception:
        pass
    candidates.extend(_CA_BUNDLE_CANDIDATES)
    for cafile in candidates:
        if cafile and os.path.isfile(cafile):
            try:
                ctx.load_verify_locations(cafile=cafile)
                return ctx
            except (ssl.SSLError, OSError):
                continue
    return ctx


def _decode_body(raw: bytes, content_encoding: Optional[str]) -> bytes:
    """Transparently gunzip / inflate a response body (bounded to `MAX_DECOMPRESSED_BYTES`)."""
    enc = (content_encoding or "").strip().lower()
    if not raw or enc in ("", "identity"):
        return raw
    if enc in ("gzip", "x-gzip"):
        wbits = 16 + zlib.MAX_WBITS
    elif enc == "deflate":
        wbits = zlib.MAX_WBITS
    else:
        raise RuntimeError(f"Unsupported Content-Encoding {enc!r} (SDK requests gzip only)")
    dec = zlib.decompressobj(wbits)
    out = dec.decompress(raw, MAX_DECOMPRESSED_BYTES + 1)
    if len(out) > MAX_DECOMPRESSED_BYTES or dec.unconsumed_tail:
        raise RuntimeError(f"Decompressed response exceeded {MAX_DECOMPRESSED_BYTES} bytes")
    return out


class SrHttpError(RuntimeError):
    """HTTP status >= 400 (ground addition: structured status/body/retry-after)."""

    def __init__(self, status: int, path: str, detail: str, retry_after: float | None = None):
        super().__init__(f"HTTP {status} {path}: {detail}")
        self.status = status
        self.detail = detail
        self.retry_after = retry_after


class SrNetworkError(RuntimeError):
    """Transport failure (timeout, reset, TLS); outcome of the request is unknown."""


class _KeepAlivePool:
    """Thread-safe per-(scheme, host, port) HTTP/HTTPS Keep-Alive connection pool."""

    def __init__(self, max_per_origin: int = MAX_POOL_PER_ORIGIN) -> None:
        self._max_per_origin = max(1, int(max_per_origin))
        self._lock = threading.Lock()
        self._idle: dict[tuple[str, str, int], list[http.client.HTTPConnection]] = {}
        self._ssl_ctx: ssl.SSLContext | None = None

    def _get_ssl_context(self) -> ssl.SSLContext:
        with self._lock:
            if self._ssl_ctx is None:
                self._ssl_ctx = _build_ssl_context()
            return self._ssl_ctx

    def acquire(
        self, scheme: str, host: str, port: int, timeout: float, fresh: bool = False
    ) -> tuple[http.client.HTTPConnection, bool]:
        if fresh:
            # Non-retryable requests never ride a possibly-stale idle socket.
            return self._make_conn(scheme, host, port, timeout), False
        key = (scheme, host, port)
        with self._lock:
            bucket = self._idle.get(key)
            if bucket:
                conn = bucket.pop()
                conn.timeout = timeout
                if conn.sock is not None:
                    try:
                        conn.sock.settimeout(timeout)
                    except OSError:
                        self.discard(conn)
                        return self._make_conn(scheme, host, port, timeout), False
                return conn, True
        return self._make_conn(scheme, host, port, timeout), False

    def _make_conn(
        self, scheme: str, host: str, port: int, timeout: float
    ) -> http.client.HTTPConnection:
        if scheme == "https":
            return http.client.HTTPSConnection(
                host, port, timeout=timeout, context=self._get_ssl_context()
            )
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def release(
        self, scheme: str, host: str, port: int, conn: http.client.HTTPConnection
    ) -> None:
        if conn.sock is None:
            self.discard(conn)
            return
        key = (scheme, host, port)
        overflow: http.client.HTTPConnection | None = None
        with self._lock:
            bucket = self._idle.setdefault(key, [])
            if len(bucket) < self._max_per_origin:
                bucket.append(conn)
            else:
                overflow = conn
        if overflow is not None:
            self.discard(overflow)

    @staticmethod
    def discard(conn: http.client.HTTPConnection | None) -> None:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def close_all(self) -> None:
        with self._lock:
            conns = [c for bucket in self._idle.values() for c in bucket]
            self._idle.clear()
        for c in conns:
            self.discard(c)


_GLOBAL_POOL = _KeepAlivePool()


def _parse_origin(url: str) -> tuple[str, str, int, str]:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"URL must be http or https with a valid hostname, got: {url!r}")
    host = parsed.hostname
    port = parsed.port or (443 if scheme == "https" else 80)
    base_path = parsed.path.rstrip("/")
    return scheme, host, port, base_path


class SpaceRaceClient:
    """Thin 1:1 HTTP Keep-Alive client for the Space Race v18 Company Plane."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
        source: str | None = None,
    ) -> None:
        raw_url = (
            base_url or os.getenv("SPACERACE_API_URL", "http://127.0.0.1:8080")
        ).strip().rstrip("/")
        scheme, host, port, base_path = _parse_origin(raw_url)
        self._scheme = scheme
        self._host = host
        self._port = port
        self._base_path = base_path
        self.base_url = raw_url
        self.token = (token or os.getenv("SPACERACE_API_TOKEN") or "").strip() or None
        self.source = (
            source or os.getenv("SPACERACE_SOURCE") or "python-sdk"
        ).strip() or "python-sdk"
        self.timeout = float(timeout)
        self._pool = _GLOBAL_POOL

    def __enter__(self) -> SpaceRaceClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def close(self) -> None:
        """Close idle pooled Keep-Alive sockets across the process."""
        self._pool.close_all()

    @staticmethod
    def _jittered_backoff(attempt: int) -> float:
        idx = min(max(0, attempt), len(BACKOFF_BASE_SECONDS) - 1)
        return BACKOFF_BASE_SECONDS[idx] * random.uniform(0.85, 1.15)

    def _build_headers(
        self,
        has_body: bool,
        auth: bool,
        optional_auth: bool,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Connection": "keep-alive",
            "User-Agent": f"spacerace-sdk/{SDK_VERSION} ({self.source})",
            "X-Spacerace-Source": self.source,
        }
        if has_body:
            headers["Content-Type"] = "application/json"
        if auth:
            if not self.token:
                raise RuntimeError(
                    "Missing API token: pass token='sr-...', set SPACERACE_API_TOKEN, or call register()"
                )
            headers["Authorization"] = f"Bearer {self.token}"
        elif optional_auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _req(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        auth: bool = False,
        optional_auth: bool = True,
        allow_retry: bool | None = None,
    ) -> Any:
        """Issue one request. `allow_retry=False` (ground addition) disables every retry.

        `auth=True` requires a token. Otherwise the bearer token is still attached whenever one is
        configured (`optional_auth=True`, the default) because a site-password preview gate returns
        `401` on otherwise-public endpoints without it.
        """
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body, allow_nan=False).encode("utf-8")

        headers = self._build_headers(
            has_body=(data is not None),
            auth=auth,
            optional_auth=optional_auth,
        )
        if data is not None:
            headers["Content-Length"] = str(len(data))

        scheme = self._scheme
        host = self._host
        port = self._port
        req_target = f"{self._base_path}{path}" if self._base_path else path
        cur_method = method.upper()
        cur_data = data
        cur_headers = dict(headers)

        # Retry policy: idempotent methods (GET/HEAD) retry 429/502/503/504 with backoff and
        # transport/stream resets once. POSTs are retried ONLY when the body carries an
        # `idempotency_key` (server-side dedupe, e.g. `/v1/company/actions`); metered stands
        # (`/v1/company/test-stand/*`) and every other non-idempotent POST are never retried.
        bare_path = path.split("?", 1)[0]
        retry_ok = cur_method in IDEMPOTENT_METHODS or (
            isinstance(body, dict) and bool(str(body.get("idempotency_key") or "").strip())
        )
        if any(bare_path.startswith(pfx) for pfx in NEVER_RETRY_PATH_PREFIXES):
            retry_ok = False
        if allow_retry is False:
            retry_ok = False

        max_retries = len(BACKOFF_BASE_SECONDS)
        attempt = 0
        redirects = 0
        transport_retries = 0

        while True:
            conn, was_reused = self._pool.acquire(
                scheme, host, port, self.timeout, fresh=not retry_ok
            )
            try:
                conn.request(cur_method, req_target, body=cur_data, headers=cur_headers)
                resp = conn.getresponse()
                status = resp.status
                conn_hdr = (resp.getheader("Connection") or "").lower()
                server_wants_close = ("close" in conn_hdr) or (
                    resp.version == 10 and "keep-alive" not in conn_hdr
                )

                if status in REDIRECT_STATUS_CODES:
                    loc = resp.getheader("Location")
                    resp.read(65536)
                    if server_wants_close or resp.will_close or not resp.isclosed():
                        self._pool.discard(conn)
                    else:
                        self._pool.release(scheme, host, port, conn)

                    if not loc or redirects >= MAX_REDIRECTS:
                        raise RuntimeError(
                            f"HTTP {status} {path}: redirect limit or missing Location"
                        )
                    redirects += 1
                    resolved = urllib.parse.urljoin(
                        f"{scheme}://{host}:{port}{req_target}", loc
                    )
                    new_scheme, new_host, new_port, _ = _parse_origin(resolved)
                    parsed_loc = urllib.parse.urlparse(resolved)
                    if (new_scheme, new_host, new_port) != (scheme, host, port):
                        cur_headers.pop("Authorization", None)
                    scheme, host, port = new_scheme, new_host, new_port
                    req_target = parsed_loc.path or "/"
                    if parsed_loc.query:
                        req_target = f"{req_target}?{parsed_loc.query}"
                    if status == 303 or (status in (301, 302) and cur_method == "POST"):
                        cur_method = "GET"
                        cur_data = None
                        cur_headers.pop("Content-Type", None)
                        cur_headers.pop("Content-Length", None)
                    continue

                if status in RETRYABLE_STATUS_CODES and retry_ok and attempt < max_retries:
                    resp.read(65536)
                    if server_wants_close or resp.will_close or not resp.isclosed():
                        self._pool.discard(conn)
                    else:
                        self._pool.release(scheme, host, port, conn)
                    retry_after = resp.getheader("Retry-After")
                    delay = self._jittered_backoff(attempt)
                    if retry_after:
                        try:
                            ra_val = float(retry_after.strip())
                            if 0.05 <= ra_val <= 5.0:
                                delay = max(delay, ra_val)
                        except ValueError:
                            pass
                    attempt += 1
                    time.sleep(delay)
                    continue

                if status >= 400:
                    err_bytes = resp.read(65536)
                    if server_wants_close or resp.will_close or not resp.isclosed():
                        self._pool.discard(conn)
                    else:
                        self._pool.release(scheme, host, port, conn)
                    try:
                        err_bytes = _decode_body(
                            err_bytes, resp.getheader("Content-Encoding")
                        )
                    except Exception:
                        pass
                    detail = err_bytes.decode("utf-8", errors="replace")
                    ra = None
                    try:
                        ra = float((resp.getheader("Retry-After") or "").strip())
                    except ValueError:
                        pass
                    raise SrHttpError(status, path, detail, ra)

                raw = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    self._pool.discard(conn)
                    raise RuntimeError(
                        f"Response from {path} exceeded {MAX_RESPONSE_BYTES} bytes"
                    )

                # Decode before returning the socket to the pool so a truncated gzip stream
                # (`zlib.error`) is retried on a fresh connection.
                raw = _decode_body(raw, resp.getheader("Content-Encoding"))

                if server_wants_close or resp.will_close:
                    self._pool.discard(conn)
                else:
                    self._pool.release(scheme, host, port, conn)

                if not raw or status == 204:
                    return {}
                return json.loads(raw.decode("utf-8"))

            except (
                _TRANSIENT_SOCKET_ERRORS + (ssl.SSLError, OSError, http.client.HTTPException)
            ) as exc:
                self._pool.discard(conn)
                if retry_ok and transport_retries < MAX_TRANSPORT_RETRIES:
                    transport_retries += 1
                    if not was_reused:
                        time.sleep(self._jittered_backoff(attempt))
                    continue
                hint = "" if retry_ok else " (not auto-retried: non-idempotent request)"
                raise SrNetworkError(f"Network error {path}: {exc}{hint}") from exc
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"Invalid JSON from {path}: {exc}") from exc

    # -------------------------------------------------------------------------
    # Discovery & Public Catalog Endpoints ($0)
    # -------------------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        """Wait-free server tick & liveness check (`GET /v1/health`)."""
        return self._req("GET", "/v1/health")

    def metrics(self) -> dict[str, Any]:
        """Server & stateless HITL worker latency telemetry (`GET /metrics`)."""
        return self._req("GET", "/metrics")

    def get_event_info(self) -> dict[str, Any]:
        """Tournament tempo, `$4.0M` startup, and `retention_window_ticks` (`GET /v1/event`)."""
        return self._req("GET", "/v1/event")

    event_info = get_event_info

    def get_schema(self) -> dict[str, Any]:
        """JSON schema of all 48 actions, 6 `P2pTerms`, and VM specs (`GET /v1/schema`)."""
        return self._req("GET", "/v1/schema")

    api_schema = get_schema

    def get_catalog(self) -> dict[str, Any]:
        """Static 50 `earth_spaceports`, J2000 nodes, 27 modules, recipes, and `macro_economy` (`GET /v1/catalog`)."""
        return self._req("GET", "/v1/catalog")

    public_catalog = get_catalog

    def register(
        self,
        name: str,
        archetype: str = "autonomous",
        email: str = "",
        members: list[str] | None = None,
        passcode: str | None = None,
        adopt_token: bool = True,
    ) -> dict[str, Any]:
        """Enroll a company on one of 50 Earth spaceports (`POST /v1/register`)."""
        payload: dict[str, Any] = {
            "name": name,
            "archetype": archetype,
            "email": email,
            "members": list(members or []),
        }
        eff_passcode = (
            passcode if passcode is not None else os.getenv("SPACERACE_PASSCODE")
        )
        if eff_passcode:
            payload["passcode"] = eff_passcode
        resp = self._req("POST", "/v1/register", payload)
        if (
            (adopt_token or not self.token)
            and isinstance(resp, dict)
            and resp.get("token")
        ):
            self.token = str(resp["token"])
        return resp

    # -------------------------------------------------------------------------
    # Company Handshake, 3-Tier Pass Telemetry & 16-Tick Ephemeral Stream
    # -------------------------------------------------------------------------

    def whoami(self) -> dict[str, Any]:
        """Wait-free `$0` handshake (`GET /v1/company/whoami`)."""
        return self._req("GET", "/v1/company/whoami", auth=True)

    get_company_whoami = whoami

    def get_telemetry(
        self, compact: bool = True, since_tick: int = 0
    ) -> dict[str, Any]:
        """3-Tier pass-gated company telemetry (`GET /v1/company/telemetry`)."""
        # The server defaults to compact, so full telemetry must be requested explicitly.
        params: dict[str, str] = {"compact": "1" if compact else "0"}
        if int(since_tick) > 0:
            params["since_tick"] = str(int(since_tick))
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        return self._req("GET", f"/v1/company/telemetry{qs}", auth=True, allow_retry=False)

    company_state = get_telemetry

    def poll_stream(self, after_seq: int = 0, limit: int = 200) -> dict[str, Any]:
        """Poll monotonic 16-tick ephemeral company packets (`GET /v1/company/stream`)."""
        clamped_limit = max(1, min(1000, int(limit)))
        qs = urllib.parse.urlencode(
            {"after_seq": max(0, int(after_seq)), "limit": clamped_limit}
        )
        return self._req("GET", f"/v1/company/stream?{qs}", auth=True)

    poll_company_stream = poll_stream

    def mint_ws_ticket(self) -> dict[str, Any]:
        """Mint a 60s single-use `wst-...` ticket for `WS /ws/company/stream` (`POST /v1/company/ws-ticket`)."""
        return self._req("POST", "/v1/company/ws-ticket", {}, auth=True)

    ws_ticket = mint_ws_ticket

    def company_events(self, since_tick: int = 0) -> dict[str, Any]:
        """16-tick clamped company event, receipt, DM, flight & downlinked recon feed (`GET /v1/company/events`)."""
        return self._req(
            "GET",
            f"/v1/company/events?since_tick={max(0, int(since_tick))}",
            auth=True,
        )

    # -------------------------------------------------------------------------
    # Actions & Metered Stateless HITL Qualification Stands
    # -------------------------------------------------------------------------

    def submit_actions(
        self,
        actions: list[dict[str, Any]],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Queue up to 64 typed actions across all 48 action kinds (`POST /v1/company/actions`).

        Asynchronous: returns `{ok, company_id, queued, deduplicated}` immediately. Each action runs
        at the next tick boundary; read its outcome from the `action_receipt` stream packet.
        """
        body: dict[str, Any] = {"actions": list(actions)}
        if idempotency_key and idempotency_key.strip():
            body["idempotency_key"] = idempotency_key.strip()
        return self._req("POST", "/v1/company/actions", body, auth=True, allow_retry=False)

    queue_actions = submit_actions

    def run_flight_qualification(
        self,
        blueprint_id: str,
        phase: str,
        body_node_id: str = "earth",
        payload_mass_t: float = 0.0,
        spaceport_id: str | None = None,
        wind_shear_ms: float | None = None,
        launch_azimuth_deg: float | None = None,
        script: str | None = None,
        program_id: str | None = None,
        booster_script: str | None = None,
        booster_program_id: str | None = None,
        entry_speed_ms: float | None = None,
        entry_fpa_deg: float | None = None,
        fuel_fraction: float | None = None,
        dispersion_seed: int | None = None,
    ) -> dict[str, Any]:
        """Metered `$2,000` 0.5s RK4 Flight Qualification Stand (`POST /v1/company/test-stand/flight`)."""
        body: dict[str, Any] = {
            "blueprint_id": blueprint_id,
            "phase": phase,
            "body_node_id": body_node_id,
            "payload_mass_t": float(payload_mass_t),
        }
        if spaceport_id is not None:
            body["spaceport_id"] = spaceport_id
        if wind_shear_ms is not None:
            body["wind_shear_ms"] = float(wind_shear_ms)
        if launch_azimuth_deg is not None:
            body["launch_azimuth_deg"] = float(launch_azimuth_deg)
        if script is not None:
            body["script"] = script
        if program_id is not None:
            body["program_id"] = program_id
        if booster_script is not None:
            body["booster_script"] = booster_script
        if booster_program_id is not None:
            body["booster_program_id"] = booster_program_id
        if entry_speed_ms is not None:
            body["entry_speed_ms"] = float(entry_speed_ms)
        if entry_fpa_deg is not None:
            body["entry_fpa_deg"] = float(entry_fpa_deg)
        if fuel_fraction is not None:
            body["fuel_fraction"] = float(fuel_fraction)
        if dispersion_seed is not None:
            body["dispersion_seed"] = int(dispersion_seed)
        return self._req(
            "POST", "/v1/company/test-stand/flight", body, auth=True
        )

    flight_testbed = run_flight_qualification

    def run_autonomy_qualification(
        self,
        code: str | None = None,
        scenario: str = "lunar_night",
        ticks: int = 72,
        seed: int | None = None,
        program_id: str | None = None,
    ) -> dict[str, Any]:
        """Metered `$750` `step_site` Qualification Stand (`POST /v1/company/test-stand/autonomy`, `<= 72` ticks)."""
        body: dict[str, Any] = {
            "scenario": scenario,
            "ticks": max(1, min(72, int(ticks))),
        }
        if code is not None:
            body["code"] = code
        if program_id is not None:
            body["program_id"] = program_id
        if seed is not None:
            body["seed"] = int(seed)
        return self._req(
            "POST", "/v1/company/test-stand/autonomy", body, auth=True
        )

    test_site_autonomy = run_autonomy_qualification

    # -------------------------------------------------------------------------
    # Macro Demand, Uniform-Batch Orderbooks, Sealed RFPs, P2P & Leaderboard
    # -------------------------------------------------------------------------

    def get_macro_market(self) -> dict[str, Any]:
        """Wait-free Earth civilizational demand curves & clearing prices (`GET /v1/market/macro`)."""
        return self._req("GET", "/v1/market/macro")

    def get_orderbook(
        self, node_id: str | None = None, commodity: str | None = None
    ) -> dict[str, Any]:
        """Per-tick uniform-price batch P2P orderbook & `macro_economy` (`GET /v1/market/orderbook`)."""
        params: dict[str, str] = {}
        if node_id and node_id.strip():
            params["node_id"] = node_id.strip()
        if commodity and commodity.strip():
            params["commodity"] = commodity.strip()
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        return self._req("GET", f"/v1/market/orderbook{qs}")

    def get_rfps(self) -> dict[str, Any]:
        """Sealed-bid reverse-auction RFPs, consortiums, and utility tariffs (`GET /v1/rfps`)."""
        return self._req("GET", "/v1/rfps", optional_auth=True)

    rfps = get_rfps

    def get_p2p_listings(self) -> dict[str, Any]:
        """Published P2P commercial service listings (`GET /v1/p2p/listings`)."""
        return self._req("GET", "/v1/p2p/listings", optional_auth=True)

    p2p_listings = get_p2p_listings

    def get_p2p_contracts(self) -> dict[str, Any]:
        """Caller's bilateral P2P smart contracts (`GET /v1/p2p/contracts`)."""
        return self._req("GET", "/v1/p2p/contracts", auth=True)

    p2p_contracts = get_p2p_contracts

    def get_public_comms(self, since_tick: int = 0) -> dict[str, Any]:
        """16-tick public broadcast comms (`GET /v1/comms`)."""
        qs = f"?since_tick={max(0, int(since_tick))}" if int(since_tick) > 0 else ""
        return self._req("GET", f"/v1/comms{qs}")

    public_comms = get_public_comms

    def get_leaderboard(self) -> dict[str, Any]:
        """Live NEV & physical off-Earth asset rankings (`GET /v1/leaderboard`)."""
        return self._req("GET", "/v1/leaderboard", optional_auth=True)

    leaderboard = get_leaderboard
