"""Workflows: reusable jobs built from input fields, steps (AI or tool) and an output template, run
by hand here and later by outside systems. Backend: app/features/workflows."""

from features import PageSpec

PAGE = PageSpec(title_key="workflows", icon="🔀", url_path="workflows", permission="workflows.read")
