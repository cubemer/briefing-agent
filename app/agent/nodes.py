from __future__ import annotations

import asyncio
import logging
import operator
from datetime import datetime, timezone
from typing import Annotated, TypedDict
from zoneinfo import ZoneInfo

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import HumanMessage

from app.agent.figures import collect_figures, figure_line, figure_reference, pick_figures
from app.agent.number_guard import unsupported_numbers
from app.agent.prompts import (
    COMPLETENESS_PROMPT,
    GROUP_PROMPT,
    SCORE_PROMPT,
    SUMMARIZE_PROMPT,
    SYNTHESIZE_PROMPT,
)
from app.config import settings
from app.delivery.telegram import send_brief, send_failure_alert
from app.delivery.telegram import MAX_MESSAGE_LEN
from app.memory.pinecone import BriefMemory
from app.memory.store import Store
from app.models import (
    BriefOutput,
    Completeness,
    EventGroups,
    Reference,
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
MIN_DESCRIPTION = 40  # characters; below this there is nothing to summarize
MAX_NOTES = 5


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
    filing_refs: list  # app.models.Reference, one per filing line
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
        "Numbers: %d series, %d new readings; %d filing lines%s",
        len(collected.figures), sum(f.is_new for f in collected.figures), len(collected.filing_lines),
        " (cold start: no history on file)" if collected.cold_start else "",
    )
    return {
        "figures": collected.figures,
        "filing_lines": collected.filing_lines,
        "filing_refs": collected.filing_refs,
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
    failed = 0

    async def score_batch(batch: list[Story]) -> list[Story]:
        nonlocal failed
        listing = "\n\n".join(
            f"id: {i}\ntitle: {s.title}\ndescription: {s.description}"
            for i, s in enumerate(batch)
        )
        result = None
        for attempt in (1, 2):  # one retry, then give the batch up and say so
            try:
                result = await _ask(llm, ScoreBatch, SCORE_PROMPT.format(stories=listing))
                break
            except Exception as e:
                logger.error("Scoring failed for a batch of %d (attempt %d): %s", len(batch), attempt, e)
        if result is None:
            failed += len(batch)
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

    # Most relevant first; at equal score a story with a description beats one without
    scored.sort(
        key=lambda s: (s.relevance_score, len(s.description.strip()) >= MIN_DESCRIPTION),
        reverse=True,
    )
    logger.info("Score filter: %d/%d stories pass threshold", len(scored), len(stories))

    errors = [f"Scoring failed for {failed} stories"] if failed else []
    events, group_error = await _group_events(llm, scored)
    if group_error:
        errors.append(group_error)
    out: dict = {"filtered_stories": events}
    if errors:
        out["errors"] = errors
    return out


async def _group_events(llm, stories: list[Story]) -> tuple[list[Story], str | None]:
    """Fold stories on the same event into the best-scored one. `stories` is best first.

    Returns the lead stories in their original order, and an error if grouping failed
    (in which case every story is kept).
    """
    for s in stories:
        s.also_reported = 0
    if len(stories) < 2:
        return stories, None
    listing = "\n\n".join(
        f"id: {i}\ntitle: {s.title}\ndescription: {s.description[:200]}"
        for i, s in enumerate(stories)
    )
    try:
        result = await _ask(llm, EventGroups, GROUP_PROMPT.format(stories=listing))
    except Exception as e:
        logger.error("Event grouping failed, keeping all %d stories: %s", len(stories), e)
        return stories, "Duplicate grouping failed; some bullets may repeat an event"

    seen: set[int] = set()
    leads: list[int] = []
    for group in result.groups:
        ids = sorted({i for i in group if 0 <= i < len(stories) and i not in seen})
        if not ids:
            continue
        seen.update(ids)
        stories[ids[0]].also_reported = len(ids) - 1  # lowest id is the best scored
        leads.append(ids[0])
    leads += [i for i in range(len(stories)) if i not in seen]  # ids the model left out
    kept = [stories[i] for i in sorted(leads)]
    logger.info("Event grouping: %d stories cover %d events", len(stories), len(kept))
    return kept, None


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
        if len(story.description.strip()) < MIN_DESCRIPTION:
            # Nothing to summarize: print the headline alone rather than pad it
            return StoryBullet(
                headline=story.title, context="", url=story.url, topic=topic,
                also_reported=story.also_reported,
            )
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
        return StoryBullet(
            headline=headline, context=context, url=story.url, topic=topic,
            also_reported=story.also_reported,
        )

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
        [figure_line(f) for f in shown]
        + [figure_line(f) + " [background only]" for f in background]
    )
    prompt = SYNTHESIZE_PROMPT.format(
        bullets=bullets_text or "(none)",
        figures=figures_text or "(none)",
        filings="\n".join(filing_lines) or "(none)",
    )

    sources = [bullets_text, figures_text, *filing_lines]
    today = datetime.now(timezone.utc)
    allowed = {today.day, today.month, today.year}

    async def draft(extra: str = "") -> str:
        response = await llm.ainvoke([HumanMessage(content=prompt + extra)])
        text = _get_text(response.content).strip()
        if not text:
            raise ValueError("empty reply")
        return text

    try:
        text = await draft()
        invented = unsupported_numbers(text, sources, allowed)
        if invented:
            logger.warning("Synthesis used numbers it was not given: %s. Retrying once.", invented)
            text = await draft(
                "\n\nYour previous draft used numbers that are not in the material above: "
                + ", ".join(invented)
                + ". Rewrite it using only numbers that appear above, copied exactly."
            )
            invented = unsupported_numbers(text, sources, allowed)
        if invented:
            logger.error("Synthesis still used unsupported numbers: %s. Using plain summary.", invented)
            return {
                "synthesis": _plain_synthesis(summaries, shown, filing_lines),
                "errors": ["Synthesis stated unsupported numbers; plain summary used instead"],
            }
        return {"synthesis": text}
    except Exception as e:
        logger.error("Synthesis failed: %s", e)
        return {
            "synthesis": "Brief synthesis unavailable.",
            "errors": [f"Synthesis error: {e}"],
        }


def _plain_synthesis(summaries, shown, filing_lines) -> str:
    """A summary built without the model, from lines that are already verified."""
    parts = []
    if summaries:
        parts.append(f"Top story: {summaries[0].headline}.")
    if shown:
        parts.append("Largest move in today's numbers: " + figure_line(shown[0])[2:] + ".")
    if filing_lines:
        parts.append(f"{len(filing_lines)} new filing lines below.")
    return " ".join(parts) or "No significant stories today."


def brief_day() -> str:
    """The brief's date where it is read. A late-evening run in Denver is still that day."""
    return datetime.now(ZoneInfo("America/Denver")).strftime("%Y-%m-%d")


async def store_deliver_node(state: BriefingState) -> dict:
    """Node 7: Store in Pinecone and deliver via Telegram."""
    summaries = state.get("summaries", [])
    synthesis = state.get("synthesis", "")
    errors = state.get("errors", [])
    summaries = list(summaries)
    shown = pick_figures(state.get("figures") or [])
    filing_lines = list(state.get("filing_lines") or [])
    filing_refs = list(state.get("filing_refs") or [])

    # Nothing at all to say: send the failure alert
    if not summaries and not shown and not filing_lines:
        error_msg = "; ".join(errors) if errors else "No stories passed filters"
        await send_failure_alert(
            error_msg, settings.telegram_bot_token, settings.telegram_chat_id
        )
        return {"final_brief": "", "errors": [error_msg]}

    # Format the brief
    today = brief_day()
    notes = [e if len(e) <= 160 else e[:157] + "..." for e in dict.fromkeys(errors)][:MAX_NOTES]
    refs_url = f"{settings.public_url.rstrip('/')}/refs/{today}"

    def build() -> str:
        return BriefOutput(
            date=today, synthesis=synthesis, bullets=summaries,
            figures=[figure_line(f) for f in shown], filings=filing_lines,
            notes=notes, refs_url=refs_url,
        ).format()

    # One Telegram message, always: trim from the least important end until it fits
    formatted = build()
    while len(formatted) > MAX_MESSAGE_LEN and (filing_lines or shown or len(summaries) > 1):
        if filing_lines:
            filing_lines.pop()
            if len(filing_refs) > len(filing_lines):
                filing_refs.pop()
        elif shown:
            shown.pop()
        else:
            summaries.pop()
        formatted = build()

    # The sources behind every line that made it in, for the references page
    refs = (
        [Reference(section="Stories", label=b.headline, url=b.url) for b in summaries]
        + [figure_reference(f) for f in shown]
        + filing_refs
    )
    def save() -> None:
        store = Store()
        try:
            store.save_brief(today, formatted, refs)
            store.save_picks(today, [f.series_id for f in shown])
        finally:
            store.close()

    try:
        await asyncio.to_thread(save)
    except Exception as e:
        logger.error("Could not save the references page: %s", type(e).__name__)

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
