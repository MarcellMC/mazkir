"""Thin wrapper around the Anthropic Claude API."""

import json
import logging
from collections.abc import Callable

import anthropic

logger = logging.getLogger(__name__)


class ClaudeService:
    """Claude API client for tool-use and simple completions."""

    def __init__(self, api_key: str):
        self.client = anthropic.Anthropic(api_key=api_key)

    def create(
        self,
        system: str,
        messages: list[dict],
        tools: list[dict] | None = None,
        model: str = "claude-sonnet-4-6",
        max_tokens: int = 4096,
        *,
        cache_static_prefix: str | None = None,
        stream: bool = False,
        on_chunk: Callable[[str], None] | None = None,
    ) -> anthropic.types.Message:
        """Claude API call with tool-use support.

        Args:
            system: Dynamic system prompt tail (current date, vault snapshot).
            messages: Conversation messages.
            tools: Tool definitions (optional).
            model: Model to use.
            max_tokens: Max tokens in response.
            cache_static_prefix: Static system prompt prefix (skill instructions +
                base guidelines + tool docs).  When provided the system arg is sent
                as a two-block list: the static prefix with ``cache_control`` set to
                ``{"type": "ephemeral"}`` followed by the dynamic tail without
                caching.  This enables Anthropic prompt caching (~10 % input cost
                reduction on cache hits).  When omitted the system arg is forwarded
                as-is (plain string — existing behaviour).
            stream: When True, use the streaming API and collect text deltas via
                ``on_chunk``.  Returns the final Message after the stream completes.
            on_chunk: Optional callback invoked with each text delta string when
                ``stream=True``.  Ignored in non-streaming mode.

        Returns:
            Raw Anthropic Message response.
        """
        if cache_static_prefix is not None:
            system_arg: str | list[dict] = [
                {
                    "type": "text",
                    "text": cache_static_prefix,
                    "cache_control": {"type": "ephemeral"},
                },
                {
                    "type": "text",
                    "text": system,
                },
            ]
        else:
            system_arg = system

        kwargs: dict = {
            "model": model,
            "system": system_arg,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if tools:
            kwargs["tools"] = tools

        if not stream:
            return self.client.messages.create(**kwargs)

        with self.client.messages.stream(**kwargs) as stream_ctx:
            for event in stream_ctx:
                if (
                    event.type == "content_block_delta"
                    and getattr(event.delta, "type", None) == "text_delta"
                ):
                    if on_chunk:
                        on_chunk(event.delta.text)
            return stream_ctx.get_final_message()

    def complete(
        self,
        prompt: str,
        system: str = "",
        model: str = "claude-haiku-4-5-20251001",
        max_tokens: int = 1024,
    ) -> str:
        """Simple single-turn completion. Used for summarization, etc.

        Args:
            prompt: User prompt.
            system: System prompt (optional).
            model: Model to use (defaults to Haiku for cost).
            max_tokens: Max tokens.

        Returns:
            Claude's response as plain text.
        """
        response = self.client.messages.create(
            model=model,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=max_tokens,
        )
        return response.content[0].text

    def create_router_choice(
        self,
        user_msg: str,
        recent_messages: list[dict],
        skill_catalog: list[dict],
        card_lines: list[str] | None = None,
        card_names: list[str] | None = None,
    ) -> dict:
        """Call Haiku with a structured prompt asking for a single skill name.

        Returns {"skill": <name>, "reason": <short string>}, plus "cards" (up to
        3 of `card_names`, which the schema holds to real names) when cards exist.
        """
        catalog_lines = "\n".join(
            f"- {s['name']}: {s['description']}\n  use when: {s['when_to_use']}"
            for s in skill_catalog
        )
        system = (
            "You are a router for the Mazkir personal assistant. "
            "Pick exactly one skill to handle the user's new message.\n\n"
            f"Available skills:\n{catalog_lines}\n\n"
            "Pick the single best match. When uncertain, pick 'mazkir'."
        )
        if card_names:
            system += (
                "\n\nMemory cards (pick up to 3 the message is about, directly or "
                "indirectly, or none):\n" + "\n".join(card_lines or [])
            )

        # The conversation is quoted inside one user message, not replayed as
        # turns. Replayed as turns, the router sits mid-chat in the assistant's
        # seat, and continuing the chat is its most natural output — it wrote
        # whole assistant replies here instead of a choice.
        transcript = "\n".join(
            f"{m['role']}: {m['content']}"
            for m in recent_messages
            if isinstance(m.get("content"), str)
        )
        content = (
            f"Recent conversation:\n{transcript}\n\nNew message to route:\n{user_msg}"
            if transcript else user_msg
        )

        properties = {
            "skill": {
                "type": "string",
                "enum": [s["name"] for s in skill_catalog],
            },
            "reason": {"type": "string"},
        }
        required = ["skill", "reason"]
        if card_names:
            # An empty enum is invalid JSON schema, so no cards means no property.
            properties["cards"] = {"type": "array", "items": {"type": "string", "enum": card_names}}
            required.append("cards")

        response = self.client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=192 if card_names else 128,
            system=system,
            messages=[{"role": "user", "content": content}],
            # Structured output: the reply is valid JSON naming a real skill,
            # by construction. Asking for JSON in the prompt only made it likely,
            # and every miss was silently routed to the fallback skill.
            output_config={
                "format": {
                    "type": "json_schema",
                    "schema": {
                        "type": "object",
                        "properties": properties,
                        "required": required,
                        "additionalProperties": False,
                    },
                },
            },
        )
        return json.loads(response.content[0].text)

    def create_fast_parse(
        self, *, system: str, content: str, schema: dict, model: str, timeout_s: float,
    ):
        """One structured-output call for the fast lane's parse (fast-lane spec §5).

        No retries and a short timeout: a slow parse is handed to the router
        rather than making the user wait for a second attempt. Returns the
        response itself, not its JSON: the parse reads `stop_reason` so a reply
        cut off at `max_tokens` is logged as that, not as a generic failure.
        1500 tokens holds 12 clauses; a longer reply is a model running away
        (it once listed invented tags until 3000), and the cap ends it early.
        Thinking is off explicitly, not by omission: Sonnet 5 thinks unless
        told not to, which blew the timeout and the cap on 11 of 100 parses.
        """
        return self.client.with_options(timeout=timeout_s, max_retries=0).messages.create(
            model=model,
            max_tokens=1500,
            thinking={"type": "disabled"},
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config={"format": {"type": "json_schema", "schema": schema}},
        )
