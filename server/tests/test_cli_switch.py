"""CLI：clients / switch / sessions（假 API，不联网）。"""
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


CLIENTS = {
    'clients': [
        {
            'target': 'workbuddy',
            'installed': True,
            'running': False,
            'version': '5.5.3',
            'supported': True,
            'accountId': None,
        }
    ],
    'probedAt': '2026-11-26T00:00:00+08:00',
    'sidecar': 'ready',
}


def switch_job(result: dict, status: str = 'done', error: dict | None = None) -> dict:
    return {
        'id': 'job_1',
        'type': 'switch.run',
        'status': status,
        'progress': 100,
        'total': 100,
        'message': '完成',
        'result': result,
        'error': error,
        'createdAt': '2026-11-26T00:00:00+08:00',
        'updatedAt': '2026-11-26T00:00:02+08:00',
    }


def test_cli_clients_json(use_api, capsys) -> None:
    use_api(FakeApi({('GET', '/api/clients'): CLIENTS}))
    assert cli.main(['clients', '--json']) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == CLIENTS


def test_cli_clients_human(use_api, capsys) -> None:
    use_api(FakeApi({('GET', '/api/clients'): CLIENTS}))
    assert cli.main(['clients']) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert 'sidecar=ready' in out
    assert 'workbuddy' in out
    assert '5.5.3' in out


def test_cli_switch_success(use_api, capsys) -> None:
    job = switch_job(
        {
            'target': 'workbuddy',
            'accountId': ACCOUNT_ID,
            'sidecarJobId': 'sjob_1',
            'sidecar': {
                'result': {'ok': True, 'target': 'workbuddy', 'nickname': 'Ablaze', 'uidMasked': 'u***5678'}
            },
        }
    )
    fake = use_api(
        FakeApi(
            {
                ('POST', '/api/switch'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): job,
            }
        )
    )
    assert cli.main(['switch', 'workbuddy', ACCOUNT_ID, '--no-restart']) == cli.EXIT_OK
    sent = fake.calls[0][2]
    assert sent['target'] == 'workbuddy'
    assert sent['accountId'] == ACCOUNT_ID
    assert sent['options'] == {'copySessions': False, 'restart': False}
    out = capsys.readouterr().out
    assert '目标=workbuddy' in out
    assert 'ok=True' in out


def test_cli_switch_passes_copy_sessions(use_api) -> None:
    fake = use_api(
        FakeApi(
            {
                ('POST', '/api/switch'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): switch_job({'sidecar': {'status': 'done', 'result': {'ok': True}}}),
            }
        )
    )
    assert cli.main(['switch', 'all', ACCOUNT_ID, '--copy-sessions']) == cli.EXIT_OK
    assert fake.calls[0][2]['options'] == {'copySessions': True, 'restart': True}


def test_cli_switch_partial_results_return_2(use_api, capsys) -> None:
    job = switch_job(
        {
            'sidecar': {
                'status': 'done',
                'result': {
                    'ok': False,
                    'target': 'all',
                    'doneCount': 1,
                    'totalCount': 2,
                    'results': [
                        {'target': 'workbuddy', 'status': 'done'},
                        {'target': 'jetbrains', 'status': 'error', 'error': {'code': 'client_not_installed', 'message': '未安装'}},
                    ],
                },
            }
        }
    )
    use_api(
        FakeApi(
            {
                ('POST', '/api/switch'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): job,
            }
        )
    )
    assert cli.main(['switch', 'all', ACCOUNT_ID]) == cli.EXIT_PARTIAL
    out = capsys.readouterr()
    assert '1/2 成功' in out.out
    assert 'client_not_installed' in out.out
    assert '部分客户端切换失败' in out.err


def test_cli_switch_job_error_returns_1(use_api, capsys) -> None:
    job = switch_job({}, status='error', error={'code': 'client_running', 'message': '客户端仍在运行'})
    use_api(
        FakeApi(
            {
                ('POST', '/api/switch'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): job,
            }
        )
    )
    assert cli.main(['switch', 'workbuddy', ACCOUNT_ID]) == cli.EXIT_ERROR
    assert '客户端仍在运行' in capsys.readouterr().err


def copy_job(copied: int = 2, error_count: int = 0) -> dict:
    return {
        'id': 'job_1',
        'type': 'session.copy',
        'status': 'done',
        'progress': 100,
        'total': 100,
        'message': '完成',
        'result': {
            'client': 'workbuddy',
            'fromAccountId': 'acc_1',
            'toAccountId': 'acc_2',
            'sessionIds': ['s1', 's2'],
            'sidecarJobId': 'sjob_copy',
            'linkSuggestion': {
                'client': 'workbuddy',
                'sourceAccountId': 'acc_1',
                'copies': [{'accountId': 'acc_2', 'sessionId': 's1-copy'}],
            },
            'sidecar': {
                'status': 'done',
                'result': {
                    'copiedCount': copied,
                    'errorCount': error_count,
                    'copies': [
                        {'sourceId': 's1', 'newId': 's1-copy', 'status': 'copied'},
                        {'sourceId': 's2', 'newId': '', 'status': 'error', 'error': {'code': 'io_error', 'message': '写失败'}},
                    ][: max(1, copied + error_count)],
                },
            },
        },
        'error': None,
        'createdAt': '2026-11-26T00:00:00+08:00',
        'updatedAt': '2026-11-26T00:00:02+08:00',
    }


SESSIONS = {
    'sessions': [
        {
            'id': 's1',
            'title': 'hello',
            'updatedAt': 1_763_000_000_000,
            'messageCount': 3,
            'bytes': 100,
            'workspace': 'proj-a',
        }
    ],
    'source': {
        'client': 'workbuddy',
        'accountId': ACCOUNT_ID,
        'uid': 'u-12345678',
        'variant': 'cn',
        'roots': [],
    },
}


def test_cli_sessions_list_json(use_api, capsys) -> None:
    use_api(FakeApi({('GET', f'/api/sessions?client=workbuddy&accountId={ACCOUNT_ID}'): SESSIONS}))
    assert (
        cli.main(['sessions', 'list', '--client', 'workbuddy', '--account', ACCOUNT_ID, '--json'])
        == cli.EXIT_OK
    )
    assert json.loads(capsys.readouterr().out) == SESSIONS


def test_cli_sessions_list_human(use_api, capsys) -> None:
    use_api(FakeApi({('GET', f'/api/sessions?client=workbuddy&accountId={ACCOUNT_ID}'): SESSIONS}))
    assert cli.main(['sessions', 'list', '--client', 'workbuddy', '--account', ACCOUNT_ID]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert 's1' in out and 'hello' in out
    assert '共 1 个会话' in out
    assert 'uid=u-12345678' in out


def test_cli_sessions_list_forwards_roots(use_api) -> None:
    fake = use_api(
        FakeApi({('GET', f'/api/sessions?client=ide&accountId={ACCOUNT_ID}&roots=D:/tmp/a'): SESSIONS})
    )
    assert (
        cli.main(
            ['sessions', 'list', '--client', 'ide', '--account', ACCOUNT_ID, '--roots', 'D:/tmp/a']
        )
        == cli.EXIT_OK
    )
    assert fake.calls[0][1].endswith('roots=D:/tmp/a')


def test_cli_sessions_copy(use_api, capsys) -> None:
    fake = use_api(
        FakeApi(
            {
                ('POST', '/api/sessions/copy'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): copy_job(),
            }
        )
    )
    assert (
        cli.main(
            [
                'sessions',
                'copy',
                '--from',
                'acc_1',
                '--to',
                'acc_2',
                '--client',
                'workbuddy',
                '--sessions',
                's1,s2',
                '--no-restart',
            ]
        )
        == cli.EXIT_OK
    )
    body = fake.calls[0][2]
    assert body == {
        'fromAccountId': 'acc_1',
        'toAccountId': 'acc_2',
        'client': 'workbuddy',
        'sessionIds': ['s1', 's2'],
        'options': {'restart': False},
    }
    out = capsys.readouterr().out
    assert '复制完成：成功 2，失败 0' in out
    assert 's1 -> s1-copy' in out
    assert '关联建议' in out


def test_cli_sessions_copy_partial_returns_2(use_api, capsys) -> None:
    use_api(
        FakeApi(
            {
                ('POST', '/api/sessions/copy'): {'jobId': 'job_1'},
                ('GET', '/api/jobs/job_1'): copy_job(copied=1, error_count=1),
            }
        )
    )
    assert (
        cli.main(
            [
                'sessions',
                'copy',
                '--from',
                'acc_1',
                '--to',
                'acc_2',
                '--client',
                'workbuddy',
                '--sessions',
                's1,s2',
            ]
        )
        == cli.EXIT_PARTIAL
    )
    captured = capsys.readouterr()
    assert '部分失败' in captured.err
    assert 'io_error' in captured.out


def test_cli_sessions_copy_requires_sessions(use_api, capsys) -> None:
    use_api(FakeApi({}))
    assert (
        cli.main(['sessions', 'copy', '--from', 'acc_1', '--to', 'acc_2', '--client', 'workbuddy'])
        == cli.EXIT_ERROR
    )


def test_cli_sessions_accepts_vscode(use_api, capsys) -> None:
    payload = {'sessions': [], 'source': {'client': 'vscode', 'accountId': ACCOUNT_ID, 'uid': 'u-1'}}
    use_api(FakeApi({('GET', f'/api/sessions?client=vscode&accountId={ACCOUNT_ID}'): payload}))
    assert (
        cli.main(['sessions', 'list', '--client', 'vscode', '--account', ACCOUNT_ID]) == cli.EXIT_OK
    )
    assert 'client=vscode' in capsys.readouterr().out
