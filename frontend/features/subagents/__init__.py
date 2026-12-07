"""Subagents: helper agents the main AI calls as one tool, each with its own instructions, model and
tools. Backend: app/features/subagents."""

from features import PageSpec

PAGE = PageSpec(title_key="subagents", icon="🤖", url_path="subagents", permission="subagents.read")
