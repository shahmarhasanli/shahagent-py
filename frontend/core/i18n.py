"""Translation lookup. Merges core strings with every feature's strings.py once per process.

Keys are one flat namespace; a key defined twice raises at startup so features can't clash.
"""

import importlib
from functools import cache

import streamlit as st

from core import strings as core_strings
from features import FEATURE_PACKAGES

LANGUAGES = {"en": "English", "az": "Azərbaycanca"}


def _sources():
    yield "core", core_strings.STRINGS
    for name in FEATURE_PACKAGES:
        yield name, importlib.import_module(f"features.{name}.strings").STRINGS


@cache
def catalog() -> dict[str, dict[str, str]]:
    merged: dict[str, dict[str, str]] = {lang: {} for lang in LANGUAGES}
    owner: dict[str, str] = {}
    for source, strings in _sources():
        for lang in LANGUAGES:
            for key, text in strings.get(lang, {}).items():
                if lang == "en":
                    if key in owner:
                        raise ValueError(f"String key {key!r} defined in both {owner[key]} and {source}")
                    owner[key] = source
                merged[lang][key] = text
    return merged


def t(key: str, **kwargs) -> str:
    strings = catalog()
    lang = st.session_state.get("lang", "en")
    text = strings.get(lang, {}).get(key) or strings["en"].get(key, key)
    return text.format(**kwargs) if kwargs else text
