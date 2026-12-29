from __future__ import annotations

import asyncio
import logging
import operator
from datetime import datetime, timezone
from typing import Annotated, TypedDict

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import HumanMessage

from app.agent.figures import collect_figures, figure_line, pick_figures
from app.agent.prompts import (
    COMPLETENESS_PROMPT,
    SCORE_PROMPT,
    SUMMARIZE_PROMPT,
    SYNTHESIZE_PROMPT,
)
from app.config import settings
from app.delivery.telegram import send_brief, send_failure_alert
from app.memory.pinecone import BriefMemory
from app.models import (
    BriefOutput,
    Completeness,
    ScoreBatch,
    Story,
    StoryBullet,
    StorySummary,
)
from app.sources.gdelt import fetch_gdelt
from app.sources.newsapi import fetch_newsapi
from app.sources.rss import fetch_rss

logger = logging.getLogger(__name__)

SCORE_BATCH = 20  # stories per scoring call


class BriefingState(TypedDict):
    stories: Annotated[list[Story], operator.add]
    filtered_stories: list[Story]
    summaries: list[StoryBullet]
    synthesis: str
    final_brief: str
    retry_count: int
    expanded_queries: list[str]
    errors: Annotated[list[str], operator.add]
    route: str
    figures: list  # app.agent.figures.Figure, computed in Python from stored numbers
    filing_lines: list[str]
    deltas_done: bool


def _get_text(content) -> str:
    """Extract text from LLM response content (may be str or list of blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(block["text"])
            elif hasattr(block, "text"):
                parts.append(block.text)
        return "\n".join(parts)
    return str(content)


async def _ask(llm, schema, prompt: str):
    """Call the model and return a validated instance of schema. Raises if there is none."""
    result = await llm.with_structured_output(schema, method="json_schema").ainvoke(
        [HumanMessage(content=prompt)]
    )
    if not isinstance(result, schema):
        raise ValueError(f"No {schema.__name__} in the model's reply")
    return result


def _get_haiku() -> ChatAnthropic:
    return ChatAnthropic(
        model=settings.scoring_model,
        api_key=settings.anthropic_api_key,
        max_tokens=16000,  # thinking counts toward this cap
        effort="low",
    )


def _get_sonnet() -> ChatAnthropic:
    return ChatAnthropic(
        model=settings.synthesis_model,
        api_key=settings.anthropic_api_key,
        max_tokens=16000,
        effort="medium",
    )


async def ingest_node(state: BriefingState) -> dict:
    """Node 1: Ingest stories from all sources."""
    queries = state.get("expanded_queries") or None

    try:
        newsapi_stories, gdelt_stories, rss_stories = await asyncio.gather(
            fetch_newsapi(queries=queries, api_key=settings.newsapi_key),
            fetch_gdelt(queries=queries),
            fetch_rss(),
        )
    except Exception as e:
        logger.error("Ingest failed: %s", e)
        return {"stories": [], "errors": [f"Ingest error: {e}"]}

    all_stories = newsapi_stories + gdelt_stories + rss_stories

    # Deduplicate by content_hash
    seen_hashes: set[str] = set()
    # Include hashes from previously ingested stories (retry case)
    for s in state.get("stories", []):
        seen_hashes.add(s.content_hash)

    unique: list[Story] = []
    for story in all_stories:
        if story.content_hash not in seen_hashes and story.url:
            seen_hashes.add(story.content_hash)
            unique.append(story)

    logger.info("Ingested %d unique stories (%d total raw)", len(unique), len(all_stories))
    return {"stories": unique}


async def compute_deltas_node(state: BriefingState) -> dict:
    """Fetch numbers and filings, store them, and compute what changed. Runs once per brief."""
    if state.get("deltas_done"):
        return {}  # the completeness loop came back round; the numbers have not changed
    try:
        collected = await collect_figures()
    except Exception as e:
        logger.error("Numbers and filings failed: %s", e)
        return {"deltas_done": True, "errors": [f"Numbers error: {type(e).__name__}"]}
    logger.info(
        "Numbers: %d series, %d new readings; %d filing lines",
        len(collected.figures), sum(f.is_new for f in collected.figures), len(collected.filing_lines),
    )
    return {
        "figures": collected.figures,
        "filing_lines": collected.filing_lines,
        "deltas_done": True,
        "errors": collected.errors,
    }


async def memory_filter_node(state: BriefingState) -> dict:
    """Node 2: Filter out stories we've already briefed on."""
    stories = state.get("stories", [])
    if not stories:
        return {"filtered_stories": []}

    try:
        memory = BriefMemory()
        novel = await memory.filter_seen(stories)
        logger.info("Memory filter: %d/%d stories are novel", len(novel), len(stories))
        return {"filtered_stories": novel}
    except Exception as e:
        logger.error("Memory filter failed, passing all stories through: %s", e)
        return {
            "filtered_stories": stories,
            "errors": [f"Memory filter error: {e}"],
        }


async def score_filter_node(state: BriefingState) -> dict:
    """Node 3: Score each story against topic weights and filter."""
    stories = state.get("filtered_stories", [])
    if not stories:
        return {"filtered_stories": []}

    llm = _get_haiku()

    async def score_batch(batch: list[Story]) -> list[Story]:
        listing = "\n\n".join(
            f"id: {i}\ntitle: {s.title}\ndescription: {s.description}"
            for i, s in enumerate(batch)
        )
        try:
            result = await _ask(llm, ScoreBatch, SCORE_PROMPT.format(stories=listing))
        except Exception as e:
            logger.error("Scoring failed for a batch of %d: %s", len(batch), e)
            return []
        by_id = {r.id: r for r in result.scores}
        kept = []
        for i, story in enumerate(batch):
            if i not in by_id:
                logger.warning("No score returned for '%s'", story.title)
                continue
            story.topic_scores = by_id[i].topic_scores.model_dump()
            story.relevance_score = by_id[i].relevance_score
            if story.relevance_score >= settings.relevance_threshold:
                kept.append(story)
        return kept

    batches = [stories[i : i + SCORE_BATCH] for i in range(0, len(stories), SCORE_BATCH)]
    scored = [s for kept in await asyncio.gather(*map(score_batch, batches)) for s in kept]

    # Sort by relevance descending
    scored.sort(key=lambda s: s.relevance_score, reverse=True)
    logger.info("Score filter: %d/%d stories pass threshold", len(scored), len(stories))
    return {"filtered_stories": scored}


async def completeness_check_node(state: BriefingState) -> dict:
    """Node 4: Check if we have enough signal to produce a brief."""
    stories = state.get("filtered_stories", [])
    retry_count = state.get("retry_count", 0)

    # If we've maxed out retries, proceed with what we have
    if retry_count >= settings.max_retries:
        logger.info("Max retries reached, proceeding with %d stories", len(stories))
        return {"route": "continue"}

    # Check coverage
    high_topics = {"geopolitics", "ai_ml", "embedded"}
    covered = set()
    for story in stories:
        for topic, score in story.topic_scores.items():
            if topic in high_topics and score > 0.3:
                covered.add(topic)

    has_enough_stories = len(stories) >= 3
    has_enough_coverage = len(covered) >= 2

    if has_enough_stories and has_enough_coverage:
        logger.info("Completeness check passed: %d stories, topics: %s", len(stories), covered)
        return {"route": "continue"}

    # Need more signal — generate expanded queries
    try:
        llm = _get_haiku()
        stories_desc = "\n".join(
            f"- {s.title} (topics: {s.topic_scores})" for s in stories
        )
        prompt = COMPLETENESS_PROMPT.format(stories=stories_desc)
        queries = (await _ask(llm, Completeness, prompt)).suggested_queries
    except Exception as e:
        logger.error("Completeness LLM call failed: %s", e)
        queries = list(high_topics - covered)

    logger.info("Completeness check: retrying with expanded queries: %s", queries)
    return {
        "route": "retry",
        "retry_count": retry_count + 1,
        "expanded_queries": queries,
    }


def route_completeness(state: BriefingState) -> str:
    """Router function for the completeness check conditional edge."""
    return state.get("route", "continue")


async def summarize_node(state: BriefingState) -> dict:
    """Node 5: Summarize each story into a bullet."""
    stories = state.get("filtered_stories", [])
    stories = stories[: settings.max_brief_bullets]  # Cap at max bullets

    llm = _get_haiku()

    async def summarize(story: Story) -> StoryBullet:
        topic = max(story.topic_scores, key=story.topic_scores.get, default="")
        try:
            data = await _ask(
                llm,
                StorySummary,
                SUMMARIZE_PROMPT.format(
                    title=story.title, description=story.description, url=story.url
                ),
            )
            headline, context = data.headline, data.context
        except Exception as e:
            logger.error("Summarize failed for '%s': %s", story.title, e)
            headline, context = story.title, story.description[:100]
        return StoryBullet(headline=headline, context=context, url=story.url, topic=topic)

    summaries = list(await asyncio.gather(*map(summarize, stories)))
    return {"summaries": summaries}


async def synthesize_node(state: BriefingState) -> dict:
    """Node 6: Generate TL;DR synthesis."""
    summaries = state.get("summaries", [])
    figures = state.get("figures") or []
    filing_lines = state.get("filing_lines") or []
    shown = pick_figures(figures)
    if not summaries and not shown and not filing_lines:
        return {"synthesis": "No significant stories today."}

    llm = _get_sonnet()
    bullets_text = "\n".join(
        f"• {b.headline} — {b.context}" for b in summaries
    )
    background = [f for f in figures if f.background and f.is_new]
    figures_text = "\n".join(
        [figure_line(f, link=False) for f in shown]
        + [figure_line(f, link=False) + " [background only]" for f in background]
    )
    prompt = SYNTHESIZE_PROMPT.format(
        bullets=bullets_text or "(none)",
        figures=figures_text or "(none)",
        filings="\n".join(filing_lines) or "(none)",
    )

    try:
        response = await llm.ainvoke([HumanMessage(content=prompt)])
        text = _get_text(response.content).strip()
        if not text:
            raise ValueError("empty reply")
        return {"synthesis": text}
    except Exception as e:
        logger.error("Synthesis failed: %s", e)
        return {
            "synthesis": "Brief synthesis unavailable.",
            "errors": [f"Synthesis error: {e}"],
        }


async def store_deliver_node(state: BriefingState) -> dict:
    """Node 7: Store in Pinecone and deliver via Telegram."""
    summaries = state.get("summaries", [])
    synthesis = state.get("synthesis", "")
    errors = state.get("errors", [])
    figure_lines = [figure_line(f) for f in pick_figures(state.get("figures") or [])]
    filing_lines = state.get("filing_lines") or []

    # Nothing at all to say: send the failure alert
    if not summaries and not figure_lines and not filing_lines:
        error_msg = "; ".join(errors) if errors else "No stories passed filters"
        await send_failure_alert(
            error_msg, settings.telegram_bot_token, settings.telegram_chat_id
        )
        return {"final_brief": "", "errors": [error_msg]}

    # Format the brief
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    brief = BriefOutput(
        date=today, synthesis=synthesis, bullets=summaries,
        figures=figure_lines, filings=filing_lines,
    )
    formatted = brief.format()

    # Store in Pinecone
    try:
        memory = BriefMemory()
        urls = [b.url for b in summaries]
        await memory.store_brief(formatted, urls)
        await memory.store_stories(state.get("filtered_stories", []))
        await memory.cleanup_old()
    except Exception as e:
        logger.error("Memory storage failed: %s", e)

    # Send to Telegram
    success = await send_brief(
        formatted, settings.telegram_bot_token, settings.telegram_chat_id
    )
    if not success:
        logger.error("Telegram delivery failed")

    return {"final_brief": formatted}
