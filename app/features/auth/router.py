"""Auth module: composes its use-case slices into one router."""

from fastapi import APIRouter

from app.features.auth.use_cases import get_me, login, register

PREFIX = "/auth"
router = APIRouter(tags=["auth"])
for use_case in (register, login, get_me):
    router.include_router(use_case.router, prefix=PREFIX)
