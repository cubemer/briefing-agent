"""Tests for the LangGraph pipeline wiring."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.agent.graph import briefing_graph
from app.models import TOPIC_WEIGHTS, Completeness, ScoreBatch, Story, StorySummary


def _make_story(title="Test", url="https://example.com", topic_scores=None):
    s = Story(url=url, title=title, source="test", description=f"Desc for {title}")
    if topic_scores:
        s.topic_scores = topic_scores
        s.relevance_score = max(topic_scores.values())
    return s


def _scores(stories):
    return ScoreBatch(
        scores=[
            {
                "id": i,
                "topic_scores": dict.fromkeys(TOPIC_WEIGHTS, 0.0) | s.topic_scores,
                "relevance_score": max(s.topic_scores.values()),
            }
            for i, s in enumerate(stories)
        ]
    )


def _structured_llm(*replies):
    llm = MagicMock()
    llm.with_structured_output.return_value.ainvoke = AsyncMock(side_effect=replies)
    return llm


def _initial_state():
    return {
        "stories": [],
        "filtered_stories": [],
        "summaries": [],
        "synthesis": "",
        "final_brief": "",
        "retry_count": 0,
        "expanded_queries": [],
        "errors": [],
        "route": "",
    }


def test_graph_compiles():
    """Graph should compile without errors."""
    assert briefing_graph is not None


def test_graph_has_all_nodes():
    """Graph should have all 8 pipeline nodes."""
    graph = briefing_graph.get_graph()
    node_names = {node.name for node in graph.nodes.values() if node.name not in ("__start__", "__end__")}
    expected = {"ingest", "compute_deltas", "memory_filter", "score_filter", "completeness_check", "summarize", "synthesize", "store_deliver"}
    assert expected == node_names


@pytest.mark.asyncio
async def test_full_pipeline_smoke():
    """End-to-end smoke test with all external calls mocked."""
    stories = [
        _make_story("Geopolitics News", "https://a.com", {"geopolitics": 0.9}),
        _make_story("AI Breakthrough", "https://b.com", {"ai_ml": 0.95}),
        _make_story("RISC-V Update", "https://c.com", {"embedded": 0.8}),
    ]

    # One scoring call for the batch, then one summary per story
    mock_haiku = _structured_llm(
        _scores(stories),
        *[StorySummary(headline=s.title, context=f"About {s.title}") for s in stories],
    )
    mock_sonnet = AsyncMock()
    mock_sonnet.ainvoke = AsyncMock(
        return_value=MagicMock(content="Big moves in geopolitics and AI today.")
    )

    mock_memory = MagicMock()
    mock_memory.filter_seen = AsyncMock(return_value=stories)
    mock_memory.store_brief = AsyncMock()
    mock_memory.store_stories = AsyncMock()
    mock_memory.cleanup_old = AsyncMock()

    with (
        patch("app.agent.nodes.fetch_newsapi", new_callable=AsyncMock, return_value=stories),
        patch("app.agent.nodes.fetch_gdelt", new_callable=AsyncMock, return_value=[]),
        patch("app.agent.nodes.fetch_rss", new_callable=AsyncMock, return_value=[]),
        patch("app.agent.nodes.BriefMemory", return_value=mock_memory),
        patch("app.agent.nodes._get_haiku", return_value=mock_haiku),
        patch("app.agent.nodes._get_sonnet", return_value=mock_sonnet),
        patch("app.agent.nodes.send_brief", new_callable=AsyncMock, return_value=True),
    ):
        result = await briefing_graph.ainvoke(_initial_state())

    assert result["final_brief"]
    assert "BRIEF" in result["final_brief"]
    assert len(result["summaries"]) == 3
    assert result["synthesis"]


@pytest.mark.asyncio
async def test_pipeline_completeness_retry():
    """Pipeline should retry ingest when completeness check fails."""
    # First ingest: only 1 story, not enough coverage
    first_story = _make_story("Lone Story", "https://a.com")

    # Second ingest: enough stories after retry
    retry_stories = [
        _make_story("Geo", "https://b.com", {"geopolitics": 0.9}),
        _make_story("AI", "https://c.com", {"ai_ml": 0.8}),
        _make_story("Embedded", "https://d.com", {"embedded": 0.7}),
    ]

    ingest_call_count = 0

    async def mock_newsapi(*args, **kwargs):
        nonlocal ingest_call_count
        ingest_call_count += 1
        if ingest_call_count == 1:
            return [first_story]
        return retry_stories

    # Score the lone story, suggest queries, score the retry batch, then summarize
    mock_haiku = _structured_llm(
        _scores([_make_story(topic_scores={"ai_ml": 0.5})]),
        Completeness(
            complete=False, suggested_queries=["geopolitics", "embedded systems"], reasoning="thin"
        ),
        _scores(retry_stories),
        *[StorySummary(headline=s.title, context="ctx") for s in retry_stories],
    )

    mock_sonnet = AsyncMock()
    mock_sonnet.ainvoke = AsyncMock(return_value=MagicMock(content="Synthesis."))

    mock_memory = MagicMock()
    mock_memory.filter_seen = AsyncMock(side_effect=lambda stories: stories)
    mock_memory.store_brief = AsyncMock()
    mock_memory.store_stories = AsyncMock()
    mock_memory.cleanup_old = AsyncMock()

    with (
        patch("app.agent.nodes.fetch_newsapi", new_callable=AsyncMock, side_effect=mock_newsapi),
        patch("app.agent.nodes.fetch_gdelt", new_callable=AsyncMock, return_value=[]),
        patch("app.agent.nodes.fetch_rss", new_callable=AsyncMock, return_value=[]),
        patch("app.agent.nodes.BriefMemory", return_value=mock_memory),
        patch("app.agent.nodes._get_haiku", return_value=mock_haiku),
        patch("app.agent.nodes._get_sonnet", return_value=mock_sonnet),
        patch("app.agent.nodes.send_brief", new_callable=AsyncMock, return_value=True),
    ):
        result = await briefing_graph.ainvoke(_initial_state())

    # Should have retried at least once
    assert ingest_call_count >= 2
    assert result["final_brief"]


@pytest.mark.asyncio
async def test_pipeline_empty_sources_sends_failure():
    """If all sources return nothing, failure alert should fire."""
    mock_memory = MagicMock()
    mock_memory.filter_seen = AsyncMock(return_value=[])

    with (
        patch("app.agent.nodes.fetch_newsapi", new_callable=AsyncMock, return_value=[]),
        patch("app.agent.nodes.fetch_gdelt", new_callable=AsyncMock, return_value=[]),
        patch("app.agent.nodes.fetch_rss", new_callable=AsyncMock, return_value=[]),
        patch("app.agent.nodes.BriefMemory", return_value=mock_memory),
        patch("app.agent.nodes.send_failure_alert", new_callable=AsyncMock) as mock_alert,
        patch("app.agent.nodes._get_haiku", return_value=AsyncMock(ainvoke=AsyncMock(return_value=MagicMock(content='{"suggested_queries":["test"]}')))),
    ):
        result = await briefing_graph.ainvoke(_initial_state())

    mock_alert.assert_called()
    assert result["final_brief"] == ""
