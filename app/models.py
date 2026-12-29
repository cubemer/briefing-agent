from __future__ import annotations

import hashlib
from datetime import date as Date
from datetime import datetime

from pydantic import BaseModel, computed_field


TOPIC_WEIGHTS: dict[str, float] = {
    "geopolitics": 1.0,
    "ai_ml": 1.0,
    "embedded": 1.0,
    "graphics": 0.6,
    "space": 0.6,
    "crypto": 0.3,
}


class TopicScores(BaseModel):
    """One field per key of TOPIC_WEIGHTS: open-ended dicts come back empty from structured output."""

    geopolitics: float
    ai_ml: float
    embedded: float
    graphics: float
    space: float
    crypto: float


class ScoredStory(BaseModel):
    id: int
    topic_scores: TopicScores
    relevance_score: float


class ScoreBatch(BaseModel):
    scores: list[ScoredStory]


class StorySummary(BaseModel):
    headline: str
    context: str


class Completeness(BaseModel):
    complete: bool
    suggested_queries: list[str]
    reasoning: str


class Observation(BaseModel):
    """One published number. The brief may only state figures that come from one of these."""

    series_id: str
    date: Date
    value: float
    prior: float | None = None
    release: str | None = None
    source_url: str = ""

    @property
    def change(self) -> float | None:
        return None if self.prior is None else self.value - self.prior

    @property
    def pct_change(self) -> float | None:
        if self.prior in (None, 0):
            return None
        return (self.value - self.prior) / abs(self.prior) * 100


class Filing(BaseModel):
    """One SEC filing from EDGAR's current-filings feed."""

    accession: str
    form: str
    filer: str
    cik: str
    filed: Date
    url: str


class InsiderBuy(BaseModel):
    """An open-market purchase reported on Form 4, not made under a 10b5-1 plan."""

    accession: str
    issuer: str
    ticker: str
    insider: str
    role: str
    date: Date
    shares: float
    price: float
    url: str

    @property
    def dollars(self) -> float:
        return self.shares * self.price


class Story(BaseModel):
    url: str
    title: str
    source: str  # "newsapi" | "gdelt" | "rss"
    published_at: datetime | None = None
    description: str = ""
    topic_scores: dict[str, float] = {}
    relevance_score: float = 0.0

    @computed_field
    @property
    def content_hash(self) -> str:
        normalized = (self.url + self.title.lower().strip()).encode()
        return hashlib.sha256(normalized).hexdigest()


class StoryBullet(BaseModel):
    headline: str
    context: str
    url: str
    topic: str = ""


class BriefOutput(BaseModel):
    date: str
    synthesis: str
    bullets: list[StoryBullet]
    figures: list[str] = []  # lines already formatted in Python from stored numbers
    filings: list[str] = []

    def format(self) -> str:
        lines = [
            f"🌅 BRIEF — {self.date}",
            "",
            self.synthesis,
            "",
            "---",
            "",
        ]
        for b in self.bullets:
            lines.append(f"• {b.headline} — {b.context} → {b.url}")
        for title, section in (("NUMBERS", self.figures), ("PAPERWORK", self.filings)):
            if section:
                if lines[-1] != "":
                    lines.append("")
                lines += [title, *section]
        return "\n".join(lines)
