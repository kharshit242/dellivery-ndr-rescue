import httpx
import pytest
import pytest_asyncio
import respx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import Base
from app.services.tms_client import TMSClient


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_dropped_response_reuses_exact_idempotency_key(db_session):
    seen_keys: list[str] = []
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        assert request.headers["Authorization"] == "Bearer test-key"
        seen_keys.append(request.headers["Idempotency-Key"])
        if call_count == 1:
            # Simulates TMS succeeding on write, then dropping HTTP response
            raise httpx.RemoteProtocolError("Server disconnected without sending a response")
        if call_count == 2:
            return httpx.Response(500, json={"error": "transient failure"})
        return httpx.Response(200, json={"status": "reattempt_scheduled", "deduped": True})

    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.post("/v1/shipments/DLV100/reattempt").mock(side_effect=handler)
        client = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        client._sleep_backoff = lambda attempt: _noop()  # fast tests

        outbox = await client.schedule_reattempt(
            db_session, "test-key", "DLV100", date_iso="2026-12-24", slot="evening"
        )
        assert outbox.status == "succeeded"
        assert len(seen_keys) == 3
        assert len(set(seen_keys)) == 1  # Identical Idempotency-Key across all 3 attempts!

        # Second call with same payload must short-circuit locally (zero extra HTTP calls)
        outbox_again = await client.schedule_reattempt(
            db_session, "test-key", "DLV100", date_iso="2026-12-24", slot="evening"
        )
        assert outbox_again.id == outbox.id
        assert call_count == 3
        await client.aclose()


@pytest.mark.asyncio
async def test_pagination_stops_on_next_page_null():
    with respx.mock(base_url="https://mock-tms.local") as mock:
        mock.get("/v1/ndr", params={"status": "open", "page": "1", "per_page": "50"}).mock(
            return_value=httpx.Response(
                200,
                json={"items": [{"ndr_id": "N1", "awb": "A1"}], "next_page": 2},
            )
        )
        mock.get("/v1/ndr", params={"status": "open", "page": "2", "per_page": "50"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        {"ndr_id": "N1", "awb": "A1"},  # duplicate across pages
                        {"ndr_id": "N2", "awb": "A2"},
                    ],
                    "next_page": None,
                },
            )
        )
        client = TMSClient("https://mock-tms.local", rate_limit_per_min=600)
        results = [item async for item in client.iter_ndrs("test-key")]
        assert [r["ndr_id"] for r in results] == ["N1", "N2"]
        await client.aclose()


async def _noop():
    return None