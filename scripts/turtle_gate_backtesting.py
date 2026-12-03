"""使用单一 Gate ETH 永续元数据快照启动原生 Freqtrade 回测。"""

import argparse
import hashlib
import json
import logging
import math
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request, urlopen

PAIR = "ETH/USDT:USDT"
CONTRACT = "ETH_USDT"
SETTLE = "usdt"
GATE_FUTURES = f"https://api.gateio.ws/api/v4/futures/{SETTLE}"
SCHEMA_VERSION = 1
LOG = logging.getLogger(__name__)


def public_sources(contract: str) -> dict[str, str]:
    return {"contract": f"{GATE_FUTURES}/contracts/{contract}",
            "tiers": f"{GATE_FUTURES}/risk_limit_tiers?contract={contract}"}


def snapshot_data(snapshot, expected_contract=CONTRACT):
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("schema_version") != SCHEMA_VERSION
        or snapshot.get("sources") != public_sources(expected_contract)
    ):
        raise ValueError("Gate 元数据快照的版本或来源不匹配")
    contract = snapshot.get("contract")
    tiers = snapshot.get("tiers")
    if not isinstance(contract, dict) or contract.get("name") != expected_contract:
        raise ValueError(f"Gate 元数据快照必须包含 {expected_contract} 合约")
    if not isinstance(tiers, list) or not tiers or any(
        not isinstance(tier, dict) or tier.get("contract", expected_contract) != expected_contract
        for tier in tiers
    ):
        raise ValueError(f"Gate 元数据快照必须包含 {expected_contract} 风险档位")
    return contract, tiers


def download_market(contract):
    sources = public_sources(contract)
    snapshot = {
        "schema_version": SCHEMA_VERSION,
        "sources": sources,
        "retrieved_at_utc": datetime.now(UTC).isoformat(),
    }
    for name, url in sources.items():
        # 启用 Gate 小数张数头，保留支持小数合约的市场实际下单步长。
        request = Request(url, headers={"Accept": "application/json", "X-Gate-Size-Decimal": "1"})
        with urlopen(request, timeout=15) as response:
            snapshot[name] = json.load(response)
    snapshot_data(snapshot, contract)
    return snapshot


def download_metadata(path: Path, contracts=(CONTRACT,)) -> None:
    if path.exists():
        raise FileExistsError(f"Gate 元数据快照已存在：{path}")
    if len(contracts) == 1:
        snapshot = download_market(contracts[0])
    else:
        snapshot = {"schema_version": SCHEMA_VERSION,
                    "markets": {contract: download_market(contract) for contract in contracts}}
    path.parent.mkdir(parents=True, exist_ok=True)
    # 独占创建，以便重复回测继续使用已经固定的原始快照。
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(snapshot, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")
    print(path.resolve())


def validate_config(config, pairs=(PAIR,)) -> None:
    from freqtrade.enums import MarginMode, RunMode, TradingMode

    exchange = config["exchange"]
    if (
        config["runmode"] != RunMode.BACKTEST
        or config.get("dry_run") is not True
        or config["original_config"].get("dry_run") is not True
        or config.get("trading_mode") != TradingMode.FUTURES
        or config.get("margin_mode") != MarginMode.ISOLATED
        or config.get("stake_currency") != "USDT"
        or exchange.get("name") != "gate"
        or exchange.get("pair_whitelist") != list(pairs)
    ):
        raise ValueError(f"Gate 快照只用于 {', '.join(pairs)} 逐仓永续 dry-run 回测")

    pairlists = config.get("pairlists", [])
    if len(pairlists) != 1 or pairlists[0].get("method") != "StaticPairList":
        raise ValueError("Gate 快照回测要求使用一个静态交易对列表")

    credentials = {"key", "apikey", "secret", "password", "uid", "accountid", "walletaddress", "privatekey", "token"}
    for settings in (
        exchange,
        exchange.get("ccxt_config", {}),
        exchange.get("ccxt_sync_config", {}),
        exchange.get("ccxt_async_config", {}),
    ):
        if any(key.lower().replace("_", "") in credentials and value for key, value in settings.items()):
            raise ValueError("Gate 快照回测要求使用空 API 凭据")


def positive(value) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def run_backtest(metadata_path: Path, cli_args: list[str], contracts=(CONTRACT,)) -> None:
    import ccxt
    import ccxt.async_support
    from unittest.mock import patch

    from freqtrade.commands import Arguments
    from freqtrade.commands.optimize_commands import setup_optimize_configuration
    from freqtrade.enums import RunMode
    from freqtrade.exceptions import FreqtradeException
    from freqtrade.exchange.gate import Gate
    from freqtrade.loggers import setup_logging_pre
    from freqtrade.optimize.backtesting import Backtesting
    from freqtrade.system import asyncio_setup, gc_set_threshold, set_mp_start_method

    raw_metadata = metadata_path.read_bytes()
    snapshot = json.loads(raw_metadata)
    if len(contracts) == 1:
        raw_markets = {contracts[0]: snapshot}
    else:
        raw_markets = snapshot.get("markets", {})
        if snapshot.get("schema_version") != SCHEMA_VERSION or set(raw_markets) != set(contracts):
            raise ValueError("Gate 元数据快照与回测合约列表不匹配")
    pairs = tuple(contract.replace("_", "/") + ":USDT" for contract in contracts)
    records = {pair: snapshot_data(raw_markets[contract], contract)
               for pair, contract in zip(pairs, contracts, strict=True)}
    setup_logging_pre()
    asyncio_setup()
    gc_set_threshold()
    set_mp_start_method()
    args = Arguments(["backtesting", *cli_args]).get_parsed_arg()

    async def fetch_markets(client, params=None):
        markets = []
        for pair, (contract, _) in records.items():
            market = client.parse_contract_market(contract, SETTLE)
            if (
                market.get("symbol") != pair
                or not market.get("swap")
                or not market.get("active")
                or not positive(market.get("contractSize"))
                or not positive(market["limits"]["amount"]["min"])
                or not positive(market["precision"]["price"])
            ):
                raise ValueError(f"Gate 快照缺少 {pair} 的合约精度或订单下限")
            markets.append(market)
        return markets

    def fetch_leverage_tiers(client, symbols=None, params=None):
        result = {}
        for pair, (_, tiers) in records.items():
            parsed = client.parse_market_leverage_tiers(tiers, client.market(pair))
            for tier in parsed:
                if (
                    not positive(tier.get("maxNotional"))
                    or tier["maxNotional"] <= tier["minNotional"]
                    or not positive(tier.get("maxLeverage"))
                    or not positive(tier.get("maintenanceMarginRate"))
                    or tier["maintenanceMarginRate"] >= 1
                ):
                    raise ValueError(f"Gate 快照中 {pair} 的风险档位无效")
            result[pair] = parsed
        return result

    try:
        config = setup_optimize_configuration(args, RunMode.BACKTEST)
        validate_config(config, pairs)
        # 单一快照已经包含该市场所需的币种。跳过独立的币种列表请求。
        async_config = config["exchange"].setdefault("ccxt_async_config", {})
        async_config.setdefault("has", {})["fetchCurrencies"] = False
        LOG.info("Gate metadata SHA256 %s", hashlib.sha256(raw_metadata).hexdigest())
        with (
            patch.object(ccxt.async_support.gate, "fetch_markets", fetch_markets),
            patch.object(ccxt.gate, "fetch_leverage_tiers", fetch_leverage_tiers),
        ):
            backtesting = Backtesting(config)
            if type(backtesting.exchange) is not Gate:
                raise ValueError("Gate 快照回测需要 Freqtrade 的原生 Gate 交易所适配器")
            backtesting.start()
    except FreqtradeException as error:
        raise ValueError(str(error)) from error


def main(argv: list[str] | None = None, *, contracts=(CONTRACT,)) -> None:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    if not argv or argv[0] in {"-h", "--help"}:
        parser.epilog = "将 Freqtrade 回测参数放在 --gate-metadata PATH 之后。"
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--gate-metadata", type=Path, metavar="PATH", help="读取固定的公开元数据快照")
    actions.add_argument("--download-metadata", type=Path, metavar="PATH", help="下载公开元数据并写入新文件")
    options = parser.parse_args(argv[:2])
    remaining = argv[2:]
    try:
        if options.download_metadata:
            if remaining:
                parser.error("--download-metadata 只接收输出路径")
            download_metadata(options.download_metadata, contracts)
        else:
            if remaining[:1] == ["backtesting"]:
                remaining = remaining[1:]
            run_backtest(options.gate_metadata, remaining, contracts)
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
