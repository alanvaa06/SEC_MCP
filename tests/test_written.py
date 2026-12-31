"""Reading figures as people write them, and comparing them to the last digit written."""

from decimal import Decimal

import pytest

from sec_filings_mcp.parse.written import (
    UnreadableFigureError,
    Written,
    agreement,
    read_written,
)


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("416.2", "416.2"),
        ("416.20", "416.20"),
        ("1,234", "1234"),
        ("1,234,567.80", "1234567.80"),
        (".5", "0.5"),
        ("+7", "7"),
        ("(3.5)", "-3.5"),
        ("( 1,234 )", "-1234"),
        ("-3.5", "-3.5"),
        ("\u22123.5", "-3.5"),
        ("$416.2", "416.2"),
        ("$ (3.5)", "-3.5"),
        ("($3.5)", "-3.5"),
        ("-$3.5", "-3.5"),
        ("$-3.5", "-3.5"),
        ("USD 416.2", "416.2"),
        ("416.2 €", "416.2"),
        ("4.16E+11", "4.16E+11"),
        ("\u00a01,234 ", "1234"),
    ],
)
def test_amounts_keep_every_digit(text: str, amount: str) -> None:
    found = read_written(text).amount
    assert found == Decimal(amount)
    assert found.as_tuple() == Decimal(amount).as_tuple()


@pytest.mark.parametrize(
    ("text", "amount"),
    [("46.9%", "0.469"), ("46.90 %", "0.4690"), ("(3.5)%", "-0.035"), ("(3.5%)", "-0.035")],
)
def test_percentages_are_fractions(text: str, amount: str) -> None:
    found = read_written(text)
    assert found.mark == "%"
    assert found.amount.as_tuple() == Decimal(amount).as_tuple()


def test_a_multiple() -> None:
    assert read_written("1.02x") == Written(Decimal("1.02"), mark="x")


@pytest.mark.parametrize(
    ("text", "currencies"),
    [("$5", None), ("US$5", {"USD"}), ("NT$5", {"TWD"}), ("€5", {"EUR"}), ("5 TWD", {"TWD"})],
)
def test_currencies(text: str, currencies: set[str] | None) -> None:
    """A bare dollar sign may be of many countries, but it is not the euro."""
    found = read_written(text)
    assert found.currency
    if currencies:
        assert found.currency.codes == currencies
    else:
        assert {"USD", "CAD", "TWD", "MXN"} <= found.currency.codes
        assert "EUR" not in found.currency.codes


@pytest.mark.parametrize(
    ("text", "advice"),
    [
        ("1.234,56", "1,234.56"),
        ("1,5", "1,234.56"),
        ("12,34,567", "1,234.56"),
        ("1 234", "1,234.56"),
        ("416.2B", "`scale`"),
        ("3.5 million", "`scale`"),
        ("416 bn", "`scale`"),
        ("-", "no number"),
        ("n/a", "no number"),
        ("", "no number"),
        ("(-3.5)", "both"),
        ("(3.5", "1,234.56"),
        ("7.46(1)", "1,234.56"),
        ("120.68(6)", "1,234.56"),
        ("(1)7.46", "1,234.56"),
        ("7.46 (USD)", "1,234.56"),
        ("~416", "1,234.56"),
        ("416-420", "1,234.56"),
        ("1e999", "1,234.56"),
        ("NaN", "no number"),
        ("Infinity", "no number"),
        ("٤١٦", "no number"),
    ],
)
def test_what_is_not_plainly_a_number_is_refused(text: str, advice: str) -> None:
    """A guess at what was meant would be compared as if it had been given."""
    with pytest.raises(UnreadableFigureError, match=advice.replace("/", ".")):
        read_written(text)


@pytest.mark.parametrize(
    ("given", "reported", "expected"),
    [
        ("416161", "416161", "match"),
        ("416161.00", "416161", "match"),
        ("416.2", "416.161", "rounded"),
        ("416.1", "416.161", None),
        ("416", "416.161", "rounded"),
        ("417", "416.161", None),
        ("2", "2.5", "rounded"),
        ("3", "2.5", "rounded"),
        ("2", "2.5001", None),
        ("-2", "2.4", None),
        ("0", "0.4", "rounded"),
        ("0", "416161", None),
        ("416.20", "416.161", None),
        ("416.16", "416.161", "rounded"),
        # The last digit written is the unit, even if it is a zero.
        ("416000", "416161", None),
        ("4.16E+5", "416161", "rounded"),
    ],
)
def test_half_a_unit_of_the_last_digit(given: str, reported: str, expected: str | None) -> None:
    assert agreement(Decimal(given), Decimal(reported)) == expected


def test_zero_in_scientific_notation_is_zero() -> None:
    """Its exponent does not make it zero to the nearest trillion."""
    assert agreement(read_written("0E+12").amount, Decimal("416161")) is None
