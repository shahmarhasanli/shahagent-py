import os
import tempfile
from types import SimpleNamespace

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_tmp}/test.db"
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret"

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.core.ratelimit import limiter  # noqa: E402
from app.db import Base, engine  # noqa: E402
from app.features.ai import agent  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(autouse=True)
async def fresh_db():
    limiter.reset()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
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


# ---------- fake Claude ----------


def text_block(text):
    return SimpleNamespace(type="text", text=text)


def tool_block(id_, name, input_):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=input_)


def response(content, stop_reason="end_turn"):
    usage = SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=0)
    return SimpleNamespace(content=content, stop_reason=stop_reason, usage=usage, stop_details=None)


class FakeClaude:
    def __init__(self, scripted):
        self.scripted = list(scripted)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        # Snapshot messages: the agent mutates the list after the call.
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.scripted.pop(0)


@pytest.fixture
def fake_claude(monkeypatch):
    def install(*responses):
        fake = FakeClaude(responses)
        monkeypatch.setattr(agent, "get_client", lambda: fake)
        return fake

    return install
