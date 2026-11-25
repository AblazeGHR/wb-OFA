"""凭据加密（Windows DPAPI）与脱敏辅助。

- 加密：`CryptProtectData` / `CryptUnprotectData`（当前 Windows 用户绑定，机器内可用）。
- 非 Windows：**明确报 not_supported，绝不降级明文**（docs/ARCHITECTURE.md §4）。
- 脱敏：`mask_uid`、`scrub`、`RedactingFilter`——日志里永远不出现 token 与完整 uid。
"""
from .dpapi import (
    DpapiError,
    NotSupported,
    is_supported,
    open_json,
    protect,
    seal_json,
    unprotect,
)
from .redact import (
    RedactingFilter,
    ScrubbingFormatter,
    install_log_redaction,
    mask_uid,
    scrub,
    scrub_mapping,
)

__all__ = [
    'DpapiError',
    'NotSupported',
    'is_supported',
    'protect',
    'unprotect',
    'seal_json',
    'open_json',
    'mask_uid',
    'scrub',
    'scrub_mapping',
    'RedactingFilter',
    'ScrubbingFormatter',
    'install_log_redaction',
]
