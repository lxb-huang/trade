"""验证短线波段 V3 多策略独立后台控制台接口（鉴权、RBAC、审计报表、多周期指标、加仓估值与 dry_run 安全锁）。"""

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pandas as pd
from sqlalchemy import text

os.environ["P5_DASHBOARD_SKIP_MARKET_LOOP"] = "1"

import web.app as web_app
from scripts import migrate_short_swing_to_pg
from web.auth import AuthManager
from web.services import short_swing_service, trade_service


ROOT = Path(__file__).resolve().parents[1]


def _write_synthetic_feather_dir(base_dir: Path) -> None:
    """在测试临时目录生成合成三币多周期 Feather 数据，确保 GitHub Actions 无本地历史行情时 100% 通过。"""
    futures_dir = base_dir / "futures"
    futures_dir.mkdir(parents=True, exist_ok=True)
    for sym, base_px in (("BTC", 50000.0), ("ETH", 2500.0), ("SOL", 100.0)):
        for tf, freq, bars in (("30m", "30min", 360), ("5m", "5min", 360), ("15m", "15min", 120), ("1h", "1h", 120)):
            dates = pd.date_range("2026-11-01", periods=bars, freq=freq, tz="UTC")
            opens = [base_px * (1.0 + 0.002 * ((i % 20) - 10) / 10.0 + i * 0.0002) for i in range(bars)]
            closes = [o * (1.001 if i % 3 else 0.9985) for i, o in enumerate(opens)]
            highs = [max(o, c) * 1.003 for o, c in zip(opens, closes)]
            lows = [min(o, c) * 0.997 for o, c in zip(opens, closes)]
            vols = [1000.0 + (i % 50) * 10.0 for i in range(bars)]
            df = pd.DataFrame({
                "date": dates,
                "open": opens,
                "high": highs,
                "low": lows,
                "close": closes,
                "volume": vols,
            })
            df.to_feather(futures_dir / f"{sym}_USDT_USDT-{tf}-futures.feather")


class ShortSwingDashboardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp_path = Path(self.tmp.name)

        self.auth_db_file = tmp_path / "auth.sqlite"
        self.auth_db_url = f"sqlite:///{self.auth_db_file.as_posix()}"
        with patch.dict(os.environ, {"DASHBOARD_ADMIN_USER": "admin", "DASHBOARD_ADMIN_PASS": "StrongPass123!"}):
            self.auth = AuthManager(
                db_url=self.auth_db_url,
                auth_file=tmp_path / "auth.json",
                audit_file=tmp_path / "audit.jsonl",
            )

        def _cleanup_auth_engine() -> None:
            short_swing_service._db_initialized_urls.discard(self.auth_db_url)
            short_swing_service._chart_cache.clear()
            eng = trade_service._sa_engines.pop(self.auth_db_url, None)
            if eng is not None:
                eng.dispose()

        self.addCleanup(_cleanup_auth_engine)

        # 复制全部 5 份短线配置文件到临时目录，并写入合成 Feather 数据（不依赖仓库外行情目录）
        self.tmp_data_dir = tmp_path / "user_data"
        self.tmp_data_dir.mkdir(parents=True, exist_ok=True)
        for meta in short_swing_service.SHORT_SWING_PRESETS.values():
            src = ROOT / "user_data" / meta["config_file"]
            shutil.copy2(src, self.tmp_data_dir / meta["config_file"])

        self.tmp_feather_dir = tmp_path / "gate-short-swing"
        _write_synthetic_feather_dir(self.tmp_feather_dir)

        self.enterContext(patch.object(web_app, "auth_manager", self.auth))
        self.enterContext(patch("web.auth.auth_manager", self.auth))
        self.enterContext(patch.object(short_swing_service, "DATA_DIR", self.tmp_data_dir))
        self.enterContext(patch.object(short_swing_service, "resolve_main_db_url", lambda: self.auth_db_url))
        self.enterContext(
            patch.object(
                short_swing_service,
                "REPORTS_BASE",
                ROOT / "user_data" / "backtest_reports" / "short-swing-backtest",
            )
        )
        self.enterContext(
            patch.object(short_swing_service, "CUSTOM_RUNS_FILE", tmp_path / "custom_runs.json")
        )
        self.enterContext(
            patch.object(short_swing_service, "SHORT_SWING_DATADIR", self.tmp_feather_dir)
        )
        self.client = TestClient(web_app.app)

    def _login(self, username: str = "admin", password: str = "StrongPass123!") -> None:
        res = self.client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(res.status_code, 200)

    def test_auth_and_rbac_for_short_swing_console(self) -> None:
        # 未登录访问受保护接口返回 401
        self.assertEqual(self.client.get("/api/short-swing/overview?preset=v3_5x").status_code, 401)
        self.assertEqual(self.client.get("/api/short-swing/backtests").status_code, 401)

        # 管理员验证权限目录已包含独立的 short_swing 模块与 4 项细粒度权限
        self._login()
        cat = self.client.get("/api/permissions")
        self.assertEqual(cat.status_code, 200)
        ss_mod = next((m for m in cat.json()["modules"] if m["module"] == "short_swing"), None)
        self.assertIsNotNone(ss_mod)
        ss_codes = {p["code"] for p in ss_mod["permissions"]}
        self.assertEqual(
            ss_codes,
            {"short_swing:view", "short_swing:backtest", "short_swing:control", "short_swing:config"},
        )

        # 1. 仅有 P5 权限（不含 short_swing:view）的账号访问短线波段全部接口必须返回 403
        p5_only = self.client.post(
            "/api/users",
            json={
                "username": "p5only",
                "password": "P5OnlyPass123!",
                "display_name": "仅P5观察员",
                "role": "custom",
                "is_superuser": False,
                "permissions": ["overview:view", "charts:view", "backtest:view", "logs:view"],
                "is_active": True,
                "notes": "",
            },
        )
        self.assertEqual(p5_only.status_code, 200)
        p5_client = TestClient(web_app.app)
        self.assertEqual(
            p5_client.post("/api/auth/login", json={"username": "p5only", "password": "P5OnlyPass123!"}).status_code,
            200,
        )
        self.assertEqual(p5_client.get("/api/short-swing/overview?preset=v3_5x").status_code, 403)
        self.assertEqual(p5_client.get("/api/short-swing/chart/BTC?preset=v3_5x").status_code, 403)
        self.assertEqual(p5_client.get("/api/short-swing/backtests").status_code, 403)
        self.assertEqual(p5_client.get("/api/short-swing/config/v3_5x").status_code, 403)
        self.assertEqual(p5_client.get("/api/short-swing/logs/v3_5x").status_code, 403)

        # 2. 授予 short_swing:view 的只读账号可查看全部短线读接口，但写/控/重测接口均返回 403
        created = self.client.post(
            "/api/users",
            json={
                "username": "viewer1",
                "password": "ViewerPass123!",
                "display_name": "短线只读观察员",
                "role": "custom",
                "is_superuser": False,
                "permissions": ["short_swing:view"],
                "is_active": True,
                "notes": "",
            },
        )
        self.assertEqual(created.status_code, 200)

        viewer_client = TestClient(web_app.app)
        login_v = viewer_client.post("/api/auth/login", json={"username": "viewer1", "password": "ViewerPass123!"})
        self.assertEqual(login_v.status_code, 200)

        self.assertEqual(viewer_client.get("/api/short-swing/overview?preset=v3_5x").status_code, 200)
        self.assertEqual(viewer_client.get("/api/short-swing/chart/BTC?preset=v3_5x").status_code, 200)
        self.assertEqual(viewer_client.get("/api/short-swing/backtests").status_code, 200)
        self.assertEqual(viewer_client.get("/api/short-swing/config/v3_5x").status_code, 200)
        self.assertEqual(viewer_client.get("/api/short-swing/logs/v3_5x").status_code, 200)
        self.assertEqual(viewer_client.post("/api/short-swing/services/v3_5x/start").status_code, 403)
        self.assertEqual(
            viewer_client.post(
                "/api/short-swing/backtests/runs",
                json={"name": "forbidden", "base_preset": "v3_5x", "timeframe": "30m", "start_date": "20250101", "end_date": "20261207"},
            ).status_code,
            403,
        )
        self.assertEqual(
            viewer_client.put(
                "/api/short-swing/config/v3_5x",
                json={
                    "timeframe": "30m",
                    "atr_period": 20,
                    "fast_mult": 4.0,
                    "slow_mult": 8.0,
                    "ema_fast_period": 48,
                    "ema_slow_period": 192,
                    "atr_long_period": 80,
                    "min_vol_ratio": 0.8,
                    "stop_atr_multiplier": 4.6,
                    "min_stop_atr_multiplier": 0.8,
                    "use_band_stop": True,
                    "cooldown_candles": 2,
                    "portfolio_cap": 3,
                    "risk_fraction": 0.025,
                    "max_notional_fraction": 2.0,
                    "max_total_notional_fraction": 4.8,
                    "research_leverage": 5.0,
                    "compound_wallet": True,
                    "pyramid_arm_atr": 4.0,
                    "pyramid_max_adds": 1,
                    "pyramid_size_mult": 1.0,
                    "pyramid_max_pair_notional_mult": 1.5,
                    "pyramid_lock_be_offset": 0.002,
                    "max_stop_liq_ratio": 0.6,
                },
            ).status_code,
            403,
        )

        # 3. 授予子权限 short_swing:control 自动补齐父依赖 short_swing:view
        auto_dep = self.client.post(
            "/api/users",
            json={
                "username": "ssop1",
                "password": "SsOpPass123!",
                "display_name": "短线操作员",
                "role": "custom",
                "is_superuser": False,
                "permissions": ["short_swing:control"],
                "is_active": True,
                "notes": "",
            },
        )
        self.assertEqual(auto_dep.status_code, 200)
        self.assertIn("short_swing:view", auto_dep.json()["permissions"])
        self.assertIn("short_swing:control", auto_dep.json()["permissions"])

    def test_overview_backtests_and_multitimeframe_chart(self) -> None:
        self._login()

        # 两个 V3 与一个 V4 预设可在控制台选择。
        ov5 = self.client.get("/api/short-swing/overview?preset=v3_5x")
        self.assertEqual(ov5.status_code, 200)
        data5 = ov5.json()
        self.assertEqual([preset["id"] for preset in data5["presets"]], ["v3_5x", "v3_6x", "v4_5x"])
        self.assertEqual(data5["config"]["short_swing"]["research_leverage"], 5.0)
        self.assertEqual(data5["config"]["short_swing"]["pyramid_max_adds"], 1)
        self.assertGreater(data5["audited"]["full_2021_2026"]["final_balance_usdt"], 1_000_000.0)
        # 验证本地模拟盘账本 / 审计报告 / 行情库盘点数据
        storage = data5["storage"]
        self.assertEqual(len(storage["dryrun_ledgers"]), 3)
        ledger_map = {item["preset_id"]: item for item in storage["dryrun_ledgers"]}
        self.assertIn("trades-short-swing-dryrun.sqlite", ledger_map["v3_5x"]["db_rel_path"])
        self.assertIn("trades-short-swing-v3-6x-dryrun.sqlite", ledger_map["v3_6x"]["db_rel_path"])
        self.assertIn("trades-short-swing-v4-convex-tuned-dryrun.sqlite", ledger_map["v4_5x"]["db_rel_path"])
        self.assertTrue(any(r["id"] == "v3_audit" and r["exists"] for r in storage["audit_reports"]))
        self.assertTrue(any(r["id"] == "v4_audit" and r["exists"] for r in storage["audit_reports"]))
        self.assertTrue(storage["market_data"]["core_ready"])
        self.assertGreaterEqual(storage["market_data"]["file_count"], 12)

        ov6 = self.client.get("/api/short-swing/overview?preset=v3_6x")
        self.assertEqual(ov6.status_code, 200)
        data6 = ov6.json()
        self.assertEqual(data6["config"]["short_swing"]["research_leverage"], 6.0)
        self.assertGreater(data6["audited"]["full_2021_2026"]["final_balance_usdt"], 1_080_000.0)

        v4 = self.client.get("/api/short-swing/config/v4_5x")
        self.assertEqual(v4.status_code, 200)
        cfg = v4.json()
        self.assertEqual(cfg["version"], "V4")
        settings = cfg["short_swing"]
        self.assertEqual(settings["consensus_mode"], 1)
        self.assertEqual(settings["same_dir_risk_decay"], 0.88)
        self.assertTrue(settings["fast_reentry_only"])
        v4_overview = self.client.get("/api/short-swing/overview?preset=v4_5x")
        self.assertEqual(v4_overview.status_code, 200)
        v4_data = v4_overview.json()
        v4_card = next(item for item in v4_data["presets"] if item["id"] == "v4_5x")
        self.assertAlmostEqual(v4_card["audited_full_final_usdt"], 296408.87, places=2)
        self.assertAlmostEqual(v4_card["audited_ex21_multiple"], 59.48, places=2)
        self.assertIsNone(v4_card["audited_oos_return_pct"])
        self.assertEqual(v4_data["audited"]["ex21_2022_2026"]["window_utc"][0], "2022-01-01")
        req = short_swing_service.ShortSwingBacktestRunRequest(name="V4 default", base_preset="v4_5x")
        self.assertEqual(req.pyramid_size_mult, settings["pyramid_size_mult"])
        self.assertEqual(req.pyramid_lock_be_offset, settings["pyramid_lock_be_offset"])
        saved = self.client.put("/api/short-swing/config/v4_5x", json={**settings, "risk_fraction": 0.02})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["config"]["short_swing"], {**settings, "risk_fraction": 0.02})
        self.assertEqual(self.client.get("/api/short-swing/chart/BTC?preset=v4_5x&timeframe=30m").status_code, 200)

        # 回测审计对比表包含 V3/V2/V1 全部归档记录，且每行均可一键重测
        bt = self.client.get("/api/short-swing/backtests")
        self.assertEqual(bt.status_code, 200)
        bt_data = bt.json()
        ids = [item["id"] for item in bt_data["audited"]]
        self.assertIn("v3_5x", ids)
        self.assertIn("v3_6x", ids)
        self.assertIn("v2_balanced", ids)
        v4_audit = next(item for item in bt_data["audited"] if item["id"] == "v4_5x")
        self.assertEqual(v4_audit["full_2021_2026"]["trades"], 935)
        self.assertEqual(v4_audit["full_2021_2026"]["window_utc_exact"][1], "2026-12-08T08:00:00+00:00")
        self.assertAlmostEqual(v4_audit["full_2021_2026_stress"]["final_balance_usdt"], 174130.58, places=2)
        from scripts.run_short_swing_backtest import run_backtest, summarize_short_swing
        self.assertTrue(callable(run_backtest) and callable(summarize_short_swing))
        for item in bt_data["audited"]:
            tpl = item.get("retest_template")
            self.assertIsNotNone(tpl, f"missing retest_template on {item['id']}")
            validated = short_swing_service.ShortSwingBacktestRunRequest(
                name=f"retest {item['id']}",
                start_date="20250101",
                end_date="20261207",
                fee=0.00075,
                starting_balance=1000.0,
                **tpl,
            )
            self.assertEqual(validated.timeframe, item["timeframe"])

        # 多周期 K 线与双层超级趋势指标接口（使用本地 Feather 数据验证 30m 与 5m）
        for tf in ("30m", "5m"):
            ch = self.client.get(f"/api/short-swing/chart/BTC?preset=v3_5x&timeframe={tf}&limit=120")
            self.assertEqual(ch.status_code, 200)
            cd = ch.json()
            self.assertEqual(cd["timeframe"], tf)
            self.assertGreaterEqual(len(cd["candles"]), 100)
            self.assertGreater(len(cd["fast_st"]), 50)
            self.assertGreater(len(cd["slow_st"]), 50)
            self.assertGreater(cd["latest"]["atr"], 0.0)

    def test_config_update_validates_bounds_and_enforces_dry_run(self) -> None:
        self._login()

        # 慢速倍数 < 快速倍数 -> 422 校验失败
        bad = self.client.put(
            "/api/short-swing/config/v3_5x",
            json={
                "timeframe": "30m",
                "atr_period": 20,
                "fast_mult": 8.0,
                "slow_mult": 4.0,
                "ema_fast_period": 48,
                "ema_slow_period": 192,
                "atr_long_period": 80,
                "min_vol_ratio": 0.8,
                "stop_atr_multiplier": 4.6,
                "min_stop_atr_multiplier": 0.8,
                "use_band_stop": True,
                "cooldown_candles": 2,
                "portfolio_cap": 3,
                "risk_fraction": 0.025,
                "max_notional_fraction": 2.0,
                "max_total_notional_fraction": 4.8,
                "research_leverage": 5.0,
                "compound_wallet": True,
                "pyramid_arm_atr": 4.0,
                "pyramid_max_adds": 1,
                "pyramid_size_mult": 1.0,
                "pyramid_max_pair_notional_mult": 1.5,
                "pyramid_lock_be_offset": 0.002,
                "max_stop_liq_ratio": 0.6,
            },
        )
        self.assertEqual(bad.status_code, 422)

        # 合法修改保存成功，且强行保持 dry_run=true 和 strategy=RustShortSwing
        ok = self.client.put(
            "/api/short-swing/config/v3_5x",
            json={
                "timeframe": "30m",
                "atr_period": 20,
                "fast_mult": 4.0,
                "slow_mult": 8.0,
                "ema_fast_period": 48,
                "ema_slow_period": 192,
                "atr_long_period": 80,
                "min_vol_ratio": 0.85,
                "stop_atr_multiplier": 4.6,
                "min_stop_atr_multiplier": 0.8,
                "use_band_stop": True,
                "cooldown_candles": 2,
                "portfolio_cap": 3,
                "risk_fraction": 0.02,
                "max_notional_fraction": 2.0,
                "max_total_notional_fraction": 4.8,
                "research_leverage": 5.0,
                "compound_wallet": True,
                "pyramid_arm_atr": 4.5,
                "pyramid_max_adds": 1,
                "pyramid_size_mult": 0.75,
                "pyramid_max_pair_notional_mult": 1.5,
                "pyramid_lock_be_offset": 0.002,
                "max_stop_liq_ratio": 0.6,
            },
        )
        self.assertEqual(ok.status_code, 200)
        saved = json.loads((self.tmp_data_dir / "config.short-swing.json").read_text(encoding="utf-8"))
        self.assertTrue(saved["dry_run"])
        self.assertEqual(saved["strategy"], "RustShortSwing")
        self.assertAlmostEqual(saved["short_swing"]["pyramid_arm_atr"], 4.5)
        self.assertAlmostEqual(saved["short_swing"]["min_vol_ratio"], 0.85)

    def test_readonly_sqlite_valuation_detects_v3_pyramid_and_be_lock(self) -> None:
        # 构造含 2 笔已成交多头加仓单与保本止损锁的模拟盘 SQLite 库
        db_file = self.tmp_data_dir / "trades-short-swing-dryrun.sqlite"
        con = sqlite3.connect(db_file)
        con.execute(
            """
            CREATE TABLE trades (
                id INTEGER PRIMARY KEY,
                pair TEXT,
                is_open INTEGER,
                is_short INTEGER,
                open_date TEXT,
                close_date TEXT,
                open_rate REAL,
                close_rate REAL,
                amount REAL,
                stake_amount REAL,
                leverage REAL,
                fee_open REAL,
                fee_close REAL,
                funding_fees REAL,
                stop_loss REAL,
                liquidation_price REAL,
                close_profit REAL,
                close_profit_abs REAL,
                exit_reason TEXT,
                enter_tag TEXT
            )
            """
        )
        con.execute(
            """
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY,
                ft_trade_id INTEGER,
                ft_order_side TEXT,
                status TEXT,
                filled REAL,
                average REAL,
                price REAL
            )
            """
        )
        con.execute(
            """
            INSERT INTO trades VALUES (
                1, 'BTC/USDT:USDT', 1, 0, '2026-12-08 00:00:00', NULL,
                102000.0, NULL, 0.02, 408.0, 5.0, 0.00075, 0.00075, 0.0,
                102204.0, 82000.0, NULL, NULL, NULL,
                'swing_long:1796600000:500.0:99000.0'
            )
            """
        )
        con.execute("INSERT INTO orders VALUES (1, 1, 'buy', 'closed', 0.01, 100000.0, 100000.0)")
        con.execute("INSERT INTO orders VALUES (2, 1, 'buy', 'closed', 0.01, 104000.0, 104000.0)")
        con.commit()
        con.close()

        # 更新临时配置指向该 SQLite
        cfg_path = self.tmp_data_dir / "config.short-swing.json"
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        raw["db_url"] = f"sqlite:///{db_file.as_posix()}"
        cfg_path.write_text(json.dumps(raw), encoding="utf-8")

        port = short_swing_service.get_short_swing_portfolio(
            "v3_5x",
            {"BTC/USDT:USDT": {"live": 106000.0, "mark": 106000.0}},
        )
        self.assertEqual(port["open_count"], 1)
        pos = port["open_positions"][0]
        self.assertTrue(pos["is_pyramided"])
        self.assertEqual(pos["entry_count"], 2)
        self.assertTrue(pos["be_locked"])
        self.assertGreater(pos["net_unreal_usdt"], 70.0)

    def test_postgres_schema_urls_db_persistence_and_migration_script(self) -> None:
        # 1. PostgreSQL 独立 Schema 连接串构造（psycopg v3 与 psycopg2 均兼容，不附带 public 防串仓）
        base_v3 = "postgresql+psycopg://p5user:secret@postgres:5432/lxb_trade"
        u_6x = short_swing_service.build_preset_pg_url(base_v3, "ss_v3_6x")
        self.assertIn("options=-csearch_path%3Dss_v3_6x", u_6x)
        self.assertNotIn("public", u_6x)
        self.assertEqual(short_swing_service.extract_db_name(base_v3), "lxb_trade")

        base_with_opts = "postgresql+psycopg2://p5user:secret@10.0.0.1:5432/lxb_trade?sslmode=require&options=-csearch_path%3Dpublic"
        u_5x = short_swing_service.build_preset_pg_url(base_with_opts, "ss_v3_5x")
        self.assertIn("sslmode=require", u_5x)
        self.assertIn("options=-csearch_path%3Dss_v3_5x", u_5x)
        self.assertNotIn("search_path%3Dpublic", u_5x)

        with self.assertRaises(ValueError):
            short_swing_service.build_preset_pg_url(base_v3, "public")

        # 2. 验证 short_swing_backtest_runs 与 short_swing_configs 落库与增删
        eng, _ = short_swing_service._ensure_short_swing_db_ready(self.auth_db_url)
        with eng.connect() as conn:
            seed_cnt = conn.execute(
                text("SELECT COUNT(*) FROM short_swing_backtest_runs WHERE run_type = 'seed_audit'")
            ).scalar()
            cfg_cnt = conn.execute(text("SELECT COUNT(*) FROM short_swing_configs")).scalar()
        self.assertGreaterEqual(int(seed_cnt or 0), 5)
        self.assertEqual(int(cfg_cnt or 0), 3)

        short_swing_service._insert_custom_run_db({
            "id": "deadbeef",
            "name": "测试在线重测",
            "base_preset": "v3_5x",
            "timeframe": "30m",
            "timerange": "20250101-20261207",
            "fee": 0.00075,
            "starting_balance": 1000.0,
            "params": {"research_leverage": 5.0, "pyramid_max_adds": 1},
            "status": "running",
            "created_by": "admin",
            "created_at": "2026-12-08T00:00:00+00:00",
        })
        short_swing_service._update_custom_run_db(
            run_id="deadbeef",
            status="completed",
            elapsed_sec=12.3,
            finished_at="2026-12-08T00:00:12+00:00",
            summary={"net_return_pct": 293.71, "final_balance_usdt": 3937.09, "relative_drawdown_pct": 63.6, "calmar_ratio": 1.62, "profit_factor": 1.24, "trades": 408},
        )
        self._login()
        bt = self.client.get("/api/short-swing/backtests").json()
        self.assertTrue(any(r["id"] == "deadbeef" and r["status"] == "completed" for r in bt["custom_runs"]))
        deleted = self.client.delete("/api/short-swing/backtests/runs/deadbeef")
        self.assertEqual(deleted.status_code, 200)

        # 3. 验证迁移脚本 dry-run 与 SQL 注释脚本存在性
        dry = migrate_short_swing_to_pg.run_migration(
            db_url=base_v3,
            data_dir=self.tmp_data_dir,
            dry_run=True,
        )
        self.assertEqual(dry["target_backend"], "postgresql")
        self.assertEqual(dry["database_name"], "lxb_trade")
        self.assertEqual(dry["seeded_configs"], 3)
        self.assertTrue((ROOT / "deploy" / "sql" / "add_short_swing_pg_comments.sql").exists())

    def test_desired_running_persistence_k8s_control_and_orderbook_5ms_interval(self) -> None:
        from unittest import mock
        from web.services import orderbook_service

        # 1. 验证订单簿 5ms 与 0ms（零节流）不再被截断到 20ms
        u_default = orderbook_service.build_upstream_ws_url("BTC", depth=20)
        self.assertIn("interval_ms=5", u_default)
        u_zero = orderbook_service.build_upstream_ws_url("ETH", depth=20, interval_ms=0)
        self.assertIn("interval_ms=0", u_zero)

        # 2. 验证旧版无 desired_running 列的库能幂等自动补列
        legacy_db = self.tmp_data_dir / "legacy_ss.sqlite"
        con = sqlite3.connect(legacy_db)
        con.execute(
            """
            CREATE TABLE short_swing_configs (
                preset_id VARCHAR(32) PRIMARY KEY,
                name VARCHAR(120) NOT NULL,
                version VARCHAR(16) NOT NULL,
                config_file VARCHAR(120) NOT NULL,
                pg_schema VARCHAR(48) NOT NULL,
                timeframe VARCHAR(16) NOT NULL,
                leverage DOUBLE PRECISION NOT NULL,
                dry_run BOOLEAN NOT NULL DEFAULT TRUE,
                config_json TEXT NOT NULL,
                updated_by VARCHAR(64) NOT NULL DEFAULT 'system',
                updated_at VARCHAR(64) NOT NULL
            )
            """
        )
        con.commit()
        con.close()
        legacy_url = f"sqlite:///{legacy_db.as_posix()}"
        short_swing_service._db_initialized_urls.discard(legacy_url)
        eng, _ = short_swing_service._ensure_short_swing_db_ready(legacy_url)
        try:
            with eng.connect() as conn:
                cols = {str(r[1]) for r in conn.execute(text("PRAGMA table_info(short_swing_configs)")).fetchall()}
            self.assertIn("desired_running", cols)
        finally:
            eng.dispose()
            short_swing_service.trade_service._sa_engines.pop(legacy_url, None)
            short_swing_service._db_initialized_urls.discard(legacy_url)

        # 3. 验证 desired_running 持久化与自动恢复（跳过已运行、仅拉起未运行档位）
        short_swing_service._set_desired_running("v3_5x", True)
        short_swing_service._set_desired_running("v3_6x", True)
        short_swing_service._set_desired_running("v3_6x", False)
        self.assertEqual(short_swing_service._list_desired_running_presets(), ["v3_5x"])

        # P5_DASHBOARD_SKIP_MARKET_LOOP=1 时跳过自动恢复
        self.assertEqual(short_swing_service.restore_short_swing_desired_services(), [])

        started: list[tuple[str, str]] = []
        with (
            mock.patch.dict(os.environ, {"P5_DASHBOARD_SKIP_MARKET_LOOP": "0"}),
            mock.patch.object(
                short_swing_service,
                "get_short_swing_service_status",
                side_effect=lambda pid, force=False: {"preset_id": pid, "running": False, "pids": []},
            ),
            mock.patch.object(
                short_swing_service,
                "control_short_swing_service",
                side_effect=lambda pid, action: started.append((pid, action)) or {"action": action},
            ),
        ):
            restored = short_swing_service.restore_short_swing_desired_services()
        self.assertEqual(restored, ["v3_5x"])
        self.assertEqual(started, [("v3_5x", "start")])

        # 4. 验证 K8s 独立 Deployment 模式下启停操作直接 Patch Deployment 而非本地子进程
        with (
            mock.patch.object(short_swing_service.process_service, "_is_k8s", return_value=True),
            mock.patch.object(short_swing_service, "_k8s_deployment_exists", return_value=True),
            mock.patch.object(short_swing_service, "_kill_local_preset_pids", return_value=[]),
            mock.patch.object(
                short_swing_service,
                "_k8s_patch_ss_deployment",
                return_value={"mode": "k8s", "deployment": "ss-v3-5x-bot", "action": "start", "ok": True, "status_code": 200},
            ) as patch_mock,
            mock.patch.object(
                short_swing_service,
                "_k8s_list_all_ss_pods",
                return_value={"ss-v3-5x-bot": ["ss-v3-5x-bot-abc123"], "ss-v3-6x-bot": []},
            ),
            mock.patch.object(short_swing_service.time, "sleep", return_value=None),
        ):
            res = short_swing_service.control_short_swing_service("v3_5x", "start")
        self.assertEqual(res["mode"], "k8s")
        self.assertEqual(res["deployment"], "ss-v3-5x-bot")
        self.assertTrue(res["status"]["running"])
        self.assertEqual(res["status"]["pids"], ["ss-v3-5x-bot-abc123"])
        patch_mock.assert_called_once_with("ss-v3-5x-bot", "start")
        self.assertEqual(short_swing_service._list_desired_running_presets(), ["v3_5x"])

        # 验证 K8s Manifest 文件存在且包含两个独立 V3 Deployment
        manifest = (ROOT / "deploy" / "k8s" / "08-ss-v3-bots.yaml").read_text(encoding="utf-8")
        self.assertIn("name: ss-v3-5x-bot", manifest)
        self.assertIn("name: ss-v3-6x-bot", manifest)
        self.assertIn("# SS_V3_5X_REPLICAS", manifest)
        self.assertIn("# SS_V3_6X_REPLICAS", manifest)


if __name__ == "__main__":
    unittest.main()
