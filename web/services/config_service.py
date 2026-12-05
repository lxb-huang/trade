"""P5 策略参数与 163 SMTP 邮件配置读写服务（严格强制 dry_run=true 且脱敏 SMTP 授权码）。"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
from typing import Any

from pydantic import BaseModel, Field, model_validator

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA_DIR = pathlib.Path(os.environ.get("P5_DATA_DIR") or (ROOT / "user_data"))
CONFIG_PATH = DATA_DIR / "config.turtle-p5.json"
SMTP_ENV_PATH = DATA_DIR / ".smtp-monitor.env"


def _resolve_python_exe() -> pathlib.Path:
    for candidate in (ROOT / ".venv" / "bin" / "python", ROOT / ".venv" / "Scripts" / "python.exe"):
        if candidate.exists():
            return candidate
    return pathlib.Path(sys.executable)


PYTHON_EXE = _resolve_python_exe()
MONITOR_SCRIPT = ROOT / "scripts" / "monitor_turtle_p5.py"


class TurtleP5ParamsUpdate(BaseModel):
    channel_entry_period: int = Field(ge=20, le=359)
    channel_exit_period: int = Field(ge=5, le=359)
    portfolio_cap: int = Field(ge=1, le=3)
    risk_fraction: float = Field(gt=0.0, le=0.10)
    max_notional_fraction: float = Field(gt=0.1, le=2.5)
    max_total_notional_fraction: float = Field(gt=0.1, le=5.0)
    research_leverage: float = Field(ge=1.0, le=10.0)
    compound_wallet: bool = True

    @model_validator(mode="after")
    def validate_relations(self) -> "TurtleP5ParamsUpdate":
        if self.channel_exit_period > self.channel_entry_period:
            raise ValueError("退出通道周期不得大于入场通道周期。")
        if self.max_notional_fraction > self.max_total_notional_fraction:
            raise ValueError("单笔名义上限不得大于组合总名义上限。")
        return self


def read_p5_config() -> dict[str, Any]:
    raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return {
        "strategy": raw.get("strategy"),
        "timeframe": raw.get("timeframe"),
        "trading_mode": raw.get("trading_mode"),
        "margin_mode": raw.get("margin_mode"),
        "dry_run": bool(raw.get("dry_run", True)),
        "dry_run_wallet": float(raw.get("dry_run_wallet", 1000.0)),
        "fee": float(raw.get("fee", 0.00075)),
        "pairs": raw.get("exchange", {}).get("pair_whitelist", []),
        "turtle_p5": raw.get("turtle_p5", {}),
    }


def update_p5_params(params: TurtleP5ParamsUpdate) -> dict[str, Any]:
    raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    # 硬性安全锁：后台绝不允许关闭 dry_run 或切到实盘
    raw["dry_run"] = True
    raw["turtle_p5"] = params.model_dump()
    CONFIG_PATH.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return read_p5_config()


def read_smtp_info() -> dict[str, Any]:
    cfg: dict[str, str] = {}
    if SMTP_ENV_PATH.exists():
        for line in SMTP_ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip()
    for key in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASS", "MAIL_TO"):
        if os.environ.get(key):
            cfg[key] = os.environ[key]
    return {
        "configured": bool(cfg.get("SMTP_USER") and cfg.get("SMTP_PASS") and cfg.get("MAIL_TO")),
        "smtp_host": cfg.get("SMTP_HOST", ""),
        "smtp_port": cfg.get("SMTP_PORT", ""),
        "smtp_user": cfg.get("SMTP_USER", ""),
        "mail_to": cfg.get("MAIL_TO", ""),
        "password_set": bool(cfg.get("SMTP_PASS")),
    }


def send_test_email() -> dict[str, Any]:
    env = dict(os.environ, PYTHONUTF8="1")
    res = subprocess.run(
        [str(PYTHON_EXE), str(MONITOR_SCRIPT), "--once", "--force-send"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    output = (res.stdout or "") + (res.stderr or "")
    return {
        "ok": res.returncode == 0,
        "returncode": res.returncode,
        "output": output.strip().splitlines()[-5:],
    }
