"""Local security controls: per-launch token auth, safe local path validation, session temp cleanup, and instance registry."""
from __future__ import annotations

import atexit
import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import shutil
import socket
import tempfile
import urllib.request
from typing import Any

import psutil
from bokeh.server.auth_provider import AuthProvider
from tornado.web import RequestHandler

from decompstat_studio import __version__ as STUDIO_VERSION

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_BROWSER_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MiB browser upload cap (use local path loader for >20 MiB)
COOKIE_NAME = "decompstat_studio_session"

_WINDOWS_RESERVED_DEVICES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

_SENSITIVE_NAME_PATTERNS = (
    re.compile(r"^\.env(\..+)?$", re.IGNORECASE),
    re.compile(r"^\.zenodo_token$", re.IGNORECASE),
    re.compile(r"^id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$", re.IGNORECASE),
    re.compile(r"\.(pem|key|p12|pfx|kdbx)$", re.IGNORECASE),
    re.compile(r"^(credentials|secrets?)\.(json|yaml|yml|txt|ini|toml)$", re.IGNORECASE),
    re.compile(r"^\.?netrc$", re.IGNORECASE),
)


def generate_launch_token() -> str:
    """Return a fresh 256-bit URL-safe per-launch access token."""
    return secrets.token_urlsafe(32)


def verify_token(supplied: str | None, expected: str) -> bool:
    """Constant-time token comparison."""
    if not supplied or not expected:
        return False
    return hmac.compare_digest(str(supplied).encode("utf-8"), str(expected).encode("utf-8"))


def validate_safe_local_path(
    raw_path: str | pathlib.Path,
    *,
    allowed_roots: list[pathlib.Path] | None = None,
    allow_nonexistent: bool = False,
) -> pathlib.Path:
    """Reject unsafe network/device paths, traversal escapes, and sensitive credential files BEFORE filesystem I/O."""
    text = str(raw_path).strip()
    if not text:
        raise ValueError("Path must not be empty.")
    if "\x00" in text or any(ord(c) < 32 for c in text):
        raise ValueError("Path contains forbidden control characters or NUL bytes.")

    # Reject Windows UNC, mixed-separator network prefixes, and device namespaces BEFORE resolve()
    norm_slash = text.replace("\\", "/")
    if norm_slash.startswith("//") or text.startswith("\\\\"):
        raise ValueError("Network UNC and device namespace paths are disallowed.")
    if re.match(r"^//[\.\?]/", norm_slash):
        raise ValueError("Windows device namespace paths are disallowed.")

    # Reject NTFS Alternate Data Streams (colon beyond Windows drive prefix like C:)
    after_drive = text[2:] if re.match(r"^[A-Za-z]:", text) else text
    if ":" in after_drive:
        raise ValueError("NTFS alternate data streams or colon-qualified device paths are disallowed.")

    # Check every path component for Windows reserved device names and sensitive credential names
    parts = [p for p in re.split(r"[\\/]+", text) if p]
    for seg in parts:
        stem = seg.split(".", 1)[0].rstrip(" .").upper()
        if stem in _WINDOWS_RESERVED_DEVICES:
            raise ValueError(f"Windows reserved device name is disallowed: {seg!r}")
    if parts:
        leaf = parts[-1]
        for pat in _SENSITIVE_NAME_PATTERNS:
            if pat.search(leaf):
                raise ValueError(f"Access to sensitive credential/key filename is blocked: {leaf!r}")

    resolved = pathlib.Path(text).expanduser().resolve()

    if allowed_roots:
        roots_res = [pathlib.Path(r).expanduser().resolve() for r in allowed_roots]
        inside = False
        for root in roots_res:
            try:
                resolved.relative_to(root)
                inside = True
                break
            except ValueError:
                continue
        if not inside:
            raise ValueError(
                f"Path '{resolved.name}' resolves outside the configured workspace allowlist."
            )

    if not allow_nonexistent and not resolved.exists():
        raise FileNotFoundError(f"File not found: {resolved.name}")
    return resolved


def sanitize_upload_filename(filename: str, allowed_suffixes: tuple[str, ...]) -> str:
    """Reduce uploaded filename strictly to a safe single-segment basename with allowed extension."""
    raw = str(filename or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError("Invalid uploaded filename.")
    # Strip any directory segments across both POSIX and Windows separators
    leaf = re.split(r"[\\/]+", raw)[-1].strip()
    if not leaf or leaf in (".", "..") or "/" in leaf or "\\" in leaf or ":" in leaf:
        raise ValueError(f"Unsafe uploaded filename: {filename!r}")
    stem = leaf.split(".", 1)[0].rstrip(" .").upper()
    if stem in _WINDOWS_RESERVED_DEVICES:
        raise ValueError(f"Reserved device filename rejected: {leaf!r}")
    low = leaf.lower()
    if not any(low.endswith(sfx) for sfx in allowed_suffixes):
        raise ValueError(f"Unsupported file extension for upload '{leaf}'. Allowed: {', '.join(allowed_suffixes)}")
    # Keep only safe characters
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", leaf)
    return cleaned


class SessionTempManager:
    """Session-scoped temporary upload directory with strict size cap and deterministic cleanup."""

    def __init__(self, max_upload_bytes: int = MAX_BROWSER_UPLOAD_BYTES) -> None:
        self.max_upload_bytes = int(max_upload_bytes)
        self._root: pathlib.Path | None = None
        self._cleaned = False

    @property
    def root_dir(self) -> pathlib.Path | None:
        return self._root

    def _ensure_root(self) -> pathlib.Path:
        if self._root is None or not self._root.exists():
            td = pathlib.Path(tempfile.mkdtemp(prefix="decompstat_studio_upload_")).resolve()
            try:
                os.chmod(td, 0o700)
            except OSError:
                pass
            self._root = td
            self._cleaned = False
        return self._root

    def save_upload(self, filename: str, payload: bytes, *, allowed_suffixes: tuple[str, ...]) -> pathlib.Path:
        """Persist an uploaded file inside the session's private temp folder enforcing the upload size cap."""
        if not isinstance(payload, (bytes, bytearray)):
            raise ValueError("Upload payload must be bytes.")
        if len(payload) > self.max_upload_bytes:
            mb = len(payload) / (1024 * 1024)
            cap_mb = self.max_upload_bytes / (1024 * 1024)
            raise ValueError(
                f"Browser upload '{filename}' ({mb:.1f} MiB) exceeds the {cap_mb:.0f} MiB browser upload limit. "
                "For datasets larger than 20 MiB, load the file directly by local path in the 'Local Files' panel "
                "(no browser transfer, bounded categorical RAM)."
            )
        safe_name = sanitize_upload_filename(filename, allowed_suffixes)
        root = self._ensure_root()
        target = (root / safe_name).resolve()
        # Belt-and-suspenders containment check
        target.relative_to(root.resolve())
        target.write_bytes(bytes(payload))
        return target

    def make_subdir(self, prefix: str = "native_import_") -> pathlib.Path:
        """Create a unique subdirectory inside the session temp root (auto-cleaned on session end)."""
        root = self._ensure_root()
        return pathlib.Path(tempfile.mkdtemp(prefix=prefix, dir=str(root))).resolve()

    def cleanup(self) -> bool:
        """Delete the session's temporary upload directory and all uploaded files."""
        if self._root is None:
            self._cleaned = True
            return True
        target = self._root
        self._root = None
        self._cleaned = True
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        return not target.exists()


def _extract_request_token(handler: RequestHandler) -> str | None:
    """Extract access token from Authorization Bearer header or ?token= query argument."""
    auth_hdr = handler.request.headers.get("Authorization", "")
    if auth_hdr.lower().startswith("bearer "):
        return auth_hdr[7:].strip()
    tok = handler.get_query_argument("token", default=None)
    if tok:
        return tok.strip()
    return None


def _is_authenticated_handler(handler: RequestHandler, expected_token: str) -> bool:
    cookie_val = handler.get_secure_cookie(COOKIE_NAME)
    if cookie_val is not None:
        try:
            if verify_token(cookie_val.decode("utf-8"), expected_token):
                return True
        except Exception:
            pass
    supplied = _extract_request_token(handler)
    if supplied and verify_token(supplied, expected_token):
        return True
    return False


def build_token_auth_provider(expected_token: str) -> AuthProvider:
    """Create a Bokeh AuthProvider enforcing per-launch token authentication across HTTP and WebSocket routes."""

    class _StudioLoginHandler(RequestHandler):
        def get(self) -> None:
            supplied = _extract_request_token(self)
            if supplied is not None:
                if verify_token(supplied, expected_token):
                    self.set_secure_cookie(
                        COOKIE_NAME,
                        expected_token,
                        httponly=True,
                        samesite="Strict",
                    )
                    nxt = self.get_query_argument("next", default="/")
                    # Allow only safe relative loopback paths (no open redirect)
                    if not nxt.startswith("/") or nxt.startswith("//"):
                        nxt = "/"
                    self.redirect(nxt)
                    return
                self.set_status(403)
                self.set_header("Content-Type", "text/plain; charset=utf-8")
                self.finish("403 Forbidden: invalid DecompStat Studio access token.")
                return

            self.set_status(403)
            self.set_header("Content-Type", "text/html; charset=utf-8")
            self.finish(
                "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
                "<title>DecompStat Studio — Access Token Required</title>"
                "<style>body{font-family:system-ui,sans-serif;max-width:480px;margin:64px auto;padding:0 16px;color:#0f172a}"
                "input{width:100%;padding:8px;margin:8px 0;box-sizing:border-box}"
                "button{padding:8px 16px;background:#0072B2;color:#fff;border:0;border-radius:4px;cursor:pointer}</style>"
                "</head><body><h2>DecompStat Studio — Access Token Required</h2>"
                "<p>This local DecompStat Studio instance requires the per-launch access token printed in your launch output.</p>"
                "<form method='post' action='/login'>"
                "<label for='token'>Access token:</label>"
                "<input id='token' name='token' type='password' autocomplete='off' required />"
                "<button type='submit'>Unlock Local Session</button></form></body></html>"
            )

        def post(self) -> None:
            supplied = self.get_body_argument("token", default="").strip()
            if verify_token(supplied, expected_token):
                self.set_secure_cookie(
                    COOKIE_NAME,
                    expected_token,
                    httponly=True,
                    samesite="Strict",
                )
                self.redirect("/")
                return
            self.set_status(403)
            self.set_header("Content-Type", "text/plain; charset=utf-8")
            self.finish("403 Forbidden: invalid DecompStat Studio access token.")

    class _StudioLogoutHandler(RequestHandler):
        def get(self) -> None:
            self.clear_cookie(COOKIE_NAME)
            self.set_status(200)
            self.set_header("Content-Type", "text/plain; charset=utf-8")
            self.finish("Logged out of DecompStat Studio.")

    class _StudioAuthProvider(AuthProvider):
        @property
        def login_url(self) -> str:
            return "/login"

        @property
        def login_handler(self) -> type[RequestHandler]:
            return _StudioLoginHandler

        @property
        def logout_url(self) -> str:
            return "/logout"

        @property
        def logout_handler(self) -> type[RequestHandler]:
            return _StudioLogoutHandler

        @property
        def get_user(self):
            def _get_user(request_handler: RequestHandler) -> str | None:
                if _is_authenticated_handler(request_handler, expected_token):
                    # If authenticated via query/header on an HTTP request, also issue HttpOnly cookie for /ws & /assets
                    if request_handler.get_secure_cookie(COOKIE_NAME) is None:
                        try:
                            request_handler.set_secure_cookie(
                                COOKIE_NAME,
                                expected_token,
                                httponly=True,
                                samesite="Strict",
                            )
                        except Exception:
                            pass
                    return "local_studio_user"
                return None

            return _get_user

    return _StudioAuthProvider()


def build_protected_handlers(
    *,
    expected_token: str,
    assets_dir: pathlib.Path,
    instance_id: str,
    pid: int,
) -> list[tuple[str, type[RequestHandler]]]:
    """Return Tornado extra_patterns for authenticated /assets/* and non-sensitive /health fingerprint."""
    assets_root = assets_dir.resolve()

    class _ProtectedAssetHandler(RequestHandler):
        def get(self, rel_path: str) -> None:
            if not _is_authenticated_handler(self, expected_token):
                self.set_status(403)
                self.set_header("Content-Type", "text/plain; charset=utf-8")
                self.finish("403 Forbidden: valid DecompStat Studio session required.")
                return
            if not rel_path or ".." in rel_path or "\\" in rel_path or rel_path.startswith("/"):
                self.set_status(403)
                self.finish("403 Forbidden: invalid asset path.")
                return
            target = (assets_root / rel_path).resolve()
            try:
                target.relative_to(assets_root)
            except ValueError:
                self.set_status(403)
                self.finish("403 Forbidden: asset path escape blocked.")
                return
            if not target.is_file():
                self.set_status(404)
                self.finish("404 Not Found")
                return
            if target.suffix.lower() == ".js":
                self.set_header("Content-Type", "application/javascript; charset=utf-8")
            else:
                self.set_header("Content-Type", "application/octet-stream")
            self.set_header("Cache-Control", "private, max-age=3600")
            self.finish(target.read_bytes())

    class _HealthHandler(RequestHandler):
        def get(self) -> None:
            # Non-sensitive service fingerprint ONLY (never leaks access token or paths!)
            self.set_header("Content-Type", "application/json; charset=utf-8")
            self.finish(
                json.dumps(
                    {
                        "service": "decompstat-studio",
                        "version": STUDIO_VERSION,
                        "instance_id": instance_id,
                        "pid": int(pid),
                        "auth_required": True,
                    }
                )
            )

    return [
        (r"/assets/(.*)", _ProtectedAssetHandler),
        (r"/health", _HealthHandler),
    ]


# --- Per-instance runtime registry (Checklist #10: safe port-collision detection & targeted stop) ---
def runtime_registry_dir() -> pathlib.Path:
    base = pathlib.Path.home() / ".decompstat-studio" / "instances"
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base.parent, 0o700)
        os.chmod(base, 0o700)
    except OSError:
        pass
    return base


def instance_record_path(port: int) -> pathlib.Path:
    return runtime_registry_dir() / f"port_{int(port)}.json"


def register_instance(*, host: str, port: int, instance_id: str, pid: int, token: str) -> pathlib.Path:
    """Record this running DecompStat Studio instance in a user-private file and auto-clean on exit."""
    rec_path = instance_record_path(port)
    payload = {
        "service": "decompstat-studio",
        "version": STUDIO_VERSION,
        "host": host,
        "port": int(port),
        "instance_id": instance_id,
        "pid": int(pid),
        "token_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "launch_url": f"http://{host}:{int(port)}/login?token={token}",
    }
    rec_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    try:
        os.chmod(rec_path, 0o600)
    except OSError:
        pass

    def _cleanup_record() -> None:
        try:
            if rec_path.is_file():
                cur = json.loads(rec_path.read_text(encoding="utf-8"))
                if cur.get("instance_id") == instance_id:
                    rec_path.unlink(missing_ok=True)
        except Exception:
            pass

    atexit.register(_cleanup_record)
    return rec_path


def probe_port_service(host: str, port: int, timeout_s: float = 1.0) -> tuple[str, dict[str, Any] | None]:
    """Classify a loopback port as 'free', 'studio', or 'other_service' (Checklist #10)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout_s)
        if s.connect_ex((host, int(port))) != 0:
            return "free", None
    try:
        with urllib.request.urlopen(f"http://{host}:{int(port)}/health", timeout=timeout_s) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("service") == "decompstat-studio":
                    return "studio", data
    except Exception:
        pass
    return "other_service", None


def stop_studio_instance(port: int, host: str = "127.0.0.1") -> tuple[bool, str]:
    """Stop ONLY the specific DecompStat Studio instance on ``port`` after verifying PID & service identity."""
    kind, health = probe_port_service(host, port)
    rec_path = instance_record_path(port)
    rec: dict[str, Any] | None = None
    if rec_path.is_file():
        try:
            rec = json.loads(rec_path.read_text(encoding="utf-8"))
        except Exception:
            rec = None

    if kind == "other_service":
        return False, f"Refusing to stop port {port}: occupied by a non-Studio service."
    if kind == "free":
        if rec_path.is_file():
            rec_path.unlink(missing_ok=True)
        return True, f"No DecompStat Studio instance is running on {host}:{port}."

    # Verify PID matches health fingerprint (and recorded instance if present)
    pid = int(health["pid"]) if health and "pid" in health else None
    inst_id = str(health.get("instance_id", "")) if health else ""
    if rec and rec.get("instance_id") and inst_id and rec["instance_id"] != inst_id:
        return False, f"Instance ID mismatch on port {port} (refusing to terminate)."
    if pid is None or not psutil.pid_exists(pid):
        return False, f"Could not verify PID for DecompStat Studio on port {port}."

    try:
        proc = psutil.Process(pid)
        cmd = " ".join(proc.cmdline())
        if "decompstat_studio" not in cmd and "decompstat-studio" not in cmd:
            return False, f"PID {pid} command line does not match DecompStat Studio; refusing to terminate."
        for child in proc.children(recursive=True):
            child.terminate()
        proc.terminate()
        proc.wait(timeout=4.0)
    except psutil.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass
    except psutil.NoSuchProcess:
        pass
    if rec_path.is_file():
        rec_path.unlink(missing_ok=True)
    return True, f"Stopped DecompStat Studio instance {inst_id} (PID {pid}) on {host}:{port}."
