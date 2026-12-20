"""RouterService — classifies a user message and picks one Skill to handle it.

The router is a small Haiku LLM call. It receives the user message + recent
conversation tail + the skill catalog (name, description, when_to_use), and
returns a single skill name. On any error or unknown response, falls back to
the configured fallback skill (typically "manager", the broadest toolbox).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from opentelemetry import trace

from src.services.skill_registry import Skill

logger = logging.getLogger(__name__)
_tracer = trace.get_tracer("mazkir.router")


@dataclass
class RouterDecision:
    skill: str
    reason: str
    # Cards the router judged the message to be about (spec §11): real names only.
    cards: tuple[str, ...] = ()

MAX_ROUTER_CARDS = 3


class RouterService:
    def __init__(self, claude, fallback_skill: str = "mazkir"):
        self.claude = claude
        self.fallback_skill = fallback_skill

    def pick(
        self, user_msg: str, recent_messages: list[dict], skills: list[Skill],
        cards: Any = None,
    ) -> RouterDecision:
        """The skill for this message, as its own `router.pick` span (fast-lane spec §11.1).

        With a card index the same call also names up to 3 cards the message is about.
        """
        with _tracer.start_as_current_span("router.pick") as span:
            decision = self._pick(user_msg, recent_messages, skills, cards)
            span.set_attribute("router.skill", decision.skill)
            span.set_attribute("router.reason", decision.reason[:200])
            span.set_attribute("router.cards", ", ".join(decision.cards))
            return decision

    def _pick(
        self,
        user_msg: str,
        recent_messages: list[dict],
        skills: list[Skill],
        cards: Any = None,
    ) -> RouterDecision:
        catalog = [
            {
                "name": s.name,
                "description": s.description,
                "when_to_use": s.when_to_use,
            }
            for s in skills
        ]
        known = {s.name for s in skills}

        extra: dict[str, Any] = {}
        if cards is not None:
            try:
                extra = {"card_lines": cards.index_lines(), "card_names": cards.names()}
            except Exception:
                logger.warning("could not list cards for the router", exc_info=True)

        try:
            try:
                choice = self.claude.create_router_choice(
                    user_msg=user_msg,
                    recent_messages=recent_messages,
                    skill_catalog=catalog,
                    **extra,
                )
            except Exception as e:
                if not extra.get("card_names"):
                    raise                       # no cards were sent: nothing to drop
                # Cards must never take routing down: a card set the API
                # refuses (or a slow call it made) gets one retry without them.
                logger.warning("Router call with cards failed (%s) — retrying without cards", e)
                extra = {}
                choice = self.claude.create_router_choice(
                    user_msg=user_msg,
                    recent_messages=recent_messages,
                    skill_catalog=catalog,
                )
        except Exception as e:
            # ERROR, not WARNING: the fallback skill may lack the tools this
            # message needs, and a skill without the tool is where a reply
            # claiming work that never ran comes from.
            logger.error("Router LLM call failed: %s — falling back to %s", e, self.fallback_skill)
            return RouterDecision(
                skill=self.fallback_skill,
                reason=f"fallback: router error ({e})",
            )

        picked = choice.get("skill")
        reason = choice.get("reason", "")

        if picked not in known:
            logger.error(
                "Router picked unknown skill %r — falling back to %s",
                picked, self.fallback_skill,
            )
            return RouterDecision(
                skill=self.fallback_skill,
                reason=f"fallback: router picked unknown skill {picked!r}",
            )

        logger.info(
            "router_pick",
            extra={
                "event_type": "router_pick",
                "skill": picked,
                "reason": reason,
            },
        )
        return RouterDecision(skill=picked, reason=reason,
                              cards=self._real_cards(choice, cards) if extra else ())

    @staticmethod
    def _real_cards(choice: dict, cards: Any) -> tuple[str, ...]:
        """The first 3 named cards that still resolve; the enum is a request, this is the check."""
        names = choice.get("cards")
        if cards is None or not isinstance(names, list):
            return ()
        kept: list[str] = []
        for name in names:
            try:
                found = isinstance(name, str) and cards.get(name) is not None
            except Exception:
                found = False
            if found and name not in kept:
                kept.append(name)
            if len(kept) == MAX_ROUTER_CARDS:
                break
        return tuple(kept)
