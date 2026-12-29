"""SEC EDGAR: who just filed what.

Covers Schedule 13D (someone crossed 5% of a company and may push for change),
Form 4 open-market purchases by insiders, and Form D (private money raised).
Companies and their officers only; these are public filings they made themselves.
"""
from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from datetime import date

import httpx

from app.config import settings
from app.models import Filing, InsiderBuy

logger = logging.getLogger(__name__)

CURRENT_URL = "https://www.sec.gov/cgi-bin/browse-edgar"
SEC = "https://www.sec.gov"
ATOM = "{http://www.w3.org/2005/Atom}"
SEC_CONCURRENCY = 2  # SEC allows 10 a second; the Fly machine is small, so go gently

FORM_13D = "SCHEDULE 13D"
FORM_4 = "4"
FORM_D = "D"

_TITLE = re.compile(r"^(?P<form>.+?) - (?P<filer>.+) \((?P<cik>\d+)\) \((?P<role>[^)]+)\)$")
_FILED = re.compile(r"Filed:</b>\s*(\d{4}-\d{2}-\d{2})")
_ACCESSION = re.compile(r"accession-number=([\d-]+)")
_COMPANY_ROLES = {"Subject", "Issuer"}


def _headers(contact: str | None = None) -> dict[str, str] | None:
    email = contact if contact is not None else settings.sec_contact_email
    return {"User-Agent": f"briefing-agent {email}"} if email else None


def parse_current(atom: str, form: str) -> list[Filing]:
    """Entries whose form type is exactly `form`, one per filing.

    A filing is listed once per party. The company it concerns (Subject or Issuer)
    is the one kept, so the brief names companies rather than individuals. A filing
    listed only under the party who filed it is left out.
    """
    by_accession: dict[str, tuple[str, Filing]] = {}
    for entry in ET.fromstring(atom).iter(f"{ATOM}entry"):
        category = entry.find(f"{ATOM}category")
        if category is None or category.get("term") != form:
            continue
        title = _TITLE.match(entry.findtext(f"{ATOM}title", ""))
        accession = _ACCESSION.search(entry.findtext(f"{ATOM}id", ""))
        filed = _FILED.search(entry.findtext(f"{ATOM}summary", ""))
        link = entry.find(f"{ATOM}link")
        if not (title and accession and filed and link is not None):
            continue
        role = title.group("role")
        held = by_accession.get(accession.group(1))
        if held and (held[0] in _COMPANY_ROLES or role not in _COMPANY_ROLES):
            continue
        by_accession[accession.group(1)] = (
            role,
            Filing(
                accession=accession.group(1),
                form=form,
                filer=title.group("filer"),
                cik=title.group("cik"),
                filed=date.fromisoformat(filed.group(1)),
                url=link.get("href", ""),
            ),
        )
    return [f for role, f in by_accession.values() if role != "Filed by"]


async def fetch_current(
    form: str, count: int = 100, contact: str | None = None
) -> list[Filing]:
    """The newest filings of one form type. `count` must be 10-100 in tens, or 500."""
    headers = _headers(contact)
    if headers is None:
        logger.warning("SEC_CONTACT_EMAIL is not set; skipping EDGAR")
        return []
    try:
        async with httpx.AsyncClient(timeout=30, headers=headers) as client:
            r = await client.get(
                CURRENT_URL,
                params={"action": "getcurrent", "type": form, "count": count, "output": "atom"},
            )
            r.raise_for_status()
        return parse_current(r.text, form)
    except Exception as e:
        logger.error("EDGAR current-filings fetch failed for %s: %s", form, type(e).__name__)
        return []


def _text(node: ET.Element | None, path: str) -> str:
    found = node.find(path) if node is not None else None
    return (found.text or "").strip() if found is not None else ""


def parse_form4(xml: str, accession: str = "", url: str = "") -> list[InsiderBuy]:
    """Open-market purchases (code P) in one Form 4, skipping any made under a 10b5-1 plan."""
    root = ET.fromstring(xml)
    if _text(root, "aff10b5One") in ("1", "true"):
        return []  # a pre-scheduled plan says nothing about what the insider thinks today
    owner = root.find("reportingOwner")
    rel = owner.find("reportingOwnerRelationship") if owner is not None else None
    roles = [
        label
        for tag, label in (("isDirector", "director"), ("isOfficer", "officer"), ("isTenPercentOwner", "10% owner"))
        if _text(rel, tag) in ("1", "true")
    ]
    title = _text(rel, "officerTitle")
    buys: list[InsiderBuy] = []
    for tx in root.iter("nonDerivativeTransaction"):
        if _text(tx, "transactionCoding/transactionCode") != "P":
            continue
        try:
            buys.append(
                InsiderBuy(
                    accession=accession,
                    issuer=_text(root, "issuer/issuerName"),
                    ticker=_text(root, "issuer/issuerTradingSymbol"),
                    insider=_text(owner, "reportingOwnerId/rptOwnerName"),
                    role=title or ", ".join(roles),
                    date=date.fromisoformat(_text(tx, "transactionDate/value")[:10]),
                    shares=float(_text(tx, "transactionAmounts/transactionShares/value")),
                    price=float(_text(tx, "transactionAmounts/transactionPricePerShare/value")),
                    url=url,
                )
            )
        except ValueError:
            continue
    return buys


_RAW_XML = re.compile(r'href="(/Archives/edgar/data/\d+/\d+/[^"/]+\.xml)"')


async def fetch_form4_buys(count: int = 40, contact: str | None = None) -> list[InsiderBuy]:
    """Open-market insider purchases among the newest `count` Form 4 feed entries."""
    headers = _headers(contact)
    filings = await fetch_current(FORM_4, count, contact)
    if not filings or headers is None:
        return []
    limit = asyncio.Semaphore(SEC_CONCURRENCY)

    async with httpx.AsyncClient(timeout=30, headers=headers) as client:

        async def one(filing: Filing) -> list[InsiderBuy]:
            try:
                async with limit:
                    index = await client.get(filing.url)
                    index.raise_for_status()
                    raw = _RAW_XML.search(index.text)
                    if not raw:
                        return []
                    doc = await client.get(SEC + raw.group(1))
                    doc.raise_for_status()
                return parse_form4(doc.text, filing.accession, filing.url)
            except Exception as e:
                logger.error("Form 4 fetch failed for %s: %s", filing.accession, type(e).__name__)
                return []

        results = await asyncio.gather(*map(one, filings))
    return [buy for buys in results for buy in buys]
