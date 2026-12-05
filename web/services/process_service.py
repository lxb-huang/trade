"""P5 模拟交易引擎与本地 163 邮件监控守护进程状态查询、启停控制与日志读取服务。"""

from __future__ import annotations

import datetime
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Any

import httpx

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA_DIR = pathlib.Path(os.environ.get("P5_DATA_DIR") or (ROOT / "user_data"))


def _resolve_python_exe() -> pathlib.Path:
    for candidate in (ROOT / ".venv" / "bin" / "python", ROOT / ".venv" / "Scripts" / "python.exe"):
        if candidate.exists():
            return candidate
    return pathlib.Path(sys.executable)


PYTHON_EXE = _resolve_python_exe()
BOT_LOG = DATA_DIR / "logs" / "turtle-p5-dryrun.log"
MONITOR_LOG = DATA_DIR / "logs" / "turtle-p5-monitor.log"
BOT_CONFIG = DATA_DIR / "config.turtle-p5.json"
MONITOR_SCRIPT = ROOT / "scripts" / "monitor_turtle_p5.py"
SYSTEMD_UNITS = {"bot": "p5-bot.service", "monitor": "p5-monitor.service"}
K8S_DEPLOYMENTS = {"bot": "p5-bot", "monitor": "p5-monitor"}
K8S_SA_DIR = pathlib.Path("/var/run/secrets/kubernetes.io/serviceaccount")

_services_cache: dict[str, Any] | None = None
_services_cache_ts: float = 0.0


def _find_pids_psutil(patterns: dict[str, str]) -> dict[str, list[int]] | None:
    if psutil is None:
        return None
    compiled = {k: re.compile(v, re.IGNORECASE) for k, v in patterns.items()}
    found: dict[str, set[int]] = {k: set() for k in patterns}
    try:
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            info = proc.info
            name = (info.get("name") or "").lower()
            if "python" not in name:
                continue
            cmdline = " ".join(info.get("cmdline") or [])
            if not cmdline:
                continue
            pid = int(info["pid"])
            for key, regex in compiled.items():
                if regex.search(cmdline):
                    found[key].add(pid)
        return {k: sorted(v) for k, v in found.items()}
    except Exception:
        return None


def _find_pids(pattern: str) -> list[int]:
    fast = _find_pids_psutil({"target": pattern})
    if fast is not None:
        return fast["target"]
    if os.name == "nt":
        cmd = (
            f"Get-CimInstance Win32_Process | "
            f"Where-Object {{ $_.CommandLine -match '{pattern}' -and $_.Name -match 'python' }} | "
            f"Select-Object -ExpandProperty ProcessId"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True, text=True, timeout=12,
        )
        return sorted({int(line.strip()) for line in res.stdout.splitlines() if line.strip().isdigit()})
    if shutil.which("pgrep"):
        res = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True, timeout=10)
        return sorted({int(line.strip()) for line in res.stdout.splitlines() if line.strip().isdigit()})
    return []


def _systemd_unit_if_managed(target: str) -> str | None:
    if os.name == "nt" or not shutil.which("systemctl"):
        return None
    unit = SYSTEMD_UNITS.get(target)
    if unit and pathlib.Path("/etc/systemd/system", unit).exists():
        return unit
    return None


def _run_systemctl(action: str, unit: str) -> dict[str, Any]:
    cmd = ["systemctl", action, unit] if os.geteuid() == 0 else ["sudo", "-n", "systemctl", action, unit]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    return {
        "mode": "systemd",
        "unit": unit,
        "action": action,
        "ok": res.returncode == 0,
        "stderr": res.stderr.strip(),
    }


def _bot_log_summary() -> dict[str, Any]:
    if not BOT_LOG.exists():
        return {"latest_heartbeat": None, "error_count": 0, "warning_count": 0, "line_count": 0}
    lines = BOT_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    hb = next((l for l in reversed(lines) if "Bot heartbeat." in l), None)
    errors = sum(1 for l in lines if " - ERROR - " in l or "Traceback" in l)
    warnings = sum(1 for l in lines if " - WARNING - " in l)
    return {
        "latest_heartbeat": hb,
        "error_count": errors,
        "warning_count": warnings,
        "line_count": len(lines),
    }


def _monitor_log_summary() -> dict[str, Any]:
    if not MONITOR_LOG.exists():
        return {"latest_sent": None, "error_count": 0, "line_count": 0}
    lines = MONITOR_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    last_sent = next((l for l in reversed(lines) if "SMTP_SENT" in l), None)
    errors = sum(1 for l in lines if " - ERROR - " in l or "Traceback" in l)
    return {
        "latest_sent": last_sent,
        "error_count": errors,
        "line_count": len(lines),
    }


def _is_k8s() -> bool:
    return bool(os.environ.get("KUBERNETES_SERVICE_HOST")) and (K8S_SA_DIR / "token").exists()


def _k8s_context() -> tuple[str, str, dict[str, str], str]:
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    base = f"https://{host}:{port}"
    ns = os.environ.get("P5_K8S_NAMESPACE") or (K8S_SA_DIR / "namespace").read_text(encoding="utf-8").strip()
    token = (K8S_SA_DIR / "token").read_text(encoding="utf-8").strip()
    headers = {"Authorization": f"Bearer {token}"}
    ca = str(K8S_SA_DIR / "ca.crt")
    return base, ns, headers, ca


def _k8s_list_running_pods(app_label: str) -> list[str]:
    try:
        base, ns, headers, ca = _k8s_context()
        url = f"{base}/api/v1/namespaces/{ns}/pods"
        res = httpx.get(url, params={"labelSelector": f"app={app_label}"}, headers=headers, verify=ca, timeout=5.0)
        res.raise_for_status()
        running: list[str] = []
        for item in res.json().get("items", []):
            phase = item.get("status", {}).get("phase")
            if phase == "Running":
                running.append(item.get("metadata", {}).get("name", app_label))
        return running
    except Exception:
        return []


def _k8s_patch_deployment(target: str, action: str) -> dict[str, Any]:
    deploy = K8S_DEPLOYMENTS[target]
    base, ns, headers, ca = _k8s_context()
    url = f"{base}/apis/apps/v1/namespaces/{ns}/deployments/{deploy}"
    if action == "stop":
        patch_body: dict[str, Any] = {"spec": {"replicas": 0}}
    elif action == "start":
        patch_body = {"spec": {"replicas": 1}}
    else:
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        patch_body = {
            "spec": {
                "replicas": 1,
                "template": {"metadata": {"annotations": {"p5.quant/restartedAt": now_iso}}},
            }
        }
    res = httpx.patch(
        url,
        json=patch_body,
        headers={**headers, "Content-Type": "application/strategic-merge-patch+json"},
        verify=ca,
        timeout=10.0,
    )
    return {
        "mode": "k8s",
        "deployment": deploy,
        "action": action,
        "ok": res.status_code < 300,
        "status_code": res.status_code,
    }


def get_services_status() -> dict[str, Any]:
    global _services_cache, _services_cache_ts
    if _is_k8s():
        bot_pods = _k8s_list_running_pods("p5-bot")
        mon_pods = _k8s_list_running_pods("p5-monitor")
        bot_log = _bot_log_summary()
        mon_log = _monitor_log_summary()
        status = {
            "bot": {
                "name": "P5 模拟交易引擎 (K8s Pod)",
                "running": len(bot_pods) > 0,
                "pids": bot_pods,
                **bot_log,
            },
            "monitor": {
                "name": "163 SMTP 邮件监控 (K8s Pod)",
                "running": len(mon_pods) > 0,
                "pids": mon_pods,
                **mon_log,
            },
        }
        _services_cache = status
        _services_cache_ts = time.time()
        return status

    fast = _find_pids_psutil({
        "bot": r"config\.turtle-p5\.json",
        "monitor": r"monitor_turtle_p5\.py",
    })
    if fast is not None:
        bot_pids = fast["bot"]
        mon_pids = fast["monitor"]
    else:
        bot_pids = _find_pids(r"config\.turtle-p5\.json")
        mon_pids = _find_pids(r"monitor_turtle_p5\.py")
    bot_log = _bot_log_summary()
    mon_log = _monitor_log_summary()
    status = {
        "bot": {
            "name": "P5 模拟交易引擎 (Freqtrade)",
            "running": len(bot_pids) > 0,
            "pids": bot_pids,
            **bot_log,
        },
        "monitor": {
            "name": "163 SMTP 邮件监控守护进程",
            "running": len(mon_pids) > 0,
            "pids": mon_pids,
            **mon_log,
        },
    }
    _services_cache = status
    _services_cache_ts = time.time()
    return status


def get_cached_services_status(max_age_sec: float = 10.0) -> dict[str, Any]:
    if _services_cache is None or (time.time() - _services_cache_ts > max_age_sec):
        return get_services_status()
    return _services_cache


def stop_service(target: str) -> dict[str, Any]:
    if _is_k8s():
        res = _k8s_patch_deployment(target, "stop")
        time.sleep(1.0)
        return {"target": target, **res}
    pattern = r"config\.turtle-p5\.json" if target == "bot" else r"monitor_turtle_p5\.py"
    unit = _systemd_unit_if_managed(target)
    if unit:
        res = _run_systemctl("stop", unit)
        time.sleep(1.0)
        return {"target": target, **res, "remaining_pids": _find_pids(pattern)}

    pids = _find_pids(pattern)
    killed = []
    for pid in pids:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True, timeout=10)
        else:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        killed.append(pid)
    time.sleep(1.0)
    return {"target": target, "killed_pids": killed, "remaining_pids": _find_pids(pattern)}


def start_service(target: str, routine_minutes: int = 30, check_seconds: int = 60) -> dict[str, Any]:
    if _is_k8s():
        res = _k8s_patch_deployment(target, "start")
        time.sleep(1.5)
        return {"target": target, **res}
    pattern = r"config\.turtle-p5\.json" if target == "bot" else r"monitor_turtle_p5\.py"
    unit = _systemd_unit_if_managed(target)
    if unit:
        res = _run_systemctl("start", unit)
        time.sleep(1.5)
        return {"target": target, **res, "pids": _find_pids(pattern)}

    existing = _find_pids(pattern)
    if existing:
        return {"target": target, "status": "already_running", "pids": existing}

    BOT_LOG.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONUTF8="1")
    if target == "bot":
        args = [
            str(PYTHON_EXE), "-m", "freqtrade", "trade",
            "-c", str(BOT_CONFIG),
            "--logfile", str(BOT_LOG),
        ]
    elif target == "monitor":
        args = [
            str(PYTHON_EXE), str(MONITOR_SCRIPT),
            "--check-seconds", str(max(15, check_seconds)),
            "--routine-minutes", str(max(5, routine_minutes)),
        ]
    else:
        raise ValueError(f"Unknown service target: {target}")

    popen_kwargs: dict[str, Any] = {
        "cwd": str(ROOT),
        "env": env,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(args, **popen_kwargs)
    time.sleep(1.5)
    return {"target": target, "status": "started", "spawned_pid": proc.pid, "pids": _find_pids(pattern)}


def restart_service(target: str, routine_minutes: int = 30, check_seconds: int = 60) -> dict[str, Any]:
    if _is_k8s():
        res = _k8s_patch_deployment(target, "restart")
        time.sleep(1.5)
        return {"target": target, **res}
    pattern = r"config\.turtle-p5\.json" if target == "bot" else r"monitor_turtle_p5\.py"
    unit = _systemd_unit_if_managed(target)
    if unit:
        res = _run_systemctl("restart", unit)
        time.sleep(1.5)
        return {"target": target, **res, "pids": _find_pids(pattern)}
    stop_res = stop_service(target)
    start_res = start_service(target, routine_minutes=routine_minutes, check_seconds=check_seconds)
    return {"stopped": stop_res, "started": start_res}


def read_logs(source: str = "bot", limit: int = 200, hide_heartbeat: bool = True, level: str = "ALL", keyword: str = "") -> dict[str, Any]:
    path = BOT_LOG if source == "bot" else MONITOR_LOG
    if not path.exists():
        return {"source": source, "file": str(path), "total_lines": 0, "lines": []}
    raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    filtered = []
    kw = keyword.strip().lower()
    for line in raw_lines:
        if hide_heartbeat and "Bot heartbeat." in line:
            continue
        if level == "ERROR" and (" - ERROR - " not in line and "Traceback" not in line):
            continue
        if level == "WARNING" and (" - WARNING - " not in line and " - ERROR - " not in line and "Traceback" not in line):
            continue
        if level == "TRADE" and not any(k in line for k in ("Short signal", "Long signal", "Order ", "fulfilled", "Exiting", "SMTP_SENT")):
            continue
        if kw and kw not in line.lower():
            continue
        filtered.append(line)
    return {
        "source": source,
        "file": path.name,
        "total_lines": len(raw_lines),
        "matched_lines": len(filtered),
        "lines": filtered[-max(10, min(limit, 1000)):],
    }
