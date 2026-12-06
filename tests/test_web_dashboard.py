"""验证量化后台 FastAPI 鉴权、会话轮换、参数安全锁与估值 API。"""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

os.environ["P5_DASHBOARD_SKIP_MARKET_LOOP"] = "1"

import web.app as web_app
from web.auth import AuthManager, COOKIE_NAME, _hash_password
from web.services import config_service, trade_service
from web.services.trade_service import get_portfolio_snapshot


class WebDashboardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp_path = Path(self.tmp.name)
        self.auth_file = tmp_path / "auth.json"
        self.audit_file = tmp_path / "audit.jsonl"
        self.auth_db_file = tmp_path / "auth.sqlite"
        self.auth_db_url = f"sqlite:///{self.auth_db_file.as_posix()}"
        self.cfg_file = tmp_path / "config.turtle-p5.json"
        self.cfg_file.write_text(
            Path(__file__).resolve().parents[1].joinpath("user_data/config.turtle-p5.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"DASHBOARD_ADMIN_USER": "admin", "DASHBOARD_ADMIN_PASS": "StrongPass123!"}):
            self.auth = AuthManager(
                db_url=self.auth_db_url,
                auth_file=self.auth_file,
                audit_file=self.audit_file,
            )

        def _cleanup_auth_engine() -> None:
            eng = trade_service._sa_engines.pop(self.auth_db_url, None)
            if eng is not None:
                eng.dispose()

        self.addCleanup(_cleanup_auth_engine)
        self.enterContext(patch.object(web_app, "auth_manager", self.auth))
        self.enterContext(patch("web.auth.auth_manager", self.auth))
        self.enterContext(patch.object(config_service, "CONFIG_PATH", self.cfg_file))
        self.client = TestClient(web_app.app)

    def test_auth_protects_endpoints_and_password_change_rotates_session(self) -> None:
        # 未登录访问受保护接口必须返回 401
        self.assertEqual(self.client.get("/api/overview").status_code, 401)
        self.assertEqual(self.client.get("/api/config").status_code, 401)

        # 错误密码被拒
        bad = self.client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
        self.assertEqual(bad.status_code, 401)

        # 正确密码登录并种下 HttpOnly Cookie
        ok = self.client.post("/api/auth/login", json={"username": "admin", "password": "StrongPass123!"})
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["authenticated"])
        old_cookie = ok.cookies.get(COOKIE_NAME)
        self.assertTrue(old_cookie)

        # 已登录可以读取配置且 SMTP 密码脱敏
        cfg_res = self.client.get("/api/config")
        self.assertEqual(cfg_res.status_code, 200)
        self.assertNotIn("SMTP_PASS", json.dumps(cfg_res.json()))

        # 修改密码后，旧会话 Token 立即失效，新会话自动生效
        chg = self.client.post(
            "/api/auth/change-password",
            json={"old_password": "StrongPass123!", "new_password": "NewStrongPass456!"},
        )
        self.assertEqual(chg.status_code, 200)
        self.assertIsNone(self.auth.verify_token(old_cookie))
        self.assertEqual(self.client.get("/api/auth/me").json()["authenticated"], True)

        # 退出登录清除会话
        self.client.post("/api/auth/logout")
        self.assertEqual(self.client.get("/api/overview").status_code, 401)

    def test_p5_config_update_validates_bounds_and_enforces_dry_run(self) -> None:
        self.client.post("/api/auth/login", json={"username": "admin", "password": "StrongPass123!"})
        # 非法关系：退出周期大于入场周期
        invalid = self.client.put(
            "/api/config/p5",
            json={
                "channel_entry_period": 60,
                "channel_exit_period": 120,
                "portfolio_cap": 3,
                "risk_fraction": 0.03,
                "max_notional_fraction": 1.2,
                "max_total_notional_fraction": 3.0,
                "research_leverage": 5,
                "compound_wallet": True,
            },
        )
        self.assertEqual(invalid.status_code, 422)

        # 合法更新：写回文件且 dry_run 保持强制 True
        valid = self.client.put(
            "/api/config/p5",
            json={
                "channel_entry_period": 330,
                "channel_exit_period": 60,
                "portfolio_cap": 3,
                "risk_fraction": 0.025,
                "max_notional_fraction": 1.2,
                "max_total_notional_fraction": 3.0,
                "research_leverage": 5,
                "compound_wallet": True,
            },
        )
        self.assertEqual(valid.status_code, 200)
        saved = json.loads(self.cfg_file.read_text(encoding="utf-8"))
        self.assertTrue(saved["dry_run"])
        self.assertAlmostEqual(saved["turtle_p5"]["risk_fraction"], 0.025)

    def test_readonly_sqlite_valuation_computes_short_unrealized_pnl_and_exit_line(self) -> None:
        db_file = Path(self.tmp.name) / "trades.sqlite"
        con = sqlite3.connect(db_file)
        con.execute(
            """CREATE TABLE trades (
                id INTEGER PRIMARY KEY, pair TEXT, is_short INTEGER, is_open INTEGER,
                open_date TEXT, open_rate REAL, close_date TEXT, close_rate REAL,
                amount REAL, stake_amount REAL, leverage REAL, fee_open REAL, fee_close REAL,
                funding_fees REAL, stop_loss REAL, liquidation_price REAL,
                close_profit REAL, close_profit_abs REAL, enter_tag TEXT, exit_reason TEXT
            )"""
        )
        con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY)")
        con.execute(
            "INSERT INTO trades VALUES (1,'BTC/USDT:USDT',1,1,'2026-12-04 08:00:00',50000.0,NULL,NULL,"
            "0.01,100.0,5.0,0.00075,0.00075,0.5,53000.0,59000.0,NULL,NULL,'turtle_short:1:1500',NULL)"
        )
        con.execute("INSERT INTO orders VALUES (1)")
        con.commit()
        con.close()

        market = {
            "BTC/USDT:USDT": {
                "live": 45000.0,
                "mark": 45000.0,
                "exit_period": 60,
                "ch_high_exit": 61000.0,
                "ch_low_exit": 42000.0,
            }
        }
        # 验证通过 SQLAlchemy 通用读取路径（PostgreSQL / SQLite 统一逻辑）也能精确计算浮盈
        from web.services.trade_service import _read_sqlalchemy_rows, _sa_engines

        sa_url = f"sqlite:///{db_file.as_posix()}"
        try:
            rows, order_cnt = _read_sqlalchemy_rows(sa_url)
            self.assertEqual(len(rows), 1)
            self.assertEqual(order_cnt, 1)
            self.assertEqual(rows[0]["pair"], "BTC/USDT:USDT")
        finally:
            eng = _sa_engines.pop(sa_url, None)
            if eng is not None:
                eng.dispose()

        snap = get_portfolio_snapshot(market, db_path=db_file)
        self.assertEqual(snap["open_count"], 1)
        pos = snap["open_positions"][0]
        # 毛浮盈 0.01*(50000-45000)=50, 手续费 0.01*(50000+45000)*0.00075=0.7125, 资金费 +0.5 => 49.7875
        self.assertAlmostEqual(pos["net_unreal_usdt"], 49.79, places=2)
        self.assertEqual(pos["trend_exit_price"], 61000.0)
        self.assertAlmostEqual(snap["estimated_equity"], 1049.79, places=2)

    def test_market_ws_tick_updates_candle_and_fast_valuation(self) -> None:
        from web.services.market_service import MarketCacheService
        from web.services.trade_service import get_fast_portfolio_snapshot

        svc = MarketCacheService()
        svc._snapshots["BTC/USDT:USDT"] = {
            "pair": "BTC/USDT:USDT",
            "symbol": "BTC",
            "live": 50000.0,
            "mark": 50000.0,
            "atr": 1000.0,
            "atr_pct": 2.0,
            "entry_period": 330,
            "exit_period": 60,
            "ch_high_entry": 60000.0,
            "ch_low_entry": 40000.0,
            "ch_high_exit": 55000.0,
            "ch_low_exit": 45000.0,
            "pos_in_entry_pct": 50.0,
            "dist_short_pct": -20.0,
            "dist_long_pct": 20.0,
            "change_24h_pct": -1.5,
        }
        svc._charts["BTC/USDT:USDT"] = {
            "pair": "BTC/USDT:USDT",
            "candles": [{"time": 1700000000, "open": 50000.0, "high": 50100.0, "low": 49900.0, "close": 50000.0}],
        }
        svc._ws_connected = True

        changed = svc._apply_live_price("BTC/USDT:USDT", 48500.0, mark_px=48510.0, event_ms=int(__import__("time").time() * 1000) - 25)
        self.assertTrue(changed)
        bbo_changed = svc._apply_book_ticker("BTC/USDT:USDT", 48499.5, 12.0, 48500.5, 8.0)
        self.assertTrue(bbo_changed)
        snaps = svc.get_snapshots()
        self.assertTrue(snaps["stream"]["gate_ws_connected"])
        self.assertEqual(snaps["stream"]["tick_count"], 2)
        self.assertGreaterEqual(snaps["stream"]["latency_ms"], 1)
        self.assertEqual(snaps["by_pair"]["BTC/USDT:USDT"]["live"], 48500.0)
        self.assertEqual(snaps["by_pair"]["BTC/USDT:USDT"]["bid"], 48499.5)
        self.assertEqual(snaps["by_pair"]["BTC/USDT:USDT"]["ask"], 48500.5)
        self.assertEqual(svc.get_latest_candles()["BTC/USDT:USDT"]["low"], 48500.0)
        self.assertEqual(svc.get_latest_candles()["BTC/USDT:USDT"]["close"], 48500.0)

        # 验证登录态下 /ws/live?mode=sync 握手可立即推送 overview 快照并支持动态切换 mode
        self.client.post("/api/auth/login", json={"username": "admin", "password": "StrongPass123!"})
        with patch.object(web_app, "market_service", svc):
            with self.client.websocket_connect("/ws/live?mode=sync") as ws:
                msg = ws.receive_json()
                self.assertEqual(msg["type"], "overview")
                self.assertIn("latest_candles", msg)
                self.assertIn("stream", msg["data"]["market"])
                self.assertTrue(msg["data"]["market"]["stream"]["gate_ws_connected"])
                ws.send_json({"type": "mode", "mode": "full"})
                ws.send_json({"type": "mode", "mode": "sync"})

        # 确认内存快速重算与完整快照结构一致
        fast = get_fast_portfolio_snapshot(snaps["by_pair"])
        self.assertIn("estimated_equity", fast)
        self.assertIn("open_positions", fast)

    def test_backtest_reports_fallback_and_pvc_override(self) -> None:
        from web.services import backtest_service

        # 默认可通过 user_data/backtest_reports 加载完整 P5 与 7 方案回测报表
        reports = backtest_service.get_backtest_reports()
        self.assertIsNotNone(reports["p5_windows"])
        self.assertIsNotNone(reports["p0_baseline"])
        self.assertEqual(len(reports["proposal_comparison"]), 7)

        # 配置 P5_DATA_DIR 时优先读取共享 PVC 目录中的最新报表
        pvc_dir = Path(self.tmp.name) / "shared"
        p5_override = pvc_dir / "backtest_reports" / backtest_service.P5_REL
        p5_override.parent.mkdir(parents=True, exist_ok=True)
        p5_override.write_text(json.dumps({"marker": "pvc_override"}), encoding="utf-8")
        with patch.dict(os.environ, {"P5_DATA_DIR": str(pvc_dir)}):
            overridden = backtest_service.get_backtest_reports()
            self.assertEqual(overridden["p5_windows"], {"marker": "pvc_override"})

    def test_backtest_runs_db_seed_filter_create_detail_and_delete(self) -> None:
        from web.services import backtest_service, trade_service

        db_file = Path(self.tmp.name) / "bt_runs.sqlite"
        db_url = f"sqlite:///{db_file.as_posix()}"

        def _dispose_test_engine() -> None:
            eng = trade_service._sa_engines.pop(db_url, None)
            if eng is not None:
                eng.dispose()
            backtest_service._schema_initialized.discard(db_url)
            backtest_service._active_run_id = None

        self.addCleanup(_dispose_test_engine)
        self.client.post("/api/auth/login", json={"username": "admin", "password": "StrongPass123!"})

        with patch.dict(os.environ, {"P5_DB_URL": db_url}):
            # 1. 自动建表并幂等导入 7 方案审计基准
            res = self.client.get("/api/backtests/runs")
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertEqual(body["storage_backend"], "sqlite")
            self.assertEqual(body["total"], 7)

            # 2. 按策略和关键词过滤
            p5_only = self.client.get("/api/backtests/runs?strategy=RustTurtlePortfolioP5&keyword=330/60").json()
            self.assertEqual(p5_only["total"], 1)
            seed_id = p5_only["items"][0]["id"]
            self.assertTrue(p5_only["items"][0]["has_charts"])

            # 3. 详情接口返回 JSONB/JSON 参数与月度收益图表数据
            detail = self.client.get(f"/api/backtests/runs/{seed_id}").json()
            self.assertEqual(detail["params"]["channel_entry_period"], 330)
            self.assertGreater(len(detail["detail"]["monthly_closed_pnl"]), 0)

            # 4. 禁止删除系统预置基准
            self.assertEqual(self.client.delete(f"/api/backtests/runs/{seed_id}").status_code, 400)

            # 5. 非法参数（退出 > 入场）返回 422
            bad = self.client.post(
                "/api/backtests/runs",
                json={"name": "bad", "start_date": "20260101", "end_date": "20260601", "channel_entry_period": 50, "channel_exit_period": 80},
            )
            self.assertEqual(bad.status_code, 422)

            # 6. 合法发起新回测（Mock 后台工作线程），写入数据库并可检索和删除
            with patch.object(backtest_service, "_execute_backtest_worker", lambda run_id, req, url: None):
                created = self.client.post(
                    "/api/backtests/runs",
                    json={
                        "name": "P5 280/60 测试",
                        "start_date": "20260101",
                        "end_date": "20260601",
                        "channel_entry_period": 280,
                        "channel_exit_period": 60,
                        "risk_fraction": 0.025,
                        "notes": "unittest",
                    },
                )
            self.assertEqual(created.status_code, 200)
            new_id = created.json()["id"]
            self.assertEqual(created.json()["status"], "running")

            # 模拟回测完成后可正常删除
            backtest_service._update_run_result(
                db_url=db_url,
                run_id=new_id,
                status="completed",
                metrics={"net_return_pct": 88.5, "net_usdt": 885.0, "max_dd_pct": 14.2, "return_dd_ratio": 6.23, "profit_factor": 3.1, "win_rate_pct": 52.0, "trades_count": 12, "peak_positions": 3},
                detail={"monthly_closed_pnl": [{"month": "2026-02", "trades": 3, "net_usdt": 300.0}], "per_pair": []},
                duration_sec=12.5,
            )
            backtest_service._active_run_id = None
            fetched = self.client.get(f"/api/backtests/runs/{new_id}").json()
            self.assertEqual(fetched["status"], "completed")
            self.assertAlmostEqual(fetched["net_return_pct"], 88.5)
            deleted = self.client.delete(f"/api/backtests/runs/{new_id}")
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(self.client.get(f"/api/backtests/runs/{new_id}").status_code, 404)

    def test_legacy_auth_json_migrates_seamlessly_into_db(self) -> None:
        tmp_path = Path(self.tmp.name) / "legacy_mig"
        tmp_path.mkdir(parents=True, exist_ok=True)
        legacy_auth = tmp_path / ".dashboard-auth.json"
        legacy_audit = tmp_path / ".dashboard-audit.jsonl"
        mig_db = tmp_path / "migrated.sqlite"
        mig_url = f"sqlite:///{mig_db.as_posix()}"

        salt = "00112233445566778899aabbccddeeff"
        secret_key = "ab" * 32
        legacy_auth.write_text(
            json.dumps(
                {
                    "username": "legacy_boss",
                    "salt": salt,
                    "password_hash": _hash_password("OldLegacyPass99!", salt),
                    "secret_key": secret_key,
                    "token_version": 3,
                    "updated_at": "2026-12-01T00:00:00+08:00",
                }
            ),
            encoding="utf-8",
        )
        legacy_audit.write_text(
            json.dumps({"time": "2026-12-01 08:00:00", "actor": "legacy_boss", "action": "login", "detail": "ok", "ip": "127.0.0.1"}) + "\n",
            encoding="utf-8",
        )

        def _cleanup_mig() -> None:
            eng = trade_service._sa_engines.pop(mig_url, None)
            if eng is not None:
                eng.dispose()

        self.addCleanup(_cleanup_mig)
        migrated = AuthManager(db_url=mig_url, auth_file=legacy_auth, audit_file=legacy_audit)
        self.assertTrue(migrated.migrated_from_file)
        user = migrated.authenticate("legacy_boss", "OldLegacyPass99!", "127.0.0.1")
        self.assertTrue(user["is_superuser"])
        self.assertEqual(user["token_version"], 3)
        self.assertEqual(migrated._get_secret_key(), secret_key)
        self.assertGreaterEqual(len(migrated.recent_audits(10)), 2)

    def test_user_management_crud_and_rbac_permission_enforcement(self) -> None:
        from starlette.websockets import WebSocketDisconnect

        # 1. 超级管理员登录
        login_res = self.client.post("/api/auth/login", json={"username": "admin", "password": "StrongPass123!"})
        self.assertEqual(login_res.status_code, 200)
        self.assertTrue(login_res.json()["is_superuser"])
        admin_id = login_res.json()["user"]["id"]

        # 2. 获取权限目录与用户列表
        cat_res = self.client.get("/api/permissions")
        self.assertEqual(cat_res.status_code, 200)
        self.assertGreaterEqual(len(cat_res.json()["modules"]), 6)

        list_res = self.client.get("/api/users")
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(list_res.json()["total"], 1)

        # 3. 禁止删除或禁用自己 / 最后一个超管
        self.assertEqual(self.client.delete(f"/api/users/{admin_id}").status_code, 400)
        self.assertEqual(self.client.put(f"/api/users/{admin_id}", json={"is_active": False}).status_code, 400)

        # 4. 创建只读观察员 viewer_u（仅 overview/charts/backtest/logs 查看权限）
        create_viewer = self.client.post(
            "/api/users",
            json={
                "username": "viewer_u",
                "password": "ViewerPass123!",
                "display_name": "只读观察员",
                "role": "viewer",
                "is_superuser": False,
                "is_active": True,
                "notes": "仅看盘",
            },
        )
        self.assertEqual(create_viewer.status_code, 200)
        viewer_id = create_viewer.json()["id"]
        self.assertEqual(create_viewer.json()["role"], "viewer")
        self.assertIn("overview:view", create_viewer.json()["permissions"])
        self.assertNotIn("config:edit", create_viewer.json()["permissions"])

        # 5. 创建仅拥有日志查看权限的受限用户 logs_only（不含 overview:view）
        create_logs_only = self.client.post(
            "/api/users",
            json={
                "username": "logs_only",
                "password": "LogsOnlyPass123!",
                "display_name": "审计值班",
                "role": "custom",
                "is_superuser": False,
                "permissions": ["logs:view"],
                "is_active": True,
            },
        )
        self.assertEqual(create_logs_only.status_code, 200)
        logs_only_id = create_logs_only.json()["id"]

        # 6. 切换为 viewer_u 登录，验证所有无权限接口均返回 403
        viewer_client = TestClient(web_app.app)
        v_login = viewer_client.post("/api/auth/login", json={"username": "viewer_u", "password": "ViewerPass123!"})
        self.assertEqual(v_login.status_code, 200)
        self.assertFalse(v_login.json()["is_superuser"])

        # 有权限：overview / logs / me / change-password
        self.assertEqual(viewer_client.get("/api/overview").status_code, 200)
        self.assertEqual(viewer_client.get("/api/logs").status_code, 200)

        # 无权限：刷新行情、修改参数、启停引擎、测试邮件、查看配置、用户管理、发起回测、删除回测
        self.assertEqual(viewer_client.post("/api/market/refresh").status_code, 403)
        self.assertEqual(viewer_client.get("/api/config").status_code, 403)
        self.assertEqual(
            viewer_client.put(
                "/api/config/p5",
                json={
                    "channel_entry_period": 330,
                    "channel_exit_period": 60,
                    "portfolio_cap": 3,
                    "risk_fraction": 0.03,
                    "max_notional_fraction": 1.2,
                    "max_total_notional_fraction": 3.0,
                    "research_leverage": 5,
                    "compound_wallet": True,
                },
            ).status_code,
            403,
        )
        self.assertEqual(viewer_client.post("/api/services/bot/restart").status_code, 403)
        self.assertEqual(viewer_client.post("/api/monitor/test-email").status_code, 403)
        self.assertEqual(viewer_client.get("/api/users").status_code, 403)
        self.assertEqual(
            viewer_client.post(
                "/api/users",
                json={"username": "hacker1", "password": "Password123!", "role": "super_admin"},
            ).status_code,
            403,
        )
        self.assertEqual(
            viewer_client.post(
                "/api/backtests/runs",
                json={"name": "denied", "start_date": "20260101", "end_date": "20260601"},
            ).status_code,
            403,
        )
        self.assertEqual(viewer_client.delete("/api/backtests/runs/1").status_code, 403)

        # 7. 切换为 logs_only 登录：无 overview:view 时 /api/overview 返回 403，/ws/live 关闭 4403，但 /api/logs 可访问
        logs_client = TestClient(web_app.app)
        self.assertEqual(
            logs_client.post("/api/auth/login", json={"username": "logs_only", "password": "LogsOnlyPass123!"}).status_code,
            200,
        )
        self.assertEqual(logs_client.get("/api/overview").status_code, 403)
        self.assertEqual(logs_client.get("/api/logs").status_code, 200)
        with self.assertRaises(WebSocketDisconnect) as ctx:
            with logs_client.websocket_connect("/ws/live"):
                pass
        self.assertEqual(ctx.exception.code, 4403)

        # 8. 管理员在线为 viewer_u 授予 settings:view（不含 audit:view/config:edit）立即生效
        upd_perm = self.client.put(
            f"/api/users/{viewer_id}/permissions",
            json={"role": "custom", "is_superuser": False, "permissions": ["overview:view", "settings:view"]},
        )
        self.assertEqual(upd_perm.status_code, 200)
        cfg_as_viewer = viewer_client.get("/api/config")
        self.assertEqual(cfg_as_viewer.status_code, 200)
        self.assertEqual(cfg_as_viewer.json()["audits"], [])
        self.assertFalse(cfg_as_viewer.json()["can_view_audits"])

        # 9. 管理员重置 viewer_u 密码后旧会话立即失效，新密码可登录
        rst = self.client.post(f"/api/users/{viewer_id}/reset-password", json={"new_password": "ResetPass789!"})
        self.assertEqual(rst.status_code, 200)
        self.assertEqual(viewer_client.get("/api/overview").status_code, 401)
        self.assertEqual(
            viewer_client.post("/api/auth/login", json={"username": "viewer_u", "password": "ResetPass789!"}).status_code,
            200,
        )

        # 10. 禁用账号后立即失效且禁止登录（403）
        dis = self.client.put(f"/api/users/{viewer_id}", json={"is_active": False})
        self.assertEqual(dis.status_code, 200)
        self.assertEqual(viewer_client.get("/api/overview").status_code, 401)
        relogin = viewer_client.post("/api/auth/login", json={"username": "viewer_u", "password": "ResetPass789!"})
        self.assertEqual(relogin.status_code, 403)

        # 11. 防越权：仅拥有用户管理权限的非超管不能创建超管或授予超出自身范围的权限
        sub_admin_res = self.client.post(
            "/api/users",
            json={
                "username": "user_mgr",
                "password": "UserMgrPass123!",
                "role": "custom",
                "is_superuser": False,
                "permissions": ["users:view", "users:create", "users:edit", "logs:view"],
            },
        )
        self.assertEqual(sub_admin_res.status_code, 200)
        sub_client = TestClient(web_app.app)
        self.assertEqual(
            sub_client.post("/api/auth/login", json={"username": "user_mgr", "password": "UserMgrPass123!"}).status_code,
            200,
        )
        self.assertEqual(
            sub_client.post(
                "/api/users",
                json={"username": "esc_super", "password": "Password123!", "role": "super_admin", "is_superuser": True},
            ).status_code,
            403,
        )
        self.assertEqual(
            sub_client.post(
                "/api/users",
                json={"username": "esc_cfg", "password": "Password123!", "role": "custom", "permissions": ["config:edit"]},
            ).status_code,
            403,
        )
        self.assertEqual(sub_client.put(f"/api/users/{admin_id}", json={"display_name": "hijack"}).status_code, 403)

        # 12. 超级管理员删除测试用户
        self.assertEqual(self.client.delete(f"/api/users/{logs_only_id}").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/users/{viewer_id}").status_code, 200)

    def test_orderbook_endpoints_rbac_and_proxy(self) -> None:
        from unittest.mock import AsyncMock
        from web.services.orderbook_service import normalize_contract

        self.assertEqual(normalize_contract("btc"), "BTC_USDT")
        self.assertEqual(normalize_contract("ETH/USDT:USDT"), "ETH_USDT")
        self.assertEqual(normalize_contract("SOL_USDT"), "SOL_USDT")

        # 未登录访问订单簿接口返回 401
        self.assertEqual(self.client.get("/api/orderbooks/health").status_code, 401)
        self.assertEqual(self.client.get("/api/orderbook/BTC").status_code, 401)

        # 登录后代理调用 Rust 订单簿引擎
        self.client.post("/api/auth/login", json={"username": "admin", "password": "StrongPass123!"})
        fake_snap = {
            "contract": "BTC_USDT",
            "symbol": "BTC",
            "pair": "BTC/USDT:USDT",
            "healthy": True,
            "stale": False,
            "best_bid": 46482.8,
            "best_ask": 46482.9,
            "spread_bps": 0.02,
            "bids": [{"price": 46482.8, "size": 100.0}],
            "asks": [{"price": 46482.9, "size": 120.0}],
            "latency": {"p50_oneway_ms": 3.9, "p99_oneway_ms": 4.6, "last_apply_us": 16},
        }
        fake_slip = {
            "contract": "BTC_USDT",
            "healthy": True,
            "estimate": {"side": "buy", "vwap": 46483.1, "slippage_vs_mid_bps": 0.05},
        }
        with patch.object(web_app, "fetch_orderbook_snapshot", new=AsyncMock(return_value=fake_snap)):
            res = self.client.get("/api/orderbook/BTC?depth=20")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["contract"], "BTC_USDT")
            self.assertLess(res.json()["latency"]["p50_oneway_ms"], 10.0)
        with patch.object(web_app, "fetch_slippage_estimate", new=AsyncMock(return_value=fake_slip)):
            res_s = self.client.get("/api/orderbook/BTC/slippage?side=buy&notional=10000")
            self.assertEqual(res_s.status_code, 200)
            self.assertEqual(res_s.json()["estimate"]["side"], "buy")

    def test_single_session_mutual_kickout_http_ws_and_migration(self) -> None:
        from starlette.websockets import WebSocketDisconnect

        # 1. 设备 A 登录（无历史在线会话）
        client_a = TestClient(web_app.app)
        res_a = client_a.post(
            "/api/auth/login",
            json={"username": "admin", "password": "StrongPass123!"},
            headers={"X-Forwarded-For": "198.51.100.10"},
        )
        self.assertEqual(res_a.status_code, 200)
        self.assertFalse(res_a.json()["kicked_previous"])
        self.assertEqual(client_a.get("/api/overview").status_code, 200)

        # 2. 设备 A 保持 WebSocket 在线期间，设备 B 用同一账号登录 -> 设备 A 立即收到互踢消息并被 4409 断开
        client_b = TestClient(web_app.app)
        with client_a.websocket_connect("/ws/session") as ws_a:
            res_b = client_b.post(
                "/api/auth/login",
                json={"username": "admin", "password": "StrongPass123!"},
                headers={"X-Forwarded-For": "203.0.113.88"},
            )
            self.assertEqual(res_b.status_code, 200)
            self.assertTrue(res_b.json()["kicked_previous"])
            self.assertEqual(res_b.json()["previous_login_ip"], "198.51.100.10")

            kick_msg = ws_a.receive_json()
            self.assertEqual(kick_msg["type"], "session_kicked")
            self.assertEqual(kick_msg["code"], "session_kicked")
            self.assertEqual(kick_msg["kicked_ip"], "203.0.113.88")
            with self.assertRaises(WebSocketDisconnect) as ws_ctx:
                ws_a.receive_text()
            self.assertEqual(ws_ctx.exception.code, 4409)

        # 3. 设备 A 后续 HTTP 接口与 /api/auth/me 均明确返回 session_kicked，WS 重连返回 4409
        ov_a = client_a.get("/api/overview")
        self.assertEqual(ov_a.status_code, 401)
        self.assertEqual(ov_a.json()["code"], "session_kicked")
        self.assertEqual(ov_a.json()["kicked_ip"], "203.0.113.88")

        me_a = client_a.get("/api/auth/me").json()
        self.assertFalse(me_a["authenticated"])
        self.assertEqual(me_a["code"], "session_kicked")
        self.assertEqual(me_a["kicked_ip"], "203.0.113.88")

        with self.assertRaises(WebSocketDisconnect) as reconnect_ctx:
            with client_a.websocket_connect("/ws/live"):
                pass
        self.assertEqual(reconnect_ctx.exception.code, 4409)

        # 4. 已被踢下线的设备 A 调用退出接口，不能误清空设备 B 的活跃会话
        self.assertEqual(client_a.post("/api/auth/logout").status_code, 200)
        self.assertEqual(client_b.get("/api/overview").status_code, 200)
        self.assertTrue(client_b.get("/api/auth/me").json()["authenticated"])

        # 5. 设备 B 主动退出后，即便重放旧 Cookie 也必须失效（session_revoked）
        cookie_b = client_b.cookies.get(COOKIE_NAME)
        self.assertTrue(cookie_b)
        self.assertEqual(client_b.post("/api/auth/logout").status_code, 200)
        replay = TestClient(web_app.app, cookies={COOKIE_NAME: cookie_b})
        replay_res = replay.get("/api/overview")
        self.assertEqual(replay_res.status_code, 401)
        self.assertEqual(replay_res.json()["code"], "session_revoked")

        # 6. 验证缺少 active_session_id 列的既有老数据库能够平滑自动补列升级
        old_db = Path(self.tmp.name) / "old_schema.sqlite"
        con = sqlite3.connect(old_db)
        con.execute(
            """
            CREATE TABLE dashboard_users (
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
                notes TEXT NOT NULL DEFAULT '',
                last_login_at TEXT,
                last_login_ip TEXT,
                created_by TEXT NOT NULL DEFAULT 'system',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        salt = "11223344556677889900aabbccddeeff"
        con.execute(
            "INSERT INTO dashboard_users (username, display_name, role, is_superuser, is_active, "
            "permissions_json, salt, password_hash, token_version, notes, created_by, created_at, updated_at) "
            "VALUES ('old_admin', '老超管', 'super_admin', 1, 1, '[]', ?, ?, 1, '', 'system', '2026-12-01', '2026-12-01')",
            (salt, _hash_password("OldSchemaPass99!", salt)),
        )
        con.commit()
        con.close()

        old_url = f"sqlite:///{old_db.as_posix()}"

        def _cleanup_old() -> None:
            eng = trade_service._sa_engines.pop(old_url, None)
            if eng is not None:
                eng.dispose()

        self.addCleanup(_cleanup_old)
        upgraded = AuthManager(db_url=old_url, auth_file=Path(self.tmp.name) / "none.json")
        u1, sid1, info1 = upgraded.authenticate_login("old_admin", "OldSchemaPass99!", "10.0.0.1")
        self.assertTrue(sid1)
        self.assertFalse(info1["kicked_previous"])
        t1 = upgraded.create_token_for_user(u1, sid1)
        u2, sid2, info2 = upgraded.authenticate_login("old_admin", "OldSchemaPass99!", "10.0.0.2")
        self.assertTrue(info2["kicked_previous"])
        self.assertEqual(upgraded.verify_token_status(t1)["code"], "session_kicked")
        t2 = upgraded.create_token_for_user(u2, sid2)
        self.assertTrue(upgraded.verify_token_status(t2)["valid"])


if __name__ == "__main__":
    unittest.main()
