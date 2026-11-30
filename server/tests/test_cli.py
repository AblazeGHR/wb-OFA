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
        self.bodies: list[tuple[str, str, object]] = []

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
        self.bodies.append(('POST', path, body))
        return self._handle('POST', path)

    def delete(self, path: str):
        return self._handle('DELETE', path)

    def request(self, method: str, path: str, body=None):
        self.bodies.append((method, path, body))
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
    assert calls['log_config']['handlers']['ofa_file']['filename'].endswith('ofa.log')
    assert '7999' in capsys.readouterr().out


def test_serve_refuses_second_instance(monkeypatch, settings, capsys) -> None:
    calls = []
    monkeypatch.setattr(cli, 'Settings', type('FakeSettings', (), {'from_env': staticmethod(lambda *a, **k: settings)}))
    monkeypatch.setattr(cli, 'acquire_serve_lock', lambda data_dir: (_ for _ in ()).throw(cli.AlreadyRunning('1234')))
    monkeypatch.setattr('uvicorn.run', lambda *a, **k: calls.append(1))
    assert cli.main(['serve']) == cli.EXIT_OK
    assert calls == []
    out = capsys.readouterr().out
    assert '已在运行' in out
    assert '1234' in out


def test_serve_refuses_port_in_use(monkeypatch, settings, capsys) -> None:
    calls = []
    class Lock:
        released = False
        def release(self):
            self.released = True
    lock = Lock()
    monkeypatch.setattr(cli, 'Settings', type('FakeSettings', (), {'from_env': staticmethod(lambda *a, **k: settings)}))
    monkeypatch.setattr(cli, 'acquire_serve_lock', lambda data_dir: lock)
    monkeypatch.setattr(cli, '_port_in_use', lambda host, port: True)
    monkeypatch.setattr('uvicorn.run', lambda *a, **k: calls.append(1))
    assert cli.main(['serve']) == cli.EXIT_ERROR
    assert calls == []
    assert lock.released
    assert '已被其他进程占用' in capsys.readouterr().out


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


EXPORT_PAYLOAD = {
    'version': 1,
    'exportedAt': '2026-11-26T12:00:00+08:00',
    'accounts': [
        {'variant': 'cn', 'uid': 'u-11111111', 'nickname': '甲', 'tokenExpiresAt': None}
    ],
}


def test_cli_accounts_export_requires_confirm(use_api, tmp_path, capsys) -> None:
    fake = use_api(FakeApi({}))
    out = tmp_path / 'export.json'
    assert (
        cli.main(['accounts', 'export', '--out', str(out), '--with-secrets']) == cli.EXIT_ERROR
    )
    assert fake.calls == []
    assert 'confirm' in capsys.readouterr().err


def test_cli_accounts_export_writes_file(use_api, tmp_path, capsys) -> None:
    use_api(FakeApi({('GET', '/api/accounts/export?includeSecrets=false&confirm=false'): EXPORT_PAYLOAD}))
    out = tmp_path / 'nested' / 'export.json'
    assert cli.main(['accounts', 'export', '--out', str(out)]) == cli.EXIT_OK
    assert json.loads(out.read_text(encoding='utf-8')) == EXPORT_PAYLOAD
    assert '1 个账号' in capsys.readouterr().out


def test_cli_accounts_export_with_secrets(use_api, tmp_path) -> None:
    fake = use_api(
        FakeApi({('GET', '/api/accounts/export?includeSecrets=true&confirm=true'): EXPORT_PAYLOAD})
    )
    out = tmp_path / 'export.json'
    assert (
        cli.main(['accounts', 'export', '--out', str(out), '--with-secrets', '--confirm'])
        == cli.EXIT_OK
    )
    assert fake.calls[0][1].endswith('includeSecrets=true&confirm=true')


IMPORT_RESULT = {
    'dryRun': True,
    'overwrite': False,
    'results': [
        {'index': 0, 'status': 'create', 'reason': '', 'accountId': None, 'variant': 'cn', 'uidMasked': 'u***1111'},
        {'index': 1, 'status': 'invalid', 'reason': '缺少 uid', 'accountId': None, 'variant': 'cn', 'uidMasked': ''},
    ],
    'summary': {'create': 1, 'update': 0, 'skip': 0, 'invalid': 1},
}


def test_cli_accounts_import_dry_run(use_api, tmp_path, capsys) -> None:
    source = tmp_path / 'import.json'
    source.write_text(json.dumps({'accounts': [{'variant': 'cn', 'uid': 'u-1'}]}), encoding='utf-8')
    fake = use_api(FakeApi({('POST', '/api/accounts/import'): IMPORT_RESULT}))
    assert cli.main(['accounts', 'import', '--file', str(source)]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert '预检' in out
    assert 'create=1' in out
    assert '缺少 uid' in out
    assert fake.calls == [('POST', '/api/accounts/import')]


def test_cli_accounts_import_apply(use_api, tmp_path, capsys) -> None:
    source = tmp_path / 'import.json'
    source.write_text(json.dumps({'accounts': []}), encoding='utf-8')
    result = dict(IMPORT_RESULT, dryRun=False)
    use_api(FakeApi({('POST', '/api/accounts/import'): result}))
    assert cli.main(['accounts', 'import', '--file', str(source), '--apply']) == cli.EXIT_OK
    assert '实际导入' in capsys.readouterr().out


def test_cli_accounts_import_bad_file(use_api, tmp_path, capsys) -> None:
    use_api(FakeApi({}))
    bad = tmp_path / 'bad.json'
    bad.write_text('not json', encoding='utf-8')
    assert cli.main(['accounts', 'import', '--file', str(bad)]) == cli.EXIT_ERROR
    assert 'JSON' in capsys.readouterr().err


KEYS_PAYLOAD = {
    'keys': [
        {
            'id': 'key_01H',
            'name': 'demo',
            'prefix': 'sk-ofa-1',
            'disabled': False,
            'tokenQuota': 1000,
            'tokensUsed': 120,
            'createdAt': '2026-11-26T10:00:00+08:00',
        }
    ],
    'snapshotAt': '2026-11-26T12:00:00+08:00',
}


def test_cli_keys_list(use_api, capsys) -> None:
    use_api(FakeApi({('GET', '/api/keys?limit=50'): KEYS_PAYLOAD}))
    assert cli.main(['keys', 'list']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert 'key_01H' in out and 'demo' in out and '120/1000' in out


def test_cli_keys_list_json(use_api, capsys) -> None:
    use_api(FakeApi({('GET', '/api/keys?limit=5'): KEYS_PAYLOAD}))
    assert cli.main(['keys', 'list', '--limit', '5', '--json']) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == KEYS_PAYLOAD


def test_cli_keys_create_shows_secret_once(use_api, capsys) -> None:
    fake = use_api(
        FakeApi(
            {
                ('POST', '/api/keys'): {
                    'key': {'id': 'key_new', 'name': 'demo', 'prefix': 'sk-ofa-2'},
                    'secret': 'sk-ofa-plaintext-once',
                }
            }
        )
    )
    assert cli.main(['keys', 'create', '--name', 'demo', '--variant', 'ai']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert 'sk-ofa-plaintext-once' in out
    assert '仅显示一次' in out
    assert fake.bodies[-1][2] == {'name': 'demo', 'variantLimit': 'ai'}


def test_cli_keys_delete(use_api, capsys) -> None:
    fake = use_api(FakeApi({('DELETE', '/api/keys/key_1'): {'deleted': True}}))
    assert cli.main(['keys', 'delete', 'key_1']) == cli.EXIT_OK
    assert '已删除' in capsys.readouterr().out
    assert fake.calls == [('DELETE', '/api/keys/key_1')]


def test_cli_gateway_status(use_api, capsys) -> None:
    payload = {
        'today': {'requests': 3, 'tokensIn': 100, 'tokensOut': 50, 'credits': 9},
        'last7Days': {'requests': 20, 'tokensIn': 900, 'tokensOut': 300, 'credits': 77},
        'generatedAt': '2026-11-26T12:00:00+08:00',
    }
    use_api(FakeApi({('GET', '/api/stats/overview'): payload}))
    assert cli.main(['gateway', 'status']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert '今日：请求 3' in out
    assert '近 7 天：请求 20' in out
    assert '不展示任何密钥明文' in out


def test_cli_checkin_help_scope(capsys) -> None:
    assert cli.main(['accounts', '--help']) == cli.EXIT_OK
    assert '仅签到' in capsys.readouterr().out
