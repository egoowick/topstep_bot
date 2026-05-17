from dataclasses import dataclass


@dataclass(frozen=True)
class Instrument:
    symbol: str
    description: str
    tick_size: float
    tick_value: float
    currency: str = "USD"

    @property
    def point_value(self) -> float:
        return self.tick_value / self.tick_size


INSTRUMENTS: dict[str, Instrument] = {
    "ES":  Instrument("ES",  "E-mini S&P 500",          0.25, 12.50),
    "MES": Instrument("MES", "Micro E-mini S&P 500",    0.25,  1.25),
    "NQ":  Instrument("NQ",  "E-mini Nasdaq-100",       0.25,  5.00),
    # TopstepX uses "ENQ" as the product code for the full-size E-mini NQ
    # contract; specs are identical to "NQ" on CME.
    "ENQ": Instrument("ENQ", "E-mini Nasdaq-100",       0.25,  5.00),
    "MNQ": Instrument("MNQ", "Micro E-mini Nasdaq-100", 0.25,  0.50),
    "RTY": Instrument("RTY", "E-mini Russell 2000",     0.10,  5.00),
    "M2K": Instrument("M2K", "Micro E-mini Russell",    0.10,  0.50),
    "YM":  Instrument("YM",  "E-mini Dow",              1.00,  5.00),
    "MYM": Instrument("MYM", "Micro E-mini Dow",        1.00,  0.50),
    "CL":  Instrument("CL",  "Crude Oil",               0.01, 10.00),
    "MCL": Instrument("MCL", "Micro Crude Oil",         0.01,  1.00),
    "GC":  Instrument("GC",  "Gold",                    0.10, 10.00),
    "MGC": Instrument("MGC", "Micro Gold",              0.10,  1.00),
}


def parse_product(contract_id: str) -> str:
    parts = contract_id.split(".")
    if len(parts) >= 5 and parts[0] == "CON":
        return parts[3]
    return contract_id


def get_instrument(symbol_or_contract: str) -> Instrument:
    product = parse_product(symbol_or_contract)
    if product not in INSTRUMENTS:
        raise KeyError(
            f"Unknown instrument: {product!r} (parsed from {symbol_or_contract!r}). "
            f"Known: {sorted(INSTRUMENTS)}"
        )
    return INSTRUMENTS[product]


def ticks_between(price_a: float, price_b: float, instrument: Instrument) -> float:
    return abs(price_a - price_b) / instrument.tick_size


def dollars_per_contract(price_a: float, price_b: float, instrument: Instrument) -> float:
    return ticks_between(price_a, price_b, instrument) * instrument.tick_value
