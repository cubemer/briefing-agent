from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.agent import figures as fig
from app.agent.figures import Collected, Figure, collect_figures, describe, figure_line, filing_lines, pick_figures
from app.agent.nodes import compute_deltas_node, store_deliver_node, synthesize_node
from app.memory.store import Store
from app.models import Filing, InsiderBuy, Observation


def _figure(series_id="WALCL", z=1.0, is_new=True, background=False, **kw):
    base = dict(
        series_id=series_id, label="Fed balance sheet", unit="$ millions", period="prior week",
        trust="1 day old, hard number", evidence="hard number", date=date(2026, 12, 23), value=6758063.0, change=8384.0,
        zscore=z, is_new=is_new, background=background, source_url="https://fred.stlouisfed.org/series/WALCL",
    )
    return Figure(**{**base, **kw})


def _weekly(series_id, values, end=date(2026, 12, 23)):
    start = end - timedelta(weeks=len(values) - 1)
    return [
        Observation(series_id=series_id, date=start + timedelta(weeks=i), value=v, source_url="https://x/" + series_id)
        for i, v in enumerate(values)
    ]


def test_describe_names_every_kind_of_series():
    assert describe("WALCL")[0] == "Fed balance sheet"
    assert describe("COT:WTI_CRUDE:spec_net") == (
        "Large speculators' net position, Wti Crude futures", "contracts", "prior week", "cot")
    assert describe("PSD:soybeans:world:ending_stocks") == (
        "World soybean ending stocks", "thousand metric tons", "prior market year", "psd")
    assert describe("UNKNOWN") is None


def test_figure_line_prints_value_change_z_and_trust():
    line = figure_line(_figure(z=0.34), today=date(2026, 12, 29))
    assert line == (
        "• Fed balance sheet: 6,758,063 $ millions, +8,384 vs prior week, z +0.3 "
        "[reading of 2026-12-23, 6 days old; hard number]"
    )
    ref = fig.figure_reference(_figure())
    assert (ref.section, ref.label, ref.url) == (
        "Numbers", "Fed balance sheet (WALCL)", "https://fred.stlouisfed.org/series/WALCL")
    # A release label stands in for the date: a market year has no meaningful age
    psd = figure_line(_figure(release="market year 2026/27, USDA estimate of 2026-12"))
    assert psd.endswith("[market year 2026/27, USDA estimate of 2026-12; hard number]")


def test_pick_takes_new_readings_most_unusual_first_and_never_background():
    figures = [
        _figure("A", z=0.5, channel="money"), _figure("B", z=-3.0, channel="energy"),
        _figure("C", z=None, channel="food"), _figure("OLD", z=9.0, is_new=False),
        _figure("COT:GOLD:spec_net", z=8.0, background=True),
    ]
    assert [f.series_id for f in pick_figures(figures)] == ["B", "A", "C"]
    assert [f.series_id for f in pick_figures(figures, limit=1)] == ["B"]


def test_filing_lines_name_companies_and_total_insider_buys_per_issuer():
    f13d = [Filing(accession="1", form="SCHEDULE 13D", filer="Target Corp", cik="1", filed=date(2026, 12, 28), url="https://sec/1")]
    buy = dict(accession="2", issuer="Acme Inc", ticker="ACME", role="director", date=date(2026, 12, 24), price=10.0, url="https://sec/2")
    buys = [
        InsiderBuy(insider="Doe Jane", shares=30000, **buy),
        InsiderBuy(insider="Roe Richard", shares=20000, **buy),
        InsiderBuy(insider="Small Buyer", shares=10, **{**buy, "issuer": "Tiny Co", "ticker": "TINY"}),
    ]
    lines, refs = filing_lines(f13d, buys, today=date(2026, 12, 29))
    assert lines[0] == "• Schedule 13D on Target Corp [filed 2026-12-28, 1 day old; tested]"
    assert lines[1] == (
        "• Insider buying at Acme Inc (ACME): 2 insiders bought $500,000 on the open market "
        "[latest buy 2026-12-24, 5 days old; mixed evidence]"
    )
    assert [(r.label, r.url) for r in refs] == [
        ("Schedule 13D on Target Corp", "https://sec/1"),
        ("Form 4, insider buying at Acme Inc (ACME)", "https://sec/2"),
    ]
    assert len(lines) == 2  # the $100 buy is below the floor
    assert "Doe" not in "".join(lines)


@pytest.mark.asyncio
async def test_collect_marks_only_changed_series_as_new(tmp_path, monkeypatch):
    walcl = _weekly("WALCL", [100.0 + i for i in range(12)])
    claims = _weekly("ICSA", [200.0] * 12)
    f13d = [Filing(accession="1", form="SCHEDULE 13D", filer="Target Corp", cik="1", filed=date(2026, 12, 28), url="https://sec/1")]

    def sources(fred):
        monkeypatch.setattr(fig, "fetch_fred", AsyncMock(return_value=fred))
        monkeypatch.setattr(fig, "fetch_eia", AsyncMock(side_effect=RuntimeError("down")))
        monkeypatch.setattr(fig, "fetch_cot", AsyncMock(return_value={}))
        monkeypatch.setattr(fig, "fetch_psd", AsyncMock(return_value={}))
        monkeypatch.setattr(fig, "fetch_current", AsyncMock(side_effect=lambda form: f13d if form == "SCHEDULE 13D" else []))
        monkeypatch.setattr(fig, "fetch_form4_buys", AsyncMock(return_value=[]))

    store = Store(tmp_path / "h.sqlite")
    sources({"WALCL": walcl, "ICSA": claims})
    first = await collect_figures(store, today=date(2026, 12, 24))
    assert first.cold_start
    assert {f.series_id for f in first.figures if f.is_new} == {"WALCL", "ICSA"}
    assert first.errors == ["EIA error: RuntimeError"]  # one source down does not stop the rest
    assert len(first.filing_lines) == 1

    # Next run: WALCL prints a new week, claims do not move, the filing is already on file
    more = _weekly("WALCL", [100.0 + i for i in range(12)] + [150.0], end=date(2026, 12, 30))
    sources({"WALCL": more, "ICSA": claims})
    second = await collect_figures(store, today=date(2026, 12, 30))
    assert not second.cold_start
    assert {f.series_id for f in second.figures if f.is_new} == {"WALCL"}
    walcl_figure = next(f for f in second.figures if f.series_id == "WALCL")
    assert walcl_figure.change == pytest.approx(39.0) and walcl_figure.zscore is None  # steady history has no spread
    assert walcl_figure.channel == "money" and walcl_figure.trust == "1 day old, hard number"
    assert second.filing_lines == []


@pytest.mark.asyncio
async def test_compute_deltas_runs_once_and_reports_failure(monkeypatch):
    collected = Collected(figures=[_figure()], filing_lines=["• x"], errors=["EIA error: X"])
    monkeypatch.setattr("app.agent.nodes.collect_figures", AsyncMock(return_value=collected))
    out = await compute_deltas_node({})
    assert out["deltas_done"] and out["figures"] == collected.figures and out["errors"] == ["EIA error: X"]
    assert await compute_deltas_node({"deltas_done": True}) == {}

    monkeypatch.setattr("app.agent.nodes.collect_figures", AsyncMock(side_effect=OSError("disk")))
    assert await compute_deltas_node({}) == {"deltas_done": True, "errors": ["Numbers error: OSError"]}


@pytest.mark.asyncio
async def test_synthesis_prompt_carries_figures_and_marks_background():
    llm = MagicMock()
    llm.ainvoke = AsyncMock(return_value=MagicMock(content="Liquidity rose."))
    state = {"summaries": [], "figures": [_figure(), _figure("COT:GOLD:spec_net", background=True)], "filing_lines": ["• filing"]}
    with patch("app.agent.nodes._get_sonnet", return_value=llm):
        out = await synthesize_node(state)
    prompt = llm.ainvoke.call_args[0][0][0].content
    assert out == {"synthesis": "Liquidity rose."}
    assert "6,758,063 $ millions" in prompt and "• filing" in prompt
    assert prompt.count("[background only]") == 1


@pytest.mark.asyncio
async def test_brief_goes_out_on_numbers_alone():
    state = {"summaries": [], "synthesis": "Liquidity rose.", "figures": [_figure()], "filing_lines": ["• filing"]}
    memory = MagicMock(store_brief=AsyncMock(), store_stories=AsyncMock(), cleanup_old=AsyncMock())
    with (
        patch("app.agent.nodes.BriefMemory", return_value=memory),
        patch("app.agent.nodes.send_brief", new_callable=AsyncMock, return_value=True) as send,
        patch("app.agent.nodes.send_failure_alert", new_callable=AsyncMock) as alert,
    ):
        out = await store_deliver_node(state)
    alert.assert_not_called()
    text = send.call_args[0][0]
    assert "NUMBERS\n• Fed balance sheet: 6,758,063" in text and "PAPERWORK\n• filing" in text
    assert "fred.stlouisfed.org" not in text  # no per-line links in the brief
    assert out["final_brief"] == text


def test_age_counts_from_the_readings_own_date():
    today = date(2026, 12, 29)
    assert fig.age(date(2026, 12, 29), today) == "today"
    assert fig.age(date(2026, 12, 28), today) == "1 day old"
    assert fig.age(date(2026, 11, 1), today) == "58 days old"


def test_pick_scales_by_channel_weight_and_caps_each_channel():
    figures = [
        _figure("JOBS", z=1.6, channel="people", weight="low"),     # 1.6 x 0.6 = 0.96
        _figure("FED", z=1.2, channel="money", weight="high"),      # 1.2 x 1.5 = 1.80
        _figure("RRP", z=1.1, channel="money", weight="high"),
        _figure("TGA", z=1.0, channel="money", weight="high"),      # third from money: skipped
        _figure("OIL", z=0.5, channel="energy", weight="normal"),
    ]
    assert [f.series_id for f in pick_figures(figures)] == ["FED", "RRP", "JOBS", "OIL"]


@pytest.mark.asyncio
async def test_cold_start_only_counts_recent_readings_as_new(tmp_path, monkeypatch):
    monkeypatch.setattr(fig, "fetch_fred", AsyncMock(return_value={"WALCL": _weekly("WALCL", [1.0, 2.0, 3.0])}))
    for name in ("fetch_eia", "fetch_cot", "fetch_psd"):
        monkeypatch.setattr(fig, name, AsyncMock(return_value={}))
    monkeypatch.setattr(fig, "fetch_current", AsyncMock(return_value=[]))
    monkeypatch.setattr(fig, "fetch_form4_buys", AsyncMock(return_value=[]))
    # WALCL's usual delay is 1 day; its newest reading (Dec 23) is 6 days old on Dec 29
    stale = await collect_figures(Store(tmp_path / "a.sqlite"), today=date(2026, 12, 29))
    assert stale.cold_start and not any(f.is_new for f in stale.figures)
    fresh = await collect_figures(Store(tmp_path / "b.sqlite"), today=date(2026, 12, 25))
    assert [f.series_id for f in fresh.figures if f.is_new] == ["WALCL"]


@pytest.mark.asyncio
async def test_synthesis_retries_then_falls_back_when_it_invents_a_number():
    figure = _figure()
    state = {"summaries": [], "figures": [figure], "filing_lines": []}

    def llm(*texts):
        m = MagicMock()
        m.ainvoke = AsyncMock(side_effect=[MagicMock(content=t) for t in texts])
        return m

    # First draft converts units itself (6.76 trillion); the retry quotes the line exactly
    good = llm("The Fed balance sheet is about $6.76 trillion.", "The Fed balance sheet rose 8,384 to 6,758,063.")
    with patch("app.agent.nodes._get_sonnet", return_value=good):
        out = await synthesize_node(state)
    assert out == {"synthesis": "The Fed balance sheet rose 8,384 to 6,758,063."}
    assert "6.76" in good.ainvoke.call_args_list[1][0][0][0].content  # the retry names the bad number

    bad = llm("Up to $6.76 trillion.", "Now $6.8 trillion.")
    with patch("app.agent.nodes._get_sonnet", return_value=bad):
        out = await synthesize_node(state)
    assert out["errors"] == ["Synthesis stated unsupported numbers; plain summary used instead"]
    assert out["synthesis"].startswith("Largest move in today's numbers: Fed balance sheet: 6,758,063")


@pytest.mark.asyncio
async def test_run_notes_appear_in_the_brief_when_something_failed():
    state = {
        "summaries": [], "synthesis": "s", "figures": [_figure()], "filing_lines": [],
        "errors": ["Scoring failed for 20 stories", "Scoring failed for 20 stories", "EIA error: ReadTimeout"],
    }
    memory = MagicMock(store_brief=AsyncMock(), store_stories=AsyncMock(), cleanup_old=AsyncMock())
    with (
        patch("app.agent.nodes.BriefMemory", return_value=memory),
        patch("app.agent.nodes.send_brief", new_callable=AsyncMock, return_value=True) as send,
    ):
        await store_deliver_node(state)
    text = send.call_args[0][0]
    assert "RUN NOTES\n• Scoring failed for 20 stories\n• EIA error: ReadTimeout\n\nSources: " in text


def _deliver():
    memory = MagicMock(store_brief=AsyncMock(), store_stories=AsyncMock(), cleanup_old=AsyncMock())
    return (
        patch("app.agent.nodes.BriefMemory", return_value=memory),
        patch("app.agent.nodes.send_brief", new_callable=AsyncMock, return_value=True),
    )


@pytest.mark.asyncio
async def test_brief_has_one_link_and_the_references_page_has_the_rest():
    from app.models import Reference, StoryBullet

    state = {
        "summaries": [StoryBullet(headline="Strike", context="What happened", url="https://news/1")],
        "synthesis": "s", "figures": [_figure()],
        "filing_lines": ["• Schedule 13D on Target Corp [filed 2026-12-28, 1 day old; tested]"],
        "filing_refs": [Reference(section="Paperwork", label="Schedule 13D on Target Corp", url="https://sec/1")],
    }
    memory_patch, send_patch = _deliver()
    with memory_patch, send_patch as send:
        await store_deliver_node(state)
    text = send.call_args[0][0]
    assert text.count("http") == 1
    assert text.splitlines()[-1].startswith("Sources: https://morning-brief-agent.fly.dev/refs/20")

    day, body, refs = Store().get_brief()
    assert body == text and text.endswith(f"/refs/{day}")
    assert [(r.section, r.url) for r in refs] == [
        ("Stories", "https://news/1"),
        ("Numbers", "https://fred.stlouisfed.org/series/WALCL"),
        ("Paperwork", "https://sec/1"),
    ]


@pytest.mark.asyncio
async def test_brief_is_trimmed_to_one_telegram_message():
    from app.delivery.telegram import MAX_MESSAGE_LEN, _split_message
    from app.models import Reference, StoryBullet

    state = {
        "summaries": [StoryBullet(headline=f"Story {i}", context="c" * 420, url=f"https://news/{i}") for i in range(8)],
        "synthesis": "s" * 400,
        "figures": [_figure(f"S{i}", channel=f"ch{i}") for i in range(6)],
        "filing_lines": [f"• Schedule 13D on Company {i} " + "x" * 80 for i in range(5)],
        "filing_refs": [Reference(section="Paperwork", label=f"Company {i}", url=f"https://sec/{i}") for i in range(5)],
    }
    memory_patch, send_patch = _deliver()
    with memory_patch, send_patch as send:
        await store_deliver_node(state)
    text = send.call_args[0][0]
    assert len(text) <= MAX_MESSAGE_LEN and len(_split_message(text)) == 1
    assert "Story 0" in text and text.splitlines()[-1].startswith("Sources: ")
    # References list only what made it into the brief
    _, _, refs = Store().get_brief()
    kept_filings = text.count("Schedule 13D on Company")
    assert kept_filings < 5 and sum(r.section == "Paperwork" for r in refs) == kept_filings
