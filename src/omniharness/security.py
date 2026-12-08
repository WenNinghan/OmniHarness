import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
from datetime import timedelta, timezone

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import update

from .models import LocalSession, PairingCode, now
from .settings import Settings

_CONTAINER_HOSTNAME_RE = re.compile(r"^[0-9a-f]{12}$")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def host_binding_id(settings: Settings) -> str:
    path = settings.secret_dir / "master.key"
    if not path.is_file():
        raise RuntimeError("Master key is missing. Run 'omniharness bootstrap' first.")
    key = path.read_bytes().strip()
    message = f"omniharness-host-binding:v1:{settings.instance_id}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()[:16]


def _read_binding_file(path) -> dict | None:
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        return None


def ensure_host_binding(settings: Settings) -> dict:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    binding_id = host_binding_id(settings)
    binding_path = settings.data_dir / "host-binding.json"
    existing = _read_binding_file(binding_path)
    bound_at = (
        existing["bound_at"]
        if existing and existing.get("binding_id") == binding_id and isinstance(existing.get("bound_at"), str) and existing.get("bound_at")
        else now().isoformat()
    )
    explicit_host = settings.host_name.strip()[:64]
    existing_host = str(existing.get("host_name", "")).strip() if existing else ""
    if explicit_host:
        host_name = explicit_host
    elif existing_host and not _CONTAINER_HOSTNAME_RE.fullmatch(existing_host):
        host_name = existing_host[:64]
    else:
        host_name = settings.resolved_host_name
    payload = {
        "schema_version": 1,
        "instance_id": settings.instance_id,
        "host_name": host_name,
        "binding_id": binding_id,
        "bound_at": bound_at,
    }
    if existing != payload:
        binding_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def get_host_binding(settings: Settings) -> dict:
    binding_id = host_binding_id(settings)
    existing = _read_binding_file(settings.data_dir / "host-binding.json")
    matched = existing if existing and existing.get("binding_id") == binding_id else None
    explicit_host = settings.host_name.strip()[:64]
    existing_host = str(matched.get("host_name", "")).strip() if matched else ""
    if explicit_host:
        bound_host = explicit_host
    elif existing_host and not _CONTAINER_HOSTNAME_RE.fullmatch(existing_host):
        bound_host = existing_host[:64]
    else:
        bound_host = settings.resolved_host_name
    return {
        "auth_mode": settings.auth_mode,
        "auto_bound": settings.auth_mode == "local_auto",
        "bound_host": bound_host,
        "binding_id": binding_id,
        "instance_id": settings.instance_id,
        "bound_at": matched.get("bound_at") if matched else None,
    }


def is_local_client_host(host: str | None) -> bool:
    if not host:
        return True
    cleaned = host.strip()
    if cleaned.lower() in {"local", "testclient", "localhost"}:
        return True
    cleaned = cleaned.split("%", 1)[0]
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    return bool(addr.is_loopback or addr.is_private)


def request_authenticated(settings: Settings, factory, cookie_token: str | None, client_host: str | None) -> bool:
    if settings.auth_mode == "local_auto":
        return is_local_client_host(client_host)
    return valid_session(factory, cookie_token)


def init_secrets(settings: Settings) -> None:
    settings.secret_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = settings.secret_dir / "master.key"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        ensure_host_binding(settings)
        return
    with os.fdopen(fd, "wb") as stream:
        stream.write(Fernet.generate_key())
    ensure_host_binding(settings)


class SecretStore:
    def __init__(self, settings: Settings):
        path = settings.secret_dir / "master.key"
        if not path.is_file():
            raise RuntimeError("Master key is missing. Run 'omniharness bootstrap' first.")
        self._cipher = Fernet(path.read_bytes().strip())

    def encrypt(self, value: str | None) -> str | None:
        return self._cipher.encrypt(value.encode()).decode() if value else None

    def decrypt(self, value: str | None) -> str | None:
        if not value:
            return None
        try:
            return self._cipher.decrypt(value.encode()).decode()
        except InvalidToken:
            raise RuntimeError("Stored credential cannot be decrypted with this master key") from None


def future(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value > now()


def create_pairing_code(factory) -> str:
    code = secrets.token_urlsafe(18)
    with factory.begin() as db:
        row = db.get(PairingCode, "local")
        if row is None:
            row = PairingCode(id="local")
            db.add(row)
        row.code_hash = digest(code)
        row.expires_at = now() + timedelta(minutes=15)
        row.consumed = False
    return code


def exchange_code(factory, code: str, session_days: int) -> str | None:
    with factory.begin() as db:
        claimed = db.execute(update(PairingCode).where(
            PairingCode.id == "local", PairingCode.consumed.is_(False),
            PairingCode.code_hash == digest(code), PairingCode.expires_at > now(),
        ).values(consumed=True))
        if claimed.rowcount != 1:
            return None
        token = secrets.token_urlsafe(32)
        db.add(LocalSession(token_hash=digest(token), expires_at=now() + timedelta(days=session_days)))
        return token


def valid_session(factory, token: str | None) -> bool:
    if not token:
        return False
    with factory() as db:
        row = db.get(LocalSession, digest(token))
        return bool(row and future(row.expires_at))
