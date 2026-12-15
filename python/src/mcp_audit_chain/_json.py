"""JSON exactly as JavaScript writes it, and RFC 8785 (JCS) on top of it.

The Node package hashes rows with JSON.stringify's rules, so this module copies
them: ECMAScript number formatting, JSON.stringify's string escaping, lengths and
slices counted in UTF-16 code units, and keys sorted by UTF-16 code units for JCS.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any

_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
_NEEDS_ESCAPE = re.compile(r'["\\\x00-\x1f\ud800-\udfff]')


def _escape_char(m: re.Match[str]) -> str:
    c = m.group(0)
    return _ESCAPES.get(c) or f"\\u{ord(c):04x}"


def _string(s: str) -> str:
    return '"' + _NEEDS_ESCAPE.sub(_escape_char, s) + '"'


def _number(x: int | float) -> str:
    """ECMAScript Number::toString, which JSON.stringify and JCS use."""
    if isinstance(x, int):
        try:
            x = float(x)
        except OverflowError:
            raise ValueError(f"JCS: {x} is too large for a JSON number") from None
    if math.isnan(x) or math.isinf(x):
        raise ValueError(f"JCS: {x} is not a JSON number")
    if x == 0:
        return "0"
    s = repr(x)  # the shortest digits that round-trip, as in ECMAScript
    sign = ""
    if s[0] == "-":
        sign, s = "-", s[1:]
    mant, _, exp = s.partition("e")
    ip, _, fp = mant.partition(".")
    if fp == "0":
        fp = ""
    raw = ip + fp
    digits = raw.lstrip("0")
    n = len(ip) + int(exp or 0) - (len(raw) - len(digits))
    digits = digits.rstrip("0")
    k = len(digits)
    if k <= n <= 21:
        out = digits + "0" * (n - k)
    elif 0 < n <= 21:
        out = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        out = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        es = f"e+{e}" if e >= 0 else f"e-{-e}"
        out = (digits if k == 1 else digits[0] + "." + digits[1:]) + es
    return sign + out


def _utf16_key(s: str) -> bytes:
    return s.encode("utf-16-be", "surrogatepass")


def _dump(v: Any, sort: bool, out: list[str]) -> None:
    if v is None:
        out.append("null")
    elif v is True:
        out.append("true")
    elif v is False:
        out.append("false")
    elif isinstance(v, str):
        out.append(_string(v))
    elif isinstance(v, (int, float)):
        out.append(_number(v))
    elif isinstance(v, dict):
        keys = list(v.keys())
        for k in keys:
            if not isinstance(k, str):
                raise TypeError(f"JSON object keys must be strings, not {type(k).__name__}")
        if sort:
            keys.sort(key=_utf16_key)
        out.append("{")
        for i, k in enumerate(keys):
            if i:
                out.append(",")
            out.append(_string(k))
            out.append(":")
            _dump(v[k], sort, out)
        out.append("}")
    elif isinstance(v, (list, tuple)):
        out.append("[")
        for i, item in enumerate(v):
            if i:
                out.append(",")
            _dump(item, sort, out)
        out.append("]")
    else:
        raise TypeError(f"JCS: a {type(v).__name__} is not a JSON value")


def to_json(value: Any) -> str:
    """JSON.stringify(value): compact, keys in insertion order, JavaScript number format."""
    out: list[str] = []
    _dump(value, False, out)
    return "".join(out)


def canonicalize(value: Any) -> str:
    """RFC 8785 JSON Canonicalization Scheme: one byte-exact serialization of a JSON value.

    Keys are sorted by UTF-16 code units, there is no whitespace, numbers use the
    ECMAScript shortest round-trip form, and strings use JSON.stringify's escaping.
    Python ints are formatted as the double JavaScript would parse them into.
    """
    out: list[str] = []
    _dump(value, True, out)
    return "".join(out)


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def parse_json(text: str) -> Any:
    """json.loads, refusing NaN and Infinity as JSON.parse does."""
    import json

    return json.loads(text, parse_constant=_reject_constant)


# --- UTF-16 helpers: JavaScript strings are UTF-16, Python strings are code points. ---


def js_len(s: str) -> int:
    """String.prototype.length: UTF-16 code units."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def js_slice(s: str, n: int) -> str:
    """s.slice(0, n) in JavaScript. A cut through a surrogate pair leaves a lone surrogate."""
    if n >= len(s) * 2 or js_len(s) <= n:
        return s
    return s.encode("utf-16-le", "surrogatepass")[: 2 * n].decode("utf-16-le", "surrogatepass")


def to_well_formed(s: str) -> str:
    """String.prototype.toWellFormed: each lone surrogate becomes U+FFFD."""
    if not _HAS_SURROGATE.search(s):
        return s
    units = s.encode("utf-16-le", "surrogatepass")
    out: list[str] = []
    i, n = 0, len(units) // 2
    while i < n:
        u = units[2 * i] | (units[2 * i + 1] << 8)
        if 0xD800 <= u <= 0xDBFF and i + 1 < n:
            lo = units[2 * i + 2] | (units[2 * i + 3] << 8)
            if 0xDC00 <= lo <= 0xDFFF:
                out.append(chr(0x10000 + ((u - 0xD800) << 10) + (lo - 0xDC00)))
                i += 2
                continue
        out.append("�" if 0xD800 <= u <= 0xDFFF else chr(u))
        i += 1
    return "".join(out)


_HAS_SURROGATE = re.compile(r"[\ud800-\udfff]")


def js_round(x: float) -> int:
    """Math.round: to the nearest integer, halves toward +infinity."""
    r = math.floor(x)
    if x - r >= 0.5:
        r += 1
    return int(r)


def iso_now() -> str:
    return js_iso(datetime.now(timezone.utc))


def js_iso(dt: datetime) -> str:
    """Date.prototype.toISOString: UTC, millisecond precision. A naive datetime is taken as UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}.{dt.microsecond // 1000:03d}Z"


def roundtrip(v: Any) -> Any:
    """JSON.parse(JSON.stringify(v)) with every string made well-formed.

    NaN and infinities become null, tuples become lists, datetimes become ISO
    strings, Pydantic models are dumped; anything else unknown becomes its str().
    """
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, str):
        return to_well_formed(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        out: dict[str, Any] = {}
        for k, item in v.items():
            key = k if isinstance(k, str) else to_json(roundtrip(k))
            out[to_well_formed(key)] = roundtrip(item)
        return out
    if isinstance(v, (list, tuple)):
        return [roundtrip(x) for x in v]
    if isinstance(v, datetime):
        return js_iso(v)
    dump = getattr(v, "model_dump", None)
    if callable(dump):
        return roundtrip(dump(mode="json", by_alias=True, exclude_none=True))
    return to_well_formed(str(v))
