from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Literal, TypeVar, cast

from google import genai
from google.genai import types
from openai import AsyncOpenAI
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import LlmUsageLog

logger = logging.getLogger("dellivery.llm_client")

# Official pricing per 1M tokens (USD) for live ₹/rescued shipment accounting
MODEL_PRICING_USD_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-2.5-flash": (0.15, 0.60),
    "nvidia/nemotron-3.5-super-vl-120b-a12b": (0.0, 0.0),
}

_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)

_NIM_JSON_EXAMPLE = (
    'Return ONLY a single JSON object (NOT a JSON schema) with these keys: '
    '{"intent":"reattempt|address_update|prepaid|rto|confirm_pending|reject_pending|'
    'close_politely|no_promise|redirect|opt_out|clarify",'
    '"language":"en|hinglish|hi|ta",'
    '"day_offset":null,"explicit_date":null,"slot":null,'
    '"address_line1":null,"address_landmark":null,"address_pincode":null,'
    '"rto_reason":null,"reply_text":"..."}'
)

_NIM_EXTRACT_EXAMPLE = (
    'Return ONLY a single JSON object (NOT a JSON schema) with these keys: '
    '{"intent":"reattempt|address_update|prepaid|rto|provide_slot|confirm_pending|reject_pending|'
    'close_politely|no_promise|redirect|opt_out|clarify",'
    '"language":"en|hinglish|hi|ta",'
    '"day_offset":null,"explicit_date":null,"slot":null,'
    '"address_line1":null,"address_landmark":null,"address_city":null,"address_pincode":null,'
    '"rto_reason":null,"faq_topic":"address_fee|courier_call|delivery_window|payment_options|none"}'
)

_NIM_VERBALIZE_EXAMPLE = (
    'Return ONLY a single JSON object (NOT a JSON schema) with this key: {"reply_text":"..."}'
)

FaqTopic = Literal["address_fee", "courier_call", "delivery_window", "payment_options", "none"]
_TModel = TypeVar("_TModel", bound=BaseModel)


class AgentDecision(BaseModel):
    intent: Literal[
        "reattempt",
        "address_update",
        "prepaid",
        "rto",
        "confirm_pending",
        "reject_pending",
        "close_politely",
        "no_promise",
        "redirect",
        "opt_out",
        "clarify",
    ]
    language: Literal["en", "hinglish", "hi", "ta"]
    day_offset: int | None = Field(
        default=None,
        description="0=today, 1=tomorrow/kal/कल/நாளை, 2=day after/parso/परसों/நாளை மறுநாள், 3=+3 days",
    )
    explicit_date: str | None = Field(default=None, description="YYYY-MM-DD if explicit date given")
    slot: Literal["morning", "afternoon", "evening"] | None = None
    address_line1: str | None = Field(
        default=None,
        description="House/flat/plot + apartment + street/area (keep [UNIT_X] tokens intact)",
    )
    address_landmark: str | None = None
    address_city: str | None = None
    address_pincode: str | None = None
    rto_reason: str | None = None
    reply_text: str = Field(description="Concise WhatsApp-style reply in the customer's exact script")


class AgentExtraction(BaseModel):
    """Stage 1 structured extraction schema (zero reply generation)."""

    intent: Literal[
        "reattempt",
        "address_update",
        "prepaid",
        "rto",
        "provide_slot",
        "confirm_pending",
        "reject_pending",
        "close_politely",
        "no_promise",
        "redirect",
        "opt_out",
        "clarify",
    ]
    language: Literal["en", "hinglish", "hi", "ta"]
    day_offset: int | None = Field(
        default=None,
        description="0=today, 1=tomorrow/kal/कल/நாளை, 2=day after/parso/परसों/நாளை மறுநாள், 3=+3 days",
    )
    explicit_date: str | None = Field(default=None, description="YYYY-MM-DD if explicit date given")
    slot: Literal["morning", "afternoon", "evening"] | None = None
    address_line1: str | None = Field(
        default=None,
        description="House/flat/plot + building/apartment + street/area (keep [UNIT_X] tokens intact)",
    )
    address_landmark: str | None = None
    address_city: str | None = None
    address_pincode: str | None = None
    rto_reason: str | None = None
    faq_topic: FaqTopic = "none"


class VerbalizedReply(BaseModel):
    """Stage 2 grounded reply schema."""

    reply_text: str = Field(description="Concise WhatsApp-style reply in the customer's exact script")


def _extract_json_payload(raw_text: str) -> str:
    cleaned = _THINK_TAG_RE.sub("", raw_text).strip()
    fence_match = _JSON_FENCE_RE.search(cleaned)
    if fence_match:
        return fence_match.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _build_gemini_http_options(timeout_ms: int = 7_000) -> types.HttpOptions:
    """Explicit HTTP timeout and disabled SDK retries for google-genai (AUD-23)."""
    kwargs: dict[str, Any] = {"timeout": timeout_ms}
    retry_cls = getattr(types, "HttpRetryOptions", None)
    if retry_cls is not None:
        kwargs["retry_options"] = retry_cls(attempts=1)
    return types.HttpOptions(**kwargs)


class LLMClient:
    OVERALL_DEADLINE_SECONDS = 15.0
    PER_PROVIDER_TIMEOUT_SECONDS = 7.0

    def __init__(self, settings: Settings):
        self.settings = settings
        self._gemini = None
        gemini_http_opts = _build_gemini_http_options(int(self.PER_PROVIDER_TIMEOUT_SECONDS * 1000))

        if settings.gemini_use_vertexai and settings.google_cloud_project:
            self._gemini = genai.Client(
                vertexai=True,
                project=settings.google_cloud_project,
                location=settings.google_cloud_location or "global",
                http_options=gemini_http_opts,
            )
            logger.info(
                "Initialized Gemini via Vertex AI ADC (project=%s, location=%s, model=%s)",
                settings.google_cloud_project,
                settings.google_cloud_location,
                settings.gemini_model,
            )
        elif settings.gemini_api_key:
            self._gemini = genai.Client(
                api_key=settings.gemini_api_key,
                vertexai=settings.gemini_use_vertexai,
                http_options=gemini_http_opts,
            )
            logger.info("Initialized Gemini via API key (model=%s)", settings.gemini_model)
        else:
            logger.warning("Gemini client NOT initialized (check GEMINI_USE_VERTEXAI + GOOGLE_CLOUD_PROJECT)")

        self._nim = (
            AsyncOpenAI(
                api_key=settings.nvidia_nim_api_key,
                base_url=settings.nvidia_nim_base_url,
                timeout=self.PER_PROVIDER_TIMEOUT_SECONDS,
                max_retries=0,
            )
            if settings.nvidia_nim_api_key
            else None
        )
        if self._nim is None:
            logger.warning("NVIDIA NIM fallback client NOT initialized (NVIDIA_NIM_API_KEY not set)")
        self._nim_schema = AgentDecision.model_json_schema()
        self._nim_extract_schema = AgentExtraction.model_json_schema()
        self._nim_verbalize_schema = VerbalizedReply.model_json_schema()

    def _compute_cost(self, model: str, input_tokens: int, output_tokens: int) -> tuple[float, float]:
        in_rate, out_rate = MODEL_PRICING_USD_PER_1M.get(model, (0.30, 2.50))
        cost_usd = (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0
        return cost_usd, cost_usd * self.settings.usd_to_inr_rate

    async def _call_gemini_schema(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        schema_cls: type[_TModel],
        temperature: float,
    ) -> tuple[_TModel, str, int, int]:
        assert self._gemini is not None
        model = self.settings.gemini_model
        resp = await asyncio.wait_for(
            self._gemini.aio.models.generate_content(
                model=model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    response_mime_type="application/json",
                    response_schema=schema_cls,
                    temperature=temperature,
                ),
            ),
            timeout=self.PER_PROVIDER_TIMEOUT_SECONDS,
        )
        parsed = schema_cls.model_validate_json(_extract_json_payload(resp.text or "{}"))
        usage = getattr(resp, "usage_metadata", None)
        input_tokens = int(getattr(usage, "prompt_token_count", 0) or 0) if usage else 0
        output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0) if usage else 0
        return parsed, model, input_tokens, output_tokens

    async def _call_nvidia_nim_schema(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        schema_cls: type[_TModel],
        schema_name: str,
        json_schema: dict[str, Any],
        example: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple[_TModel, str, int, int]:
        assert self._nim is not None
        model = self.settings.nvidia_nim_model
        messages = [
            {"role": "system", "content": f"{system_prompt}\n{example}"},
            {"role": "user", "content": user_prompt},
        ]

        try:
            completion = await self._nim.chat.completions.create(
                model=model,
                messages=cast(Any, messages),
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=cast(Any, {
                    "type": "json_schema",
                    "json_schema": {
                        "name": schema_name,
                        "schema": json_schema,
                    },
                }),
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )
        except Exception as schema_exc:
            status_code = getattr(schema_exc, "status_code", None)
            if status_code not in (400, 422):
                raise
            logger.warning("NIM json_schema rejected (%s); retrying once with json_object", type(schema_exc).__name__)
            completion = await self._nim.chat.completions.create(
                model=model,
                messages=cast(Any, messages),
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=cast(Any, {"type": "json_object"}),
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )

        raw = completion.choices[0].message.content or "{}"
        parsed = schema_cls.model_validate_json(_extract_json_payload(raw))
        input_tokens = int(completion.usage.prompt_tokens or 0) if completion.usage else 0
        output_tokens = int(completion.usage.completion_tokens or 0) if completion.usage else 0
        return parsed, model, input_tokens, output_tokens

    # Backward-compatible hooks retained for tests & subclasses
    async def _call_gemini(
        self, system_prompt: str, user_prompt: str
    ) -> tuple[AgentDecision, str, int, int]:
        return await self._call_gemini_schema(
            system_prompt, user_prompt, schema_cls=AgentDecision, temperature=0.0
        )

    async def _call_nvidia_nim(
        self, system_prompt: str, user_prompt: str
    ) -> tuple[AgentDecision, str, int, int]:
        return await self._call_nvidia_nim_schema(
            system_prompt,
            user_prompt,
            schema_cls=AgentDecision,
            schema_name="agent_decision",
            json_schema=self._nim_schema,
            example=_NIM_JSON_EXAMPLE,
            temperature=0.0,
            max_tokens=1024,
        )

    async def _call_gemini_extract(
        self, system_prompt: str, user_prompt: str
    ) -> tuple[AgentExtraction, str, int, int]:
        return await self._call_gemini_schema(
            system_prompt, user_prompt, schema_cls=AgentExtraction, temperature=0.0
        )

    async def _call_nvidia_nim_extract(
        self, system_prompt: str, user_prompt: str
    ) -> tuple[AgentExtraction, str, int, int]:
        return await self._call_nvidia_nim_schema(
            system_prompt,
            user_prompt,
            schema_cls=AgentExtraction,
            schema_name="agent_extraction",
            json_schema=self._nim_extract_schema,
            example=_NIM_EXTRACT_EXAMPLE,
            temperature=0.0,
            max_tokens=512,
        )

    async def _call_gemini_verbalize(
        self, system_prompt: str, user_prompt: str
    ) -> tuple[VerbalizedReply, str, int, int]:
        return await self._call_gemini_schema(
            system_prompt, user_prompt, schema_cls=VerbalizedReply, temperature=0.15
        )

    async def _call_nvidia_nim_verbalize(
        self, system_prompt: str, user_prompt: str
    ) -> tuple[VerbalizedReply, str, int, int]:
        return await self._call_nvidia_nim_schema(
            system_prompt,
            user_prompt,
            schema_cls=VerbalizedReply,
            schema_name="verbalized_reply",
            json_schema=self._nim_verbalize_schema,
            example=_NIM_VERBALIZE_EXAMPLE,
            temperature=0.15,
            max_tokens=512,
        )

    async def _run_with_fallback(
        self,
        db: AsyncSession | None,
        *,
        conversation_id: str | None,
        stage: str,
        gemini_fn: Any,
        nim_fn: Any,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        start = time.monotonic()
        primary = getattr(self.settings, "llm_primary_provider", "gemini").lower()
        order = ["nvidia_nim", "gemini"] if primary == "nvidia_nim" else ["gemini", "nvidia_nim"]

        result: Any | None = None
        used_provider = ""
        used_model = ""
        input_tokens = 0
        output_tokens = 0
        errors: list[str] = []

        budget = (
            min(self.OVERALL_DEADLINE_SECONDS, timeout_seconds)
            if timeout_seconds is not None
            else self.OVERALL_DEADLINE_SECONDS
        )
        min_remaining = 0.5 if timeout_seconds is None else 0.1
        deadline = start + budget

        for provider in order:
            remaining = deadline - time.monotonic()
            if remaining <= min_remaining:
                errors.append(f"{provider}: skipped (deadline {round(budget, 2)}s exceeded)")
                break

            if provider == "gemini" and self._gemini is not None:
                try:
                    result, used_model, input_tokens, output_tokens = await asyncio.wait_for(
                        gemini_fn(system_prompt, user_prompt),
                        timeout=min(self.PER_PROVIDER_TIMEOUT_SECONDS, remaining),
                    )
                    used_provider = "gemini"
                    break
                except Exception as exc:
                    errors.append(f"gemini: {type(exc).__name__}: {exc}")
                    logger.warning("Gemini %s failed (%s); trying fallback provider", stage, type(exc).__name__)

            elif provider == "nvidia_nim" and self._nim is not None:
                try:
                    result, used_model, input_tokens, output_tokens = await asyncio.wait_for(
                        nim_fn(system_prompt, user_prompt),
                        timeout=min(self.PER_PROVIDER_TIMEOUT_SECONDS, remaining),
                    )
                    used_provider = "nvidia_nim"
                    break
                except Exception as exc:
                    errors.append(f"nvidia_nim: {type(exc).__name__}: {exc}")
                    logger.warning("NVIDIA NIM %s failed (%s); trying fallback provider", stage, type(exc).__name__)

        if result is None:
            raise RuntimeError(f"All LLM providers failed ({stage}): {' | '.join(errors)}")

        latency_ms = int((time.monotonic() - start) * 1000)
        cost_usd, cost_inr = self._compute_cost(used_model, input_tokens, output_tokens)

        if db is not None:
            db.add(
                LlmUsageLog(
                    conversation_id=conversation_id,
                    provider=used_provider,
                    model=used_model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_usd=cost_usd,
                    cost_inr=cost_inr,
                    latency_ms=latency_ms,
                )
            )
            await db.flush()

        meta: dict[str, Any] = {
            "stage": stage,
            "provider": used_provider,
            "model": used_model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_inr": round(cost_inr, 5),
            "latency_ms": latency_ms,
        }
        return result, meta

    async def extract(
        self,
        db: AsyncSession | None,
        *,
        conversation_id: str | None,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
    ) -> tuple[AgentExtraction, dict[str, Any]]:
        """Stage 1 structured extraction (temperature=0.0, no reply_text)."""
        return await self._run_with_fallback(
            db,
            conversation_id=conversation_id,
            stage="extract",
            gemini_fn=self._call_gemini_extract,
            nim_fn=self._call_nvidia_nim_extract,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout_seconds=timeout_seconds,
        )

    async def verbalize(
        self,
        db: AsyncSession | None,
        *,
        conversation_id: str | None,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: float | None = None,
    ) -> tuple[VerbalizedReply, dict[str, Any]]:
        """Stage 2 grounded reply generation (temperature=0.15)."""
        return await self._run_with_fallback(
            db,
            conversation_id=conversation_id,
            stage="verbalize",
            gemini_fn=self._call_gemini_verbalize,
            nim_fn=self._call_nvidia_nim_verbalize,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout_seconds=timeout_seconds,
        )

    async def decide(
        self,
        db: AsyncSession | None,
        *,
        conversation_id: str | None,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[AgentDecision, dict[str, Any]]:
        """Legacy single-stage decision method retained for backward compatibility."""
        return await self._run_with_fallback(
            db,
            conversation_id=conversation_id,
            stage="decide",
            gemini_fn=self._call_gemini,
            nim_fn=self._call_nvidia_nim,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
