---
name: add-use-case
description: Add one endpoint (a use case) to an existing shahagent-py module as a vertical slice, with its test and, if staff need it, the Streamlit call and UI. Use for "add an endpoint", "let staff do X", or porting one BE command/query handler.
---

# Add a use case to an existing module

Goal: one new file in `app/features/<module>/use_cases/`, registered, tested, and wired into the
frontend if staff use it. Read `.claude/rules/backend-slices.md` first if it isn't loaded.

## 1. Find the shape

- Pick the module. If you are porting, read the BE handler in
  `../ShahAgent-BE/ShahAgent/Features/<Module>/Cqrs/<UseCase>/` (command/query, validator, handler)
  and the controller action that maps it to a route. Keep the same behaviour and validation.
- Look at a sibling slice in the same module and copy its style.
- Decide the route, method, who may call it (`Ctx` for any staff, `AdminCtx` for owner/admin),
  the request model and the response model. Reuse a response from `schemas.py` if one fits.

## 2. Write the slice

`app/features/<module>/use_cases/<verb>_<noun>.py`:

```python
"""POST /<module>/<path>: <what it does for the user>."""

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.core.deps import DB, Ctx
from app.features.<module>.schemas import <Thing>Out

router = APIRouter()


class <Verb><Noun>In(BaseModel):
    name: str = Field(min_length=1, max_length=200)


@router.post("/<path>", response_model=<Thing>Out, status_code=status.HTTP_201_CREATED)
async def <verb>_<noun>(body: <Verb><Noun>In, ctx: Ctx, db: DB):
    ...
```

- Need a "load or 404"? Use or add one in the module's `dependencies.py`.
- Logic another slice or module will need goes in `service.py`, not here.
- Don't add `tenant_id` filters on `TenantOwned` models; the session already has them.

## 3. Register it

Add the module import and put it in the tuple in `app/features/<module>/router.py`. Put static
paths before `/{id}` paths.

## 4. Test it

Add tests in `tests/` through HTTP with the `client` and `owner` fixtures:
- the happy path,
- the main validation or business error,
- for anything that reads or changes workspace data: a second workspace gets 404 (or an empty
  list) and can't change the first workspace's rows,
- for `AdminCtx` slices: an `agent` member gets 403.

## 5. Frontend (only if staff use it)

- Add a function to `frontend/features/<module>/api.py`.
- Use it from `page.py` through `core.ui.call(...)`.
- New text goes in that feature's `strings.py` in both `en` and `az`.

## 6. Check

```powershell
uv run ruff check .
uv run pytest
```

If the endpoint mirrors a BE one that `Shahagent-ui` or `shahagent-flutter` call, say so in your
summary so the contract stays aligned.
