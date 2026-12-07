"""Popular hosted MCP servers a workspace can connect in one step (a port of ShahAgent-BE
`McpRemoteCatalog`, same provider ids, endpoints and fields).

Most vendors sign in with MCP OAuth. Some also accept a personal access token. The three Google
servers have no automatic client registration, so they sign in through a platform OAuth app
(`MCP_OAUTH_PLATFORM_CLIENTS["google"]`), when one is configured.

Field values become part of a vendor hostname, so they are limited to DNS label characters.
"""

import re
from dataclasses import dataclass, field

_FIELD_VALUE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,60}$")
GOOGLE = "google"  # key of the platform OAuth app the Google servers share


class CatalogFieldError(ValueError):
    """A provider field is missing or not allowed. Safe to show to staff."""


@dataclass(frozen=True)
class Field:
    name: str  # also the {placeholder} in the endpoint template
    placeholder: str
    allowed_values: tuple[str, ...] = ()


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    description: str
    endpoint_template: str
    supports_access_token: bool = False
    fields: tuple[Field, ...] = field(default_factory=tuple)
    platform_client: str | None = None  # a platform OAuth app signs in (no client registration)


PROVIDERS: tuple[Provider, ...] = (
    Provider("linear", "Linear", "Issues, projects, and cycles.", "https://mcp.linear.app/mcp"),
    Provider("notion", "Notion", "Read and write pages and databases.", "https://mcp.notion.com/mcp"),
    Provider(
        "google-drive",
        "Google Drive",
        "Files, docs, and shared drives.",
        "https://drivemcp.googleapis.com/mcp/v1",
        platform_client=GOOGLE,
    ),
    Provider(
        "gmail",
        "Gmail",
        "Search, read, and draft email.",
        "https://gmailmcp.googleapis.com/mcp/v1",
        platform_client=GOOGLE,
    ),
    Provider(
        "google-calendar",
        "Google Calendar",
        "Events, availability, and calendars.",
        "https://calendarmcp.googleapis.com/mcp/v1",
        platform_client=GOOGLE,
    ),
    Provider("atlassian", "Jira & Confluence", "Atlassian issues and pages.", "https://mcp.atlassian.com/v1/mcp"),
    Provider("slack", "Slack", "Channels, messages, and users.", "https://mcp.slack.com/mcp"),
    Provider(
        "intercom",
        "Intercom",
        "Customer conversations, contacts, and help center.",
        "https://mcp.{region}.intercom.com/mcp",
        supports_access_token=True,
        fields=(Field("region", "us", ("us", "eu")),),
    ),
    Provider(
        "zendesk",
        "Zendesk",
        "Tickets, users, and help center.",
        "https://{subdomain}.zendesk.com/api/mcp",
        fields=(Field("subdomain", "my-company"),),
    ),
    Provider("hubspot", "HubSpot", "CRM contacts, deals, and notes.", "https://mcp.hubspot.com"),
    Provider("stripe", "Stripe", "Payments, customers, and invoices.", "https://mcp.stripe.com"),
    Provider(
        "paddle",
        "Paddle",
        "Subscriptions, products, and billing.",
        "https://mcp.paddle.com/mcp",
        supports_access_token=True,
    ),
    Provider(
        "paddle-sandbox",
        "Paddle Sandbox",
        "Sandbox subscriptions, products, and billing.",
        "https://sandbox-mcp.paddle.com/mcp",
        supports_access_token=True,
    ),
    Provider("airtable", "Airtable", "Bases, tables, and records.", "https://mcp.airtable.com/mcp"),
    Provider("asana", "Asana", "Tasks, projects, and workspaces.", "https://mcp.asana.com/v2/mcp"),
    Provider("clickup", "ClickUp", "Tasks, lists, and docs.", "https://mcp.clickup.com/mcp"),
    Provider("monday", "monday.com", "Boards, items, and workflows.", "https://mcp.monday.com/mcp"),
    Provider("paypal", "PayPal", "Payments, invoices, and disputes.", "https://mcp.paypal.com"),
    Provider(
        "shopify",
        "Shopify",
        "Orders, products, and inventory for one store.",
        "https://{shop}.myshopify.com/api/mcp",
        fields=(Field("shop", "my-store"),),
    ),
    Provider(
        "github",
        "GitHub",
        "Repositories, issues, and pull requests.",
        "https://api.githubcopilot.com/mcp/",
        supports_access_token=True,
    ),
)


def find(provider_id: str) -> Provider | None:
    wanted = provider_id.strip().lower()
    return next((p for p in PROVIDERS if p.id == wanted), None)


def endpoint_url(provider: Provider, values: dict[str, str | None] | None) -> str:
    """The provider's endpoint with its fields filled in. Raises CatalogFieldError."""
    url = provider.endpoint_template
    values = values or {}
    for f in provider.fields:
        value = (values.get(f.name) or "").strip()
        if not value and f.allowed_values and f.placeholder in f.allowed_values:
            value = f.placeholder  # a choice with a default
        if not value:
            raise CatalogFieldError(f"{f.name} is required for {provider.name}")
        if f.allowed_values:
            match = next((a for a in f.allowed_values if a.lower() == value.lower()), None)
            if match is None:
                raise CatalogFieldError(f"{f.name} must be one of: {', '.join(f.allowed_values)}")
            value = match
        elif not _FIELD_VALUE.match(value):
            raise CatalogFieldError(f"{f.name} may only contain letters, numbers and hyphens")
        url = url.replace("{" + f.name + "}", value)
    # Intercom's US host is mcp.intercom.com, not mcp.us.intercom.com.
    return url.replace("://mcp.us.intercom.com", "://mcp.intercom.com")
