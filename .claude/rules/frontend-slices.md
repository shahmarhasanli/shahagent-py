---
paths:
  - "frontend/**/*.py"
---

# Streamlit frontend slices

These load when you work in `frontend/`.

- Feature folders mirror the backend modules: `frontend/features/<module>/` with `api.py`
  (one function per endpoint it calls), `page.py` (`render()`, UI only), `strings.py` (EN + AZ)
  and `__init__.py` (`PAGE = PageSpec(...)` if it has a nav entry). Register new features in
  `FEATURE_PACKAGES` in `frontend/features/__init__.py`.
- `core/` is the shared kernel (HTTP client, i18n, UI helpers). Features import from `core`,
  never from each other.
- Pages never call `core.api` directly; they go through their feature's `api.py`.
- Every API call in a page goes through `core.ui.call(...)` so errors show inline and a 401
  returns the user to sign-in.
- Text: always `t("key")`. Add each new key to the feature's `strings.py` in both `en` and `az`;
  put it in `core/strings.py` only if two or more features use it. `tests/test_frontend_strings.py`
  fails on a missing or duplicate key.
- The frontend only talks to the API. Never import from `app/` or touch the database.
- Performance: wrap parts that refresh on a timer in `@st.fragment(run_every=...)` so only that
  part reruns. Group inputs in `st.form` so typing doesn't rerun the page. Keep the shared
  `httpx.Client` in `core/api.py`; don't create clients per call.
- Streamlit can't hold SSE open; poll with fragments instead of using `/stream` endpoints.
