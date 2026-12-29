from datetime import date

import pytest

from app.sources.edgar import fetch_current, parse_current, parse_form4


def _entry(title, accession, term, filed="2026-12-28"):
    return f"""<entry>
<title>{title}</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/{accession}-index.htm"/>
<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; {filed} &lt;b&gt;AccNo:&lt;/b&gt; {accession} &lt;b&gt;Size:&lt;/b&gt; 5 KB</summary>
<category scheme="https://www.sec.gov/" label="form type" term="{term}"/>
<id>urn:tag:sec.gov,2008:accession-number={accession}</id>
</entry>"""


def _feed(*entries):
    return '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">' + "".join(entries) + "</feed>"


def test_parse_current_keeps_exact_form_only():
    feed = _feed(
        _entry("D - Acme Fund, LLC (0000000001) (Filer)", "0000000001-26-000001", "D"),
        _entry("DEFA14A - Other Corp (0000000002) (Filer)", "0000000002-26-000001", "DEFA14A"),
        _entry("D/A - Third LP (0000000003) (Filer)", "0000000003-26-000001", "D/A"),
    )
    filings = parse_current(feed, "D")
    assert [f.filer for f in filings] == ["Acme Fund, LLC"]
    assert filings[0].cik == "0000000001" and filings[0].filed == date(2026, 12, 28)


def test_parse_current_dedupes_filing_listed_per_party():
    feed = _feed(
        _entry("4 - Doe Jane (0000000009) (Reporting)", "0000000009-26-000007", "4"),
        _entry("4 - Acme Inc (0000000010) (Issuer)", "0000000009-26-000007", "4"),
    )
    filings = parse_current(feed, "4")
    assert len(filings) == 1 and filings[0].filer == "Acme Inc"


def test_parse_current_names_the_company_and_drops_filer_only_listings():
    feed = _feed(
        _entry("SCHEDULE 13D - Smith John (0000000011) (Filed by)", "0000000011-26-000001", "SCHEDULE 13D"),
        _entry("SCHEDULE 13D - Target Corp (0000000012) (Subject)", "0000000011-26-000001", "SCHEDULE 13D"),
        _entry("SCHEDULE 13D - Roe Richard (0000000013) (Filed by)", "0000000013-26-000001", "SCHEDULE 13D"),
    )
    assert [f.filer for f in parse_current(feed, "SCHEDULE 13D")] == ["Target Corp"]


def _form4(code="P", plan="0", price="12.50"):
    return f"""<?xml version="1.0"?><ownershipDocument>
<issuer><issuerName>Acme Inc</issuerName><issuerTradingSymbol>ACME</issuerTradingSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerName>Doe Jane</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>1</isDirector><isOfficer>1</isOfficer><officerTitle>CEO</officerTitle></reportingOwnerRelationship></reportingOwner>
<aff10b5One>{plan}</aff10b5One>
<nonDerivativeTable><nonDerivativeTransaction>
<transactionDate><value>2026-12-24</value></transactionDate>
<transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>1000</value></transactionShares>
<transactionPricePerShare><value>{price}</value></transactionPricePerShare></transactionAmounts>
</nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""


def test_form4_open_market_buy():
    (buy,) = parse_form4(_form4(), "acc", "https://sec.gov/x")
    assert (buy.ticker, buy.insider, buy.role, buy.dollars) == ("ACME", "Doe Jane", "CEO", 12500)


def test_form4_skips_sales_grants_and_planned_buys():
    assert parse_form4(_form4(code="S")) == []
    assert parse_form4(_form4(code="A")) == []
    assert parse_form4(_form4(plan="1")) == []


def test_form4_skips_a_row_with_no_price():
    assert parse_form4(_form4(price="")) == []


@pytest.mark.asyncio
async def test_no_contact_email_means_no_request():
    assert await fetch_current("4", contact="") == []
