---
paths:
  - "app/features/**/*.py"
---

# Backend vertical slices

These load when you work in `app/features/`.

- One use case per file in `app/features/<module>/use_cases/<verb>_<noun>.py`. It holds the request
  model, the endpoint and the logic, and exposes `router = APIRouter()` with no prefix or tags.
  Name it after the BE handler: `Contacts/Cqrs/CreateContact` → `contacts/use_cases/create_contact.py`.
- Start each slice with a docstring: `"""METHOD /path: what it does for the user."""`.
- A request or response model used by one slice lives in that slice. Move it to the module's
  `schemas.py` only when a second slice or another module needs it. Don't rename models that
  are already in the API: their names appear in OpenAPI.
- Logic needed by two or more slices, or by another module, goes in `service.py` (domain logic)
  or `dependencies.py` (loaders like `get_<thing>_or_404`, auth guards). Slices never import
  other slices.
- Another module may import this module's `models`, `schemas`, `service` and `dependencies`,
  never its `use_cases`.
- Register the slice in the module's `router.py` tuple. Order matters when paths overlap: a
  static path (`/stream`) must come before `/{id}`.
- Keep endpoints thin enough to read top to bottom. No repositories, mediators or interfaces
  for a single implementation: the SQLAlchemy session is the unit of work.
- Tenant isolation is automatic (`app/core/tenancy.py`). Don't add `tenant_id` filters on
  `TenantOwned` models. `Membership` and `User` are not tenant-owned: filter those by
  `ctx.tenant_id` yourself. Opting out with `skip_tenant_filter` needs a comment saying why.
- Admin-only writes take `AdminCtx`; everything else staff does takes `Ctx`.
- Close the session (`await db.close()`) before long work: streaming responses and agent runs.
- Async all the way: no blocking I/O in endpoints (use `await`, or `run_in_threadpool` for CPU
  or sync library work such as PDF parsing of big files).
- Any change to `models.py` needs a migration in `migrations/versions/`
  (`uv run alembic revision --autogenerate -m "..."`, then review it). Never edit a migration
  that has already been applied somewhere; add a new one.
