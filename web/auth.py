"""基于 PostgreSQL/SQLite 双后端、scrypt 哈希与 RBAC 细粒度权限的后台管理鉴权服务。"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import threading
import time
from collections import defaultdict
from typing import Any

from fastapi import Cookie, Depends, HTTPException, Request, status
from sqlalchemy import text

from web.services.trade_service import _get_sa_engine, resolve_db_url

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA_DIR = pathlib.Path(os.environ.get("P5_DATA_DIR") or (ROOT / "user_data"))
AUTH_FILE = DATA_DIR / ".dashboard-auth.json"
AUDIT_FILE = DATA_DIR / ".dashboard-audit.jsonl"
COOKIE_NAME = "p5_dashboard_session"
SESSION_TTL_SECONDS = 24 * 3600
MAX_LOGIN_FAILS = 10
LOGIN_WINDOW_SECONDS = 300
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")

# ============================================================
# 模块与操作按钮细粒度权限目录（前后端唯一数据源）
# ============================================================

PERMISSION_MODULES: list[dict[str, Any]] = [
    {
        "module": "overview",
        "label": "实时总览大盘",
        "description": "账户估算净值、实时持仓盯市与三币种 330/60 通道概览",
        "permissions": [
            {
                "code": "overview:view",
                "label": "查看实时总览",
                "type": "module",
                "description": "访问实时总览大盘及 WebSocket 毫秒行情推送",
                "depends_on": None,
            },
            {
                "code": "market:refresh",
                "label": "手动刷新行情",
                "type": "action",
                "description": "使用【刷新实时行情】按钮强制同步 Gate 行情",
                "depends_on": "overview:view",
            },
        ],
    },
    {
        "module": "charts",
        "label": "K 线与 330/60 通道",
        "description": "4 小时 K 线图表、唐奇安入场/退出通道与 2N 止损线",
        "permissions": [
            {
                "code": "charts:view",
                "label": "查看 K 线图表",
                "type": "module",
                "description": "访问 K 线模块及总览页【看 K 线】跳转",
                "depends_on": None,
            },
        ],
    },
    {
        "module": "backtest",
        "label": "成交与回测对比",
        "description": "7 方案对照、PostgreSQL 历史回测归档库与云端回测任务",
        "permissions": [
            {
                "code": "backtest:view",
                "label": "查看回测与成交",
                "type": "module",
                "description": "查看历史回测列表、图表对比、详情与已平仓成交",
                "depends_on": None,
            },
            {
                "code": "backtest:run",
                "label": "发起云端回测",
                "type": "action",
                "description": "使用【发起云端新回测】与【复用】按钮运行回测",
                "depends_on": "backtest:view",
            },
            {
                "code": "backtest:delete",
                "label": "删除回测记录",
                "type": "action",
                "description": "删除非系统预置的历史回测归档记录",
                "depends_on": "backtest:view",
            },
        ],
    },
    {
        "module": "settings",
        "label": "引擎控制与配置",
        "description": "模拟引擎与邮件监控进程控制、P5 策略参数与审计日志",
        "permissions": [
            {
                "code": "settings:view",
                "label": "查看引擎与配置",
                "type": "module",
                "description": "查看进程运行状态、策略参数与脱敏 SMTP 配置",
                "depends_on": None,
            },
            {
                "code": "service:control",
                "label": "启停引擎与监控",
                "type": "action",
                "description": "使用启动、安全重启、停止按钮控制交易与监控进程",
                "depends_on": "settings:view",
            },
            {
                "code": "config:edit",
                "label": "修改策略参数",
                "type": "action",
                "description": "编辑并保存 config.turtle-p5.json 中的 P5 策略参数",
                "depends_on": "settings:view",
            },
            {
                "code": "monitor:test_email",
                "label": "发送测试邮件",
                "type": "action",
                "description": "使用【立即发测试邮件】验证 163 SMTP 告警通道",
                "depends_on": "settings:view",
            },
            {
                "code": "audit:view",
                "label": "查看审计日志",
                "type": "action",
                "description": "查看后台登录、配置变更与用户管理审计记录",
                "depends_on": "settings:view",
            },
        ],
    },
    {
        "module": "logs",
        "label": "实时运行日志",
        "description": "模拟交易引擎与 163 邮件监控的实时日志检索",
        "permissions": [
            {
                "code": "logs:view",
                "label": "查看实时日志",
                "type": "module",
                "description": "查看并筛选模拟引擎与监控进程运行日志",
                "depends_on": None,
            },
        ],
    },
    {
        "module": "users",
        "label": "用户与权限管理",
        "description": "PostgreSQL 后台用户列表、账号维护与细粒度权限分配",
        "permissions": [
            {
                "code": "users:view",
                "label": "查看用户管理",
                "type": "module",
                "description": "查看后台管理用户列表与各账号权限分配状态",
                "depends_on": None,
            },
            {
                "code": "users:create",
                "label": "新增后台用户",
                "type": "action",
                "description": "使用【新增后台用户】按钮创建管理账号并分配权限",
                "depends_on": "users:view",
            },
            {
                "code": "users:edit",
                "label": "编辑用户与权限",
                "type": "action",
                "description": "编辑用户信息、分配模块/按钮权限、重置密码及启停账号",
                "depends_on": "users:view",
            },
            {
                "code": "users:delete",
                "label": "删除后台用户",
                "type": "action",
                "description": "永久删除非本人且非最后一位超级管理员的用户账号",
                "depends_on": "users:view",
            },
        ],
    },
    {
        "module": "short_swing",
        "label": "短线波段 V3 控制台",
        "description": "5m/15m/30m 双层超级趋势多策略总览、K 线、2021–2026 审计重测、参数配置与模拟引擎启停",
        "permissions": [
            {
                "code": "short_swing:view",
                "label": "查看短线波段控制台",
                "type": "module",
                "description": "显示左侧【短线波段控制台 V3】菜单，查看模拟盘持仓、多周期 K 线、审计报表与运行日志",
                "depends_on": None,
            },
            {
                "code": "short_swing:backtest",
                "label": "发起与删除短线回测",
                "type": "action",
                "description": "使用【发起短线在线回测】【重新回测】与【删除】按钮管理短线波段在线回测任务",
                "depends_on": "short_swing:view",
            },
            {
                "code": "short_swing:control",
                "label": "启停短线模拟引擎",
                "type": "action",
                "description": "使用启动、安全重启、停止按钮控制 V3/V2 各档短线模拟盘进程",
                "depends_on": "short_swing:view",
            },
            {
                "code": "short_swing:config",
                "label": "修改短线策略参数",
                "type": "action",
                "description": "编辑并保存 5 套短线波段预设参数（强制 dry_run=true 安全锁）",
                "depends_on": "short_swing:view",
            },
        ],
    },
]

PERMISSION_META: dict[str, dict[str, Any]] = {
    item["code"]: {**item, "module": group["module"], "module_label": group["label"]}
    for group in PERMISSION_MODULES
    for item in group["permissions"]
}
ALL_PERMISSIONS: list[str] = list(PERMISSION_META.keys())
ALL_PERMISSIONS_SET: set[str] = set(ALL_PERMISSIONS)

ROLE_PRESETS: dict[str, dict[str, Any]] = {
    "super_admin": {
        "code": "super_admin",
        "label": "超级管理员",
        "description": "拥有全部模块与按钮最高权限，可管理所有后台用户与权限分配",
        "is_superuser": True,
        "permissions": list(ALL_PERMISSIONS),
    },
    "operator": {
        "code": "operator",
        "label": "运维交易员",
        "description": "负责盘面盯市、引擎启停、参数调整、发起回测、发送测试邮件与日志审计",
        "is_superuser": False,
        "permissions": [
            "overview:view",
            "market:refresh",
            "charts:view",
            "backtest:view",
            "backtest:run",
            "settings:view",
            "service:control",
            "config:edit",
            "monitor:test_email",
            "audit:view",
            "logs:view",
            "short_swing:view",
            "short_swing:backtest",
            "short_swing:control",
            "short_swing:config",
        ],
    },
    "researcher": {
        "code": "researcher",
        "label": "策略研究员",
        "description": "专注行情图表分析与云端回测研究，无引擎启停、参数修改与用户管理权限",
        "is_superuser": False,
        "permissions": [
            "overview:view",
            "market:refresh",
            "charts:view",
            "backtest:view",
            "backtest:run",
            "backtest:delete",
            "logs:view",
            "short_swing:view",
            "short_swing:backtest",
        ],
    },
    "viewer": {
        "code": "viewer",
        "label": "只读观察员",
        "description": "仅查看总览、K 线、回测对比、日志与短线波段只读视图，隐藏所有写操作与控制按钮",
        "is_superuser": False,
        "permissions": [
            "overview:view",
            "charts:view",
            "backtest:view",
            "logs:view",
            "short_swing:view",
        ],
    },
    "custom": {
        "code": "custom",
        "label": "自定义权限",
        "description": "按需自由勾选各个模块访问与操作按钮权限",
        "is_superuser": False,
        "permissions": [],
    },
}


def get_permission_catalog() -> dict[str, Any]:
    return {
        "modules": PERMISSION_MODULES,
        "roles": list(ROLE_PRESETS.values()),
        "all_permissions": list(ALL_PERMISSIONS),
    }


def normalize_permissions(raw_perms: list[str] | tuple[str, ...] | None, is_superuser: bool = False) -> list[str]:
    if is_superuser:
        return list(ALL_PERMISSIONS)
    chosen: set[str] = set()
    for code in raw_perms or []:
        c = str(code).strip()
        if c in ALL_PERMISSIONS_SET:
            chosen.add(c)
            dep = PERMISSION_META[c].get("depends_on")
            if dep and dep in ALL_PERMISSIONS_SET:
                chosen.add(dep)
    return [code for code in ALL_PERMISSIONS if code in chosen]


def user_has_permission(user: dict[str, Any] | None, permission: str) -> bool:
    if not user or not user.get("is_active"):
        return False
    if user.get("is_superuser"):
        return True
    return permission in (user.get("permissions") or [])


def _now_str() -> str:
    return datetime.datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S")


def _is_postgres(db_url: str) -> bool:
    return db_url.startswith("postgresql") or db_url.startswith("postgres")


def _ensure_sqlite_parent(db_url: str) -> None:
    if db_url.startswith("sqlite:///"):
        raw = db_url[len("sqlite:///"):]
        p = pathlib.Path(raw)
        if not p.is_absolute():
            p = ROOT / p
        p.parent.mkdir(parents=True, exist_ok=True)


def _parse_json_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, list):
        return [str(x) for x in val]
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            return [str(x) for x in parsed] if isinstance(parsed, list) else []
        except Exception:
            return []
    return []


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


def _validate_username(username: str) -> str:
    cleaned = username.strip()
    if not _USERNAME_RE.match(cleaned):
        raise HTTPException(
            status_code=400,
            detail="用户名须为 3-32 位字母、数字、下划线、点或短横线。",
        )
    return cleaned


def _validate_password(password: str) -> None:
    if len(password) < 8:
        raise HTTPException(status_code=400, detail="密码长度至少为 8 位。")
    if len(password) > 128:
        raise HTTPException(status_code=400, detail="密码长度不能超过 128 位。")


class AuthSessionError(HTTPException):
    """带结构化失效原因码（如单端互踢 session_kicked）的 401 鉴权异常。"""

    def __init__(
        self,
        detail: str = "未登录或登录已过期",
        code: str = "unauthenticated",
        kicked_at: str | None = None,
        kicked_ip: str | None = None,
    ) -> None:
        super().__init__(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)
        self.code = code
        self.kicked_at = kicked_at
        self.kicked_ip = kicked_ip


def _row_to_user(row: dict[str, Any], include_secrets: bool = False) -> dict[str, Any]:
    is_super = bool(row.get("is_superuser"))
    is_active = bool(row.get("is_active"))
    role = str(row.get("role") or ("super_admin" if is_super else "viewer"))
    raw_perms = _parse_json_list(row.get("permissions_json"))
    perms = normalize_permissions(raw_perms, is_superuser=is_super)
    role_meta = ROLE_PRESETS.get(role) or ROLE_PRESETS["custom"]
    active_sid = str(row.get("active_session_id") or "")
    user: dict[str, Any] = {
        "id": int(row["id"]),
        "username": str(row["username"]),
        "display_name": str(row.get("display_name") or row["username"]),
        "role": role,
        "role_label": role_meta["label"],
        "is_superuser": is_super,
        "is_active": is_active,
        "permissions": perms,
        "permission_count": len(perms),
        "notes": str(row.get("notes") or ""),
        "last_login_at": row.get("last_login_at"),
        "last_login_ip": row.get("last_login_ip"),
        "created_by": str(row.get("created_by") or "system"),
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
        "token_version": int(row.get("token_version") or 1),
    }
    if include_secrets:
        user["salt"] = str(row["salt"])
        user["password_hash"] = str(row["password_hash"])
        user["active_session_id"] = active_sid
    return user


class AuthManager:
    """支持 PostgreSQL 持久化、旧 JSON 自动平滑迁移与 RBAC 权限校验的管理员鉴权管理器。"""

    def __init__(
        self,
        db_url: str | None = None,
        auth_file: pathlib.Path = AUTH_FILE,
        audit_file: pathlib.Path = AUDIT_FILE,
        lazy: bool = False,
    ) -> None:
        self._explicit_db_url = db_url
        self.auth_file = auth_file
        self.audit_file = audit_file
        self._failed_logins: dict[str, list[float]] = defaultdict(list)
        self._initial_password: str | None = None
        self._initial_username: str | None = None
        self._migrated_from_file: bool = False
        self._lock = threading.Lock()
        self._initialized_urls: set[str] = set()
        self._secret_cache: dict[str, str] = {}
        if not lazy:
            self.ensure_initialized()

    def resolve_auth_db_url(self) -> str:
        if self._explicit_db_url:
            return self._explicit_db_url
        # 若调用方（如单元测试）显式传入自定义临时 auth_file，则默认在同目录隔离 SQLite，避免污染工作区库
        if self.auth_file != AUTH_FILE:
            return f"sqlite:///{(self.auth_file.parent / 'dashboard-auth.sqlite').as_posix()}"
        return resolve_db_url()

    @property
    def storage_backend(self) -> str:
        return "postgresql" if _is_postgres(self.resolve_auth_db_url()) else "sqlite"

    @property
    def initial_password(self) -> str | None:
        self.ensure_initialized()
        return self._initial_password

    @property
    def initial_username(self) -> str | None:
        self.ensure_initialized()
        return self._initial_username

    @property
    def migrated_from_file(self) -> bool:
        self.ensure_initialized()
        return self._migrated_from_file

    def _read_legacy_auth_file(self) -> dict[str, Any] | None:
        if not self.auth_file.exists():
            return None
        try:
            data = json.loads(self.auth_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("username") and data.get("salt") and data.get("password_hash"):
                return data
        except Exception:
            return None
        return None

    def ensure_initialized(self) -> str:
        db_url = self.resolve_auth_db_url()
        if db_url in self._initialized_urls:
            return db_url
        with self._lock:
            if db_url in self._initialized_urls:
                return db_url
            _ensure_sqlite_parent(db_url)
            eng = _get_sa_engine(db_url)
            is_pg = _is_postgres(db_url)

            users_ddl = (
                """
                CREATE TABLE IF NOT EXISTS dashboard_users (
                    id SERIAL PRIMARY KEY,
                    username VARCHAR(64) UNIQUE NOT NULL,
                    display_name VARCHAR(120) NOT NULL DEFAULT '',
                    role VARCHAR(32) NOT NULL DEFAULT 'viewer',
                    is_superuser BOOLEAN NOT NULL DEFAULT FALSE,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    permissions_json JSONB NOT NULL DEFAULT '[]'::jsonb,
                    salt VARCHAR(64) NOT NULL,
                    password_hash VARCHAR(128) NOT NULL,
                    token_version INTEGER NOT NULL DEFAULT 1,
                    active_session_id VARCHAR(64) NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    last_login_at VARCHAR(32),
                    last_login_ip VARCHAR(64),
                    created_by VARCHAR(64) NOT NULL DEFAULT 'system',
                    created_at VARCHAR(32) NOT NULL,
                    updated_at VARCHAR(32) NOT NULL
                )
                """
                if is_pg
                else """
                CREATE TABLE IF NOT EXISTS dashboard_users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT 'viewer',
                    is_superuser INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    permissions_json TEXT NOT NULL DEFAULT '[]',
                    salt TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    token_version INTEGER NOT NULL DEFAULT 1,
                    active_session_id TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    last_login_at TEXT,
                    last_login_ip TEXT,
                    created_by TEXT NOT NULL DEFAULT 'system',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            meta_ddl = """
                CREATE TABLE IF NOT EXISTS dashboard_auth_meta (
                    meta_key VARCHAR(64) PRIMARY KEY,
                    meta_value TEXT NOT NULL,
                    updated_at VARCHAR(32) NOT NULL
                )
            """
            audit_ddl = (
                """
                CREATE TABLE IF NOT EXISTS dashboard_audit_logs (
                    id SERIAL PRIMARY KEY,
                    event_time VARCHAR(32) NOT NULL,
                    actor VARCHAR(64) NOT NULL,
                    action VARCHAR(64) NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    ip VARCHAR(64) NOT NULL DEFAULT ''
                )
                """
                if is_pg
                else """
                CREATE TABLE IF NOT EXISTS dashboard_audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_time TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    ip TEXT NOT NULL DEFAULT ''
                )
                """
            )

            legacy = self._read_legacy_auth_file()
            now = _now_str()

            with eng.begin() as conn:
                conn.execute(text(users_ddl))
                conn.execute(text(meta_ddl))
                conn.execute(text(audit_ddl))
                # 兼容既有数据库平滑升级：补齐单端互踢所需的 active_session_id 字段
                if is_pg:
                    conn.execute(
                        text(
                            "ALTER TABLE dashboard_users "
                            "ADD COLUMN IF NOT EXISTS active_session_id VARCHAR(64) NOT NULL DEFAULT ''"
                        )
                    )
                else:
                    cols = {
                        str(r[1])
                        for r in conn.execute(text("PRAGMA table_info(dashboard_users)")).fetchall()
                    }
                    if "active_session_id" not in cols:
                        conn.execute(
                            text(
                                "ALTER TABLE dashboard_users "
                                "ADD COLUMN active_session_id TEXT NOT NULL DEFAULT ''"
                            )
                        )
                conn.execute(
                    text("CREATE INDEX IF NOT EXISTS idx_dashboard_users_active ON dashboard_users (is_active)")
                )
                conn.execute(
                    text("CREATE INDEX IF NOT EXISTS idx_dashboard_audit_logs_id ON dashboard_audit_logs (id DESC)")
                )

                # 1. 初始化/迁移全局 HMAC 签名密钥
                secret_row = conn.execute(
                    text("SELECT meta_value FROM dashboard_auth_meta WHERE meta_key = 'jwt_secret_key'")
                ).fetchone()
                if secret_row and secret_row[0]:
                    secret_key = str(secret_row[0])
                else:
                    secret_key = (
                        str(legacy["secret_key"])
                        if legacy and legacy.get("secret_key")
                        else secrets.token_hex(32)
                    )
                    meta_insert = (
                        "INSERT INTO dashboard_auth_meta (meta_key, meta_value, updated_at) "
                        "VALUES ('jwt_secret_key', :val, :now) ON CONFLICT (meta_key) DO NOTHING"
                        if is_pg
                        else "INSERT OR IGNORE INTO dashboard_auth_meta (meta_key, meta_value, updated_at) "
                        "VALUES ('jwt_secret_key', :val, :now)"
                    )
                    conn.execute(text(meta_insert), {"val": secret_key, "now": now})
                    row_after = conn.execute(
                        text("SELECT meta_value FROM dashboard_auth_meta WHERE meta_key = 'jwt_secret_key'")
                    ).fetchone()
                    secret_key = str(row_after[0]) if row_after else secret_key
                self._secret_cache[db_url] = secret_key

                # 2. 若审计表为空且存在旧 .dashboard-audit.jsonl，先按时间顺序迁移历史审计日志（最近 200 条）
                audit_count = int(conn.execute(text("SELECT COUNT(*) FROM dashboard_audit_logs")).scalar() or 0)
                if audit_count == 0 and self.audit_file.exists():
                    lines = self.audit_file.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]
                    for line in lines:
                        try:
                            entry = json.loads(line)
                            conn.execute(
                                text(
                                    "INSERT INTO dashboard_audit_logs (event_time, actor, action, detail, ip) "
                                    "VALUES (:t, :a, :act, :d, :ip)"
                                ),
                                {
                                    "t": str(entry.get("time") or now)[:32],
                                    "a": str(entry.get("actor") or "unknown")[:64],
                                    "act": str(entry.get("action") or "legacy")[:64],
                                    "d": str(entry.get("detail") or ""),
                                    "ip": str(entry.get("ip") or "")[:64],
                                },
                            )
                        except Exception:
                            continue

                # 3. 若用户表为空，自动迁移旧版 .dashboard-auth.json 或生成初始超级管理员
                user_count = int(conn.execute(text("SELECT COUNT(*) FROM dashboard_users")).scalar() or 0)
                if user_count == 0:
                    insert_user_sql = (
                        """
                        INSERT INTO dashboard_users (
                            username, display_name, role, is_superuser, is_active,
                            permissions_json, salt, password_hash, token_version,
                            notes, created_by, created_at, updated_at
                        ) VALUES (
                            :username, :display_name, 'super_admin', TRUE, TRUE,
                            CAST(:permissions_json AS jsonb), :salt, :password_hash, :token_version,
                            :notes, :created_by, :created_at, :updated_at
                        ) ON CONFLICT (username) DO NOTHING
                        """
                        if is_pg
                        else """
                        INSERT OR IGNORE INTO dashboard_users (
                            username, display_name, role, is_superuser, is_active,
                            permissions_json, salt, password_hash, token_version,
                            notes, created_by, created_at, updated_at
                        ) VALUES (
                            :username, :display_name, 'super_admin', 1, 1,
                            :permissions_json, :salt, :password_hash, :token_version,
                            :notes, :created_by, :created_at, :updated_at
                        )
                        """
                    )
                    if legacy:
                        username = str(legacy["username"]).strip() or "admin"
                        conn.execute(
                            text(insert_user_sql),
                            {
                                "username": username,
                                "display_name": "超级管理员",
                                "permissions_json": json.dumps(ALL_PERMISSIONS),
                                "salt": str(legacy["salt"]),
                                "password_hash": str(legacy["password_hash"]),
                                "token_version": int(legacy.get("token_version", 1)),
                                "notes": "由本地 .dashboard-auth.json 自动迁移",
                                "created_by": "migration",
                                "created_at": now,
                                "updated_at": now,
                            },
                        )
                        self._initial_username = username
                        self._migrated_from_file = True
                        conn.execute(
                            text(
                                "INSERT INTO dashboard_audit_logs (event_time, actor, action, detail, ip) "
                                "VALUES (:t, 'system', 'migrate_legacy_auth', :d, 'local')"
                            ),
                            {"t": now, "d": f"已将原管理员 {username} 自动迁移至数据库表 dashboard_users"},
                        )
                    else:
                        username = os.environ.get("DASHBOARD_ADMIN_USER", "admin").strip() or "admin"
                        password = os.environ.get("DASHBOARD_ADMIN_PASS") or secrets.token_urlsafe(12)
                        salt = secrets.token_hex(16)
                        conn.execute(
                            text(insert_user_sql),
                            {
                                "username": username,
                                "display_name": "超级管理员",
                                "permissions_json": json.dumps(ALL_PERMISSIONS),
                                "salt": salt,
                                "password_hash": _hash_password(password, salt),
                                "token_version": 1,
                                "notes": "系统初始化默认超级管理员",
                                "created_by": "system",
                                "created_at": now,
                                "updated_at": now,
                            },
                        )
                        self._initial_username = username
                        self._initial_password = password

            self._initialized_urls.add(db_url)
            return db_url

    def _get_secret_key(self) -> str:
        db_url = self.ensure_initialized()
        cached = self._secret_cache.get(db_url)
        if cached:
            return cached
        eng = _get_sa_engine(db_url)
        with eng.connect() as conn:
            row = conn.execute(
                text("SELECT meta_value FROM dashboard_auth_meta WHERE meta_key = 'jwt_secret_key'")
            ).fetchone()
        if not row or not row[0]:
            raise RuntimeError("dashboard_auth_meta 缺少 jwt_secret_key")
        self._secret_cache[db_url] = str(row[0])
        return self._secret_cache[db_url]

    def _fetch_user_row_by_username(self, username: str) -> dict[str, Any] | None:
        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        with eng.connect() as conn:
            row = conn.execute(
                text("SELECT * FROM dashboard_users WHERE LOWER(username) = LOWER(:u) LIMIT 1"),
                {"u": username.strip()},
            ).mappings().first()
        return dict(row) if row else None

    def _fetch_user_row_by_id(self, user_id: int) -> dict[str, Any] | None:
        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        with eng.connect() as conn:
            row = conn.execute(
                text("SELECT * FROM dashboard_users WHERE id = :uid"),
                {"uid": user_id},
            ).mappings().first()
        return dict(row) if row else None

    def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        row = self._fetch_user_row_by_id(user_id)
        return _row_to_user(row) if row else None

    def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        row = self._fetch_user_row_by_username(username)
        return _row_to_user(row) if row else None

    def record_audit(self, actor: str, action: str, detail: str = "", ip: str = "") -> None:
        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO dashboard_audit_logs (event_time, actor, action, detail, ip) "
                    "VALUES (:t, :actor, :action, :detail, :ip)"
                ),
                {
                    "t": _now_str(),
                    "actor": str(actor or "unknown")[:64],
                    "action": str(action)[:64],
                    "detail": str(detail or ""),
                    "ip": str(ip or "")[:64],
                },
            )

    def recent_audits(self, limit: int = 30) -> list[dict[str, Any]]:
        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        with eng.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT event_time, actor, action, detail, ip "
                    "FROM dashboard_audit_logs ORDER BY id DESC LIMIT :limit"
                ),
                {"limit": max(1, min(int(limit), 200))},
            ).mappings().all()
        return [
            {
                "time": str(r["event_time"]),
                "actor": str(r["actor"]),
                "action": str(r["action"]),
                "detail": str(r["detail"]),
                "ip": str(r["ip"]),
            }
            for r in rows
        ]

    def check_rate_limit(self, client_ip: str) -> None:
        now = time.time()
        recent = [ts for ts in self._failed_logins[client_ip] if now - ts < LOGIN_WINDOW_SECONDS]
        self._failed_logins[client_ip] = recent
        if len(recent) >= MAX_LOGIN_FAILS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="登录失败次数过多，请 5 分钟后再试。",
            )

    def authenticate_login(
        self,
        username: str,
        password: str,
        client_ip: str,
    ) -> tuple[dict[str, Any], str, dict[str, Any]]:
        """校验账号密码并签发全局唯一 active_session_id（单端互踢：自动顶掉旧会话）。"""
        self.check_rate_limit(client_ip)
        row = self._fetch_user_row_by_username(username)
        if not row:
            self._failed_logins[client_ip].append(time.time())
            self.record_audit(username.strip() or "unknown", "login_failed", "用户名不存在", client_ip)
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")

        pwd_hash = _hash_password(password, str(row["salt"]))
        if not hmac.compare_digest(pwd_hash, str(row["password_hash"])):
            self._failed_logins[client_ip].append(time.time())
            self.record_audit(str(row["username"]), "login_failed", "密码错误", client_ip)
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户名或密码错误")

        if not bool(row.get("is_active")):
            self.record_audit(str(row["username"]), "login_blocked", "账号已禁用", client_ip)
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="该账号已被禁用，请联系管理员。")

        self._failed_logins.pop(client_ip, None)
        prev_sid = str(row.get("active_session_id") or "")
        prev_ip = row.get("last_login_ip")
        prev_at = row.get("last_login_at")
        new_sid = secrets.token_hex(16)
        now = _now_str()
        clean_ip = client_ip[:64]

        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "UPDATE dashboard_users SET active_session_id = :sid, "
                    "last_login_at = :now, last_login_ip = :ip WHERE id = :uid"
                ),
                {"sid": new_sid, "now": now, "ip": clean_ip, "uid": int(row["id"])},
            )
        row["active_session_id"] = new_sid
        row["last_login_at"] = now
        row["last_login_ip"] = clean_ip
        kick_info = {
            "kicked_previous": bool(prev_sid),
            "previous_login_ip": prev_ip,
            "previous_login_at": prev_at,
        }
        return _row_to_user(row), new_sid, kick_info

    def authenticate(self, username: str, password: str, client_ip: str) -> dict[str, Any]:
        user, _, _ = self.authenticate_login(username, password, client_ip)
        return user

    def verify_credentials(self, username: str, password: str, client_ip: str) -> bool:
        try:
            self.authenticate(username, password, client_ip)
            return True
        except HTTPException as exc:
            if exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
                raise
            return False

    def create_token_for_user(self, user: dict[str, Any], session_id: str | None = None) -> str:
        secret_key = self._get_secret_key()
        sid = session_id
        if sid is None:
            row = self._fetch_user_row_by_id(int(user["id"]))
            sid = str(row.get("active_session_id") or "") if row else ""
        payload = {
            "uid": int(user["id"]),
            "sub": str(user["username"]),
            "ver": int(user.get("token_version", 1)),
            "sid": sid,
            "exp": int(time.time()) + SESSION_TTL_SECONDS,
        }
        raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
        sig = hmac.new(secret_key.encode("utf-8"), raw.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{raw}.{sig}"

    def create_token(self, username: str) -> str:
        user = self.get_user_by_username(username)
        if not user:
            raise HTTPException(status_code=401, detail="用户不存在")
        return self.create_token_for_user(user)

    def verify_token_status(self, token: str | None) -> dict[str, Any]:
        """校验会话令牌并返回细粒度状态（区分未登录、过期、单端互踢、改密/强制下线、禁用）。"""
        invalid_res = {
            "valid": False,
            "user": None,
            "session_id": "",
            "code": "unauthenticated",
            "detail": "未登录或登录已过期",
            "kicked_at": None,
            "kicked_ip": None,
        }
        if not token or "." not in token:
            return invalid_res
        try:
            secret_key = self._get_secret_key()
        except Exception:
            return invalid_res
        raw, sig = token.rsplit(".", 1)
        expected = hmac.new(secret_key.encode("utf-8"), raw.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return invalid_res
        try:
            payload = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
        except Exception:
            return invalid_res
        if int(payload.get("exp", 0)) < int(time.time()):
            return {
                **invalid_res,
                "code": "session_expired",
                "detail": "登录已过期，请重新登录",
            }

        uid = payload.get("uid")
        sub = payload.get("sub")
        row = self._fetch_user_row_by_id(int(uid)) if isinstance(uid, int) else None
        if row is None and isinstance(sub, str):
            row = self._fetch_user_row_by_username(sub)
        if not row:
            return invalid_res
        if isinstance(sub, str) and str(row["username"]) != sub:
            return invalid_res
        if not bool(row.get("is_active")):
            return {
                **invalid_res,
                "code": "account_disabled",
                "detail": "该账号已被禁用，请联系管理员。",
            }
        if int(payload.get("ver", 0)) != int(row.get("token_version") or 1):
            return {
                **invalid_res,
                "code": "session_revoked",
                "detail": "登录会话已失效（密码已变更或已被强制下线），请重新登录。",
            }

        token_sid = str(payload.get("sid") or "")
        db_sid = str(row.get("active_session_id") or "")
        if db_sid and token_sid != db_sid:
            kicked_at = row.get("last_login_at")
            kicked_ip = row.get("last_login_ip")
            when_part = f"于 {kicked_at} " if kicked_at else ""
            ip_part = f"（IP: {kicked_ip}）" if kicked_ip else ""
            return {
                "valid": False,
                "user": None,
                "session_id": token_sid,
                "code": "session_kicked",
                "detail": f"您的账号已{when_part}在其他设备{ip_part}登录，当前会话已强制下线。",
                "kicked_at": kicked_at,
                "kicked_ip": kicked_ip,
            }
        if not db_sid and token_sid:
            return {
                "valid": False,
                "user": None,
                "session_id": token_sid,
                "code": "session_revoked",
                "detail": "当前会话已退出或失效，请重新登录。",
                "kicked_at": None,
                "kicked_ip": None,
            }

        return {
            "valid": True,
            "user": _row_to_user(row),
            "session_id": token_sid,
            "code": "ok",
            "detail": "",
            "kicked_at": None,
            "kicked_ip": None,
        }

    def verify_token_user(self, token: str | None) -> dict[str, Any] | None:
        res = self.verify_token_status(token)
        return res["user"] if res["valid"] else None

    def verify_token(self, token: str | None) -> str | None:
        user = self.verify_token_user(token)
        return str(user["username"]) if user else None

    def logout_token(self, token: str | None, client_ip: str = "") -> tuple[dict[str, Any] | None, str]:
        """注销当前有效会话；若旧会话早已被新设备顶掉，则不清空新设备的 active_session_id。"""
        res = self.verify_token_status(token)
        if not res["valid"] or not res["user"]:
            return None, ""
        user = res["user"]
        sid = str(res.get("session_id") or "")
        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        with eng.begin() as conn:
            if sid:
                conn.execute(
                    text(
                        "UPDATE dashboard_users SET active_session_id = '' "
                        "WHERE id = :uid AND active_session_id = :sid"
                    ),
                    {"uid": int(user["id"]), "sid": sid},
                )
            else:
                conn.execute(
                    text(
                        "UPDATE dashboard_users SET active_session_id = '', "
                        "token_version = token_version + 1 WHERE id = :uid"
                    ),
                    {"uid": int(user["id"])},
                )
        self.record_audit(user["username"], "logout", "用户主动退出登录并注销会话", client_ip)
        return user, sid

    def change_password(
        self,
        username: str,
        old_password: str,
        new_password: str,
        client_ip: str,
    ) -> dict[str, Any]:
        _validate_password(new_password)
        row = self._fetch_user_row_by_username(username)
        if not row:
            raise HTTPException(status_code=404, detail="当前用户不存在。")
        old_hash = _hash_password(old_password, str(row["salt"]))
        if not hmac.compare_digest(old_hash, str(row["password_hash"])):
            raise HTTPException(status_code=400, detail="当前密码不正确。")
        salt = secrets.token_hex(16)
        new_hash = _hash_password(new_password, salt)
        new_ver = int(row.get("token_version") or 1) + 1
        new_sid = secrets.token_hex(16)
        now = _now_str()

        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "UPDATE dashboard_users SET salt = :salt, password_hash = :ph, "
                    "token_version = :ver, active_session_id = :sid, updated_at = :now WHERE id = :uid"
                ),
                {"salt": salt, "ph": new_hash, "ver": new_ver, "sid": new_sid, "now": now, "uid": int(row["id"])},
            )
        self.record_audit(str(row["username"]), "change_password", "用户已修改本人登录密码并刷新唯一会话", client_ip)
        updated = self.get_user_by_id(int(row["id"]))
        assert updated is not None
        return updated

    # ---------------------- 用户与权限管理 CRUD ----------------------

    def _count_active_superusers(self, conn: Any) -> int:
        is_pg = _is_postgres(self.resolve_auth_db_url())
        sql = (
            "SELECT COUNT(*) FROM dashboard_users WHERE is_superuser = TRUE AND is_active = TRUE"
            if is_pg
            else "SELECT COUNT(*) FROM dashboard_users WHERE is_superuser = 1 AND is_active = 1"
        )
        return int(conn.execute(text(sql)).scalar() or 0)

    def _resolve_role_and_permissions(
        self,
        actor: dict[str, Any],
        role: str,
        is_superuser: bool,
        permissions: list[str] | None,
    ) -> tuple[str, bool, list[str]]:
        role_code = (role or "custom").strip()
        if role_code not in ROLE_PRESETS:
            raise HTTPException(status_code=400, detail=f"不支持的角色类型: {role_code}")

        effective_super = bool(is_superuser or role_code == "super_admin")
        if effective_super:
            role_code = "super_admin"
            if not actor.get("is_superuser"):
                raise HTTPException(status_code=403, detail="仅超级管理员可授予超级管理员角色。")
            return role_code, True, list(ALL_PERMISSIONS)

        if permissions is None:
            raw_perms = list(ROLE_PRESETS[role_code]["permissions"])
        else:
            raw_perms = list(permissions)
        norm_perms = normalize_permissions(raw_perms, is_superuser=False)

        # 防越权：非超级管理员仅能授予自己已拥有的权限子集
        if not actor.get("is_superuser"):
            actor_perms = set(actor.get("permissions") or [])
            extra = [p for p in norm_perms if p not in actor_perms]
            if extra:
                raise HTTPException(
                    status_code=403,
                    detail=f"不可授予超出自身范围的权限: {', '.join(extra)}",
                )
        return role_code, False, norm_perms

    def list_users(self, keyword: str = "", role: str = "", status_filter: str = "") -> dict[str, Any]:
        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        is_pg = _is_postgres(db_url)
        clauses: list[str] = []
        params: dict[str, Any] = {}

        if keyword.strip():
            clauses.append("(LOWER(username) LIKE :kw OR LOWER(display_name) LIKE :kw OR LOWER(notes) LIKE :kw)")
            params["kw"] = f"%{keyword.strip().lower()}%"
        if role.strip():
            clauses.append("role = :role")
            params["role"] = role.strip()
        if status_filter == "active":
            clauses.append("is_active = TRUE" if is_pg else "is_active = 1")
        elif status_filter == "disabled":
            clauses.append("is_active = FALSE" if is_pg else "is_active = 0")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with eng.connect() as conn:
            rows = conn.execute(
                text(f"SELECT * FROM dashboard_users {where_sql} ORDER BY is_superuser DESC, id ASC"),
                params,
            ).mappings().all()
            total = int(conn.execute(text("SELECT COUNT(*) FROM dashboard_users")).scalar() or 0)
            active_count = int(
                conn.execute(
                    text(
                        "SELECT COUNT(*) FROM dashboard_users WHERE is_active = TRUE"
                        if is_pg
                        else "SELECT COUNT(*) FROM dashboard_users WHERE is_active = 1"
                    )
                ).scalar()
                or 0
            )
            super_count = self._count_active_superusers(conn)

        items = [_row_to_user(dict(r)) for r in rows]
        return {
            "storage_backend": "postgresql" if is_pg else "sqlite",
            "total": total,
            "filtered_total": len(items),
            "active_count": active_count,
            "superuser_count": super_count,
            "items": items,
        }

    def create_user(
        self,
        actor: dict[str, Any],
        username: str,
        password: str,
        display_name: str = "",
        role: str = "viewer",
        is_superuser: bool = False,
        permissions: list[str] | None = None,
        is_active: bool = True,
        notes: str = "",
        client_ip: str = "",
    ) -> dict[str, Any]:
        cleaned_user = _validate_username(username)
        _validate_password(password)
        if self._fetch_user_row_by_username(cleaned_user):
            raise HTTPException(status_code=409, detail=f"用户名「{cleaned_user}」已存在。")

        role_code, effective_super, norm_perms = self._resolve_role_and_permissions(
            actor, role, is_superuser, permissions
        )
        salt = secrets.token_hex(16)
        pwd_hash = _hash_password(password, salt)
        now = _now_str()
        display = display_name.strip() or cleaned_user
        note_text = notes.strip()[:300]

        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        is_pg = _is_postgres(db_url)

        with eng.begin() as conn:
            if is_pg:
                new_id = int(
                    conn.execute(
                        text(
                            """
                            INSERT INTO dashboard_users (
                                username, display_name, role, is_superuser, is_active,
                                permissions_json, salt, password_hash, token_version,
                                notes, created_by, created_at, updated_at
                            ) VALUES (
                                :username, :display_name, :role, :is_superuser, :is_active,
                                CAST(:permissions_json AS jsonb), :salt, :password_hash, 1,
                                :notes, :created_by, :created_at, :updated_at
                            ) RETURNING id
                            """
                        ),
                        {
                            "username": cleaned_user,
                            "display_name": display,
                            "role": role_code,
                            "is_superuser": effective_super,
                            "is_active": bool(is_active),
                            "permissions_json": json.dumps(norm_perms),
                            "salt": salt,
                            "password_hash": pwd_hash,
                            "notes": note_text,
                            "created_by": actor["username"],
                            "created_at": now,
                            "updated_at": now,
                        },
                    ).scalar_one()
                )
            else:
                res = conn.execute(
                    text(
                        """
                        INSERT INTO dashboard_users (
                            username, display_name, role, is_superuser, is_active,
                            permissions_json, salt, password_hash, token_version,
                            notes, created_by, created_at, updated_at
                        ) VALUES (
                            :username, :display_name, :role, :is_superuser, :is_active,
                            :permissions_json, :salt, :password_hash, 1,
                            :notes, :created_by, :created_at, :updated_at
                        )
                        """
                    ),
                    {
                        "username": cleaned_user,
                        "display_name": display,
                        "role": role_code,
                        "is_superuser": 1 if effective_super else 0,
                        "is_active": 1 if is_active else 0,
                        "permissions_json": json.dumps(norm_perms),
                        "salt": salt,
                        "password_hash": pwd_hash,
                        "notes": note_text,
                        "created_by": actor["username"],
                        "created_at": now,
                        "updated_at": now,
                    },
                )
                new_id = int(res.lastrowid)

        self.record_audit(
            actor["username"],
            "create_user",
            f"id={new_id} user={cleaned_user} role={role_code} perms={len(norm_perms)}",
            client_ip,
        )
        created = self.get_user_by_id(new_id)
        assert created is not None
        return created

    def update_user(
        self,
        actor: dict[str, Any],
        user_id: int,
        display_name: str | None = None,
        role: str | None = None,
        is_superuser: bool | None = None,
        permissions: list[str] | None = None,
        is_active: bool | None = None,
        notes: str | None = None,
        client_ip: str = "",
    ) -> dict[str, Any]:
        target_row = self._fetch_user_row_by_id(user_id)
        if not target_row:
            raise HTTPException(status_code=404, detail=f"未找到用户 #{user_id}")
        target = _row_to_user(target_row)

        if target["is_superuser"] and not actor.get("is_superuser"):
            raise HTTPException(status_code=403, detail="无权修改超级管理员账号。")

        next_display = target["display_name"] if display_name is None else (display_name.strip() or target["username"])
        next_notes = target["notes"] if notes is None else notes.strip()[:300]
        next_active = target["is_active"] if is_active is None else bool(is_active)

        if role is not None or is_superuser is not None or permissions is not None:
            req_role = role if role is not None else target["role"]
            req_super = target["is_superuser"] if is_superuser is None else bool(is_superuser)
            if role is not None and role != "super_admin" and is_superuser is None:
                req_super = False
            req_perms = permissions if permissions is not None else (
                None if (role is not None and role != target["role"] and role != "custom") else target["permissions"]
            )
            next_role, next_super, next_perms = self._resolve_role_and_permissions(
                actor, req_role, req_super, req_perms
            )
        else:
            next_role = target["role"]
            next_super = target["is_superuser"]
            next_perms = target["permissions"]

        if target["id"] == actor["id"] and not next_active:
            raise HTTPException(status_code=400, detail="不能禁用当前正在登录的账号。")
        if target["id"] == actor["id"] and target["is_superuser"] and not next_super:
            raise HTTPException(status_code=400, detail="不能取消当前登录账号的超级管理员身份。")

        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        is_pg = _is_postgres(db_url)
        now = _now_str()

        # 若禁用了账号，递增 token_version 并清空 active_session_id 立即强制下线
        disabling = target["is_active"] and not next_active
        next_ver = target["token_version"] + (1 if disabling else 0)
        next_sid = "" if disabling else str(target_row.get("active_session_id") or "")

        with eng.begin() as conn:
            if target["is_superuser"] and target["is_active"] and (not next_super or not next_active):
                if self._count_active_superusers(conn) <= 1:
                    raise HTTPException(status_code=400, detail="系统至少需保留一名启用状态的超级管理员。")

            sql = (
                """
                UPDATE dashboard_users SET
                    display_name = :display_name,
                    role = :role,
                    is_superuser = :is_superuser,
                    is_active = :is_active,
                    permissions_json = CAST(:permissions_json AS jsonb),
                    notes = :notes,
                    token_version = :token_version,
                    active_session_id = :active_session_id,
                    updated_at = :updated_at
                WHERE id = :uid
                """
                if is_pg
                else """
                UPDATE dashboard_users SET
                    display_name = :display_name,
                    role = :role,
                    is_superuser = :is_superuser,
                    is_active = :is_active,
                    permissions_json = :permissions_json,
                    notes = :notes,
                    token_version = :token_version,
                    active_session_id = :active_session_id,
                    updated_at = :updated_at
                WHERE id = :uid
                """
            )
            conn.execute(
                text(sql),
                {
                    "display_name": next_display,
                    "role": next_role,
                    "is_superuser": next_super if is_pg else (1 if next_super else 0),
                    "is_active": next_active if is_pg else (1 if next_active else 0),
                    "permissions_json": json.dumps(next_perms),
                    "notes": next_notes,
                    "token_version": next_ver,
                    "active_session_id": next_sid,
                    "updated_at": now,
                    "uid": user_id,
                },
            )

        self.record_audit(
            actor["username"],
            "update_user",
            f"id={user_id} user={target['username']} role={next_role} active={next_active} perms={len(next_perms)}",
            client_ip,
        )
        updated = self.get_user_by_id(user_id)
        assert updated is not None
        return updated

    def reset_user_password(
        self,
        actor: dict[str, Any],
        user_id: int,
        new_password: str,
        client_ip: str = "",
    ) -> dict[str, Any]:
        _validate_password(new_password)
        target_row = self._fetch_user_row_by_id(user_id)
        if not target_row:
            raise HTTPException(status_code=404, detail=f"未找到用户 #{user_id}")
        target = _row_to_user(target_row)
        if target["is_superuser"] and not actor.get("is_superuser"):
            raise HTTPException(status_code=403, detail="无权重置超级管理员密码。")

        salt = secrets.token_hex(16)
        new_hash = _hash_password(new_password, salt)
        new_ver = target["token_version"] + 1
        now = _now_str()

        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        with eng.begin() as conn:
            conn.execute(
                text(
                    "UPDATE dashboard_users SET salt = :salt, password_hash = :ph, "
                    "token_version = :ver, active_session_id = '', updated_at = :now WHERE id = :uid"
                ),
                {"salt": salt, "ph": new_hash, "ver": new_ver, "now": now, "uid": user_id},
            )

        self.record_audit(
            actor["username"],
            "reset_user_password",
            f"id={user_id} user={target['username']} 已重置密码并刷新会话版本",
            client_ip,
        )
        updated = self.get_user_by_id(user_id)
        assert updated is not None
        return updated

    def delete_user(self, actor: dict[str, Any], user_id: int, client_ip: str = "") -> dict[str, Any]:
        target_row = self._fetch_user_row_by_id(user_id)
        if not target_row:
            raise HTTPException(status_code=404, detail=f"未找到用户 #{user_id}")
        target = _row_to_user(target_row)

        if target["id"] == actor["id"]:
            raise HTTPException(status_code=400, detail="不能删除当前正在登录的账号。")
        if target["is_superuser"] and not actor.get("is_superuser"):
            raise HTTPException(status_code=403, detail="无权删除超级管理员账号。")

        db_url = self.ensure_initialized()
        eng = _get_sa_engine(db_url)
        with eng.begin() as conn:
            if target["is_superuser"] and target["is_active"]:
                if self._count_active_superusers(conn) <= 1:
                    raise HTTPException(status_code=400, detail="系统至少需保留一名启用状态的超级管理员。")
            conn.execute(text("DELETE FROM dashboard_users WHERE id = :uid"), {"uid": user_id})

        self.record_audit(
            actor["username"],
            "delete_user",
            f"id={user_id} user={target['username']}",
            client_ip,
        )
        return {"ok": True, "deleted_id": user_id, "username": target["username"]}


auth_manager = AuthManager(lazy=True)


def extract_token(
    request: Request,
    session_cookie: str | None = Cookie(default=None, alias=COOKIE_NAME),
) -> str | None:
    token = session_cookie
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
    return token


def require_auth_user(
    request: Request,
    session_cookie: str | None = Cookie(default=None, alias=COOKIE_NAME),
) -> dict[str, Any]:
    token = extract_token(request, session_cookie)
    res = auth_manager.verify_token_status(token)
    if not res["valid"] or not res["user"]:
        raise AuthSessionError(
            detail=res["detail"] or "未登录或登录已过期",
            code=res["code"] or "unauthenticated",
            kicked_at=res.get("kicked_at"),
            kicked_ip=res.get("kicked_ip"),
        )
    return res["user"]


def require_user(user: dict[str, Any] = Depends(require_auth_user)) -> str:
    return str(user["username"])


def require_permission(permission: str):
    meta = PERMISSION_META.get(permission)
    perm_label = meta["label"] if meta else permission

    def _dependency(user: dict[str, Any] = Depends(require_auth_user)) -> dict[str, Any]:
        if not user_has_permission(user, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"无权限访问或执行此操作（缺少权限：{perm_label} [{permission}]）",
            )
        return user

    return _dependency
