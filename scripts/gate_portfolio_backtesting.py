"""从固定的 Gate 市场快照加载 BTC、ETH、SOL，运行原生 Freqtrade 回测。"""

from turtle_gate_backtesting import main


if __name__ == "__main__":
    main(contracts=("BTC_USDT", "ETH_USDT", "SOL_USDT"))
