"""Cover pages of older Schedules 13D and 13G, set in the ways real filers set them."""

from datetime import date

import pytest

from sec_filings_mcp.parse.covers import cusip_in, event_in, parse_covers
from sec_filings_mcp.parse.stakes import Owner, parse_stake

# 0001104659-24-059901, about Polestar: the filer EDGAR names is Volvo, not the largest owner.
POLESTAR = """CUSIP No. 731105201
1. | Names of Reporting Person: I.R.S. Identification Nos. of above persons (entities only): \
98-0626415 Volvo Car Corporation
2. | Check the Appropriate Box if a Member of a Group (See Instructions) (a) ☐ (b) ☐
Number of Shares Beneficially Owned by Each Reporting Person With: | 7. | Sole Voting Power: \
380,322,995 (1)
11. | Aggregate Amount Beneficially Owned by Each Reporting Person: 380,322,995 (1)
12. | Check if the Aggregate Amount in Row (11) Excludes Certain Shares (See Instructions): ☐
13. | Percent of Class Represented by Amount in Row (11): 18.0% (2)
14. | Type of Reporting Person (See Instructions): CO
CUSIP No. 731105201
1. | Names of Reporting Person: I.R.S. Identification Nos. of above persons (entities only): \
Shufu Li
2. | Check the Appropriate Box if a Member of a Group (See Instructions) (a) ☐ (b) ☐
11. | Aggregate Amount Beneficially Owned by Each Reporting Person: 1,725,733,592 (1)
12. | Check if the Aggregate Amount in Row (11) Excludes Certain Shares (See Instructions): ☐
13. | Percent of Class Represented by Amount in Row (11): 81.8% (2)
14. | Type of Reporting Person (See Instructions): IN
"""


def test_each_person_has_a_page_of_their_own() -> None:
    owners = [(owner.name, owner.shares, owner.percent) for owner in parse_covers(POLESTAR)]
    assert owners == [
        ("Volvo Car Corporation", 380_322_995, 18.0),
        ("Shufu Li", 1_725_733_592, 81.8),
    ]


ROWS = """{name}
2 CHECK THE APPROPRIATE BOX IF A MEMBER OF A GROUP (a) [ ] (b) [ ]
9. {amount}
10. CHECK BOX IF THE AGGREGATE AMOUNT IN ROW (9) EXCLUDES CERTAIN SHARES
11. {percent}
12. TYPE OF REPORTING PERSON HC
"""


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "1. NAME OF REPORTING PERSON\nS.S. OR I.R.S. IDENTIFICATION NO. OF ABOVE PERSON\n"
            "The Vanguard Group - 23-1945930",
            "The Vanguard Group",
        ),
        (
            "1 | NAME OF REPORTING SS OR I.R.S. IDENTIFICATION NO. OF ABOVE PERSON "
            "Accel Leaders Fund L.P. (“ALF”)",
            "Accel Leaders Fund L.P.",
        ),
        ("(1) NAMES\n----\n of reporting persons.\n\n LMM LLC\n 52-2204753", "LMM LLC"),
        ("1. Names of Reporting Persons David and Lucile Packard", "David and Lucile Packard"),
    ],
)
def test_names(name: str, expected: str) -> None:
    amount = "AGGREGATE AMOUNT BENEFICIALLY OWNED BY EACH REPORTING PERSON 5"
    percent = "PERCENT OF CLASS REPRESENTED BY AMOUNT IN ROW 9 5.1%"
    (owner,) = parse_covers(ROWS.format(name=name, amount=amount, percent=percent))
    assert owner.name == expected


@pytest.mark.parametrize(
    ("amount", "percent", "expected"),
    [
        ("BY EACH PERSON......3,610,000", "BY LINE 9 -- 5.4201", (3610000, 5.4201)),
        # What the filer typed there is the percentage, not 14 shares.
        ("BY EACH REPORTING PERSON 14.62%", "BY AMOUNT IN ROW (9) 14.62%", (None, 14.62)),
        # 0000017283-01-000357: neither the row nor the rule is a number of shares.
        (
            "BY EACH REPORTING PERSON\nno longer reportable under Rule 13D-G\n\n NONE",
            "BY AMOUNT IN ROW 9\n 0.0%",
            (0, 0),
        ),
        # A footnote's mark sticks to the number once the text has lost its styles.
        (
            "BY EACH REPORTING PERSON 393,188,8511",
            "BY AMOUNT IN ROW (11) 51.7%2",
            (393188851, 51.7),
        ),
        (
            "BY EACH REPORTING PERSON (See Item 5) 42,451,806",
            "BY AMOUNT IN ROW 18.41%*",
            (42451806, 18.41),
        ),
        (
            "BY EACH REPORTING PERSON\n 9.\n   30,727,810 shares",
            "IN ROW (9)\n11.\n  8.22%",
            (30727810, 8.22),
        ),
        ("BY EACH REPORTING PERSON\n-0-", "BY AMOUNT IN ROW (9)\nNONE", (0, 0)),
        ("BY EACH REPORTING PERSON *", "BY AMOUNT IN ROW (9) *", (None, None)),
        ("BY EACH REPORTING PERSON < 5%", "BY AMOUNT IN ROW (9) < 5%", (None, None)),
        ("BY EACH REPORTING PERSON See Row 6 above", "BY AMOUNT IN ROW (9) 3.4%1", (None, 3.4)),
    ],
)
def test_amounts(amount: str, percent: str, expected: tuple[float | None, float | None]) -> None:
    text = ROWS.format(
        name="1. NAME OF REPORTING PERSON Acme LLC",
        amount=f"AGGREGATE AMOUNT BENEFICIALLY OWNED {amount}",
        percent=f"PERCENT OF CLASS REPRESENTED {percent}",
    )
    (owner,) = parse_covers(text)
    assert (owner.shares, owner.percent) == expected


def test_a_schedule_without_cover_pages_answers_in_item_4() -> None:
    text = """Item 4. Ownership

(a) Amount Beneficially Owned: 123,501,432

(b) Percent of Class: 5.999%

(c) Number of shares as to which such person has: sole power to vote"""
    (owner,) = parse_covers(text)
    assert (owner.name, owner.shares, owner.percent) == ("", 123_501_432, 5.999)


def test_a_cover_left_empty_is_answered_in_item_4() -> None:
    """As in 0002063571-26-000001, about GameStop."""
    stake = parse_stake(b"""<edgarSubmission xmlns="http://www.sec.gov/edgar/schedule13g"><formData>
    <coverPageHeaderReportingPersonDetails><reportingPersonName/><classPercent/>
    </coverPageHeaderReportingPersonDetails><items>
    <item2><filingPersonName>Ali Ehad Turker</filingPersonName></item2>
    <item4><amountBeneficiallyOwned>269,777</amountBeneficiallyOwned>
    <classPercent>0.09%</classPercent><numberOfSharesPersonHas>
    <solePowerOrDirectToVote>269,777</solePowerOrDirectToVote></numberOfSharesPersonHas>
    </item4></items></formData></edgarSubmission>""")
    assert stake.owners == (Owner("Ali Ehad Turker", 269_777, 0.09, 269_777),)


def test_the_first_page() -> None:
    text = """CUSIP NO. 36467W109   13G
December 31, 1999
(Date of Event Which Requires Filing of this Statement)"""
    assert cusip_in(text) == "36467W109"
    assert event_in(text) == date(1999, 12, 31)
