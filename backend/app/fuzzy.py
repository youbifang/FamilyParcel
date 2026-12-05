"""与前端一致的轻量模糊搜索匹配规则。"""

from __future__ import annotations

import re
import unicodedata

_SEPARATOR = re.compile(r"[\s\W_]+", re.UNICODE)


def fuzzy_normalize(value: object) -> str:
    text = unicodedata.normalize("NFKC", "" if value is None else str(value)).lower()
    return _SEPARATOR.sub("", text)


def _is_subsequence(needle: str, haystack: str) -> bool:
    i = 0
    for ch in haystack:
        if ch == needle[i]:
            i += 1
            if i == len(needle):
                return True
    return False


def fuzzy_match(query: object, *fields: object) -> bool:
    needle = fuzzy_normalize(query)
    if not needle:
        return True
    values = [v for v in (fuzzy_normalize(f) for f in fields) if v]
    if not values:
        return False
    if any(needle in v for v in values):
        return True

    tokens = [t for t in (_SEPARATOR.split(
        unicodedata.normalize("NFKC", "" if query is None else str(query)).lower()
    )) if fuzzy_normalize(t)]
    if len(tokens) > 1 and all(any(fuzzy_normalize(t) in v for v in values) for t in tokens):
        return True

    if len(needle) < 2:
        return False
    return _is_subsequence(needle, "".join(values))
