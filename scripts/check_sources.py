"""Fetch every candidate source once and report which ones answer.

Usage: python scripts/check_sources.py [name-substring]

A source that fails here is dropped from config/channels.yaml, not guessed at.
Sources that need a key (EIA, USDA PSD/NASS) or a contact header (SEC EDGAR)
are listed as SKIPPED unless the matching environment variable is set.
"""
from __future__ import annotations

import asyncio
import os
import sys

import httpx

FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}"
FEDREG = "https://www.federalregister.gov/api/v1/documents.json?per_page=1&conditions[agencies][]={}"

FRED_SERIES = [
    "WALCL", "RRPONTSYD", "WTREGEN", "T10Y2Y", "BAMLH0A0HYM2", "DTWEXBGS",
    "DCOILWTICO", "ICSA", "CPIAUCSL", "UNRATE", "U6RATE",
    "IHLIDXUSTPSOFTDEVE", "IHLIDXUSTPCONS", "IHLIDXUSTPELECENGI", "IHLIDXUSTPDRIV",
]

# name -> (channel, url, text that must appear in a good reply)
SOURCES: dict[str, tuple[str, str, str]] = {
    **{f"fred:{s}": ("series", FRED.format(s), s) for s in FRED_SERIES},
    # food
    # usda.gov refuses automated clients; USDA's own release library has an API.
    "wasde": ("food", "https://esmis.nal.usda.gov/api/v1/release/findByIdentifier/wasde", "release_datetime"),
    "ffpi": ("food", "https://www.fao.org/worldfoodsituation/foodpricesindex/en/", "Food Price Index"),
    "blm_land_sales": ("food", FEDREG.format("land-management-bureau") + "&conditions[term]=sale", "results"),
    # energy: OPEC's report (momr) is dropped, opec.org refuses automated clients.
    # money
    "fed_press": ("money", "https://www.federalreserve.gov/feeds/press_all.xml", "<item"),
    "fed_speeches": ("money", "https://www.federalreserve.gov/feeds/speeches.xml", "<item"),
    "ecb_press": ("money", "https://www.ecb.europa.eu/rss/press.html", "<item"),
    # Bank of England feeds are dropped (HTTP 403); its speeches arrive via BIS.
    "boj_news": ("money", "https://www.boj.or.jp/en/rss/whatsnew.xml", "<item"),
    "bis_speeches": ("money", "https://www.bis.org/doclist/cbspeeches.rss", "<item"),
    "auctions": ("money", "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query?page[size]=1&sort=-auction_date", "auction_date"),
    "cbdc_tracker": ("money", "https://www.atlanticcouncil.org/cbdctracker/", "CBDC"),
    # positioning
    "cot": ("positioning", "https://publicreporting.cftc.gov/resource/6dca-aqww.json?$limit=1&$order=report_date_as_yyyy_mm_dd%20DESC", "report_date"),
    # ICI fund flows are dropped, ici.org refuses automated clients.
    # machines
    # Dropped: Avionics International (403), Diesel Progress (now Power Progress,
    # no feed) and SAE (no feed). These three trade feeds answer instead.
    "avweb": ("machines", "https://www.avweb.com/feed/", "<item"),
    "oem_off_highway": ("machines", "https://www.oemoffhighway.com/rss", "<item"),
    "semi_engineering": ("machines", "https://semiengineering.com/feed/", "<item"),
    "faa_rules": ("machines", FEDREG.format("federal-aviation-administration") + "&conditions[type][]=RULE", "results"),
    "easa_news": ("machines", "https://www.easa.europa.eu/en/newsroom-and-events/news/feed.xml", "<item"),
    "easa_rules": ("machines", "https://www.easa.europa.eu/en/document-library/regulations/feed.xml", "<item"),
    "easa_proposals": ("machines", "https://www.easa.europa.eu/en/document-library/notices-of-proposed-amendment/feed.xml", "<item"),
    "export_controls": ("machines", FEDREG.format("industry-and-security-bureau"), "results"),
    # TSMC's investor site refuses automated clients; the Taiwan Stock Exchange
    # publishes every listed company's monthly revenue. TSMC is company 2330.
    "tsmc_revenue": ("machines", "https://openapi.twse.com.tw/v1/opendata/t187ap05_L", '"2330"'),
    # SIA's site refuses automated clients; SIA's figures are the WSTS billings.
    "sia_sales": ("machines", "https://www.wsts.org/67/Historical-Billings-Report", "Historical-Billings-Report"),
    # Korea 20-day exports are dropped: no machine-readable route found.
    # crown
    "bjj_heroes": ("crown", "https://www.bjjheroes.com/feed", "<item"),
    # FloGrappling has no feed (404).
    "jits_magazine": ("crown", "https://jitsmagazine.com/feed/", "<item"),
    # palantir
    "contracts": ("palantir", "https://www.defense.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=400&Site=945&max=5", "<item"),
    "odni_reports": ("palantir", "https://www.odni.gov/newsroom/?query-19-category=reports", "report"),
    "ncsc_reports": ("palantir", "https://www.ncsc.gov.uk/api/1/services/v1/report-rss-feed.xml", "<item"),
    "estonia_report": ("palantir", "https://raport.valisluureamet.ee/2026/en", "Estonia"),
    "cisa_advisories": ("palantir", "https://www.cisa.gov/cybersecurity-advisories/all.xml", "<item"),
}

# name -> (channel, env var it needs)
NEEDS_KEY = {
    "eia:WCESTUS1": ("energy", "EIA_API_KEY"),
    "eia:natgas_storage": ("energy", "EIA_API_KEY"),
    "usda_psd": ("food", "USDA_FAS_API_KEY"),
    "crop_progress": ("food", "USDA_NASS_API_KEY"),
    "edgar": ("palantir", "SEC_CONTACT_EMAIL"),
}

# httpx identifies itself as python-httpx; FRED stalls on some custom agents.
LIMIT = asyncio.Semaphore(4)  # FRED throttles bursts


async def check(client: httpx.AsyncClient, name: str, url: str, needle: str) -> tuple[str, str]:
    try:
        async with LIMIT:
            r = await client.get(url)
    except Exception as e:
        return name, f"FAIL  {type(e).__name__}"
    if r.status_code != 200:
        return name, f"FAIL  HTTP {r.status_code}"
    needles = ("<item", "<entry") if needle == "<item" else (needle.lower(),)
    if not any(n in r.text.lower() for n in needles):
        return name, f"FAIL  200 but no '{needle}' in reply"
    return name, f"OK    {len(r.content):>8} bytes"


async def main(only: str = "") -> int:
    picked = {n: v for n, v in SOURCES.items() if only in n}
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as client:
        results = await asyncio.gather(
            *(check(client, n, url, needle) for n, (_, url, needle) in picked.items())
        )
    failed = 0
    for name, status in results:
        failed += status.startswith("FAIL")
        print(f"{status:<40} {picked[name][0]:<12} {name}")
    for name, (channel, env) in NEEDS_KEY.items():
        if only in name and not os.environ.get(env):
            print(f"{'SKIPPED needs ' + env:<40} {channel:<12} {name}")
    print(f"\n{len(results) - failed} of {len(results)} answered")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "")))
