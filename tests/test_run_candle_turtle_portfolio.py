"""Regression checks for frozen portfolio selection and exact multi-position accounting."""

import argparse
import contextlib
import io
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from scripts import run_candle_turtle_portfolio as portfolio


class RunCandleTurtlePortfolioTest(unittest.TestCase):
    def test_selects_confirmed_development_winner_before_both_holdouts(self):
        structure = portfolio.STRUCTURES[0]
        chosen = portfolio.sizing_grid(structure)[-1]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "config.json"
            config.write_text(json.dumps({
                "strategy": portfolio.BASE, "dry_run": True, "trading_mode": "futures",
                "margin_mode": "isolated", "timeframe": "4h", "dataformat_ohlcv": "feather",
                "dry_run_wallet": 1000, "max_open_trades": 3, "stake_currency": "USDT",
                "exchange": {"name": "gate", "pair_whitelist": list(portfolio.PAIRS)},
            }), encoding="utf-8")
            source = root / "strategies"
            source.mkdir()
            (source / f"{portfolio.BASE}.py").write_text(f"class {portfolio.BASE}:\n    pass\n", encoding="utf-8")
            for filename in portfolio.DEPENDENCIES:
                (source / filename).write_text("# test only\n", encoding="utf-8")
            library = root / "test-rust-quant"
            library.write_text("test only", encoding="utf-8")
            output = root / "result"
            phases = []

            def execute(config, datadir, variants, directory, candidates, labels, fee, env, metadata, wallet, lots, evidence):
                phases.append((directory.name, len(candidates), labels, fee))
                if labels == portfolio.HOLDOUT:
                    settled = json.loads((output / "frozen_candidate.json").read_text(encoding="utf-8"))
                    self.assertEqual(settled["name"], chosen.name)
                    self.assertEqual(candidates, (chosen,))
                rows = []
                for c in candidates:
                    if labels == portfolio.HOLDOUT:
                        net = -3.0
                    elif c.confirmation_mode == 0:
                        net = 20.0  # The comparison is deliberately higher than any eligible candidate.
                    elif c == chosen:
                        net = 10.0
                    elif c == structure:
                        net = 4.0
                    else:
                        net = -10.0
                    rows.append({
                        "name": c.name, **portfolio.asdict(c), "net_usdt": net, "net_return_pct": net / 10,
                        "trades": 4, "profit_factor": 1.1, "relative_drawdown_pct": 2.0, "forced_exits": 0,
                        "peak_positions": 2, "second_entries": 1, "third_entries": 0,
                    })
                return rows

            with (
                patch.dict("os.environ", {"RUST_QUANT_LIB": str(library)}),
                patch.object(portfolio, "audit_history", return_value=[]),
                patch.object(portfolio, "market_evidence", return_value={}),
                patch.object(portfolio, "run_phase", side_effect=execute),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                portfolio.run(argparse.Namespace(config=config, datadir=root, output=output, gate_metadata=None))
            self.assertEqual(phases, [
                ("development_structures", 15, portfolio.DEVELOPMENT, 0.00075),
                ("development_sizing", 11, portfolio.DEVELOPMENT, 0.00075),
                ("holdout", 1, portfolio.HOLDOUT, 0.00075),
                ("holdout_stress", 1, portfolio.HOLDOUT, 0.001),
            ])
            summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["development_winner"]["name"], chosen.name)
            self.assertEqual(summary["development_best_unconfirmed"]["net_usdt"], 20)
            self.assertEqual(summary["holdout"]["net_usdt"], -3)

    def test_counts_simultaneous_strong_positions_and_rejects_weak_occupancy(self):
        base = 1_800_000_000_000
        hour = 3_600_000
        def trade(pair, entry, exit, marker="strong"):
            enter_ms = base + entry * hour
            return {
                "pair": pair, "open_timestamp": enter_ms, "close_timestamp": base + exit * hour,
                "is_short": False, "enter_tag": f"turtle_long:{(enter_ms - portfolio.PARENT_MS) // 1000}:42:{marker}",
            }
        btc, eth, sol = portfolio.PAIRS
        trades = [trade(btc, 0, 10), trade(eth, 4, 12), trade(sol, 4, 8)]
        checked = portfolio.audit_concurrency(trades, 3)
        self.assertEqual(checked["peak_positions"], 3)
        self.assertEqual(checked["second_entries"], 1)
        self.assertEqual(checked["third_entries"], 1)
        self.assertEqual(checked["hours_at_least_two"], 6)
        self.assertEqual(checked["hours_at_least_three"], 4)
        with self.assertRaisesRegex(ValueError, "cap breached"):
            portfolio.audit_concurrency(trades, 2)
        with self.assertRaisesRegex(ValueError, "strong"):
            portfolio.audit_concurrency([trade(btc, 0, 10, "normal"), trade(eth, 4, 12)], 3)
        with self.assertRaisesRegex(ValueError, "same-pair"):
            portfolio.audit_concurrency([trade(btc, 0, 10), trade(btc, 4, 12)], 3)
        state = portfolio.audit_concurrency([trade(btc, 0, 4, "normal"), trade(eth, 4, 12, "normal")], 3)
        self.assertEqual(state["peak_positions"], 1)

    def test_checks_decimal_lot_even_if_wrong_size_matches_nominal_margin_range(self):
        pair = portfolio.PAIRS[1]
        candidate = portfolio.Candidate(55, 20, 1, 2, 0.10, 1)
        lots = {pair: Decimal("0.001")}
        trade = {
            "pair": pair, "amount": 0.067, "open_rate": 1500.0, "leverage": 1,
            "stake_amount": 100.5, "max_stake_amount": 100.5,
        }
        portfolio.check_margin(trade, candidate, 1000, lots)
        with self.assertRaisesRegex(ValueError, "lot rounding"):
            portfolio.check_margin(
                {**trade, "amount": 0.068, "stake_amount": 102.0, "max_stake_amount": 102.0},
                candidate, 1000, lots,
            )

    def test_profit_factor_is_null_when_native_zero_means_no_losses(self):
        factor, wins, losses = portfolio.profit_factor([{"profit_abs": 4.0}], 0.0)
        self.assertIsNone(factor)
        self.assertEqual((wins, losses), (1, 0))
        self.assertEqual(portfolio.profit_factor([{"profit_abs": -4.0}], 0.0), (0.0, 0, 1))
        with self.assertRaisesRegex(ValueError, "profit factor"):
            portfolio.profit_factor([{"profit_abs": 10.0}, {"profit_abs": -5.0}], 0.0)

    def test_force_exit_keeps_native_fill_and_reprices_only_window_end_sensitivity(self):
        end = 1_800_000_000_000
        opened, closed = end - 2 * portfolio.PARENT_MS, end - portfolio.PARENT_MS
        labels = portfolio.HOLDOUT
        trade = {
            "pair": portfolio.PAIRS[2], "open_timestamp": opened, "close_timestamp": closed,
            "is_short": True, "amount": 12.5, "open_rate": 90.0, "close_rate": 70.3,
            "fee_close": 0.001,
            "orders": [
                {"order_filled_timestamp": opened, "ft_is_entry": True,
                 "ft_order_side": "sell", "safe_price": 90.0, "amount": 12.5},
                {"order_filled_timestamp": closed, "ft_is_entry": False,
                 "ft_order_side": "buy", "safe_price": 70.3, "amount": 12.5},
            ],
        }
        evidence = portfolio.MarketEvidence(
            (opened, end - portfolio.HOUR_MS, end), (0.01, 0.02, 999.0),
            {labels: portfolio.WindowEnd(70.3, 72.52, 72.51)},
        )
        portfolio.audit_fills(trade)
        funding = evidence.funding(trade, closed)
        self.assertEqual(funding, 0.125)
        result = portfolio.forced_exit_sensitivity(trade, evidence, labels, end, funding)
        self.assertAlmostEqual(result["trade_price_net_delta_usdt"], -27.52775)
        self.assertEqual(trade["close_rate"], 70.3)
        with self.assertRaisesRegex(ValueError, "entry and exit fills"):
            portfolio.audit_fills({**trade, "close_timestamp": closed + portfolio.HOUR_MS})
        with self.assertRaisesRegex(ValueError, "last 4h"):
            portfolio.forced_exit_sensitivity(
                {**trade, "close_rate": 72.52}, evidence, labels, end, funding,
            )


if __name__ == "__main__":
    unittest.main()
