"""客户端日志限额扫描：解析、归因、去重、过期与 `GET /api/rate-limits` 合并。

所有用例只写 `tmp_path` 下的临时日志目录，**绝不扫真实 `~/.codebuddy/logs`**。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ofa.accounts import log_limits
from ofa.accounts.log_limits import LogLimitScanner

UTC8 = timezone(timedelta(hours=8))
REAL_UID = '897172c9-7c10-4300-aa96-31fb83f21d06'

AUTH_LINE = (
    '[2026/11/29 02:38:17.800] [Info] [pid=55380] [AuthenticationManager]  '
    '[FirstScreen] [AuthDoInitProbe] stage=fastPathBeforeEmit totalMs=94 sinceLastMs=1 '
    'uid={uid} hasAccessToken=true\n'
)
#: 真实日志里的 429 行（截到与本功能相关的字段）。
QUOTA_LINE = (
    '[2026/11/29 02:38:18.818] [Error] [pid=55380] [ModelProvider]  '
    '{"model":"deepseek-v4.1-flash","step":863,"attempt_no":1,'
    '"error_category":"quota","error_subcategory":"quota_token_limit",'
    '"http_status_code":429,"retryable":false,'
    '"event_id":"01a22373-74c2-7ab5-8f63-32d47ff14dad",'
    '"event_name":"agent.model_call.completed","result":"failed"}\n'
)
RESET_TEXT = '将在 2026-11-29 20:50:36 UTC+8 重置'
RESET_LINE = (
    '[2026/11/29 02:38:18.820] [Info] [pid=55380] [Interruption] '
    f'Catch block entered, error: 429 您的使用量已超出频率限制，{RESET_TEXT}，您也可以切换其他模型继续使用。 '
    '(01a225bc-bd62-7ce5-b988-15335ea620e1/01a22244-c698-73ef-add0-d80fe9e55b06)\n'
)
#: `_line_epoch_ms` 按本机本地时区解释无时区的日志时间戳。
FIRST_SEEN_MS = int(datetime(2026, 11, 29, 2, 38, 18, 818000).astimezone().timestamp() * 1000)
RESET_MS = int(datetime(2026, 11, 29, 20, 50, 36, tzinfo=UTC8).timestamp() * 1000)
BASE_NOW = FIRST_SEEN_MS / 1000


class FakeClock:
    def __init__(self, now: float = BASE_NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def write_log(
    root: Path, lines: list[str], *, name: str = 'session.log', day: str = '2026-11-29'
) -> Path:
    folder = root / day
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(''.join(lines), encoding='utf-8')
    return path


def make_scanner(runtime, root: Path, clock: FakeClock | None = None, **kwargs) -> LogLimitScanner:
    return LogLimitScanner(runtime.store, log_dir=root, clock=clock or FakeClock(), **kwargs)


# ── 解析与归因 ───────────────────────────────────────────
def test_real_sample_line_attributes_to_account(runtime, seed_account, tmp_path) -> None:
    account = seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), QUOTA_LINE])

    rows = make_scanner(runtime, root).scan()

    assert rows == [
        {
            'accountId': account['id'],
            'limited': [
                {
                    'model': 'deepseek-v4.1-flash',
                    'resetAt': 0,  # 没有官方重置时刻 = 未知
                    'firstSeenAt': FIRST_SEEN_MS,
                    'hitCount': 1,
                }
            ],
        }
    ]


def test_official_reset_text_is_parsed(runtime, seed_account, tmp_path) -> None:
    account = seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    line = QUOTA_LINE.replace('"retryable":false', f'"retryable":false,"msg":"{RESET_TEXT}"')
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), line])

    rows = make_scanner(runtime, root).scan()

    entry = rows[0]['limited'][0]
    assert rows[0]['accountId'] == account['id']
    assert entry['resetAt'] == RESET_MS


def test_event_without_uid_or_unknown_uid_is_dropped(runtime, seed_account, tmp_path) -> None:
    seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    write_log(root, [QUOTA_LINE], name='no-uid.log')
    write_log(root, [AUTH_LINE.format(uid='00000000-0000-0000-0000-000000000000'), QUOTA_LINE],
              name='unknown-uid.log')

    assert make_scanner(runtime, root).scan() == []


def test_decrypt_failure_skips_account_without_error(runtime, seed_account, tmp_path) -> None:
    account = seed_account(uid=REAL_UID)
    with runtime.db.write() as conn:
        conn.execute(
            'UPDATE account_secrets SET cipher = ? WHERE account_id = ?',
            (b'not-a-dpapi-blob', account['id']),
        )
    root = tmp_path / 'logs'
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), QUOTA_LINE])

    assert make_scanner(runtime, root).scan() == []  # 不抛错、也不瞎归因


def test_tool_command_echo_is_not_a_limit_event(runtime, seed_account, tmp_path) -> None:
    """日志会回显 `grep "quota_token_limit" ... '"model":"[^"]*"'`，不能算限额。"""
    seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    echo = (
        '[2026/11/29 02:39:00.000] [Info] [pid=1] [BashTool] execute start | '
        'command="grep -h quota_token_limit x.log | grep -o \'"model":"[^"]*"\'"\n'
    )
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), echo])

    assert make_scanner(runtime, root).scan() == []


# ── 去重、过期与缓存 ─────────────────────────────────────
def test_same_model_hits_collapse_and_count(runtime, seed_account, tmp_path) -> None:
    account = seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    later = QUOTA_LINE.replace('02:38:18.818', '02:40:00.000')
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), QUOTA_LINE, later, QUOTA_LINE])

    rows = make_scanner(runtime, root).scan()

    assert len(rows) == 1
    assert len(rows[0]['limited']) == 1
    entry = rows[0]['limited'][0]
    assert rows[0]['accountId'] == account['id']
    assert entry['hitCount'] == 3
    assert entry['firstSeenAt'] == FIRST_SEEN_MS  # 取最早


def test_unknown_reset_is_kept_six_hours(runtime, seed_account, tmp_path) -> None:
    seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), QUOTA_LINE])
    clock = FakeClock()
    scanner = make_scanner(runtime, root, clock)

    assert scanner.scan()  # 命中时保留

    clock.advance(5 * 3600)
    assert scanner.scan()  # 6 小时内还留着

    clock.advance(2 * 3600)
    assert scanner.scan() == []  # 超过 6 小时丢弃


def test_unknown_reset_expiry_counts_from_latest_hit(runtime, seed_account, tmp_path) -> None:
    """6 小时从最近一次命中起算：重复命中同一模型会续命，避免限额还在却提前消失。"""
    seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    later = QUOTA_LINE.replace('02:38:18.818', '07:38:18.818')
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), QUOTA_LINE, later])
    clock = FakeClock()
    scanner = make_scanner(runtime, root, clock)

    assert scanner.scan()[0]['limited'][0]['hitCount'] == 2

    clock.advance(7 * 3600)  # 距首次 7h、距最近一次 2h：仍保留
    assert scanner.scan()[0]['limited'][0]['firstSeenAt'] == FIRST_SEEN_MS

    clock.advance(5 * 3600)  # 距最近一次 7h：过期
    assert scanner.scan() == []


def test_adjacent_interruption_line_supplies_reset_time(runtime, seed_account, tmp_path) -> None:
    """429 行没有重置时刻，紧跟的 [Interruption] 文案行有：必须关联到同一事件。"""
    seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), QUOTA_LINE, RESET_LINE])

    rows = make_scanner(runtime, root).scan()

    assert len(rows) == 1
    assert rows[0]['limited'][0]['resetAt'] == RESET_MS


def test_future_reset_is_kept_and_past_reset_dropped(runtime, seed_account, tmp_path) -> None:
    seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    line = QUOTA_LINE.replace('"retryable":false', f'"retryable":false,"msg":"{RESET_TEXT}"')
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), line])
    clock = FakeClock()
    scanner = make_scanner(runtime, root, clock)

    assert scanner.scan()[0]['limited'][0]['resetAt'] == RESET_MS  # 未来时刻保留

    clock.now = RESET_MS / 1000 + 61
    assert scanner.scan() == []  # 已知重置时刻已过


def test_scan_cache_avoids_repeated_file_reads(runtime, seed_account, tmp_path, monkeypatch) -> None:
    seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), QUOTA_LINE])
    clock = FakeClock()
    scanner = make_scanner(runtime, root, clock)
    calls = 0
    original = scanner._scan_once  # noqa: SLF001 - 统计真实扫描次数

    def counted(now: float):
        nonlocal calls
        calls += 1
        return original(now)

    monkeypatch.setattr(scanner, '_scan_once', counted)

    scanner.scan()
    scanner.scan()
    assert calls == 1  # 30s 内复用缓存

    clock.advance(31)
    scanner.scan()
    assert calls == 2


def test_files_without_quota_needles_are_not_line_parsed(runtime, seed_account, tmp_path, monkeypatch) -> None:
    seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), 'ordinary line\n'], name='plain.log')
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), QUOTA_LINE], name='quota.log')
    parsed: list[str] = []
    original = log_limits._parse_file  # noqa: SLF001 - 验证字节粗筛生效

    def spy(path):
        parsed.append(path.name)
        return original(path)

    monkeypatch.setattr(log_limits, '_parse_file', spy)

    make_scanner(runtime, root).scan()

    assert parsed == ['quota.log']


# ── 与网关台账合并 ───────────────────────────────────────
async def test_api_merges_gateway_and_logs(runtime, client, seed_account, tmp_path) -> None:
    account = seed_account(uid=REAL_UID)
    root = tmp_path / 'logs'
    # 日志里同时有「网关也观察到的模型」和「只有日志知道的模型」。
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), QUOTA_LINE])
    other = QUOTA_LINE.replace('deepseek-v4.1-flash', 'glm-5.2')
    write_log(root, [AUTH_LINE.format(uid=REAL_UID), other], name='other.log')
    runtime.log_limits = make_scanner(runtime, root, FakeClock())
    runtime.gateway.pool.penalize(
        account['id'], 'soft_rate', model='deepseek-v4.1-flash', retry_after=600
    )

    body = (await client.get('/api/rate-limits')).json()

    assert body['source'] == 'gateway+logs'
    assert [row['accountId'] for row in body['accounts']] == [account['id']]
    limited = {entry['model']: entry for entry in body['accounts'][0]['limited']}
    assert set(limited) == {'deepseek-v4.1-flash', 'glm-5.2'}
    # 同键网关优先：日志那条 resetAt=0，网关的是「现在 + 600s」。
    assert limited['deepseek-v4.1-flash']['resetAt'] > int(time.time() * 1000)
    assert limited['deepseek-v4.1-flash']['hitCount'] == 1
    assert limited['glm-5.2']['resetAt'] == 0  # 只有日志条目


async def test_api_source_stays_gateway_without_log_entries(runtime, client, seed_account) -> None:
    account = seed_account(uid=REAL_UID)
    runtime.gateway.pool.penalize(account['id'], 'soft_rate', model='glm-5.2', retry_after=60)

    body = (await client.get('/api/rate-limits')).json()

    assert body['source'] == 'gateway'
    assert [entry['model'] for entry in body['accounts'][0]['limited']] == ['glm-5.2']
