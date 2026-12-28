"""Fail-closed security guardrails for private live-model Windows QA."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

ALLOWED_GEMINI_HOST = "generativelanguage.googleapis.com"
ALLOWED_ENGINES = ("deskdive", "freefall")
ALLOWED_OUTCOMES = ("pass", "fail", "unverified", "stopped", "blocked")

WINDOWS_ENV_ALLOWLIST = frozenset(
    {
        "SYSTEMROOT",
        "WINDIR",
        "PATH",
        "PATHEXT",
        "COMSPEC",
        "SYSTEMDRIVE",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "USERNAME",
        "USERDOMAIN",
        "SESSIONNAME",
        "OS",
    }
)
POSIX_ENV_ALLOWLIST = frozenset({"PATH", "LANG", "LC_ALL", "TERM"})

_ISOLATED_DIR_ENV_VARS = (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "XDG_CONFIG_HOME",
)

_SECRET_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"sk-[0-9A-Za-z_-]{16,}"),
    re.compile(r"gh[pousr]_[0-9A-Za-z]{20,}"),
)


class GuardrailError(ValueError):
    """Raised when live QA preconditions or safety invariants are violated."""


def validate_gemini_endpoint(endpoint: str) -> str:
    """Require exact canonical HTTPS Gemini root with no percent-encoding, port, query, or extra path."""
    if not isinstance(endpoint, str) or not endpoint or endpoint != endpoint.strip():
        raise GuardrailError("invalid Gemini endpoint")
    if any(ord(c) < 32 or ord(c) == 127 for c in endpoint) or "\\" in endpoint or "%" in endpoint:
        raise GuardrailError("invalid characters in Gemini endpoint")
    parts = urlsplit(endpoint)
    if parts.scheme != "https":
        raise GuardrailError("Gemini endpoint must use https")
    # Comparing raw netloc blocks userinfo (@) and non-default port overrides.
    if parts.netloc.lower() != ALLOWED_GEMINI_HOST or (parts.hostname or "").lower() != ALLOWED_GEMINI_HOST:
        raise GuardrailError("Gemini endpoint host is not allowed")
    if parts.port is not None:
        raise GuardrailError("Gemini endpoint must not specify a custom port")
    if parts.query or parts.fragment:
        raise GuardrailError("Gemini endpoint must not contain query or fragment")
    if parts.path not in ("", "/", "/v1", "/v1beta"):
        raise GuardrailError("Gemini endpoint path must be exactly root, /v1, or /v1beta")
    return endpoint


def validate_sha256_hex(value: str | None, *, label: str = "sha256") -> str:
    """Require a non-zero 64-char lowercase hex SHA-256 digest."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise GuardrailError(f"{label} must be 64 lowercase hex characters")
    if value == "0" * 64:
        raise GuardrailError(f"{label} must not be all zeros")
    return value


def is_symlink_or_reparse(path: Path) -> bool:
    """Return True if path is a symlink or Windows NTFS reparse point."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def assert_no_reparse_ancestors(path: Path, *, label: str = "report path") -> None:
    if is_symlink_or_reparse(path):
        raise GuardrailError(f"refusing symlink or reparse-point {label}")
    for parent in path.parents:
        if parent.exists() and is_symlink_or_reparse(parent):
            raise GuardrailError(f"refusing symlink or reparse-point {label} ancestor")


def validate_api_key(raw: str | None) -> str:
    """Validate and trim a session API key without ever echoing its value."""
    if raw is None or not isinstance(raw, str):
        raise GuardrailError("GEMINI_API_KEY is missing")
    if any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise GuardrailError("GEMINI_API_KEY contains control characters")
    key = raw.strip()
    if not key:
        raise GuardrailError("GEMINI_API_KEY is empty")
    if len(key) > 1024:
        raise GuardrailError("GEMINI_API_KEY exceeds maximum length")
    if any(c.isspace() for c in key):
        raise GuardrailError("GEMINI_API_KEY must not contain internal whitespace")
    return key


def assert_private_live_context(
    env: Mapping[str, str],
    endpoint: str,
    *,
    allow_stub: bool = False,
) -> str | None:
    """Refuse live-model execution outside an explicitly private context."""
    if allow_stub:
        return None
    if env.get("JAYFLOW_LIVE_QA_PRIVATE") != "1":
        raise GuardrailError("live QA requires JAYFLOW_LIVE_QA_PRIVATE=1")
    if env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_REPOSITORY_VISIBILITY") != "private":
        raise GuardrailError("refusing live-model QA in non-private GitHub Actions repository")
    validate_gemini_endpoint(endpoint)
    return validate_api_key(env.get("GEMINI_API_KEY"))


def assert_scripted_local_context(
    env: Mapping[str, str],
    *,
    is_windows: bool | None = None,
) -> None:
    """Require Windows and explicit opt-in for credential-free scripted local integration."""
    use_win = (sys.platform == "win32") if is_windows is None else is_windows
    if not use_win:
        raise GuardrailError("scripted-local mode requires a Windows runner")
    if env.get("JAYFLOW_LIVE_QA_SCRIPTED") != "1":
        raise GuardrailError("scripted-local mode requires JAYFLOW_LIVE_QA_SCRIPTED=1")
    if env.get("GEMINI_API_KEY"):
        raise GuardrailError("scripted-local mode must not receive GEMINI_API_KEY")


def build_fixture_env(
    root: Path,
    base_env: Mapping[str, str],
    *,
    is_windows: bool | None = None,
) -> dict[str, str]:
    """Create a stripped, secret-free environment with isolated per-run dirs."""
    use_win = (sys.platform == "win32") if is_windows is None else is_windows
    allowlist = WINDOWS_ENV_ALLOWLIST if use_win else POSIX_ENV_ALLOWLIST
    env = {k: v for k, v in base_env.items() if k.upper() in allowlist}
    for name in _ISOLATED_DIR_ENV_VARS:
        folder = root / name.lower()
        folder.mkdir(parents=True, exist_ok=True)
        env[name] = str(folder)
    return env


def build_client_env(
    root: Path,
    base_env: Mapping[str, str],
    *,
    is_windows: bool | None = None,
) -> dict[str, str]:
    """Build secret-free client IPC env sharing the owner's isolated dirs."""
    return build_fixture_env(root, base_env, is_windows=is_windows)


def build_engine_env(
    root: Path,
    base_env: Mapping[str, str],
    *,
    api_key: str | None,
    is_windows: bool | None = None,
) -> dict[str, str]:
    """Build engine env from stripped fixture env, injecting key in memory only."""
    env = build_fixture_env(root, base_env, is_windows=is_windows)
    if api_key is not None:
        env["GEMINI_API_KEY"] = validate_api_key(api_key)
    return env


def _scrub_string(text: str, active_secrets: Sequence[str], max_str_len: int) -> str:
    out = text
    for secret in active_secrets:
        if secret in out:
            out = out.replace(secret, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub("[REDACTED]", out)
    if len(out) > max_str_len:
        out = out[:max_str_len] + "...[truncated]"
    return out


def scrub_secrets(
    value: Any,
    secrets: Sequence[str],
    *,
    max_str_len: int = 512,
) -> Any:
    """Recursively redact explicit secrets and common token patterns, bounding strings."""
    active = tuple(sorted({s for s in secrets if isinstance(s, str) and len(s) >= 6}, key=len, reverse=True))

    def _walk(item: Any) -> Any:
        if isinstance(item, str):
            return _scrub_string(item, active, max_str_len)
        if isinstance(item, dict):
            return {
                _scrub_string(str(k), active, max_str_len): _walk(v)
                for k, v in item.items()
            }
        if isinstance(item, list):
            return [_walk(v) for v in item]
        if isinstance(item, tuple):
            return [_walk(v) for v in item]
        return item

    return _walk(value)


def write_redacted_report(
    path: Path,
    report: dict[str, Any],
    secrets: Sequence[str],
) -> dict[str, Any]:
    """Atomically write a redacted JSON report, rejecting symlinks/reparse points and leaks."""
    assert_no_reparse_ancestors(path, label="report path")
    clean = scrub_secrets(report, secrets)
    payload = json.dumps(clean, indent=2, sort_keys=True) + "\n"
    for secret in secrets:
        if isinstance(secret, str) and len(secret) >= 6 and secret in payload:
            raise GuardrailError("secret detected in serialized QA report")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    if is_symlink_or_reparse(tmp):
        raise GuardrailError("refusing to write temp report to a symlink or reparse point")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        if tmp.exists() and not is_symlink_or_reparse(tmp):
            try:
                tmp.unlink()
            except OSError:
                pass
        raise
    return clean
