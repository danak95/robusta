"""OAuth 2.1 client for the Atlassian Remote MCP server.

The MCP server at https://mcp.atlassian.com/v1/mcp runs its own OAuth issuer
(cf.mcp.atlassian.com) — tokens minted by the standard Atlassian 3LO flow
against auth.atlassian.com are not accepted. The MCP Python SDK ships an
RFC 7591 (dynamic client registration) + PKCE flow that targets exactly that
issuer; this module wires it up with a file-backed token cache and a local
loopback HTTP server for the authorization-code callback.

On first use, opens a browser to the Atlassian consent screen. On subsequent
runs the cached client registration and refresh token are reused.
"""

import asyncio
import http.server
import logging
import threading
import urllib.parse
import webbrowser
from pathlib import Path

from mcp.client.auth import OAuthClientProvider, TokenStorage
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

REDIRECT_PORT = 8765
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/callback"
TOKEN_CACHE = Path(__file__).resolve().parent / ".mcp_oauth.json"

log = logging.getLogger(__name__)


class FileTokenStorage(TokenStorage):
    """Persist OAuth client registration + tokens to a single JSON file.

    The SDK calls set_client_info() once after dynamic registration and
    set_tokens() after each (re)issuance, including silent refreshes.
    """

    def __init__(self, path: Path):
        self.path = path
        self._client_info: OAuthClientInformationFull | None = None
        self._tokens: OAuthToken | None = None
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            import json
            data = json.loads(self.path.read_text())
            if data.get("client_info"):
                self._client_info = OAuthClientInformationFull.model_validate(data["client_info"])
            if data.get("tokens"):
                self._tokens = OAuthToken.model_validate(data["tokens"])
        except Exception:
            log.exception("failed to load OAuth cache from %s; starting fresh", self.path)

    def _save(self) -> None:
        import json
        data = {
            "client_info": self._client_info.model_dump(mode="json") if self._client_info else None,
            "tokens": self._tokens.model_dump(mode="json") if self._tokens else None,
        }
        self.path.write_text(json.dumps(data, indent=2))

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self._client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._client_info = client_info
        self._save()

    async def get_tokens(self) -> OAuthToken | None:
        return self._tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._tokens = tokens
        self._save()


async def _redirect_handler(authorization_url: str) -> None:
    print(f"Opening browser for Atlassian MCP authorization:\n  {authorization_url}\n")
    webbrowser.open(authorization_url)


async def _callback_handler() -> tuple[str, str | None]:
    """Spin up a one-shot loopback HTTP server and capture (code, state)."""
    captured: dict[str, str] = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            params = urllib.parse.parse_qs(parsed.query)
            if "code" in params:
                captured["code"] = params["code"][0]
                captured["state"] = params.get("state", [""])[0]
                body = b"<h2>OK \xe2\x80\x94 you can close this tab.</h2>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
            else:
                captured["error"] = params.get("error", ["unknown"])[0]
                body = f"<h2>Auth error: {captured['error']}</h2>".encode()
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
            done.set()

    def run_server():
        srv = http.server.HTTPServer(("localhost", REDIRECT_PORT), Handler)
        while not done.is_set():
            srv.handle_request()

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()
    await asyncio.get_running_loop().run_in_executor(None, done.wait)

    if "code" not in captured:
        raise RuntimeError(f"OAuth callback failed: {captured.get('error', 'no code received')}")
    return captured["code"], captured.get("state") or None


def build_oauth_provider(server_url: str) -> OAuthClientProvider:
    metadata = OAuthClientMetadata(
        redirect_uris=[REDIRECT_URI],
        token_endpoint_auth_method="none",
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        client_name="confluence-qa-agent",
        scope="read:confluence-content.all read:confluence-space.summary "
              "read:confluence-content.summary search:confluence read:me offline_access",
    )
    return OAuthClientProvider(
        server_url=server_url,
        client_metadata=metadata,
        storage=FileTokenStorage(TOKEN_CACHE),
        redirect_handler=_redirect_handler,
        callback_handler=_callback_handler,
    )
