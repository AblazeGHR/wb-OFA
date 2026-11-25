"""Windows DPAPI 加解密（ctypes 直连 crypt32）。

为什么要 DPAPI 而不是自管密钥：密钥绑定当前 Windows 用户，磁盘上的 `ofa.db` 被拷走
也解不开；不需要我们再存一份主密钥（那反而多一个泄露点）。

约定：
- 进程只在本机、当前用户下运行（`CRYPTPROTECT_UI_FORBIDDEN`，不弹窗）。
- 非 Windows **不降级**：抛 `NotSupported`（code=`not_supported`），让上层返回明确错误。
- entropy 参与加密：本服务用 `account_id` 作为 entropy，密文与行绑定，
  防止把 A 账号的密文搬到 B 账号行上仍能解开。
"""
from __future__ import annotations

import ctypes
import json
import sys
from typing import Any

# 测试可 monkeypatch 该标志以覆盖「非 Windows → not_supported」分支。
_SUPPORTED: bool = sys.platform.startswith('win')

_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class DpapiError(RuntimeError):
    """DPAPI 调用失败（密文损坏、entropy 不匹配、权限不足等）。"""

    code = 'dpapi_error'
    http_status = 500


class NotSupported(DpapiError):
    """当前平台不支持 DPAPI；不降级明文。"""

    code = 'not_supported'
    http_status = 501

    def __init__(self, message: str = '当前平台不支持 DPAPI 加密，已拒绝以明文保存凭据') -> None:
        super().__init__(message)


def is_supported() -> bool:
    return bool(_SUPPORTED) and sys.platform.startswith('win')


if sys.platform.startswith('win'):  # pragma: no cover - 平台相关，测试仅走 Windows 分支
    from ctypes import wintypes

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]

    class _CRYPTPROTECT_PROMPTSTRUCT(ctypes.Structure):
        _fields_ = [
            ('cbSize', wintypes.DWORD),
            ('dwPromptFlags', wintypes.DWORD),
            ('hwndApp', wintypes.HWND),
            ('szPrompt', wintypes.LPCWSTR),
        ]

    _crypt32 = ctypes.WinDLL('crypt32', use_last_error=True)
    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.POINTER(_CRYPTPROTECT_PROMPTSTRUCT),
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.POINTER(_CRYPTPROTECT_PROMPTSTRUCT),
        wintypes.DWORD,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _make_blob(data: bytes | None):
    """构造 DATA_BLOB + 持有底层缓冲区（防止被 GC 回收）。"""
    from ctypes import wintypes  # 局部导入：非 Windows 也能 import 本模块

    if data is None:
        return None, None
    if not data:
        return _DATA_BLOB(0, ctypes.POINTER(ctypes.c_char)()), None
    buf = ctypes.create_string_buffer(bytes(data), len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _blob_bytes(blob) -> bytes:
    if not blob.cbData or not blob.pbData:
        return b''
    return ctypes.string_at(blob.pbData, blob.cbData)


def _require_supported() -> None:
    if not is_supported():
        raise NotSupported()


def protect(plaintext: bytes, entropy: bytes | str | None = None) -> bytes:
    """用当前用户密钥加密；返回 DPAPI 密文。"""
    _require_supported()
    data = bytes(plaintext)
    entropy_bytes = _entropy_bytes(entropy)
    in_blob, in_buf = _make_blob(data)
    entropy_blob, entropy_buf = _make_blob(entropy_bytes)
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        'ofa-account-secret',
        ctypes.byref(entropy_blob) if entropy_blob is not None else None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    _ = (in_buf, entropy_buf)  # 保持引用
    if not ok:
        raise DpapiError(f'CryptProtectData 失败（WinError {ctypes.get_last_error()}）')
    try:
        return _blob_bytes(out_blob)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)


def unprotect(ciphertext: bytes, entropy: bytes | str | None = None) -> bytes:
    """解密 DPAPI 密文；entropy 不匹配或密文损坏抛 `DpapiError`。"""
    _require_supported()
    cipher = bytes(ciphertext)
    if not cipher:
        raise DpapiError('密文为空')
    entropy_bytes = _entropy_bytes(entropy)
    in_blob, in_buf = _make_blob(cipher)
    entropy_blob, entropy_buf = _make_blob(entropy_bytes)
    out_blob = _DATA_BLOB()
    description = ctypes.c_wchar_p()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        ctypes.byref(description),
        ctypes.byref(entropy_blob) if entropy_blob is not None else None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    _ = (in_buf, entropy_buf)  # 保持引用
    if not ok:
        raise DpapiError(f'CryptUnprotectData 失败（WinError {ctypes.get_last_error()}）')
    try:
        if description:
            _kernel32.LocalFree(description)
        return _blob_bytes(out_blob)
    finally:
        if out_blob.pbData:
            _kernel32.LocalFree(out_blob.pbData)


def _entropy_bytes(entropy: bytes | str | None) -> bytes | None:
    if entropy is None:
        return None
    return entropy.encode('utf-8') if isinstance(entropy, str) else bytes(entropy)


# ── JSON 便捷层（账号凭据用这一对）──────────────────────────
def seal_json(payload: dict[str, Any], entropy: bytes | str | None = None) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')
    return protect(raw, entropy)


def open_json(ciphertext: bytes, entropy: bytes | str | None = None) -> dict[str, Any]:
    raw = unprotect(ciphertext, entropy)
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DpapiError(f'凭据明文不是合法 JSON：{exc}') from exc
    if not isinstance(data, dict):
        raise DpapiError('凭据明文不是 JSON 对象')
    return data
