"""Windows Credential Manager integration for API keys and secret scrubbing."""

from __future__ import annotations

import ctypes
import os
import re
import sys
from ctypes import wintypes

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
CRED_PREFIX = "Winflow/api_key/"

VENDOR_ENV_VARS: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "vercel": "AI_GATEWAY_API_KEY",
    "openai-compatible": "OPENAI_API_KEY",
}


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


_PCREDENTIALW = ctypes.POINTER(_CREDENTIALW)


def _advapi32():
    dll = ctypes.WinDLL("advapi32", use_last_error=True)
    dll.CredWriteW.argtypes = [_PCREDENTIALW, wintypes.DWORD]
    dll.CredWriteW.restype = wintypes.BOOL
    dll.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_PCREDENTIALW)]
    dll.CredReadW.restype = wintypes.BOOL
    dll.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    dll.CredDeleteW.restype = wintypes.BOOL
    dll.CredFree.argtypes = [ctypes.c_void_p]
    dll.CredFree.restype = None
    return dll


def _target_name(vendor: str) -> str:
    return f"{CRED_PREFIX}{vendor.strip().lower()}"


def set_api_key(vendor: str, secret: str) -> None:
    """Save or delete an API key in Windows Credential Manager."""
    key = secret.strip()
    if not key:
        delete_api_key(vendor)
        return
    if sys.platform != "win32":
        raise RuntimeError("Windows Credential Manager requires Windows")
    dll = _advapi32()
    target = _target_name(vendor)
    blob = key.encode("utf-16-le")
    buf = (ctypes.c_byte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIALW()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.Comment = "Winflow API Key"
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = buf
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = vendor.strip().lower()
    if not dll.CredWriteW(ctypes.byref(cred), 0):
        raise ctypes.WinError(ctypes.get_last_error())


def get_api_key(vendor: str) -> str | None:
    """Read an API key from Windows Credential Manager (or process env fallback)."""
    v = vendor.strip().lower()
    if sys.platform == "win32":
        dll = _advapi32()
        pcred = _PCREDENTIALW()
        if dll.CredReadW(_target_name(v), CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
            try:
                size = int(pcred.contents.CredentialBlobSize)
                if size > 0 and pcred.contents.CredentialBlob:
                    raw = ctypes.string_at(pcred.contents.CredentialBlob, size)
                    val = raw.decode("utf-16-le", errors="ignore").strip()
                    if val:
                        return val
            finally:
                dll.CredFree(pcred)
    env_name = VENDOR_ENV_VARS.get(v)
    if env_name:
        env_val = os.environ.get(env_name, "").strip()
        if env_val:
            return env_val
    return None


def delete_api_key(vendor: str) -> bool:
    """Remove an API key from Windows Credential Manager."""
    if sys.platform != "win32":
        return False
    dll = _advapi32()
    ok = bool(dll.CredDeleteW(_target_name(vendor), CRED_TYPE_GENERIC, 0))
    return ok


def has_api_key(vendor: str) -> bool:
    return bool(get_api_key(vendor))


def build_brain_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build environment dict for the child brain process, injecting stored keys."""
    env = dict(base_env if base_env is not None else os.environ)
    for vendor, env_var in VENDOR_ENV_VARS.items():
        val = get_api_key(vendor)
        if val:
            env[env_var] = val
    return env


_KEY_PATTERN = re.compile(r"\b(sk-[A-Za-z0-9_\-]{12,}|AIza[0-9A-Za-z_\-]{20,}|gsk_[A-Za-z0-9]{20,})\b")


def scrub_secrets(text: str) -> str:
    """Scrub known credential values and common API key patterns from display text."""
    out = _KEY_PATTERN.sub("[REDACTED]", text)
    for vendor in VENDOR_ENV_VARS:
        val = get_api_key(vendor)
        if val and len(val) >= 6:
            out = out.replace(val, "[REDACTED]")
    return out
