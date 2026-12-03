"""Checks for UTC coverage and freezing an independently selected candidate."""

import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import run_turtle_search as search


class TurtleSearchTest(unittest.TestCase):
    def test_freezes_development_winner_before_holdout_and_uses_fixed_scenarios(self):
        self.check_frozen_workflow(calendar=False)

    def test_calendar_grid_replays_only_its_winner_on_both_holdouts(self):
        self.check_frozen_workflow(calendar=True)

    def check_frozen_workflow(self, calendar):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config.json"
            config.write_text(json.dumps({
                "strategy": search.BASE_STRATEGY, "dry_run": True, "trading_mode": "futures",
                "margin_mode": "isolated", "timeframe": "4h", "dataformat_ohlcv": "feather",
                "dry_run_wallet": 1000, "max_open_trades": 1, "stake_currency": "USDT",
                "exchange": {"name": "gate", "pair_whitelist": [search.PAIR]},
            }), encoding="utf-8")
            source = root / "strategies" / f"{search.BASE_STRATEGY}.py"
            source.parent.mkdir()
            source.write_text(f"class {search.BASE_STRATEGY}:\n    pass\n", encoding="utf-8")
            source.with_name("RustTrend.py").write_text("# test helper\n", encoding="utf-8")
            library = root / "rust-quant"
            library.write_bytes(b"test library identity")
            output = root / "result"
            grid = search.CALENDAR_CANDIDATES if calendar else search.CANDIDATES
            winner = grid[-3]
            seen = []

            def execute(config, datadir, variants, path, candidates, labels, fee, env, gate_metadata):
                seen.append((len(candidates), labels, fee))
                if labels != search.DEVELOPMENT:
                    frozen = json.loads((output / "frozen_candidate.json").read_text(encoding="utf-8"))
                    self.assertEqual(frozen["name"], winner.name)
                    self.assertEqual(candidates, (winner,))
                return path

            def evaluate(report, candidates, labels, fee, wallet):
                return [
                    {
                        "name": candidate.name,
                        "net_return_pct": 15.0 if labels == search.DEVELOPMENT and candidate == winner else -2.0,
                        "net_usdt": -20,
                        "trades": 25,
                        "profit_factor": 0.95,
                        "relative_drawdown_pct": 3.0,
                        "final_balance_usdt": 980,
                        "realized_margin_min_usdt": 100.05,
                        "realized_margin_max_usdt": 100.15,
                    }
                    for candidate in candidates
                ]

            with (
                patch.dict("os.environ", {"RUST_QUANT_LIB": str(library)}),
                patch.object(search, "audit_history", return_value=[]),
                patch.object(search, "run_backtest", side_effect=execute),
                patch.object(search, "evaluate", side_effect=evaluate),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                search.run(argparse.Namespace(
                    config=config, datadir=root, output=output, stress=True, gate_metadata=None,
                    calendar_channels=calendar,
                ))
            count = 72 if calendar else 36
            self.assertEqual(len({candidate.name for candidate in grid}), count)
            expected = [
                (count, search.DEVELOPMENT, 0.00075),
                (1, search.HOLDOUT, 0.00075),
                (1, search.HOLDOUT, 0.001),
            ]
            if calendar:
                expected.extend([
                    (1, search.EARLIER_HOLDOUT, 0.00075),
                    (1, search.EARLIER_HOLDOUT, 0.001),
                ])
                module = (output / "strategies" / "TurtleSearchVariants.py").read_text(encoding="utf-8")
                self.assertEqual(module.count("startup_candle_count = 360"), count)
            self.assertEqual(seen, expected)
            result = json.loads((output / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(result["development_winner"]["name"], winner.name)
            self.assertEqual(result["holdout"]["net_return_pct"], -2.0)

    def test_rejects_wrong_wallet_pnl_or_trades_crossing_holdout(self):
        start, end = search.utc_window(search.HOLDOUT)
        start_ms = int(start.timestamp() * 1000)
        end_ms = int(end.timestamp() * 1000)
        candidate = search.CANDIDATES[0]
        trade = {
            "pair": search.PAIR, "is_open": False, "is_short": False, "exit_reason": "exit_signal",
            "open_timestamp": start_ms + 14_400_000, "close_timestamp": start_ms + 28_800_000,
            "leverage": 1, "stake_amount": 100.5, "max_stake_amount": 100.5,
            "amount": 0.067, "open_rate": 1500, "fee_open": search.FEE, "fee_close": search.FEE,
            "profit_abs": 10.0, "funding_fees": -0.002,
        }
        stats = {
            "strategy_name": candidate.name, "backtest_start_ts": start_ms,
            "backtest_end_ts": end_ms - 14_400_000, "pairlist": [search.PAIR],
            "timeframe": "4h", "timeframe_detail": "1h", "trading_mode": "futures",
            "margin_mode": "isolated", "stake_currency": "USDT", "starting_balance": 1000,
            "trades": [trade], "total_trades": 1, "final_balance": 1010,
            "profit_total_abs": 10.0, "profit_total": 0.01, "max_relative_drawdown": 0.01,
            "wallet_stats": {"max_relative_drawdown": 0.02}, "profit_factor": 0.0, "winrate": 1.0,
        }
        result = search.summarize(stats, candidate, search.HOLDOUT, search.FEE, 1000)
        self.assertEqual(result["relative_drawdown_pct"], 2.0)
        self.assertEqual(result["net_return_pct"], 1.0)
        self.assertEqual(result["realized_margin_min_usdt"], 100.5)
        with self.assertRaisesRegex(ValueError, "outside"):
            search.realized_margin(
                {**trade, "stake_amount": 99.0, "max_stake_amount": 99.0, "amount": 0.066},
                candidate, 1000,
            )
        with self.assertRaisesRegex(ValueError, "final balance"):
            search.summarize({**stats, "final_balance": 1020}, candidate, search.HOLDOUT, search.FEE, 1000)
        trade["close_timestamp"] = end_ms
        with self.assertRaisesRegex(ValueError, "unexpected window"):
            search.summarize(stats, candidate, search.HOLDOUT, search.FEE, 1000)


if __name__ == "__main__":
    unittest.main()
