---
name: add-module
description: Port or create a whole feature module in shahagent-py (backend slices, models, tests and a Streamlit page), named after the ShahAgent-BE module. Use for "port the Tasks module", "add a calendar feature", or any new area with its own tables.
---

# Add a module

Read `.claude/rules/backend-slices.md` and `.claude/rules/frontend-slices.md` if they aren't loaded.

## 1. Plan before writing

- Name: the BE folder `../ShahAgent-BE/ShahAgent/Features/<Module>` in snake_case
  (`KnowledgeBase` → keep the existing `knowledge`; new ones follow the BE name, e.g. `tasks`).
- If porting, read the BE module's entities, `Cqrs/*` handlers and controller, and its doc in
  `../ShahAgent-BE/docs/` if there is one. List the use cases to port now and the ones to leave out.
- When it has more than ~5 use cases or new tables, plan in plan mode (see the workspace
  `CLAUDE.md`, "Planning") and get the plan approved before coding.

## 2. Backend

Create `app/features/<module>/`:

```
__init__.py
models.py        entities; tenant-owned tables mix in TenantOwned (app.core.tenancy)
schemas.py       DTOs used by more than one slice (usually <Thing>Out)
dependencies.py  get_<thing>_or_404 and other shared loaders (if needed)
service.py       logic shared with other slices/modules (if needed)
use_cases/__init__.py
use_cases/<verb>_<noun>.py   one per use case (see the add-use-case skill)
router.py        composes slices:
                 PREFIX = "/<module>"; router = APIRouter(tags=["<module>"])
                 for use_case in (...): router.include_router(use_case.router, prefix=PREFIX)
```

Then add `"<module>"` to `FEATURES` in `app/features/__init__.py`. That loads its models and
mounts its router under `/api`; `main.py` needs no change.

New tables and columns need an Alembic migration. With the database at head, run
`uv run alembic revision --autogenerate -m "<module>: add <tables>"`, then read the file in
`migrations/versions/`. Fix what autogenerate gets wrong (renames, data changes, extensions,
enum types to drop on downgrade). `tests/test_migrations.py` fails if a model has no migration.

## 3. Tests

`tests/test_<module>.py` through HTTP (`client`, `owner` fixtures):
- each use case's happy path and main error,
- a cross-workspace test: a second workspace can't list, read, change or delete the first's rows,
- role checks for admin-only slices.

## 4. Frontend

Create `frontend/features/<module>/` with `__init__.py` (`PAGE = PageSpec(...)`), `api.py`,
`page.py` (`render()`), `strings.py` (EN and AZ), and add it to `FEATURE_PACKAGES` in
`frontend/features/__init__.py` at the place it should appear in the navigation.

## 5. Docs and checks

- Add the module to the layout section of `docs/architecture.md` and remove it from "Next modules to port".
- If the AI should use the module (e.g. look up tasks), follow the add-ai-tool skill.

```powershell
uv run ruff check .
uv run pytest
```
