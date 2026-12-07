"""API keys: how a company's own systems start workflows (/api/v1), each with its own scope,
permissions and webhook. Backend: app/features/api_keys."""

from features import PageSpec

PAGE = PageSpec(title_key="api_keys", icon="🔑", url_path="api-keys", permission="api_keys.manage")
