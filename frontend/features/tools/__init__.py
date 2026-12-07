"""What the AI can call: built-in tools, MCP servers and API tools, one tab each.
Backend: app/features/ai (built-in tools and access rules); MCP servers and API tools follow."""

from features import PageSpec

PAGE = PageSpec(title_key="tools", icon="🧰", url_path="tools", permission="tools.read")
