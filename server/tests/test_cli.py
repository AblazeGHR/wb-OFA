"""CLI：与 API 同一份数据、--json 输出、退出码（0/1/2）。"""
from __future__ import annotations

import json

import pytest

import ofa.cli as cli

ACCOUNT = {
    'id': 'acc_01H',
    'variant': 'cn',
    'nickname': 'Ablaze',
    'uidMasked': 'u***5678',
    'status': 'active',
    'tokenExpiresAt': None,
    'credits': {
        'remaining': 100,
        'capacity': 200,
        'soonestExpireAt': None,
        'updatedAt': '2026-11-25T22:00:00+08:00',
        'stale': False,
        'error': None,
    },
    'lastCheckinAt': None,
    'createdAt': '2026-11-20T10:00:00+08:00',
    'updatedAt': '2026-11-25T22:00:00+08:00',
}


class FakeApi:
    def __init__(self, responses: dict | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple[str, str]] = []

    def _handle(self, method: str, path: str):
        self.calls.append((method, path))
        value = self.responses.get((method, path))
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise AssertionError(f'未预期的请求 {method} {path}')
        return value

    def get(self, path: str):
        return self._handle('GET', path)

    def post(self, path: str, body=None):
        return self._handle('POST', path)

    def delete(self, path: str):
        return self._handle('DELETE', path)

    def request(self, method: str, path: str, body=None):
        return self._handle(method, path)

    def close(self) -> None:
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


@pytest.fixture
def use_api(monkeypatch, settings):
    def install(fake: FakeApi) -> FakeApi:
        monkeypatch.setattr(cli, 'Settings', type('FakeSettings', (), {'from_env': staticmethod(lambda *a, **k: settings)}))
        monkeypatch.setattr(cli, 'ApiClient', lambda *a, **k: fake)
        return fake

    return install


def test_status_json(use_api, capsys) -> None:
    use_api(
        FakeApi(
            {
                ('GET', '/api/health'): {
                    'ok': True,
                    'version': '0.1.0',
                    'uptimeSec': 12,
                    'sidecar': 'down',
                },
                ('GET', '/api/accounts'): {'accounts': [ACCOUNT], 'snapshotAt': '2026-11-25T22:00:01+08:00'},
            }
        )
    )
    assert cli.main(['status', '--json']) == cli.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload['health']['version'] == '0.1.0'
    assert payload['accountCount'] == 1


def test_accounts_list_json_matches_api(use_api, capsys) -> None:
    snapshot = {'accounts': [ACCOUNT], 'snapshotAt': '2026-11-25T22:00:01+08:00'}
    use_api(FakeApi({('GET', '/api/accounts'): snapshot}))
    assert cli.main(['accounts', 'list', '--json']) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == snapshot


def test_accounts_list_human(use_api, capsys) -> None:
    use_api(FakeApi({('GET', '/api/accounts'): {'accounts': [ACCOUNT], 'snapshotAt': 'now'}}))
    assert cli.main(['accounts', 'list']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert 'Ablaze' in out
    assert 'u***5678' in out
    assert '100/200' in out


def test_accounts_list_empty_has_hint(use_api, capsys) -> None:
    use_api(FakeApi({('GET', '/api/accounts'): {'accounts': [], 'snapshotAt': 'now'}}))
    assert cli.main(['accounts', 'list']) == cli.EXIT_OK
    assert 'ofa accounts login' in capsys.readouterr().out


def test_accounts_remove(use_api, capsys) -> None:
    use_api(FakeApi({('DELETE', '/api/accounts/acc_01H'): {'deleted': True, 'id': 'acc_01H'}}))
    assert cli.main(['accounts', 'remove', 'acc_01H']) == cli.EXIT_OK
    assert 'acc_01H' in capsys.readouterr().out


def test_accounts_credits_all_success(use_api, capsys) -> None:
    job = {
        'id': 'job_1',
        'type': 'credits.refresh',
        'status': 'done',
        'progress': 1,
        'total': 1,
        'message': '完成',
        'result': {
            'ok': 1,
            'failed': 0,
            'accounts': [
                {'accountId': 'acc_01H', 'ok': True, 'remaining': 100, 'capacity': 200, 'soonestExpireAt': None}
            ],
        },
        'error': None,
        'createdAt': 'now',
        'updatedAt': 'now',
    }
    use_api(
        FakeApi(
            {
                ('POST', '/api/accounts/acc_01H/credits/refresh'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): job,
            }
        )
    )
    assert cli.main(['accounts', 'credits', 'acc_01H']) == cli.EXIT_OK
    assert '剩余 100/200' in capsys.readouterr().out


def test_accounts_credits_partial_returns_2(use_api, capsys) -> None:
    job = {
        'id': 'job_2',
        'type': 'credits.refresh',
        'status': 'done',
        'progress': 2,
        'total': 2,
        'message': '完成',
        'result': {
            'ok': 1,
            'failed': 1,
            'accounts': [
                {'accountId': 'acc_a', 'ok': True, 'remaining': 1, 'capacity': 2, 'soonestExpireAt': None},
                {'accountId': 'acc_b', 'ok': False, 'error': {'code': 'upstream_timeout', 'message': '超时'}},
            ],
        },
        'error': None,
        'createdAt': 'now',
        'updatedAt': 'now',
    }
    use_api(
        FakeApi(
            {
                ('POST', '/api/accounts/credits/refresh'): {'jobId': 'job_2'},
                ('GET', '/api/jobs/job_2'): job,
            }
        )
    )
    assert cli.main(['accounts', 'credits', 'all']) == cli.EXIT_PARTIAL
    captured = capsys.readouterr()
    assert 'acc_b' in captured.err
    assert '部分失败' in captured.err


def test_accounts_credits_job_error_returns_1(use_api, capsys) -> None:
    job = {
        'id': 'job_3',
        'type': 'credits.refresh',
        'status': 'error',
        'progress': 0,
        'total': 1,
        'message': '失败',
        'result': {},
        'error': {'code': 'internal_error', 'message': '内部错误'},
        'createdAt': 'now',
        'updatedAt': 'now',
    }
    use_api(
        FakeApi(
            {
                ('POST', '/api/accounts/acc_01H/credits/refresh'): {'jobId': 'job_3'},
                ('GET', '/api/jobs/job_3'): job,
            }
        )
    )
    assert cli.main(['accounts', 'credits', 'acc_01H', '--json']) == cli.EXIT_ERROR
    assert json.loads(capsys.readouterr().out)['job']['status'] == 'error'


def test_accounts_login_confirmed(use_api, capsys) -> None:
    use_api(
        FakeApi(
            {
                ('POST', '/api/auth/login/start'): {
                    'flowId': 'flow_1',
                    'variant': 'cn',
                    'qrImageDataUrl': 'data:image/png;base64,AAA',
                    'expiresAt': '2026-11-25T22:05:00+08:00',
                    'pollIntervalMs': 500,
                    'authUrl': 'https://www.codebuddy.cn/login?state=st-1',
                },
                ('GET', '/api/auth/login/flow_1'): {
                    'flowId': 'flow_1',
                    'status': 'confirmed',
                    'account': ACCOUNT,
                    'error': None,
                },
            }
        )
    )
    assert cli.main(['accounts', 'login', '--variant', 'cn', '--no-open', '--timeout', '10']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert '登录成功' in out
    assert 'Ablaze' in out


def test_accounts_login_expired_returns_1(use_api, capsys) -> None:
    use_api(
        FakeApi(
            {
                ('POST', '/api/auth/login/start'): {
                    'flowId': 'flow_2',
                    'variant': 'cn',
                    'qrImageDataUrl': 'data:image/png;base64,AAA',
                    'expiresAt': '2026-11-25T22:05:00+08:00',
                    'pollIntervalMs': 500,
                },
                ('GET', '/api/auth/login/flow_2'): {
                    'flowId': 'flow_2',
                    'status': 'expired',
                    'account': None,
                    'error': '登录流程已过期',
                },
            }
        )
    )
    assert cli.main(['accounts', 'login', '--variant', 'cn', '--no-open', '--timeout', '10']) == cli.EXIT_ERROR
    assert '登录流程已过期' in capsys.readouterr().err


def test_service_unavailable_hint(use_api, capsys) -> None:
    use_api(FakeApi({('GET', '/api/accounts'): cli.CliError('连不上', code='service_unavailable')}))
    assert cli.main(['accounts', 'list']) == cli.EXIT_ERROR
    assert '连不上' in capsys.readouterr().err


def test_unknown_command_returns_1(capsys) -> None:
    assert cli.main(['nonsense']) == cli.EXIT_ERROR


def test_serve_uses_settings_port(monkeypatch, settings, capsys) -> None:
    calls: dict = {}

    def fake_run(app, **kwargs):
        calls['app'] = app
        calls.update(kwargs)

    import uvicorn

    monkeypatch.setattr(cli, 'Settings', type('FakeSettings', (), {'from_env': staticmethod(lambda *a, **k: settings)}))
    monkeypatch.setattr(uvicorn, 'run', fake_run)
    assert cli.main(['serve', '--port', '7999']) == cli.EXIT_OK
    assert calls['port'] == 7999
    assert calls['host'] == '127.0.0.1'
    assert '7999' in capsys.readouterr().out


def test_accounts_rename(use_api, capsys) -> None:
    renamed = dict(ACCOUNT, nickname='新昵称')
    fake = use_api(FakeApi({('PATCH', '/api/accounts/acc_01H'): renamed}))
    assert cli.main(['accounts', 'rename', 'acc_01H', '新昵称']) == cli.EXIT_OK
    assert fake.calls == [('PATCH', '/api/accounts/acc_01H')]
    assert 'acc_01H' in capsys.readouterr().out


def test_accounts_rename_json(use_api, capsys) -> None:
    renamed = dict(ACCOUNT, nickname='新昵称')
    use_api(FakeApi({('PATCH', '/api/accounts/acc_01H'): renamed}))
    assert cli.main(['accounts', 'rename', 'acc_01H', '新昵称', '--json']) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)['nickname'] == '新昵称'
