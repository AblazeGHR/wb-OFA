"""脱敏：uid 掩码、token/手机号清洗、日志过滤器。

硬要求（docs/ARCHITECTURE.md §4）：API、日志、错误信息里只允许出现 `uidMasked` 与昵称，
禁止 token、完整 uid、手机号明文。本模块是唯一实现点，其他模块一律调用它，
不要自己拼字符串。
"""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable, Mapping

REDACTED = '<redacted>'

# 键名命中这些词的字段一律不落日志/不回显
SENSITIVE_KEYS = frozenset(
    {
        'accesstoken',
        'access_token',
        'refreshtoken',
        'refresh_token',
        'token',
        'idtoken',
        'id_token',
        'authorization',
        'cookie',
        'set-cookie',
        'x-device-token',
        'device_token',
        'password',
        'secret',
        'apikey',
        'api_key',
        'key_hash',
        'cipher',
        'raw',
    }
)

_BEARER_RE = re.compile(r'(?i)\b(bearer\s+)[A-Za-z0-9._\-+/=]{6,}')
_JSON_SECRET_RE = re.compile(
    r'(?i)("(?:access_?token|refresh_?token|token|authorization|cookie|device_?token|secret|password)"\s*:\s*")[^"]*(")'
)
_QUERY_SECRET_RE = re.compile(r'(?i)([?&](?:access_token|refresh_token|token|state|code)=)[^&\s]+')
# 形如 `token=xxx` / `state=xxx` 的裸键值（`code=` 故意不在此列：错误信息里的
# `code=10085` 是排障关键信息，不能被抹掉；URL 形态的 `code=` 由上一个正则处理）。
_KV_SECRET_RE = re.compile(r'(?i)((?<![?&\w])(?:access_token|refresh_token|token|state)=)[^\s,;)\]]+')
_PHONE_RE = re.compile(r'(?<!\d)(1[3-9]\d{9})(?!\d)')
# 常见敏感头在异常字符串里的裸形态
_HEADER_SECRET_RE = re.compile(r'(?i)\b(x-device-token|set-cookie)(\s*:\s*)[^\s,;]+')


def mask_uid(uid: str | int | None) -> str:
    """uid 掩码，形态对齐契约示例 `u***1234`（首字符 + *** + 末 4 位）。

    长度不足 5 时只保留首字符，避免「掩码比原文还清楚」。
    """
    text = str(uid or '').strip()
    if not text:
        return ''
    if len(text) <= 4:
        return text[0] + '***'
    return text[0] + '***' + text[-4:]


def _mask_phone(text: str) -> str:
    return _PHONE_RE.sub(lambda m: m.group(1)[:3] + '****' + m.group(1)[-4:], text)


def scrub(text: Any, secrets: Iterable[str] = ()) -> str:
    """清洗任意文本中的 token / 手机号 / 指定明文密钥。

    `secrets` 传入本次上下文里已知的敏感值（如 access token），按字面替换——
    用于「异常信息里意外带出了 token」这类兜底。
    """
    if text is None:
        return ''
    out = str(text)
    for secret in secrets:
        value = str(secret or '')
        if len(value) >= 4:
            out = out.replace(value, REDACTED)
    out = _BEARER_RE.sub(lambda m: m.group(1) + REDACTED, out)
    out = _JSON_SECRET_RE.sub(lambda m: m.group(1) + REDACTED + m.group(2), out)
    out = _QUERY_SECRET_RE.sub(lambda m: m.group(1) + REDACTED, out)
    out = _KV_SECRET_RE.sub(lambda m: m.group(1) + REDACTED, out)
    out = _HEADER_SECRET_RE.sub(lambda m: m.group(1) + m.group(2) + REDACTED, out)
    return _mask_phone(out)


def is_sensitive_key(key: str) -> bool:
    return str(key or '').strip().lower().replace('-', '_') in SENSITIVE_KEYS or str(key).strip().lower() in SENSITIVE_KEYS


def scrub_mapping(payload: Mapping[str, Any] | None, secrets: Iterable[str] = ()) -> dict[str, Any]:
    """深拷贝并脱敏：敏感键置占位、`uid` 转掩码、其余字符串过 `scrub`。"""
    known = list(secrets)

    def walk(value: Any, depth: int = 0) -> Any:
        if depth > 6:
            return REDACTED
        if isinstance(value, Mapping):
            out: dict[str, Any] = {}
            for key, item in value.items():
                name = str(key)
                if is_sensitive_key(name):
                    out[name] = REDACTED
                elif name.lower() in ('uid', 'user_id', 'userid'):
                    out[name] = mask_uid(item)
                else:
                    out[name] = walk(item, depth + 1)
            return out
        if isinstance(value, (list, tuple)):
            return [walk(item, depth + 1) for item in value]
        if isinstance(value, str):
            return scrub(value, known)
        return value

    return walk(payload or {})


class ScrubbingFormatter:
    """包裹既有 `logging.Formatter`：先按原格式渲染，再对最终文本脱敏。

    为什么包 formatter 而不是只挂 filter：`token=%s` 这类「密钥在模板里、值在 args 里」
    的组合，只有渲染完才能识别；而渲染完再改 `record.msg` 会破坏 uvicorn 的
    `AccessFormatter`（它要拆 `record.args` 的 5 元组）。包在 formatter 外层两头都不误伤。
    """

    def __init__(self, inner: logging.Formatter, secrets: Iterable[str] = ()) -> None:
        self._inner = inner
        self._secrets = tuple(secrets)

    def format(self, record: logging.LogRecord) -> str:
        return scrub(self._inner.format(record), self._secrets)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class RedactingFilter(logging.Filter):
    """就地脱敏日志记录（保留 `record.args` 的结构，不破坏 uvicorn 访问日志）。

    **不要**把 `record.args` 清空：uvicorn 的 `AccessFormatter.formatMessage`
    会把它拆成 5 元组（client/method/path/version/status）。早期实现清空 args 后，
    访问日志每行都抛 ``ValueError: not enough values to unpack``，日志系统自己刷 traceback。
    这里只就地清洗字符串元素，长度与类型不变。
    """

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = tuple(secrets)

    def _clean(self, value: object) -> object:
        if isinstance(value, str):
            return scrub(value, self._secrets)[:4000]
        return value

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 - logging API
        try:
            record.msg = self._clean(record.msg)
            args = record.args
            if isinstance(args, tuple):
                record.args = tuple(self._clean(item) for item in args)
            elif isinstance(args, dict):
                record.args = {key: self._clean(item) for key, item in args.items()}
        except Exception:  # noqa: BLE001 - 脱敏失败不能拖垮业务日志
            pass
        return True


def install_log_redaction(
    loggers: Iterable[str | logging.Logger] | None = None,
    secrets: Iterable[str] = (),
) -> None:
    """给目标 logger 的 handler 包上脱敏 formatter，并给 logger 挂就地脱敏 filter。

    默认覆盖 root、`ofa`、uvicorn 三个 logger 与 httpx。幂等：重复调用不会叠加包装。
    root 没有 handler 时补一个（否则 `ofa.*` 的 INFO 日志会被 lastResort 丢掉）。
    """
    targets: list[logging.Logger] = []
    if loggers is None:
        for name in ('', 'ofa', 'uvicorn', 'uvicorn.error', 'uvicorn.access', 'httpx'):
            targets.append(logging.getLogger(name))
    else:
        for item in loggers:
            targets.append(item if isinstance(item, logging.Logger) else logging.getLogger(item))

    # httpx 的 INFO 日志会把完整 URL（含 uid / state 这类查询参数）写进日志。
    # 默认压到 WARNING：需要的排障信息我们自己用脱敏后的语句打。
    httpx_logger = logging.getLogger('httpx')
    if httpx_logger.level in (logging.NOTSET, logging.DEBUG, logging.INFO):
        httpx_logger.setLevel(logging.WARNING)

    shared = RedactingFilter(secrets)
    for logger in targets:
        if not any(isinstance(f, RedactingFilter) for f in logger.filters):
            logger.addFilter(shared)
        for handler in logger.handlers:
            if not isinstance(handler.formatter, ScrubbingFormatter):
                handler.setFormatter(ScrubbingFormatter(handler.formatter or logging.Formatter(), secrets))

    root = logging.getLogger('')
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(ScrubbingFormatter(logging.Formatter('%(levelname)s:     %(message)s'), secrets))
        handler.addFilter(shared)
        root.addHandler(handler)
        if root.level > logging.INFO or root.level == logging.NOTSET:
            root.setLevel(logging.INFO)
