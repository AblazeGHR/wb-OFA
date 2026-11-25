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


# ── Token 统计（只读扫描本机会话）────────────────────────
def _fmt_int(value: Any) -> str:
    try:
        return f'{int(value or 0):,}'
    except (TypeError, ValueError):
        return '0'


def _token_row(label: str, row: dict[str, Any]) -> str:
    return (
        f"{label:<18} total {_fmt_int(row.get('total')):>14}  "
        f"in {_fmt_int(row.get('input')):>13}  out {_fmt_int(row.get('output')):>12}  "
        f"cacheR {_fmt_int(row.get('cacheRead')):>12}  cacheW {_fmt_int(row.get('cacheWrite')):>10}  "
        f"req {_fmt_int(row.get('records')):>7}"
    )


def cmd_tokenstats_overview(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    days = max(1, min(365, int(args.days or 30)))
    with ApiClient(settings) as api:
        payload = api.get(f'/api/token-stats/overview?days={days}')
    if as_json:
        _print_json(payload)
        return EXIT_OK
    totals = payload.get('totals') or {}
    print(
        f"Token 总览（最近 {payload.get('rangeDays')} 天 · "
        f"{payload.get('from')} ~ {payload.get('to')}）"
    )
    print(f"  {_token_row('合计', totals)}")
    rate = totals.get('cacheHitRate')
    print(f"  缓存命中率 {rate * 100:.1f}%" if isinstance(rate, (int, float)) else '  缓存命中率 -')
    sources = payload.get('sources') or []
    if sources:
        print('按来源：')
        for row in sources:
            print(f"  {_token_row(str(row.get('key')), row)}")
    models = payload.get('models') or []
    if models:
        print('按模型（前 5）：')
        for row in models[:5]:
            print(f"  {_token_row(str(row.get('key')), row)}")
    projects = payload.get('projects') or []
    if projects:
        print('按项目（前 5）：')
        for row in projects[:5]:
            print(f"  {_token_row(str(row.get('key')), row)}")
    scan = payload.get('scan') or {}
    print(f"文件 {scan.get('files', 0)} 个 · 解析错误 {scan.get('parseErrors', 0)} 行")
    return EXIT_OK


def cmd_tokenstats_refresh(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        accepted = api.post('/api/token-stats/refresh')
        job_id = str(accepted.get('jobId') or '')
        if not as_json:
            print(f"Token 统计刷新任务：{job_id or '(后台执行)'}（等待完成…）")
        job = _wait_job(api, job_id) if job_id else {}
    if as_json:
        _print_json({'job': job} if job else {'job': None, 'mode': 'background'})
        return EXIT_OK
    if not job:
        print('已在后台开始扫描；用 `ofa tokenstats status` 查看进度。')
        return EXIT_OK
    if job.get('status') == 'error':
        error = job.get('error') or {}
        print(f"任务失败：{error.get('message') or job.get('message')}", file=sys.stderr)
        return EXIT_ERROR
    result = job.get('result') or {}
    print(
        f"扫描完成：文件 {_fmt_int(result.get('files'))} 个（变更 {_fmt_int(result.get('changed'))}、"
        f"未变 {_fmt_int(result.get('unchanged'))}、删除 {_fmt_int(result.get('removed'))}）、"
        f"重复 {_fmt_int(result.get('duplicates'))}、解析错误 {_fmt_int(result.get('parseErrors'))}、"
        f"耗时 {_fmt_int(result.get('durationMs'))}ms"
    )
    return EXIT_OK


def cmd_tokenstats_status(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        payload = api.get('/api/token-stats/status')
    if as_json:
        _print_json(payload)
        return EXIT_OK
    cache = payload.get('cache') or {}
    last = payload.get('lastScan') or {}
    print(
        f"Token 统计：{'就绪' if payload.get('ready') else '未就绪'}"
        f"{'（扫描中）' if payload.get('scanning') else ''} · "
        f"文件 {payload.get('files', 0)} 个 · 缓存 "
        f"{'有' if cache.get('exists') else '无'}（{_fmt_int(cache.get('sizeBytes'))} 字节，"
        f"龄期 {cache.get('ageSec') if cache.get('ageSec') is not None else '-'}s）"
    )
    if last:
        print(
            f"上次扫描：{last.get('startedAt')} · 变更 {last.get('changed')} · "
            f"错误 {last.get('parseErrors')} · {last.get('durationMs')}ms"
        )
    if payload.get('lastError'):
        print(f"最近错误：{payload['lastError']}", file=sys.stderr)
    for row in payload.get('sources') or []:
        status = '可用' if row.get('supported') else f"不可用（{row.get('reason') or '-'}）"
        print(f"  {str(row.get('key')):<16} {status:<28} 文件 {row.get('files', 0)} · 请求 {row.get('records', 0)}")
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

    tokenstats = sub.add_parser('tokenstats', help='本机 Token 统计（只读扫描会话日志）')
    tokenstats_sub = tokenstats.add_subparsers(dest='tokenstats_command', required=True)
    overview = tokenstats_sub.add_parser('overview', help='按时间窗口汇总 Token')
    overview.add_argument('--days', type=int, default=30, help='统计窗口天数（1..365，默认 30）')
    tokenstats_sub.add_parser('refresh', help='重新扫描本地会话（增量）')
    tokenstats_sub.add_parser('status', help='扫描状态与数据源可用性')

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
    ('tokenstats', 'overview'): cmd_tokenstats_overview,
    ('tokenstats', 'refresh'): cmd_tokenstats_refresh,
    ('tokenstats', 'status'): cmd_tokenstats_status,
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

    sub_command = getattr(args, 'accounts_command', None) or getattr(args, 'tokenstats_command', None)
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
