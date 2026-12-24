# shahagent-py

Python port of the ShahAgent core: FastAPI, async SQLAlchemy, an AI agent on the Anthropic
Messages API, and a Streamlit staff app. `README.md` is for new users; the details are
in `docs/`. Read the one for your task: `architecture.md` (layout), `ai.md` (agent, models, limits), `knowledge.md`, `tools.md`
(tools, subagents, workflows), `public-api.md`, `permissions.md` (roles, isolation), `observability.md`, `setup.md` (database,
migrations, API tour). Update it when behaviour changes.

## Commands (uv)

```powershell
uv sync --all-groups
docker compose up -d db           # PostgreSQL + pgvector; the app and the tests need it
uv run pytest                     # Claude and embeddings are faked, no API keys needed
uv run ruff check .               # lint (a hook also runs ruff on every .py file Claude edits)
uv run ruff format .
uv run uvicorn app.main:app --reload --port 8000              # applies pending migrations on startup
uv run alembic revision --autogenerate -m "what changed"      # after any models.py change; review it
uv run --group frontend streamlit run frontend/app.py   # staff UI on 8501, needs the API
```

Before finishing: `uv run ruff check .` and `uv run pytest` both pass.

## Architecture: vertical slices

Backend and frontend are both organized by feature, and the feature names match
`../ShahAgent-BE/ShahAgent/Features/<Module>` so ports stay one to one.

- Backend: `app/features/<module>/use_cases/<verb>_<noun>.py` is one use case (request model +
  endpoint + logic), like a BE `Cqrs/<UseCase>` folder. Shared pieces sit beside it: `models.py`,
  `schemas.py`, `service.py`, `dependencies.py`. `router.py` composes the slices. Modules are
  registered once in `FEATURES` (`app/features/__init__.py`).
- Frontend: `frontend/features/<module>/` with `api.py`, `page.py`, `strings.py`. `frontend/core/`
  is the shared kernel. Registered in `FEATURE_PACKAGES` (`frontend/features/__init__.py`).
- Slices never import other slices. Cross-module code goes through `service.py`,
  `dependencies.py`, `schemas.py` or `models.py`.

Detailed rules load automatically from `.claude/rules/` when you touch those folders.

## Rules

- Never bypass tenant isolation. Tenant-owned models mix in `TenantOwned`. Use
  `.execution_options(skip_tenant_filter=True)` only for a lookup that truly has to cross
  workspaces, and say why in a comment.
- Don't hold a DB session open while Claude is generating or while streaming. Follow `features/ai`.
- Keep the public API stable: don't rename paths, fields or schema names without saying so.
- Every UI string in EN and AZ.
- Use current Claude model IDs from settings, not hard-coded old ones.
- Never read or commit `.env`. `shahagent.db` is a local dev database.

## Skills in this project

- `add-use-case`: one new endpoint as a slice, with tests and frontend wiring.
- `add-module`: port or create a whole module (backend, tests, Streamlit page).
- `add-ai-tool`: a new agent tool with strict schema, guards and fake-Claude tests.
