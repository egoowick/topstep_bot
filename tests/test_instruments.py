import pytest

from instruments import (
    INSTRUMENTS,
    dollars_per_contract,
    get_instrument,
    parse_product,
    ticks_between,
)


class TestParseProduct:
    def test_topstepx_contract_id(self):
        assert parse_product("CON.F.US.MNQ.M26") == "MNQ"
        assert parse_product("CON.F.US.ES.H26") == "ES"
        assert parse_product("CON.F.US.MCL.Z25") == "MCL"
        assert parse_product("CON.F.US.ENQ.M26") == "ENQ"

    def test_already_short_symbol(self):
        assert parse_product("MNQ") == "MNQ"
        assert parse_product("ES") == "ES"

    def test_unknown_format_returned_as_is(self):
        assert parse_product("weird-symbol") == "weird-symbol"


class TestGetInstrument:
    def test_lookup_by_short_symbol(self):
        i = get_instrument("MNQ")
        assert i.symbol == "MNQ"
        assert i.tick_size == 0.25
        assert i.tick_value == 0.50

    def test_lookup_by_contract_id(self):
        i = get_instrument("CON.F.US.MNQ.M26")
        assert i.symbol == "MNQ"

    def test_unknown_raises(self):
        with pytest.raises(KeyError, match="Unknown instrument"):
            get_instrument("CON.F.US.XXX.M26")


class TestPointValue:
    @pytest.mark.parametrize("symbol,expected_point_value", [
        ("ES",  50.0),
        ("MES",  5.0),
        ("NQ",  20.0),
        ("ENQ", 20.0),
        ("MNQ",  2.0),
        ("RTY", 50.0),
        ("M2K",  5.0),
        ("YM",   5.0),
        ("MYM",  0.5),
        ("CL", 1000.0),
        ("MCL", 100.0),
        ("GC", 100.0),
        ("MGC", 10.0),
    ])
    def test_point_value(self, symbol, expected_point_value):
        assert get_instrument(symbol).point_value == pytest.approx(expected_point_value)


class TestTicksBetween:
    def test_mnq_one_point(self):
        i = get_instrument("MNQ")
        assert ticks_between(20000.00, 20001.00, i) == pytest.approx(4.0)

    def test_es_ten_points(self):
        i = get_instrument("ES")
        assert ticks_between(5000.00, 4990.00, i) == pytest.approx(40.0)

    def test_cl_one_point(self):
        i = get_instrument("CL")
        assert ticks_between(70.00, 71.00, i) == pytest.approx(100.0)


class TestDollarsPerContract:
    def test_mnq_ten_point_move(self):
        i = get_instrument("MNQ")
        assert dollars_per_contract(20000.0, 20010.0, i) == pytest.approx(20.0)

    def test_es_ten_point_move(self):
        i = get_instrument("ES")
        assert dollars_per_contract(5000.0, 5010.0, i) == pytest.approx(500.0)

    def test_mcl_one_dollar_move(self):
        i = get_instrument("MCL")
        assert dollars_per_contract(70.00, 71.00, i) == pytest.approx(100.0)

    def test_aplus_risk_example(self):
        i = get_instrument("MNQ")
        entry, stop = 20000.0, 19990.0
        risk_per_contract = dollars_per_contract(entry, stop, i)
        assert risk_per_contract == pytest.approx(20.0)


class TestRegistryShape:
    def test_no_duplicates(self):
        assert len(INSTRUMENTS) == len(set(INSTRUMENTS))

    def test_keys_match_symbols(self):
        for k, v in INSTRUMENTS.items():
            assert k == v.symbol

    def test_all_instruments_have_positive_specs(self):
        for sym, i in INSTRUMENTS.items():
            assert i.tick_size > 0, sym
            assert i.tick_value > 0, sym
