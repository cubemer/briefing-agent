from app.agent.number_guard import unsupported_numbers

SOURCES = [
    "• Fed balance sheet (WALCL): 6,758,063 $ millions, +8,384 vs prior week, z +0.3 "
    "[reading of 2026-12-23, 6 days old; hard number]",
    "• Underemployment rate (U-6) (U6RATE): 7.50 percent, -0.40 vs prior month, z -1.7",
    "• Insider buying at Acme Inc (ACME): 3 insiders bought $950,000 on the open market",
    "• Schedule 13D on Target Corp [filed 2026-12-28, 1 day old; tested]",
]


def test_numbers_copied_from_sources_pass_whatever_their_dress():
    text = (
        "The Fed balance sheet rose 8,384 to 6,758,063, U-6 fell 0.4 to 7.5%, "
        "and insiders bought $950,000 at Acme; a Schedule 13D landed on Target on 2026-12-28."
    )
    assert unsupported_numbers(text, SOURCES) == []


def test_minus_sign_and_trailing_zero_variants_match():
    assert unsupported_numbers("U-6 moved \u22120.40 to 7.50.", SOURCES) == []


def test_an_invented_or_converted_number_is_flagged():
    assert unsupported_numbers("The balance sheet is $6.76 trillion, up 0.12%.", SOURCES) == ["$6.76", "0.12%"]


def test_small_counts_years_and_allowed_dates_pass():
    text = "Two stories and 3 filings on December 29, 2026, with the 10-year in focus."
    assert unsupported_numbers(text, SOURCES, allowed={29}) == []
    assert unsupported_numbers(text, SOURCES) == ["29"]


def test_identifiers_are_not_numbers():
    assert unsupported_numbers("A Schedule 13D and the 10Y yield.", []) == []


def test_each_bad_number_is_reported_once():
    assert unsupported_numbers("Up 44.2, then 44.2 again.", SOURCES) == ["44.2"]
