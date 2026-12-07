"""Feature slices, named after the backend modules in app/features/.

Each slice:
    api.py       the backend calls this feature makes (one function per endpoint)
    page.py      `render()` for the Streamlit page; UI only, calls api.py
    strings.py   STRINGS = {"en": {...}, "az": {...}} for text only this feature uses
    __init__.py  PAGE (a PageSpec) if the feature has a page in the signed-in navigation

Adding a feature = create the folder and add its name to FEATURE_PACKAGES.
"""

from dataclasses import dataclass

# Order is the navigation order. "auth" has no nav entry: it is the signed-out page.
FEATURE_PACKAGES = [
    "auth",
    "conversations",
    "contacts",
    "knowledge",
    "ai",
    "tools",
    "subagents",
    "workflows",
    "api_keys",
    "widget",
    "workspaces",
    "roles",
]


@dataclass(frozen=True)
class PageSpec:
    title_key: str
    icon: str
    url_path: str
    default: bool = False
    permission: str | None = None  # hidden from members without it
