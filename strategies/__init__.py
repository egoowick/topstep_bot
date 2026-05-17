"""
Available strategies:
- APlusStrategy : Liquidity sweep → FVG → Displacement (A+ Buy Setup)
- Add new strategies here by importing them and adding to STRATEGIES dict
"""

from strategies.aplus_strategy import APlusStrategy

STRATEGIES = {
    "aplus": APlusStrategy,
    # "sma_crossover": SMACrossoverStrategy,
    # "mean_reversion": MeanReversionStrategy,
    # "breakout": BreakoutStrategy,
}

DEFAULT_STRATEGY = "aplus"


def get_strategy(name: str):
    cls = STRATEGIES.get(name.lower())
    if cls is None:
        available = ", ".join(STRATEGIES.keys())
        raise ValueError(f"Unknown strategy '{name}'. Available: {available}")
    return cls