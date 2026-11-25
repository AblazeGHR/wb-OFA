"""CLI：`ofa tokenstats overview|refresh|status`（走 REST，与 Web 同源）。"""
from __future__ import annotations

import json

import ofa.cli as cli

OVERVIEW = {
    'generatedAt': '2026-11-26T10:00:00+08:00',
    'rangeDays': 7,
    'from': '2026-11-20',
    'to': '2026-11-26',
    'totals': {
        'total': 150,
        'input': 120,
        'output': 25,
        'cacheRead': 30,
        'cacheWrite': 5,
        'uncachedInput': 90,
        'records': 3,
        'cacheHitRate': 0.25,
    },
    'sources': [{'key': 'codebuddy-cli', 'total': 150, 'input': 120, 'output': 25, 'cacheRead': 30,
                 'cacheWrite': 5, 'records': 3, 'files': 2, 'parseErrors': 0}],
    'models': [{'key': 'glm-5.2', 'total': 150, 'input': 120, 'output': 25, 'cacheRead': 30,
                'cacheWrite': 5, 'records': 3}],
    'projects': [{'key': 'example-project', 'total': 150, 'input': 120, 'output': 25, 'cacheRead': 30,
                  'cacheWrite': 5, 'records': 3}],
    'scan': {'files': 2, 'parseErrors': 0},
}

STATUS = {
    'ready': True,
    'loaded': True,
    'scanning': False,
    'cacheRebuilt': False,
    'cache': {'file': 'tokenstats-cache.json', 'exists': True, 'sizeBytes': 2048, 'ageSec': 12, 'version': 1},
    'lastScan': {'startedAt': '2026-11-26T10:00:00+08:00', 'changed': 1, 'unchanged': 1,
                 'parseErrors': 0, 'durationMs': 34},
    'lastError': '',
    'sources': [
        {'key': 'codebuddy-cli', 'kind': 'jsonl', 'supported': True, 'reason': '', 'files': 2, 'records': 3},
        {'key': 'codebuddy-ide', 'kind': 'ide_history', 'supported': False,
         'reason': 'data dir not found', 'files': 0, 'records': 0},
    ],
    'totals': {'total': 150, 'input': 120, 'output': 25, 'cacheRead': 30, 'cacheWrite': 5, 'records': 3},
    'files': 2,
    'generatedAt': '2026-11-26T10:00:00+08:00',
}

REFRESH_RESULT = {
    'files': 2,
    'changed': 1,
    'unchanged': 1,
    'removed': 0,
    'duplicates': 0,
    'parseErrors': 0,
    'durationMs': 42,
}


class FakeApi:
    def __init__(self, responses: dict) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str]] = []

    def _call(self, method: str, path: str):
        self.calls.append((method, path))
        if (method, path) not in self.responses:
            raise AssertionError(f'未预期的请求 {method} {path}')
        return self.responses[(method, path)]

    def get(self, path: str):
        return self._call('GET', path)

    def post(self, path: str, body=None):
        return self._call('POST', path)

    def close(self) -> None:
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> bool:
        return False


def use(monkeypatch, fake: FakeApi) -> None:
    monkeypatch.setattr(cli, 'ApiClient', lambda settings: fake)


def test_overview_json(monkeypatch, capsys) -> None:
    fake = FakeApi({('GET', '/api/token-stats/overview?days=7'): OVERVIEW})
    use(monkeypatch, fake)
    assert cli.main(['tokenstats', 'overview', '--days', '7', '--json']) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['totals']['input'] == 120
    assert payload['rangeDays'] == 7


def test_overview_human(monkeypatch, capsys) -> None:
    fake = FakeApi({('GET', '/api/token-stats/overview?days=30'): {**OVERVIEW, 'rangeDays': 30}})
    use(monkeypatch, fake)
    assert cli.main(['tokenstats', 'overview']) == 0
    out = capsys.readouterr().out
    assert 'Token 总览' in out
    assert 'codebuddy-cli' in out
    assert 'glm-5.2' in out
    assert '缓存命中率 25.0%' in out


def test_status_human(monkeypatch, capsys) -> None:
    fake = FakeApi({('GET', '/api/token-stats/status'): STATUS})
    use(monkeypatch, fake)
    assert cli.main(['tokenstats', 'status']) == 0
    out = capsys.readouterr().out
    assert 'Token 统计' in out
    assert 'codebuddy-cli' in out
    assert 'data dir not found' in out  # IDE 不可用的原因要显示出来


def test_status_json(monkeypatch, capsys) -> None:
    fake = FakeApi({('GET', '/api/token-stats/status'): STATUS})
    use(monkeypatch, fake)
    assert cli.main(['tokenstats', 'status', '--json']) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['ready'] is True


def test_refresh_waits_for_job(monkeypatch, capsys) -> None:
    fake = FakeApi(
        {
            ('POST', '/api/token-stats/refresh'): {'jobId': 'job_test'},
            ('GET', '/api/jobs/job_test'): {'id': 'job_test', 'status': 'done', 'result': REFRESH_RESULT},
        }
    )
    use(monkeypatch, fake)
    assert cli.main(['tokenstats', 'refresh']) == 0
    out = capsys.readouterr().out
    assert '扫描完成' in out
    assert '文件 2 个' in out
    assert ('POST', '/api/token-stats/refresh') in fake.calls


def test_refresh_reports_job_error(monkeypatch, capsys) -> None:
    fake = FakeApi(
        {
            ('POST', '/api/token-stats/refresh'): {'jobId': 'job_bad'},
            ('GET', '/api/jobs/job_bad'): {
                'id': 'job_bad',
                'status': 'error',
                'error': {'code': 'internal_error', 'message': 'boom'},
            },
        }
    )
    use(monkeypatch, fake)
    assert cli.main(['tokenstats', 'refresh']) == 1
    assert 'boom' in capsys.readouterr().err
