"""CLI：accounts checkin / tasks list / settings get|set（全部用假 API，不联网）。"""
from __future__ import annotations

import json

import pytest

import ofa.cli as cli

ACCOUNT_ID = 'acc_01H'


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


def checkin_job(ok: bool = True, failed: int = 0) -> dict:
    return {
        'id': 'job_1',
        'type': 'checkin.run',
        'status': 'done',
        'progress': 1,
        'total': 1,
        'message': '完成',
        'result': {
            'ok': 1 if ok else 0,
            'failed': failed,
            'total': 1,
            'accounts': [
                {
                    'accountId': ACCOUNT_ID,
                    'ok': ok,
                    'checkin': {'status': 'ok' if ok else 'failed', 'message': ''},
                    'active': {'status': 'ok', 'message': '', 'growth': {'status': 'skipped'}},
                    'refresh': {'ok': True, 'refreshed': False, 'reason': 'not_due'},
                    'credits': {'ok': True, 'delta': 5, 'remaining': 105},
                }
            ],
        },
        'error': None,
        'createdAt': '2026-11-25T09:00:00+08:00',
        'updatedAt': '2026-11-25T09:00:01+08:00',
    }


def test_accounts_checkin_all_success(use_api, capsys) -> None:
    use_api(
        FakeApi(
            {
                ('POST', '/api/accounts/checkin'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): checkin_job(),
            }
        )
    )
    assert cli.main(['accounts', 'checkin']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert '签到=ok' in out
    assert '活跃=ok' in out
    assert '积分+5' in out


def test_accounts_checkin_single_target(use_api, capsys) -> None:
    fake = use_api(
        FakeApi(
            {
                ('POST', f'/api/accounts/{ACCOUNT_ID}/checkin'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): checkin_job(),
            }
        )
    )
    assert cli.main(['accounts', 'checkin', ACCOUNT_ID]) == cli.EXIT_OK
    assert fake.calls[0][1] == f'/api/accounts/{ACCOUNT_ID}/checkin'


def test_accounts_checkin_partial_returns_2(use_api, capsys) -> None:
    use_api(
        FakeApi(
            {
                ('POST', '/api/accounts/checkin'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): checkin_job(ok=False, failed=1),
            }
        )
    )
    assert cli.main(['accounts', 'checkin']) == cli.EXIT_PARTIAL
    assert '部分失败' in capsys.readouterr().err


def test_accounts_checkin_job_error_returns_1(use_api, capsys) -> None:
    job = checkin_job()
    job['status'] = 'error'
    job['error'] = {'code': 'internal_error', 'message': '内部错误'}
    use_api(
        FakeApi(
            {
                ('POST', '/api/accounts/checkin'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): job,
            }
        )
    )
    assert cli.main(['accounts', 'checkin', '--json']) == cli.EXIT_ERROR
    assert json.loads(capsys.readouterr().out)['job']['status'] == 'error'


def test_tasks_list_json(use_api, capsys) -> None:
    payload = {'jobs': [checkin_job()]}
    use_api(FakeApi({('GET', '/api/jobs?limit=5'): payload}))
    assert cli.main(['tasks', 'list', '--limit', '5', '--json']) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == payload


def test_tasks_list_human(use_api, capsys) -> None:
    use_api(FakeApi({('GET', '/api/jobs?limit=20'): {'jobs': [checkin_job()]}}))
    assert cli.main(['tasks', 'list']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert 'checkin.run' in out
    assert '共 1 条' in out


def test_settings_get_json(use_api, capsys) -> None:
    snapshot = {
        'scheduler': {
            'checkin': {'enabled': True, 'times': ['09:00']},
            'keepalive': {'enabled': True, 'times': ['22:00']},
            'active': {'enabled': False, 'times': ['10:00']},
        },
        'credits': {'cacheTtlSec': 60, 'staleSec': 300},
    }
    use_api(FakeApi({('GET', '/api/settings'): snapshot}))
    assert cli.main(['settings', 'get', '--json']) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == snapshot


def test_settings_get_human(use_api, capsys) -> None:
    snapshot = {
        'scheduler': {
            'checkin': {'enabled': True, 'times': ['09:00']},
            'keepalive': {'enabled': True, 'times': ['22:00']},
            'active': {'enabled': False, 'times': ['10:00']},
        },
        'credits': {'cacheTtlSec': 60, 'staleSec': 300},
    }
    use_api(FakeApi({('GET', '/api/settings'): snapshot}))
    assert cli.main(['settings', 'get']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert 'scheduler.checkin.enabled = true' in out
    assert 'credits.cacheTtlSec = 60' in out


def test_settings_set_bool_builds_patch(use_api, capsys) -> None:
    fake = use_api(
        FakeApi(
            {
                ('PUT', '/api/settings'): {
                    'scheduler': {
                        'checkin': {'enabled': False, 'times': ['09:00']},
                        'keepalive': {'enabled': True, 'times': ['22:00']},
                        'active': {'enabled': False, 'times': ['10:00']},
                    },
                    'credits': {'cacheTtlSec': 60, 'staleSec': 300},
                }
            }
        )
    )
    assert cli.main(['settings', 'set', 'scheduler.checkin.enabled', 'false']) == cli.EXIT_OK
    method, path, body = fake.calls[0]
    assert (method, path) == ('PUT', '/api/settings')
    assert body == {'scheduler': {'checkin': {'enabled': False}}}
    assert '已更新' in capsys.readouterr().out


def test_settings_set_times_as_list(use_api) -> None:
    fake = use_api(FakeApi({('PUT', '/api/settings'): {'scheduler': {}, 'credits': {}}}))
    assert cli.main(['settings', 'set', 'scheduler.checkin.times', '09:00,21:00']) == cli.EXIT_OK
    assert fake.calls[0][2] == {'scheduler': {'checkin': {'times': ['09:00', '21:00']}}}


def test_settings_set_int_value(use_api) -> None:
    fake = use_api(FakeApi({('PUT', '/api/settings'): {'scheduler': {}, 'credits': {}}}))
    assert cli.main(['settings', 'set', 'credits.cacheTtlSec', '120']) == cli.EXIT_OK
    assert fake.calls[0][2] == {'credits': {'cacheTtlSec': 120}}


def test_settings_set_invalid_key_returns_1(capsys) -> None:
    assert cli.main(['settings', 'set', 'gateway.enabled', 'true']) == cli.EXIT_ERROR
    assert '设置键不合法' in capsys.readouterr().err
