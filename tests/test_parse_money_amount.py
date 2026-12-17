from web.routes.finance import parse_money_amount


def test_parse_money_amount_accepts_spaced_thousands():
    assert parse_money_amount("24 749") == 24749.0
    assert parse_money_amount("24\u00a0749") == 24749.0  # NBSP
    assert parse_money_amount("24\u202f749") == 24749.0  # narrow NBSP
    assert parse_money_amount("1 500,50") == 1500.5
    assert parse_money_amount("1500.50") == 1500.5
    assert parse_money_amount("24.749") == 24749.0
    assert parse_money_amount("1.234.567") == 1234567.0
    assert parse_money_amount("1.500,50") == 1500.5
    assert parse_money_amount("24.75") == 24.75


def test_parse_money_amount_rejects_invalid():
    assert parse_money_amount("") is None
    assert parse_money_amount("0") is None
    assert parse_money_amount("-10") is None
    assert parse_money_amount("abc") is None
    assert parse_money_amount(None) is None
