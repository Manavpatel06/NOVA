"""nova-hub's ONE listening socket (2026-11-22, docs/decisions/0019).

The second file allowed to import a transport (tests/test_no_network_or_
process_spawn.py TRANSPORT_ALLOWLIST): nova.security.egress is how NOVA
reaches OUT; this is how the hub is reached IN, and nothing else listens.

It binds 127.0.0.1 only -- never a LAN or Tailscale address. The only way in
from another device is `tailscale serve`, which terminates HTTPS on the
tailnet and forwards here with a Tailscale-User-Login header naming who is
asking; HubService.is_owner() decides what that person gets, and only for
requests addressed to the hub's own name (HubService.host_ok: a web page
open on the hub can't reach this port under some other name and pass). The firewall
(setup_hub.sh) already drops everything not coming over Tailscale.

Requests and replies are small JSON. Sentence text is never logged here.

Cross-site requests are refused (2026-11-25). The owner check is about the
DEVICE (Tailscale names who is connecting, not which web page), so without
this any website open in a browser on one of Manav's devices could fire
requests here -- it couldn't read the answers, but it could start things.
Browsers always mark such requests (Origin / Sec-Fetch-Site), and a request
body must be declared JSON, which browsers can't send cross-site without
asking first (CORS preflight, which this server never grants).
"""
from __future__ import annotations

import json
import re
import secrets
from pathlib import Path
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from nova.hub.service import HubError, HubService
from nova.log import get_logger

_log = get_logger("hub.listener")

BIND_HOST = "127.0.0.1"
FUNNEL_HEADER = "Tailscale-Funnel-Request"
PHONE_ROUTE = re.compile(r"/v1/phone/(voice|pin|heard|wait|status)(?:\?([A-Za-z0-9=_&-]{0,200}))?")
MAX_FORM = 16_000
TALK_PAGE = Path(__file__).with_name("talk.html")
FACE_PAGE = Path(__file__).with_name("face.html")
MAX_BODY = 6_000_000
OWNER_HEADER = "Tailscale-User-Login"


def make_server(service: HubService, port: int) -> ThreadingHTTPServer:
    """The hub's server, bound to loopback. port 0 = any free port (tests)."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "nova-hub"
        sys_version = ""
        # a client that trickles its request (now that Funnel puts one route
        # on the internet) is dropped instead of holding a thread forever;
        # server-side waits (long polls, NOVA thinking) aren't socket reads
        timeout = 30

        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 -- no paths/bodies in our logs
            return

        def _read(self, length: int) -> bytes:
            self._read_for = id(self.headers)
            return self.rfile.read(length)

        def _read_chunked(self, limit: int) -> bytes | None:
            """A body sent in chunks (no Content-Length). None if it is too big or malformed."""
            self._read_for = id(self.headers)
            data = b""
            while True:
                line = self.rfile.readline(64)
                try:
                    size = int(line.split(b";")[0].strip() or b"x", 16)
                except ValueError:
                    return None
                if size == 0:
                    while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):
                        pass
                    return data
                if size < 0 or len(data) + size > limit:
                    return None
                data += self.rfile.read(size)
                self.rfile.readline(8)

        def _phone_shape(self) -> dict[str, Any]:
            """What a phone request looked like, for finding out why a call failed:
            shapes only, never a number, a name or anything said."""
            h = self.headers
            return {"method": self.command,
                    "type": re.sub(r"[^a-z/+.-]", "", (h.get("content-type") or "").split(";")[0].lower())[:40],
                    "length": bool(h.get("content-length")),
                    "chunked": "chunked" in (h.get("transfer-encoding") or "").lower(),
                    # the path without its query (an address key may be in there), then the query's names only
                    "path": re.sub(r"[^A-Za-z0-9/_.-]", "~", self.path.partition("?")[0])[:60],
                    "query": ",".join(sorted(re.sub(r"[^A-Za-z0-9_-]", "~", q.partition("=")[0])[:20]
                                             for q in self.path.partition("?")[2].split("&") if q))[:120],
                    "signed": bool(h.get("x-twilio-signature") or h.get("x-plivo-signature-v3"))}

        def _drain(self) -> None:
            """A request refused before its body was read: read (and drop) the
            body first, up to the size limit. Otherwise Windows resets the
            connection and the client never sees the refusal."""
            if getattr(self, "_read_for", None) == id(self.headers) or self.command not in ("POST", "PUT"):
                return
            self._read_for = id(self.headers)
            try:
                length = int(self.headers.get("content-length") or 0)
            except ValueError:
                return
            if 0 < length <= 65_536:   # small bodies only; a big refused one just gets the connection closed
                try:
                    self.rfile.read(length)
                except OSError:
                    pass

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            self._drain()
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> Any:
            ctype = (self.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                raise HubError("body must be sent as application/json")
            try:
                length = int(self.headers.get("content-length") or 0)
            except ValueError:
                raise HubError("bad content-length") from None
            if length <= 0 or length > MAX_BODY:
                raise HubError("body missing or too large")
            try:
                return json.loads(self._read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise HubError("body is not JSON") from None

        def _is_owner(self) -> bool:
            if self.headers.get(FUNNEL_HEADER) is not None:
                return False  # from the public internet (Funnel): never the owner
            return service.host_ok(self.headers.get("host"), port_bound) and service.is_owner(
                self.headers.get(OWNER_HEADER))

        def _cross_site(self) -> bool:
            """A browser sent this from some other website."""
            fetch_site = (self.headers.get("sec-fetch-site") or "").strip().lower()
            if fetch_site and fetch_site not in ("same-origin", "none"):
                return True
            origin = (self.headers.get("origin") or "").strip().lower().rstrip("/")
            if not origin:
                return False
            name = service.hub_name()
            return not name or origin != f"https://{name}"

        def _owner_only(self) -> bool:
            if self._cross_site():
                _log.warning("refused %s %s: sent from another website", self.command, self.path)
                self._send(HTTPStatus.FORBIDDEN, {"error": "cross-site requests are not allowed"})
                return False
            if self._is_owner():
                return True
            _log.warning("refused %s %s: not the hub's owner", self.command, self.path)
            self._send(HTTPStatus.FORBIDDEN, {"error": "only the hub's owner may do this"})
            return False

        def _send_html(self, page: str) -> None:
            data = page.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(data)))
            self.send_header("content-security-policy", "default-src 'none'; style-src 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(data)

        def _hub_screen(self) -> bool:
            """The hub's own browser (the face on its screen): loopback by
            address, never through Tailscale (which always names a user)."""
            return (self.headers.get(OWNER_HEADER) is None and self.headers.get(FUNNEL_HEADER) is None
                    and (self.headers.get("host") or "").strip().lower() == f"127.0.0.1:{port_bound}")

        def _send_phone_setup(self) -> None:
            from html import escape as esc

            address = service.phone_address()
            if not address:
                self._send(HTTPStatus.NOT_FOUND, {"error": "the phone isn't set up: run nova-hub phone on the hub"})
                return
            page = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                    "<title>NOVA phone address</title><body style='font:16px system-ui;max-width:720px;margin:40px auto;"
                    "padding:0 16px;background:#111;color:#eee'><h2>NOVA's phone address</h2>"
                    "<p>Paste this into your phone carrier as the address for incoming calls (HTTP POST). "
                    "Treat it like a password: don't share it or post it.</p>"
                    f"<input id=a readonly value='{esc(address, quote=True)}' style='width:100%;padding:10px;"
                    "font:14px monospace;background:#222;color:#eee;border:1px solid #555;border-radius:6px'>"
                    "<p><button onclick=\"navigator.clipboard.writeText(document.getElementById('a').value);"
                    "this.textContent='Copied'\" style='padding:10px 18px;font-size:16px'>Copy</button></p>"
                    "<p>Twilio trial: Home &rarr; Make a voice call &rarr; Receive a call &rarr; Custom &rarr; "
                    "Webhook URL &rarr; POST &rarr; Save.<br>Twilio paid: Phone Numbers &rarr; your number &rarr; "
                    "Voice configuration &rarr; A call comes in &rarr; Webhook.</p></body>").encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("cache-control", "no-store")
            self.send_header("referrer-policy", "no-referrer")
            self.send_header("content-security-policy", "default-src 'none'; script-src 'unsafe-inline'; "
                                                        "style-src 'unsafe-inline'; frame-ancestors 'none'")
            self.send_header("x-frame-options", "DENY")
            self.send_header("cross-origin-opener-policy", "same-origin")
            self.send_header("content-length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def _send_talk_page(self, page: Path = TALK_PAGE) -> None:
            nonce = secrets.token_urlsafe(18)
            data = page.read_text(encoding="utf-8").replace("__NONCE__", nonce).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(data)))
            self.send_header("cache-control", "no-store")
            self.send_header("x-frame-options", "DENY")
            self.send_header("referrer-policy", "no-referrer")
            self.send_header("content-security-policy",
                             f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
                             "connect-src 'self'; media-src blob: data:; base-uri 'none'; form-action 'none'; "
                             "frame-ancestors 'none'")
            self.send_header("permissions-policy", "microphone=(self), camera=(), geolocation=()")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.headers.get(FUNNEL_HEADER) is not None:
                if self.path.startswith("/v1/phone"):
                    service.phone_note("refused: GET", **self._phone_shape())
                self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
            if self.path in ("/talk", "/"):
                if self._owner_only():
                    self._send_talk_page()
                return
            if self.path == "/phone-setup":   # the address to paste into the carrier's console (owner only)
                # opened by clicking a link somewhere else (a chat, a note) is fine: the page goes to the
                # owner's own tab, can't be framed (see its headers) and no other site can read it. Anything
                # that isn't a plain page visit is still refused as cross-site.
                h = self.headers
                visit = ((h.get("sec-fetch-mode") or "").lower() == "navigate"
                         and (h.get("sec-fetch-dest") or "").lower() == "document" and not h.get("origin"))
                if not self._is_owner():
                    _log.warning("refused GET /phone-setup: not the hub's owner")
                    self._send(HTTPStatus.FORBIDDEN, {"error": "only the hub's owner may do this"})
                elif visit or self._owner_only():
                    self._send_phone_setup()
                return
            if self.path in ("/face", "/v1/face/state"):
                if self._cross_site():
                    self._send(HTTPStatus.FORBIDDEN, {"error": "cross-site requests are not allowed"})
                elif not (self._hub_screen() or self._is_owner()):
                    self._send(HTTPStatus.FORBIDDEN, {"error": "only the hub's screen or its owner"})
                elif self.path == "/face":
                    self._send_talk_page(FACE_PAGE)
                else:
                    self._send(HTTPStatus.OK, service.face_state())
                return
            ack = re.fullmatch(r"/v1/ack/([0-9a-f]{8})\?t=([A-Za-z0-9_-]{8,40})", self.path)
            if ack:
                if self._owner_only():
                    self._send_html(service.ack_page(ack.group(1), ack.group(2)))
                return
            if self.path == "/v1/health":
                local = self.headers.get(OWNER_HEADER) is None and service.host_ok(self.headers.get("host"), port_bound)
                self._send(HTTPStatus.OK, service.health(full=local or self._is_owner()))
            else:
                self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def _handle(self, action) -> None:
            if not self._owner_only():
                return
            try:
                self._send(HTTPStatus.OK, action(self._body()))
            except HubError as exc:
                self._send(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001 -- one bad request never takes the hub down
                _log.error("%s %s failed (%s)", self.command, self.path, type(exc).__name__)
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal error"})

        def _phone(self, route: str, query: str) -> None:
            """Twilio's webhooks, the only thing Funnel exposes (ADR 0025).
            The phone module checks Twilio's signature before anything else."""
            from urllib.parse import parse_qsl

            name = service.hub_name()
            host = (self.headers.get("host") or "").strip().lower().rstrip(".")
            if host not in ({name, f"{name}:8443"} if name else set()) | {f"127.0.0.1:{port_bound}"}:
                service.phone_note("refused: wrong host", route=route, **self._phone_shape())
                self._send(HTTPStatus.FORBIDDEN, {"error": "wrong host"})
                return
            ctype = (self.headers.get("content-type") or "").split(";")[0].strip().lower()
            chunked = "chunked" in (self.headers.get("transfer-encoding") or "").lower()
            try:
                length = int(self.headers.get("content-length") or 0)
            except ValueError:
                length = -1
            if ctype != "application/x-www-form-urlencoded" or not (0 < length <= MAX_FORM or (chunked and length == 0)):
                service.phone_note("refused: bad request", route=route, **self._phone_shape())
                self._send(HTTPStatus.BAD_REQUEST, {"error": "bad request"})
                return
            try:
                body = self._read_chunked(MAX_FORM) if chunked and length == 0 else self._read(length)
                if body is None:
                    service.phone_note("refused: bad request", route=route, **self._phone_shape())
                    self._send(HTTPStatus.BAD_REQUEST, {"error": "bad request"})
                    return
                form = dict(parse_qsl(body.decode("utf-8"), keep_blank_values=True,
                                      max_num_fields=60))
                sigs = {h: self.headers.get(h) for h in ("x-twilio-signature", "x-plivo-signature-v3",
                                                         "x-plivo-signature-v3-nonce",
                                                         "x-twilio-webhooks-signature-settings")}
                sigs["_names"] = ",".join(sorted(re.sub(r"[^a-z0-9-]", "", k.lower())[:40] for k in self.headers.keys()))
                status, twiml = service.phone_webhook(route, query, form, sigs)
            except Exception as exc:  # noqa: BLE001 -- never a stack trace to the internet
                _log.error("phone webhook failed (%s)", type(exc).__name__)
                service.phone_note("error", route=route, error=type(exc).__name__, **self._phone_shape())
                status, twiml = 500, '<?xml version="1.0" encoding="UTF-8"?><Response><Hangup/></Response>'
            data = twiml.encode("utf-8")
            self.send_response(status)
            self.send_header("content-type", "text/xml; charset=utf-8")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            phone = PHONE_ROUTE.fullmatch(self.path)
            if phone:
                self._phone(phone.group(1), phone.group(2) or "")
                return
            if self.headers.get(FUNNEL_HEADER) is not None:
                if self.path.startswith("/v1/phone"):
                    service.phone_note("refused: unknown address", **self._phone_shape())
                self._send(HTTPStatus.FORBIDDEN, {"error": "not available from the internet"})
                return
            if self.path in service.ROUTES:
                self._handle(getattr(service, service.ROUTES[self.path]))
            else:
                self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_PUT(self) -> None:  # noqa: N802
            if self.path == "/v1/memory" and self.headers.get(FUNNEL_HEADER) is None:
                self._handle(service.put_memory)
            else:
                self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})

    server = ThreadingHTTPServer((BIND_HOST, port), Handler)
    server.daemon_threads = True
    port_bound = server.server_address[1]
    return server
