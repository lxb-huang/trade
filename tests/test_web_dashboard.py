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
from web.auth import AuthManager, COOKIE_NAME
from web.services import config_service
from web.services.trade_service import get_portfolio_snapshot


class WebDashboardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp_path = Path(self.tmp.name)
        self.auth_file = tmp_path / "auth.json"
        self.audit_file = tmp_path / "audit.jsonl"
        self.cfg_file = tmp_path / "config.turtle-p5.json"
        self.cfg_file.write_text(
            Path(__file__).resolve().parents[1].joinpath("user_data/config.turtle-p5.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"DASHBOARD_ADMIN_USER": "admin", "DASHBOARD_ADMIN_PASS": "StrongPass123!"}):
            self.auth = AuthManager(auth_file=self.auth_file, audit_file=self.audit_file)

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

        # 验证登录态下 /ws/live 握手可立即推送 overview 快照
        self.client.post("/api/auth/login", json={"username": "admin", "password": "StrongPass123!"})
        with patch.object(web_app, "market_service", svc):
            with self.client.websocket_connect("/ws/live") as ws:
                msg = ws.receive_json()
                self.assertEqual(msg["type"], "overview")
                self.assertIn("stream", msg["data"]["market"])
                self.assertTrue(msg["data"]["market"]["stream"]["gate_ws_connected"])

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


if __name__ == "__main__":
    unittest.main()
