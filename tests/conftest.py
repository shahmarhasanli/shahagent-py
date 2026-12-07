import os
import tempfile
from types import SimpleNamespace

# Tests need PostgreSQL with pgvector (docker compose up -d db, or TEST_DATABASE_URL). The test
# database is created on first run and rebuilt from the migrations at the start of every run.
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://shahagent:shahagent@localhost:5432/shahagent_test"
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret"
os.environ["VOYAGE_API_KEY"] = ""  # no real embeddings calls; tests install a fake embedder
os.environ["KNOWLEDGE_WORKER_ENABLED"] = "false"  # tests run ingestion jobs with the `ingest` fixture
os.environ["AI_MAINTENANCE_WORKER_ENABLED"] = "false"  # tests call ai.worker.worker.run_once()
os.environ["WORKFLOW_WORKER_ENABLED"] = "false"  # tests run queued workflow runs with workflows.worker.drain()
os.environ["WEBHOOK_WORKER_ENABLED"] = "false"  # tests send webhooks with api_keys.worker.worker.drain()
os.environ["STORAGE_DIR"] = tempfile.mkdtemp(prefix="shahagent-test-storage-")

import asyncio  # noqa: E402

import httpx  # noqa: E402
import httpx2  # noqa: E402
import pytest  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
from mcp_types import ToolAnnotations  # noqa: E402
from sqlalchemy import make_url, text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.core import outbound  # noqa: E402
from app.core.ratelimit import limiter  # noqa: E402
from app.db import Base, engine, run_migrations  # noqa: E402
from app.features.ai import llm  # noqa: E402
from app.features.knowledge import embeddings, rerank  # noqa: E402
from app.main import app  # noqa: E402


async def _create_test_database() -> None:
    url = make_url(TEST_DATABASE_URL)
    admin = create_async_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            exists = await conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database})
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    finally:
        await admin.dispose()


@pytest.fixture(scope="session", autouse=True)
async def database():
    """Empty the test database, then build it with the Alembic migrations (not create_all), so a
    broken or missing migration fails the run."""
    await _create_test_database()
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await run_migrations()
    yield
    await engine.dispose()


@pytest.fixture(autouse=True)
async def fresh_db(database):
    limiter.reset()
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
async def owner(client):
    r = await client.post(
        "/api/auth/register",
        json={
            "email": "owner@example.com",
            "password": "password123",
            "full_name": "Owner",
            "workspace_name": "Acme Vet",
        },
    )
    assert r.status_code == 201, r.text
    data = r.json()
    tenant_id = data["workspaces"][0]["id"]
    return {"Authorization": f"Bearer {data['access_token']}", "X-Tenant-Id": tenant_id}


@pytest.fixture
def teammate(client, owner):
    """Add a member to the owner's workspace and return their headers (and user id as "user_id")."""

    async def add(name: str = "agent", role: str = "agent") -> dict:
        email = f"{name}@example.com"
        r = await client.post(
            "/api/workspace/members",
            headers=owner,
            json={"email": email, "full_name": name.title(), "password": "password123", "role": role},
        )
        assert r.status_code == 201, r.text
        login = (await client.post("/api/auth/login", json={"email": email, "password": "password123"})).json()
        headers = {"Authorization": f"Bearer {login['access_token']}", "X-Tenant-Id": owner["X-Tenant-Id"]}
        return {**headers, "user_id": r.json()["user_id"]}

    return add


def headers_of(member: dict) -> dict:
    """The HTTP headers of a `teammate` (without its user_id)."""
    return {k: v for k, v in member.items() if k != "user_id"}


# ---------- knowledge ingestion ----------


@pytest.fixture
def ingest():
    """Run the queued knowledge ingestion jobs now (the background worker is off in tests)."""
    from app.features.knowledge.worker import worker

    return worker.drain


@pytest.fixture
def add_knowledge(client, owner, ingest):
    """Add a text document the AI may use with customers and index it, for tests that just need
    searchable knowledge. (New documents are staff-only unless a visibility is given.)"""

    async def add(title: str, content: str, headers: dict | None = None, visibility: str = "customer_safe") -> dict:
        r = await client.post(
            "/api/knowledge/documents/text",
            headers=headers or owner,
            json={"title": title, "content": content, "visibility": visibility},
        )
        assert r.status_code == 202, r.text
        await ingest()
        return r.json()

    return add


# ---------- fake Claude ----------


# The fake replaces the Anthropic SDK client under LangChain's ChatAnthropic (llm.get_client), so
# `calls` holds the real request LangChain built and replies go through its real parsing.


def text_block(text):
    return {"type": "text", "text": text}


def tool_block(id_, name, input_):
    return {"type": "tool_use", "id": id_, "name": name, "input": input_}


def response(content, stop_reason="end_turn", stop_details=None, cache_read=0, cache_write=0):
    from anthropic.types.beta import BetaMessage

    return BetaMessage.model_validate(
        {
            "id": "msg_fake",
            "type": "message",
            "role": "assistant",
            "model": "fake",
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "stop_details": stop_details,
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": cache_write,
            },
        }
    )


class FakeBatches:
    """Message Batches: created batches stay in progress until the test calls `finish`."""

    def __init__(self):
        self.created: dict[str, list[dict]] = {}
        self.ended: dict[str, object] = {}

    async def create(self, requests):
        batch_id = f"batch_{len(self.created) + 1}"
        self.created[batch_id] = list(requests)
        return SimpleNamespace(id=batch_id, processing_status="in_progress")

    async def retrieve(self, batch_id):
        return SimpleNamespace(id=batch_id, processing_status="ended" if batch_id in self.ended else "in_progress")

    def finish(self, batch_id, reply=lambda request: "context"):
        """End the batch; `reply(request)` gives each request's text (None: the request errored)."""
        self.ended[batch_id] = reply

    async def results(self, batch_id):
        reply = self.ended[batch_id]

        async def entries():
            for request in self.created[batch_id]:
                text = reply(request)
                if text is None:
                    yield SimpleNamespace(custom_id=request["custom_id"], result=SimpleNamespace(type="errored"))
                else:
                    message = response([text_block(text)])
                    yield SimpleNamespace(
                        custom_id=request["custom_id"], result=SimpleNamespace(type="succeeded", message=message)
                    )

        return entries()


class _Raw:
    def __init__(self, parsed):
        self._parsed = parsed

    async def parse(self):
        return self._parsed


class FakeClaude:
    """Scripted replies, in order; an exception in the script is raised by that call."""

    def __init__(self, scripted):
        self.scripted = list(scripted)
        self.calls = []
        self.batches = FakeBatches()
        raw = SimpleNamespace(create=self._create_raw)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create, with_raw_response=raw))
        self.messages = SimpleNamespace(create=self._create, with_raw_response=raw, batches=self.batches)

    async def _create(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        reply = self.scripted.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    async def _create_raw(self, **kwargs):
        # Through the public attributes, so a test can wrap `beta.messages.create`.
        create = self.beta.messages.create if "betas" in kwargs else self.messages.create
        return _Raw(await create(**kwargs))


@pytest.fixture
def fake_claude(monkeypatch):
    def install(*responses):
        fake = FakeClaude(responses)
        monkeypatch.setattr(llm, "get_client", lambda: fake)
        return fake

    return install


# ---------- fake embeddings ----------

# Words in one group share a direction, so "jab" finds "vaccination" with no word in common.
_CONCEPTS = [{"rabies", "vaccination", "vaccine", "jab", "shot"}, {"open", "opening", "hours", "saturday"}]


class FakeEmbedder:
    """fail=True fails every call; fail_times=N fails only the first N calls. Reports one token per word."""

    def __init__(self, fail: bool = False, fail_times: int = 0):
        self.model = get_settings().embedding_model
        self.fail = fail
        self.fail_times = fail_times
        self.calls: list[tuple[list[str], str]] = []
        self.tokens_used = 0

    async def embed(self, texts, input_type):
        self.calls.append((list(texts), input_type))
        if self.fail or len(self.calls) <= self.fail_times:
            raise httpx.ConnectError("embeddings provider unreachable")
        self.tokens_used += sum(len(t.split()) for t in texts)
        return [self._vector(t) for t in texts]

    @staticmethod
    def _vector(text_):
        words = set(text_.lower().replace("?", " ").replace(".", " ").split())
        vec = [0.0] * get_settings().embedding_dimensions
        for axis, group in enumerate(_CONCEPTS):
            vec[axis] = float(len(words & group))
        if not any(vec):
            vec[-1] = 1.0  # unrelated text points somewhere else entirely
        return vec


@pytest.fixture
def fake_embedder(monkeypatch):
    def install(fail: bool = False, fail_times: int = 0):
        fake = FakeEmbedder(fail, fail_times)
        monkeypatch.setattr(embeddings, "get_embedder", lambda: fake)
        return fake

    return install


# ---------- fake reranker ----------


def _rerank_terms(text_):
    words = set(text_.lower().replace("?", " ").replace(".", " ").replace(",", " ").split())
    return words | {f"concept:{i}" for i, group in enumerate(_CONCEPTS) if words & group}


class FakeReranker:
    """Scores a document by the share of the query's words (and concepts) it contains."""

    model = "fake-rerank"

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls: list[tuple[str, list[str]]] = []
        self.tokens_used = 0

    async def rerank(self, query, documents):
        self.calls.append((query, list(documents)))
        if self.fail:
            raise httpx.ConnectError("rerank provider unreachable")
        self.tokens_used += sum(len(query.split()) + len(d.split()) for d in documents)
        wanted = _rerank_terms(query)
        return [len(wanted & _rerank_terms(d)) / max(len(wanted), 1) for d in documents]


@pytest.fixture
def fake_reranker(monkeypatch):
    def install(fail: bool = False):
        fake = FakeReranker(fail)
        monkeypatch.setattr(rerank, "get_reranker", lambda: fake)
        return fake

    return install


# ---------- MCP servers and secrets (tools tests) ----------


class _Recorder:
    """ASGI wrapper that remembers the Authorization header of each request to the MCP server."""

    def __init__(self, app):
        self.app, self.auth = app, []

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            self.auth.append(dict(scope["headers"]).get(b"authorization", b"").decode())
        await self.app(scope, receive, send)


@pytest.fixture
async def mcp_server(monkeypatch):
    server = MCPServer("orders")

    @server.tool(annotations=ToolAnnotations(read_only_hint=True))
    def get_order(order_id: str) -> str:
        """Look up an order by its id."""
        return f"order {order_id} shipped"

    @server.tool()
    def cancel_order(order_id: str) -> str:
        """Cancel an order."""
        if order_id == "X":
            raise ValueError("order X can't be cancelled")
        return f"order {order_id} cancelled"

    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    recorder = _Recorder(app)
    monkeypatch.setattr(outbound, "mcp_transport", lambda: httpx2.ASGITransport(app=recorder))
    # The server's lifespan must start and stop in one task; pytest runs fixture setup and
    # teardown in different ones, so a background task holds it open.
    started, stop = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(hold())
    await started.wait()
    yield recorder
    stop.set()
    await task


@pytest.fixture
def secret_key(monkeypatch):
    monkeypatch.setattr(get_settings(), "secrets_encryption_key", Fernet.generate_key().decode())
