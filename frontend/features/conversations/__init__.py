"""Staff inbox. Backend: app/features/conversations (+ ai runs and reply-now)."""

from features import PageSpec

PAGE = PageSpec(title_key="inbox", icon="💬", url_path="inbox", default=True, permission="conversations.read")
