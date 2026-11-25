"""CLI：rotate status / run-now（假 API）。"""
from __future__ import annotations

import json

import pytest

import ofa.cli as cli


class FakeApi:
    def __init__(self, responses: dict | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple[str, str, dict | None]] = []

    def request(self, method: str, path: str, body: dict | None = None):
        self.calls.append((method, path, body))
        value = self.responses.get((method, path))
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise AssertionError(f'未预期的请求 {method} {path}')
        return value

    def get(self, path: str):
        return self.request('GET', path)

    def post(self, path: str, body: dict | None = None):
        return self.request('POST', path, body)

    def delete(self, path: str):
        return self.request('DELETE', path)

    def close(self) -> None:
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


@pytest.fixture
def use_api(monkeypatch, settings):
    def install(fake: FakeApi) -> FakeApi:
        fake_settings = type('FakeSettings', (), {'from_env': staticmethod(lambda *a, **k: settings)})
        monkeypatch.setattr(cli, 'Settings', fake_settings)
        monkeypatch.setattr(cli, 'ApiClient', lambda *a, **k: fake)
        return fake

    return install


STATUS = {
    'enabled': True,
    'strategy': 'soonest',
    'lastRunAt': '2026-11-26T10:30:02+08:00',
    'lastResult': {
        'status': 'done',
        'reason': 'switched',
        'restartRequired': False,
        'account': {'id': 'acc_1', 'uidMasked': 'u***5678', 'remaining': 100},
    },
    'nextRunAt': '2026-11-26T11:00:00+08:00',
}


def rotate_job(result: dict, status: str = 'done', error: dict | None = None) -> dict:
    return {
        'id': 'job_1',
        'type': 'rotate.run',
        'status': status,
        'progress': 1,
        'total': 1,
        'message': '完成',
        'result': result,
        'error': error,
        'createdAt': '2026-11-26T10:30:00+08:00',
        'updatedAt': '2026-11-26T10:30:02+08:00',
    }


def test_rotate_status_json(use_api, capsys) -> None:
    use_api(FakeApi({('GET', '/api/rotate/status'): STATUS}))
    assert cli.main(['rotate', 'status', '--json']) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == STATUS


def test_rotate_status_human(use_api, capsys) -> None:
    use_api(FakeApi({('GET', '/api/rotate/status'): STATUS}))
    assert cli.main(['rotate', 'status']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert 'enabled=True' in out
    assert 'strategy=soonest' in out
    assert 'nextRunAt=2026-11-26T11:00:00+08:00' in out
    assert 'acc_1' in out


def test_rotate_run_now_done(use_api, capsys) -> None:
    use_api(
        FakeApi(
            {
                ('POST', '/api/rotate/run-now'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): rotate_job(
                    {
                        'status': 'done',
                        'reason': 'switched',
                        'restartRequired': True,
                        'message': '已切换 CLI 默认账号（CLI 需重启后生效）',
                        'account': {'id': 'acc_1', 'uidMasked': 'u***5678', 'remaining': 100},
                    }
                ),
            }
        )
    )
    assert cli.main(['rotate', 'run-now']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert '轮换结果：done' in out
    assert 'acc_1' in out
    assert 'CLI 需要重启' in out


def test_rotate_run_now_skipped_is_ok(use_api, capsys) -> None:
    use_api(
        FakeApi(
            {
                ('POST', '/api/rotate/run-now'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): rotate_job(
                    {'status': 'skipped', 'reason': 'cli_session_active', 'message': 'CLI 有活跃会话'}
                ),
            }
        )
    )
    assert cli.main(['rotate', 'run-now']) == cli.EXIT_OK
    assert 'skipped' in capsys.readouterr().out


def test_rotate_run_now_error_returns_1(use_api, capsys) -> None:
    use_api(
        FakeApi(
            {
                ('POST', '/api/rotate/run-now'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): rotate_job(
                    {}, status='error', error={'code': 'switch_timeout', 'message': '切号超时'}
                ),
            }
        )
    )
    assert cli.main(['rotate', 'run-now']) == cli.EXIT_ERROR
    assert '切号超时' in capsys.readouterr().err
