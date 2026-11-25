"""加密与脱敏：DPAPI 加解密、uid 掩码、token 清洗。"""
from __future__ import annotations

import logging

import pytest

from ofa.security import dpapi
from ofa.security.redact import (
    RedactingFilter,
    ScrubbingFormatter,
    install_log_redaction,
    mask_uid,
    scrub,
    scrub_mapping,
)


def test_protect_unprotect_roundtrip() -> None:
    plain = b'access-token-plaintext'
    blob = dpapi.protect(plain)
    assert blob != plain
    assert b'access-token-plaintext' not in blob
    assert dpapi.unprotect(blob) == plain


def test_seal_json_roundtrip_with_entropy() -> None:
    secrets = {'access_token': 'tok-1', 'refresh_token': 'r-1', 'uid': 'u-1'}
    blob = dpapi.seal_json(secrets, 'acc_01')
    assert dpapi.open_json(blob, 'acc_01') == secrets


def test_seal_json_wrong_entropy_is_rejected() -> None:
    blob = dpapi.seal_json({'access_token': 'tok-1'}, 'acc_01')
    with pytest.raises(dpapi.DpapiError):
        dpapi.open_json(blob, 'acc_02')


def test_not_supported_never_falls_back_to_plaintext(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dpapi, '_SUPPORTED', False)
    assert dpapi.is_supported() is False
    with pytest.raises(dpapi.NotSupported) as protect_error:
        dpapi.protect(b'secret')
    assert protect_error.value.code == 'not_supported'
    with pytest.raises(dpapi.NotSupported):
        dpapi.unprotect(b'cipher')


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('u-12345678', 'u***5678'),
        ('123456', '1***3456'),
        ('abcd', 'a***'),
        ('', ''),
        (None, ''),
    ],
)
def test_mask_uid(raw, expected) -> None:
    assert mask_uid(raw) == expected


def test_scrub_hides_tokens_and_phones() -> None:
    text = 'Authorization: Bearer abcdef1234567890, {"accessToken":"tok-value-1"}, phone=13812345678'
    cleaned = scrub(text)
    assert 'abcdef1234567890' not in cleaned
    assert 'tok-value-1' not in cleaned
    assert '13812345678' not in cleaned
    assert '138****5678' in cleaned


def test_scrub_replaces_known_secret_literals() -> None:
    assert 'very-secret-token' not in scrub('failed with very-secret-token', ['very-secret-token'])


def test_scrub_mapping_masks_uid_and_secret_keys() -> None:
    payload = {'uid': 'u-12345678', 'access_token': 'tok', 'nested': [{'refresh_token': 'r'}]}
    cleaned = scrub_mapping(payload)
    assert cleaned['uid'] == 'u***5678'
    assert cleaned['access_token'] == '<redacted>'
    assert cleaned['nested'][0]['refresh_token'] == '<redacted>'


def test_logging_filter_scrubs_args_in_place() -> None:
    record = logging.LogRecord(
        name='ofa.test',
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='request failed header=%s',
        args=('Bearer abcdef123456789',),
        exc_info=None,
    )
    RedactingFilter().filter(record)
    assert 'abcdef123456789' not in record.getMessage()
    assert len(record.args) == 1  # 结构必须保留，否则 uvicorn AccessFormatter 会崩


def test_scrubbing_formatter_catches_template_plus_args() -> None:
    formatter = ScrubbingFormatter(logging.Formatter('%(message)s'))
    record = logging.LogRecord(
        name='httpx',
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='token=%s',
        args=('raw-token-xyz',),
        exc_info=None,
    )
    assert 'raw-token-xyz' not in formatter.format(record)


def test_scrubbing_formatter_keeps_uvicorn_access_log_intact() -> None:
    from uvicorn.logging import AccessFormatter

    inner = AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False)
    formatter = ScrubbingFormatter(inner)
    record = logging.LogRecord(
        name='uvicorn.access',
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=('127.0.0.1:5555', 'GET', '/api/accounts', '1.1', 200),
        exc_info=None,
    )
    rendered = formatter.format(record)
    assert 'GET /api/accounts' in rendered
    assert '200' in rendered


def test_install_log_redaction_is_idempotent() -> None:
    logger = logging.getLogger('ofa.test.redaction')
    logger.handlers.clear()
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter('%(message)s'))
    logger.addHandler(handler)
    logger.propagate = False
    install_log_redaction([logger])
    install_log_redaction([logger])
    formatters = [item.formatter for item in logger.handlers]
    assert sum(isinstance(item, ScrubbingFormatter) for item in formatters) == 1
    logger.handlers.clear()


def test_install_log_redaction_quiets_httpx_urls(monkeypatch) -> None:
    import logging as logging_module

    httpx_logger = logging_module.getLogger('httpx')
    monkeypatch.setattr(httpx_logger, 'level', logging_module.INFO)
    install_log_redaction(['ofa.test.silence'])
    assert httpx_logger.level == logging_module.WARNING
