"""`ofa` 命令行：与 REST 同能力（M1 只含账号、积分、服务）。

CLI 一律走本地 REST（而不是直接读 DB），这样 CLI 与 Web 看到的必然一致；
服务没起时给出明确提示，而不是各自写一套数据访问逻辑。

退出码（契约 §5）：0 成功、1 参数/操作错误、2 部分成功。
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
import webbrowser
from typing import Any, Sequence

import httpx

from .config import Settings

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PARTIAL = 2

TERMINAL_FLOW = frozenset({'confirmed', 'expired', 'error', 'cancelled'})
TERMINAL_JOB = frozenset({'done', 'error', 'cancelled'})


class CliError(RuntimeError):
    def __init__(self, message: str, code: str = 'client_error', status: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


class ApiClient:
    """极简 REST 客户端（CLI 与测试共用）。"""

    def __init__(
        self,
        settings: Settings,
        *,
        base_url: str | None = None,
        token: str | None = None,
        timeout: float = 10.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self._base_url = (base_url or f'http://{settings.host}:{settings.port}').rstrip('/')
        self._token = token if token is not None else settings.admin_token
        self._timeout = timeout
        self._client = client

    @property
    def base_url(self) -> str:
        return self._base_url

    def _http(self) -> httpx.Client:
        if self._client is None:
            headers = {'Accept': 'application/json'}
            if self._token:
                headers['Authorization'] = f'Bearer {self._token}'
            self._client = httpx.Client(base_url=self._base_url, timeout=self._timeout, headers=headers)
        return self._client

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = self._http().request(method, path, json=body)
        except httpx.HTTPError as exc:
            raise CliError(
                f'无法连接 OFA 服务（{self._base_url}，{type(exc).__name__}）；先运行 `ofa serve`',
                code='service_unavailable',
            ) from None
        payload: Any
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code >= 400:
            error = payload.get('error') if isinstance(payload, dict) else None
            message = (error or {}).get('message') or f'HTTP {response.status_code}'
            code = (error or {}).get('code') or 'http_error'
            raise CliError(message, code=code, status=response.status_code)
        return payload if isinstance(payload, dict) else {'data': payload}

    def get(self, path: str) -> dict[str, Any]:
        return self.request('GET', path)

    def post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request('POST', path, body)

    def delete(self, path: str) -> dict[str, Any]:
        return self.request('DELETE', path)

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self) -> 'ApiClient':
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


# ── 输出 ────────────────────────────────────────────────
def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False))


def _credits_text(account: dict[str, Any]) -> str:
    credits = account.get('credits')
    if not credits:
        return '未查询'
    remaining = credits.get('remaining')
    capacity = credits.get('capacity')
    if remaining is None and credits.get('error'):
        return '查询失败'
    text = f"{'-' if remaining is None else remaining}/{'-' if capacity is None else capacity}"
    if credits.get('stale'):
        text += '（过期）'
    return text


def _account_line(account: dict[str, Any]) -> str:
    return (
        f"{account.get('id', '-'):<32} {account.get('variant', '-'):<2} "
        f"{(account.get('nickname') or '-'):<14} {(account.get('uidMasked') or '-'):<11} "
        f"{account.get('status', '-'):<11} {_credits_text(account):<18} "
        f"{account.get('updatedAt', '-')}"
    )


# ── 命令实现 ────────────────────────────────────────────
def cmd_status(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        health = api.get('/api/health')
        accounts = api.get('/api/accounts')
    snapshot = {
        'health': health,
        'accountCount': len(accounts.get('accounts') or []),
        'snapshotAt': accounts.get('snapshotAt'),
    }
    if as_json:
        _print_json(snapshot)
        return EXIT_OK
    print(
        f"OFA {health.get('version', '?')} · 运行 {health.get('uptimeSec', 0)}s · "
        f"sidecar={health.get('sidecar', 'down')}"
    )
    print(f"账号 {snapshot['accountCount']} 个 · 快照 {snapshot['snapshotAt']}")
    return EXIT_OK


def cmd_accounts_list(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        payload = api.get('/api/accounts')
    accounts = payload.get('accounts') or []
    if as_json:
        _print_json(payload)
        return EXIT_OK
    if not accounts:
        print('账号库为空；用 `ofa accounts login --variant cn` 扫码添加。')
        return EXIT_OK
    print(f"{'ID':<32} {'版本':<2} {'昵称':<14} {'UID':<11} {'状态':<11} {'积分':<18} 更新时间")
    for account in accounts:
        print(_account_line(account))
    print(f'\n共 {len(accounts)} 个账号 · 快照 {payload.get("snapshotAt")}')
    return EXIT_OK


def cmd_accounts_login(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        try:
            start = api.post('/api/auth/login/start', {'variant': args.variant, 'includeAuthUrl': True})
        except CliError as exc:
            print(f'发起登录失败：{exc.message}（{exc.code}）', file=sys.stderr)
            return EXIT_ERROR
        flow_id = start.get('flowId', '')
        auth_url = start.get('authUrl') or ''
        interval = max(0.5, float(start.get('pollIntervalMs') or 1500) / 1000.0)
        if not as_json:
            print(f"已于 {time.strftime('%H:%M:%S')} 发起扫码登录：variant={args.variant} flow={flow_id}")
            print(f"过期时间：{start.get('expiresAt')}")
            if auth_url:
                print(f'授权链接：{auth_url}')
                if not args.no_open:
                    try:
                        webbrowser.open(auth_url)
                        print('已在默认浏览器中打开授权页（用手机扫码或直接登录）。')
                    except Exception:  # noqa: BLE001 - 打开浏览器失败不影响轮询
                        print('（自动打开浏览器失败，请手动访问上面的链接）')
            print('等待授权…（Ctrl+C 取消）')
        deadline = time.monotonic() + max(5, int(args.timeout))
        flow: dict[str, Any] = {}
        try:
            while time.monotonic() < deadline:
                flow = api.get(f'/api/auth/login/{flow_id}')
                status = flow.get('status')
                if status in TERMINAL_FLOW:
                    break
                time.sleep(interval)
        except KeyboardInterrupt:
            try:
                api.post(f'/api/auth/login/{flow_id}/cancel')
            except CliError:
                pass
            print('\n已取消。', file=sys.stderr)
            return EXIT_ERROR

        status = flow.get('status', 'pending')
        if status == 'confirmed':
            account = flow.get('account') or {}
            if as_json:
                _print_json(flow)
            else:
                print(
                    f"登录成功：{account.get('nickname') or '-'} "
                    f"({account.get('uidMasked') or '-'}) variant={account.get('variant')} id={account.get('id')}"
                )
            return EXIT_OK
        if as_json:
            _print_json(flow)
        message = flow.get('error') or ('等待扫码超时' if status not in TERMINAL_FLOW else f'登录未完成（{status}）')
        print(f'登录失败：{message}', file=sys.stderr)
        return EXIT_ERROR


def cmd_accounts_remove(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        result = api.delete(f'/api/accounts/{args.account_id}')
    if as_json:
        _print_json(result)
    else:
        print(f"已删除账号 {result.get('id')}")
    return EXIT_OK


def _wait_job(api: ApiClient, job_id: str, timeout: float = 180.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    job: dict[str, Any] = {}
    while time.monotonic() < deadline:
        job = api.get(f'/api/jobs/{job_id}')
        if job.get('status') in TERMINAL_JOB:
            return job
        time.sleep(0.5)
    return job


def cmd_accounts_credits(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        if args.target == 'all':
            accepted = api.post('/api/accounts/credits/refresh')
        else:
            accepted = api.post(f'/api/accounts/{args.target}/credits/refresh')
        job_id = accepted.get('jobId', '')
        if not as_json:
            print(f'积分刷新任务：{job_id}（等待完成…）')
        job = _wait_job(api, job_id)
    if as_json:
        _print_json({'job': job})
    result = job.get('result') or {}
    rows = result.get('accounts') or []
    if not as_json and job.get('status') != 'error':
        for item in rows:
            if item.get('ok'):
                print(
                    f"{item.get('accountId')}  剩余 {item.get('remaining')}/"
                    f"{item.get('capacity')}  最近到期 {item.get('soonestExpireAt') or '-'}"
                )
            else:
                error = (item.get('error') or {}).get('message') or '未知错误'
                print(f"{item.get('accountId')}  失败：{error}", file=sys.stderr)
    if job.get('status') == 'error':
        error = job.get('error') or {}
        print(f"任务失败：{error.get('message') or job.get('message')}", file=sys.stderr)
        return EXIT_ERROR
    failed = int(result.get('failed') or 0)
    if failed:
        print(f'部分失败：{failed} 个账号刷新失败', file=sys.stderr)
        return EXIT_PARTIAL
    return EXIT_OK


def _checkin_summary_line(entry: dict[str, Any]) -> str:
    parts = [f"{entry.get('accountId', '-')}"]
    checkin = entry.get('checkin') or {}
    active = entry.get('active') or {}
    refresh = entry.get('refresh') or {}
    credits = entry.get('credits') or {}
    if checkin:
        parts.append(f"签到={checkin.get('status', '-')}")
    if active:
        growth = active.get('growth') or {}
        text = f"活跃={active.get('status', '-')}"
        if growth.get('tier'):
            text += f"(连登{growth.get('days', '-')}天/{growth.get('tier')})"
        parts.append(text)
    if refresh.get('refreshed'):
        parts.append('续期=已刷新')
    elif refresh.get('reason') in ('refresh_failed', 'missing_refresh_token', 'secrets_unavailable'):
        parts.append(f"续期失败({refresh.get('reason')})")
    if credits.get('delta'):
        parts.append(f"积分{credits['delta']:+d}")
    if credits.get('remaining') is not None:
        parts.append(f"余额={credits['remaining']}")
    if entry.get('error'):
        parts.append(f"错误={(entry['error'] or {}).get('message', '-')}")
    return '  '.join(parts)


def cmd_accounts_checkin(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    target = args.target or 'all'
    with ApiClient(settings) as api:
        if target == 'all':
            accepted = api.post('/api/accounts/checkin')
        else:
            accepted = api.post(f'/api/accounts/{target}/checkin')
        job_id = accepted.get('jobId', '')
        if not as_json:
            print(f'签到任务：{job_id}（等待完成…）')
        job = _wait_job(api, job_id, timeout=600.0)

    if as_json:
        _print_json({'job': job})
    result = job.get('result') or {}
    entries = result.get('accounts') or []
    if not as_json and job.get('status') != 'error':
        for entry in entries:
            print(_checkin_summary_line(entry))
    if job.get('status') == 'error':
        error = job.get('error') or {}
        print(f"任务失败：{error.get('message') or job.get('message')}", file=sys.stderr)
        return EXIT_ERROR
    failed = int(result.get('failed') or 0)
    if failed:
        print(f'部分失败：{failed} 个账号', file=sys.stderr)
        return EXIT_PARTIAL
    return EXIT_OK


def cmd_tasks_list(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        payload = api.get(f'/api/jobs?limit={int(args.limit)}')
    jobs = payload.get('jobs') or []
    if as_json:
        _print_json(payload)
        return EXIT_OK
    if not jobs:
        print('还没有任务记录。')
        return EXIT_OK
    print(f"{'ID':<32} {'类型':<16} {'状态':<10} {'进度':<9} 创建时间")
    for job in jobs:
        progress = f"{job.get('progress', 0)}/{job.get('total', 0)}"
        print(
            f"{job.get('id', '-'):<32} {job.get('type', '-'):<16} {job.get('status', '-'):<10} "
            f"{progress:<9} {job.get('createdAt', '-')}"
        )
    print(f'\n共 {len(jobs)} 条')
    return EXIT_OK


def cmd_settings_get(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        snapshot = api.get('/api/settings')
    if as_json:
        _print_json(snapshot)
        return EXIT_OK
    scheduler = snapshot.get('scheduler') or {}
    for name in ('checkin', 'keepalive', 'active'):
        task = scheduler.get(name) or {}
        times = ','.join(task.get('times') or [])
        print(f"scheduler.{name}.enabled = {'true' if task.get('enabled') else 'false'}")
        print(f'scheduler.{name}.times   = {times}')
    credits = snapshot.get('credits') or {}
    print(f"credits.cacheTtlSec = {credits.get('cacheTtlSec')}")
    print(f"credits.staleSec    = {credits.get('staleSec')}")
    return EXIT_OK


def _parse_setting_value(key: str, raw: str) -> Any:
    text = raw.strip()
    lowered = text.lower()
    if lowered in ('true', 'false'):
        return lowered == 'true'
    if text.lstrip('-').isdigit():
        return int(text)
    if ',' in text:
        return [part.strip() for part in text.split(',') if part.strip()]
    if key.endswith('.times'):
        return [text]  # 单个时刻也按数组提交
    return text


def _settings_patch(key: str, value: Any) -> dict[str, Any]:
    parts = [part for part in key.split('.') if part]
    if len(parts) < 2 or parts[0] not in ('scheduler', 'credits'):
        raise CliError(f'设置键不合法：{key}（形如 scheduler.checkin.enabled）', code='invalid_request')
    patch: dict[str, Any] = {}
    cursor = patch
    for part in parts[:-1]:
        cursor = cursor.setdefault(part, {})
    cursor[parts[-1]] = value
    return patch


def cmd_settings_set(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    value = _parse_setting_value(args.key, args.value)
    patch = _settings_patch(args.key, value)
    with ApiClient(settings) as api:
        snapshot = api.request('PUT', '/api/settings', patch)
    if as_json:
        _print_json(snapshot)
    else:
        print(f'已更新 {args.key} = {value}')
        scheduler = snapshot.get('scheduler') or {}
        for name in ('checkin', 'keepalive', 'active'):
            task = scheduler.get(name) or {}
            print(f"  {name}: enabled={str(task.get('enabled')).lower()} times={','.join(task.get('times') or [])}")
    return EXIT_OK


def cmd_serve(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    import uvicorn

    from .main import create_app

    host = args.host or settings.host
    port = int(args.port or settings.port)
    resolved = dataclasses.replace(settings, host=host, port=port)
    payload = {
        'url': f'http://{host}:{port}',
        'dataDir': str(resolved.data_dir),
        'adminToken': bool(resolved.admin_token),
    }
    if as_json:
        _print_json(payload)
    else:
        print(f"OFA 服务启动中：{payload['url']}  数据目录：{payload['dataDir']}")
        print(f"管理端鉴权：{'OFA_ADMIN_TOKEN 已设置' if resolved.admin_token else '未设置（仅本机）'}")
    uvicorn.run(create_app(resolved), host=host, port=port)
    return EXIT_OK


# ── 参数解析 ────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='ofa', description='OFA：WorkBuddy / CodeBuddy 本机服务 CLI')
    parser.add_argument('--json', action='store_true', help='输出机器可读 JSON（也可写在子命令后）')
    sub = parser.add_subparsers(dest='command', required=False)

    sub.add_parser('status', help='服务与账号库概览')

    accounts = sub.add_parser('accounts', help='账号库操作')
    accounts_sub = accounts.add_subparsers(dest='accounts_command', required=True)

    accounts_sub.add_parser('list', help='列出账号')

    login = accounts_sub.add_parser('login', help='扫码登录并入库')
    login.add_argument('--variant', choices=('cn', 'ai'), required=True, help='cn=国内版，ai=国际版')
    login.add_argument('--no-open', action='store_true', help='不要自动打开浏览器')
    login.add_argument('--timeout', type=int, default=300, help='等待授权的最长秒数（默认 300）')

    remove = accounts_sub.add_parser('remove', help='删除账号')
    remove.add_argument('account_id', help='账号 id（acc_...）')

    credits = accounts_sub.add_parser('credits', help='刷新并查看积分')
    credits.add_argument('target', help='账号 id 或 all')

    checkin = accounts_sub.add_parser('checkin', help='签到 + 活跃上报 + 连登奖励')
    checkin.add_argument('target', nargs='?', default='all', help='账号 id 或 all（默认 all）')

    tasks = sub.add_parser('tasks', help='任务记录')
    tasks_sub = tasks.add_subparsers(dest='tasks_command', required=True)
    tasks_list = tasks_sub.add_parser('list', help='最近的任务')
    tasks_list.add_argument('--limit', type=int, default=20, help='条数（默认 20）')

    settings_cmd = sub.add_parser('settings', help='运营设置（调度 / 积分）')
    settings_sub = settings_cmd.add_subparsers(dest='settings_command', required=True)
    settings_sub.add_parser('get', help='读取当前设置')
    settings_set = settings_sub.add_parser('set', help='修改一项设置')
    settings_set.add_argument('key', help='形如 scheduler.checkin.enabled')
    settings_set.add_argument('value', help='新值（布尔/整数/逗号分隔列表）')

    serve = sub.add_parser('serve', help='启动本地服务')
    serve.add_argument('--host', default=None, help='监听地址（默认 127.0.0.1）')
    serve.add_argument('--port', type=int, default=None, help='监听端口（默认 7870）')

    return parser


_HANDLERS = {
    ('status', None): cmd_status,
    ('accounts', 'list'): cmd_accounts_list,
    ('accounts', 'login'): cmd_accounts_login,
    ('accounts', 'remove'): cmd_accounts_remove,
    ('accounts', 'credits'): cmd_accounts_credits,
    ('accounts', 'checkin'): cmd_accounts_checkin,
    ('tasks', 'list'): cmd_tasks_list,
    ('settings', 'get'): cmd_settings_get,
    ('settings', 'set'): cmd_settings_set,
    ('serve', None): cmd_serve,
}


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    as_json = '--json' in raw
    raw = [item for item in raw if item != '--json']
    parser = build_parser()
    try:
        args = parser.parse_args(raw)
    except SystemExit as exc:  # argparse 的参数错误 → 契约里的退出码 1
        return EXIT_OK if exc.code == 0 else EXIT_ERROR

    sub_command = (
        getattr(args, 'accounts_command', None)
        or getattr(args, 'tasks_command', None)
        or getattr(args, 'settings_command', None)
    )
    key = (getattr(args, 'command', None), sub_command)
    handler = _HANDLERS.get(key)
    if handler is None:
        parser.print_help()
        return EXIT_ERROR

    settings = Settings.from_env()
    try:
        return handler(args, settings, as_json)
    except CliError as exc:
        print(f'错误：{exc.message}（{exc.code}）', file=sys.stderr)
        return EXIT_ERROR


if __name__ == '__main__':  # pragma: no cover
    raise SystemExit(main())
