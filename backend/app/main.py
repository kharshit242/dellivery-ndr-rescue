import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select

from app.api.chat_routes import router as chat_router
from app.api.eval_routes import router as eval_router
from app.api.ops_routes import router as ops_router
from app.config import get_settings
from app.db.models import BrandConfig
from app.db.session import AsyncSessionLocal, init_db
from app.services.llm_client import LLMClient
from app.services.orchestrator import NDROrchestrator
from app.services.poller import background_poll_loop
from app.services.security import SecurityMiddleware, validate_production_security
from app.services.tms_client import TMSClient

DEFAULT_BRAND_CONFIGS = [
    {
        "brand_name": "Dellivery",
        "tone": "warm_professional",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "support@dellivery.in",
    },
    {
        "brand_name": "Bewakoof",
        "tone": "friendly_casual",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "care@bewakoof.com",
    },
    {
        "brand_name": "Bombay Shaving Co",
        "tone": "warm_professional",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "care@bombayshavingcompany.com",
    },
    {
        "brand_name": "Lenskart Lite",
        "tone": "helpful_empathetic",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "support@lenskart.com",
    },
    {
        "brand_name": "Mamaearth",
        "tone": "warm_friendly",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "care@mamaearth.in",
    },
    {
        "brand_name": "Plum",
        "tone": "warm_friendly",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "hello@plumgoodness.com",
    },
    {
        "brand_name": "Snitch",
        "tone": "concise_direct",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "support@snitch.co.in",
    },
    {
        "brand_name": "Sugar Cosmetics",
        "tone": "formal_premium",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "hello@sugarcosmetics.com",
    },
    {
        "brand_name": "The Souled Store",
        "tone": "friendly_casual",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "connect@thesouledstore.com",
    },
    {
        "brand_name": "Wakefit",
        "tone": "helpful_empathetic",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "support@wakefit.co",
    },
    {
        "brand_name": "boAt",
        "tone": "friendly_casual",
        "allowed_actions": ["reattempt", "address_update", "prepaid", "rto"],
        "supported_languages": ["en", "hinglish", "hi", "ta"],
        "support_contact": "support@imaginemarketingindia.com",
    },
]


async def seed_brand_configs() -> None:
    async with AsyncSessionLocal() as session:
        for cfg in DEFAULT_BRAND_CONFIGS:
            exists = await session.scalar(
                select(BrandConfig).where(BrandConfig.brand_name == cfg["brand_name"])
            )
            if not exists:
                session.add(BrandConfig(**cfg))
        await session.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    validate_production_security(settings)
    await init_db()
    await seed_brand_configs()

    tms_client = TMSClient(
        base_url=settings.tms_base_url,
        rate_limit_per_min=settings.tms_rate_limit_per_min,
    )
    llm_client = LLMClient(settings)
    orchestrator = NDROrchestrator(tms_client=tms_client, llm_client=llm_client)

    app.state.tms_client = tms_client
    app.state.llm_client = llm_client
    app.state.orchestrator = orchestrator

    stop_event = asyncio.Event()
    poller_task: asyncio.Task | None = None
    if settings.enable_background_poller and settings.tms_api_key:
        poller_task = asyncio.create_task(
            background_poll_loop(settings, tms_client, orchestrator, stop_event)
        )

    yield

    stop_event.set()
    if poller_task:
        poller_task.cancel()
        try:
            await poller_task
        except asyncio.CancelledError:
            pass
    await tms_client.aclose()


_settings = get_settings()
_is_prod = _settings.environment.lower() == "production"

app = FastAPI(
    title="Dellivery NDR Rescue API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None if _is_prod else "/docs",
    redoc_url=None if _is_prod else "/redoc",
    openapi_url=None if _is_prod else "/openapi.json",
)

_cors_origins = [
    origin.strip()
    for origin in _settings.cors_allowed_origins.split(",")
    if origin.strip()
]

# SecurityMiddleware runs inside CORSMiddleware (last-added is outermost) so 413/429 keep CORS headers
app.add_middleware(
    SecurityMiddleware,
    max_body_bytes=_settings.max_request_body_bytes,
    rate_limit_per_min=_settings.rate_limit_requests_per_min,
    eval_rate_limit_per_min=_settings.eval_rate_limit_per_min,
    per_conversation_rate_limit_per_min=_settings.per_conversation_rate_limit_per_min,
    sandbox_ndr_rate_limit_per_hour=_settings.sandbox_ndr_rate_limit_per_hour,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins or ["http://localhost:3000"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(eval_router)
app.include_router(ops_router)
app.include_router(chat_router)


@app.get("/health")
async def health():
    settings = get_settings()
    return {
        "status": "ok",
        "primary_provider": settings.llm_primary_provider,
        "gemini_model": settings.gemini_model,
        "gemini_use_vertexai": settings.gemini_use_vertexai,
        "nvidia_nim_model": settings.nvidia_nim_model,
    }