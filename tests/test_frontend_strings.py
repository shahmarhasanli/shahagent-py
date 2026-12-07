"""The Streamlit app's text: every key exists in EN and AZ, no key is defined twice, none is missing.

Reads the pure strings.py modules directly, so it runs without the `frontend` dependency group.
"""

import importlib
import re
import sys
from pathlib import Path

import pytest

from app.features.ai.models import RunPurpose
from app.features.mcp_connectors.catalog import PROVIDERS as MCP_CATALOG
from app.features.roles.service import PERMISSIONS

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
LANGS = ("en", "az")
# Keys built at runtime from API enums, e.g. t(f"status_{s}").
DYNAMIC = {
    "status_": ["open", "pending_human", "closed"],
    "doc_status_": ["uploaded", "processing", "ready", "failed"],
    "visibility_": ["internal", "customer_safe", "public"],
    "audience_": ["staff", "customer"],
    "source_": ["ai", "staff_search"],
    "provider_purpose_": ["embedding", "rerank"],
    # Every AI run purpose needs a label on the AI usage page.
    "run_purpose_": [v for k, v in vars(RunPurpose).items() if k.isupper()],
    "eval_mode_": ["retrieval", "answer"],
    # Every permission in the backend catalog needs a label on the Roles page.
    "permission_": [code.replace(".", "_") for code in PERMISSIONS],
    "tune_warning_": ["few_cases", "no_unanswerable"],
    "sender_": ["contact", "ai", "employee", "system"],
    "channel_": ["web_widget", "email", "phone", "whatsapp", "telegram", "instagram", "messenger"],
    "role_": ["owner", "admin", "agent"],
    "tool_for_": ["customer", "staff"],
    "conn_auth_": ["none", "bearer", "api_key", "basic", "oauth"],
    "sub_mode_": ["forward", "structured"],
    "sub_use_case_": ["customer", "staff"],
    "sub_source_": ["builtin", "mcp", "api"],
    "wf_source_": ["builtin", "mcp", "api", "subagent"],
    "wf_status_": ["queued", "running", "completed", "failed", "cancelled", "skipped"],
    "wf_on_error_": ["stop", "continue"],
    "ak_status_": ["active", "revoked", "expired"],
    "ak_delivery_": ["pending", "delivered", "failed"],
    "ak_run_": ["queued", "running", "completed", "failed", "cancelled"],
    "wf_op_": ["equals", "not_equals", "contains", "is_empty", "is_not_empty"],
    # Every field of the MCP catalog (backend) needs a label on its card.
    "mcp_catalog_field_": sorted({f.name for p in MCP_CATALOG for f in p.fields}),
}


@pytest.fixture(scope="module")
def sources() -> dict[str, dict]:
    sys.path.insert(0, str(FRONTEND))
    try:
        features = importlib.import_module("features")
        found = {"core": importlib.import_module("core.strings").STRINGS}
        for name in features.FEATURE_PACKAGES:
            found[name] = importlib.import_module(f"features.{name}.strings").STRINGS
        return found
    finally:
        sys.path.remove(str(FRONTEND))


def test_every_source_has_the_same_keys_in_en_and_az(sources):
    for name, strings in sources.items():
        assert set(strings["en"]) == set(strings["az"]), f"{name}: EN and AZ keys differ"


def test_no_key_is_defined_in_two_places(sources):
    seen: dict[str, str] = {}
    for name, strings in sources.items():
        for key in strings["en"]:
            assert key not in seen, f"{key!r} is in both {seen[key]} and {name}"
            seen[key] = name


def test_every_key_the_ui_uses_is_defined(sources):
    defined = {k for s in sources.values() for k in s["en"]}
    used = set()
    for path in FRONTEND.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        used |= set(re.findall(r"""\bt\(\s*["']([a-z0-9_]+)["']\s*[,)]""", text))
        used |= set(re.findall(r"""title_key=["']([a-z0-9_]+)["']""", text))
    for prefix, values in DYNAMIC.items():
        used |= {prefix + v for v in values}
    assert not used - defined, f"missing strings: {sorted(used - defined)}"
