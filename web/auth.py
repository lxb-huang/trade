"""基于 scrypt 哈希与 HMAC-SHA256 签名 Cookie 的本地管理员鉴权与审计日志。"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import os
import pathlib
import secrets
import time
from collections import defaultdict
from typing import Any

from fastapi import Cookie, HTTPException, Request, status

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA_DIR = pathlib.Path(os.environ.get("P5_DATA_DIR") or (ROOT / "user_data"))
AUTH_FILE = DATA_DIR / ".dashboard-auth.json"
AUDIT_FILE = DATA_DIR / ".dashboard-audit.jsonl"
COOKIE_NAME = "p5_dashboard_session"
SESSION_TTL_SECONDS = 24 * 3600
MAX_LOGIN_FAILS = 10
LOGIN_WINDOW_SECONDS = 300
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))


def _hash_password(password: str, salt_hex: str) -> str:
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=bytes.fromhex(salt_hex),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return dk.hex()


class AuthManager:
    def __init__(self, auth_file: pathlib.Path = AUTH_FILE, audit_file: pathlib.Path = AUDIT_FILE) -> None:
        self.auth_file = auth_file
        self.audit_file = audit_file
        self._failed_logins: dict[str, list[float]] = defaultdict(list)
        self._initial_password: str | None = None
        self._state = self._load_or_create()

    @property
    def initial_password(self) -> str | None:
        return self._initial_password

    def _load_or_create(self) -> dict[str, Any]:
        if self.auth_file.exists():
            return json.loads(self.auth_file.read_text(encoding="utf-8"))
        self.auth_file.parent.mkdir(parents=True, exist_ok=True)
        username = os.environ.get("DASHBOARD_ADMIN_USER", "admin").strip() or "admin"
        password = os.environ.get("DASHBOARD_ADMIN_PASS") or secrets.token_urlsafe(12)
        salt = secrets.token_hex(16)
        state = {
            "username": username,
            "salt": salt,
            "password_hash": _hash_password(password, salt),
            "secret_key": secrets.token_hex(32),
            "token_version": 1,
            "updated_at": datetime.datetime.now(TZ_CN).isoformat(),
        }
        self.auth_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        self._initial_password = password
        return state

    def _save(self) -> None:
        self.auth_file.parent.mkdir(parents=True, exist_ok=True)
        self.auth_file.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")

    def reload(self) -> None:
        if self.auth_file.exists():
            self._state = json.loads(self.auth_file.read_text(encoding="utf-8"))

    def record_audit(self, actor: str, action: str, detail: str = "", ip: str = "") -> None:
        self.audit_file.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "time": datetime.datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S"),
            "actor": actor,
            "action": action,
            "detail": detail,
            "ip": ip,
        }
        with self.audit_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def recent_audits(self, limit: int = 30) -> list[dict[str, Any]]:
        if not self.audit_file.exists():
            return []
        lines = self.audit_file.read_text(encoding="utf-8", errors="replace").splitlines()
        out = []
        for line in reversed(lines[-limit:]):
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def check_rate_limit(self, client_ip: str) -> None:
        now = time.time()
        recent = [ts for ts in self._failed_logins[client_ip] if now - ts < LOGIN_WINDOW_SECONDS]
        self._failed_logins[client_ip] = recent
        if len(recent) >= MAX_LOGIN_FAILS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="登录失败次数过多，请 5 分钟后再试。",
            )

    def verify_credentials(self, username: str, password: str, client_ip: str) -> bool:
        self.check_rate_limit(client_ip)
        self.reload()
        user_ok = hmac.compare_digest(username.strip(), self._state["username"])
        pwd_hash = _hash_password(password, self._state["salt"])
        pwd_ok = hmac.compare_digest(pwd_hash, self._state["password_hash"])
        if user_ok and pwd_ok:
            self._failed_logins.pop(client_ip, None)
            return True
        self._failed_logins[client_ip].append(time.time())
        return False

    def create_token(self, username: str) -> str:
        payload = {
            "sub": username,
            "ver": int(self._state.get("token_version", 1)),
            "exp": int(time.time()) + SESSION_TTL_SECONDS,
        }
        raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
        sig = hmac.new(self._state["secret_key"].encode("utf-8"), raw.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{raw}.{sig}"

    def verify_token(self, token: str | None) -> str | None:
        if not token or "." not in token:
            return None
        raw, sig = token.rsplit(".", 1)
        expected = hmac.new(self._state["secret_key"].encode("utf-8"), raw.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            payload = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
        except Exception:
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        if int(payload.get("ver", 0)) != int(self._state.get("token_version", 1)):
            return None
        sub = payload.get("sub")
        return str(sub) if isinstance(sub, str) and sub == self._state["username"] else None

    def change_password(self, old_password: str, new_password: str, client_ip: str) -> None:
        if len(new_password) < 8:
            raise HTTPException(status_code=400, detail="新密码长度至少为 8 位。")
        if not self.verify_credentials(self._state["username"], old_password, client_ip):
            raise HTTPException(status_code=400, detail="当前密码不正确。")
        salt = secrets.token_hex(16)
        self._state["salt"] = salt
        self._state["password_hash"] = _hash_password(new_password, salt)
        self._state["token_version"] = int(self._state.get("token_version", 1)) + 1
        self._state["updated_at"] = datetime.datetime.now(TZ_CN).isoformat()
        self._save()
        self.record_audit(self._state["username"], "change_password", "管理员已修改密码", client_ip)


auth_manager = AuthManager()


def require_user(
    request: Request,
    session_cookie: str | None = Cookie(default=None, alias=COOKIE_NAME),
) -> str:
    token = session_cookie
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
    user = auth_manager.verify_token(token)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录或登录已过期")
    return user
