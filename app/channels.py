"""Load config/channels.yaml: the channels, their signals, and each signal's trust label."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "channels.yaml"

Evidence = Literal["hard", "tested", "mixed", "weak", "hunch"]
Weight = Literal["high", "normal", "low"]

EVIDENCE_LABEL = {
    "hard": "hard number",
    "tested": "tested",
    "mixed": "mixed evidence",
    "weak": "weak evidence",
    "hunch": "hunch",
}


class Signal(BaseModel):
    name: str
    channel: str
    delay_days: int
    evidence: Evidence

    def trust(self) -> str:
        """The label the brief prints when it leans on this signal."""
        age = "same day" if self.delay_days == 0 else f"{self.delay_days} day{'' if self.delay_days == 1 else 's'} old"
        return f"{age}, {EVIDENCE_LABEL[self.evidence]}"


class Channel(BaseModel):
    name: str
    weight: Weight
    signals: list[Signal]
    dropped: list[str] = []


class BriefConfig(BaseModel):
    max_bullets: int = 12
    daily: list[str] = []
    weekly: list[str] = []
    never_show: list[str] = []


class ChannelConfig(BaseModel):
    channels: list[Channel]
    brief: BriefConfig

    def signal(self, name: str) -> Signal | None:
        for channel in self.channels:
            for signal in channel.signals:
                if signal.name == name:
                    return signal
        return None

    def signals(self) -> list[Signal]:
        return [s for c in self.channels for s in c.signals]


def parse_channels(raw: dict) -> ChannelConfig:
    channels = [
        Channel(
            name=name,
            weight=body["weight"],
            dropped=body.get("drop") or [],
            signals=[
                Signal(name=sig, channel=name, delay_days=delay, evidence=evidence)
                for sig, (delay, evidence) in (body.get("keep") or {}).items()
            ],
        )
        for name, body in raw["channels"].items()
    ]
    return ChannelConfig(channels=channels, brief=BriefConfig(**(raw.get("brief") or {})))


@lru_cache
def load_channels(path: Path = CONFIG_PATH) -> ChannelConfig:
    return parse_channels(yaml.safe_load(path.read_text()))
