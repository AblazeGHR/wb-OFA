"""`ofa` 命令行：与 REST 同能力（M1 只含账号、积分、服务）。

CLI 一律走本地 REST（而不是直接读 DB），这样 CLI 与 Web 看到的必然一致；
服务没起时给出明确提示，而不是各自写一套数据访问逻辑。

退出码（契约 §5）：0 成功、1 参数/操作错误、2 部分成功。
"""
from __future__ import annotations

import argparse
import copy
import dataclasses
import json
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any, Sequence

import httpx

from .config import Settings
from .instance import AlreadyRunning, acquire_serve_lock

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
            self._client = httpx.Client(
                base_url=self._base_url, timeout=self._timeout, headers=headers, trust_env=False
            )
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


def cmd_keys_list(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        payload = api.get(f'/api/keys?limit={int(args.limit)}')
    if as_json:
        _print_json(payload)
        return EXIT_OK
    keys = payload.get('keys') or []
    if not keys:
        print('还没有 API Key。')
        return EXIT_OK
    print(f"{'ID':<28} {'名称':<20} {'前缀':<14} {'状态':<6} {'用量':<12} 创建时间")
    for item in keys:
        quota = item.get('tokenQuota')
        used = item.get('tokensUsed', 0)
        usage = f'{used}/{quota}' if quota else str(used)
        state = '停用' if item.get('disabled') else '启用'
        print(
            f"{str(item.get('id') or '-'):<28} {str(item.get('name') or '-'):<20} "
            f"{str(item.get('prefix') or '-'):<14} {state:<6} {usage:<12} {item.get('createdAt', '-')}"
        )
    return EXIT_OK


def cmd_keys_create(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    body: dict[str, Any] = {'name': args.name}
    if args.variant:
        body['variantLimit'] = args.variant
    if args.token_quota:
        body['tokenQuota'] = int(args.token_quota)
    with ApiClient(settings) as api:
        payload = api.post('/api/keys', body)
    if as_json:
        _print_json(payload)
        return EXIT_OK
    key = payload.get('key') or {}
    print(f"已创建 API Key {key.get('id')}（{key.get('name') or '-'}，前缀 {key.get('prefix')}）")
    print(f"密钥（仅显示一次，请立刻保存）：{payload.get('secret')}")
    return EXIT_OK


def cmd_keys_delete(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        payload = api.delete(f'/api/keys/{args.key_id}')
    if as_json:
        _print_json(payload)
    else:
        print(f"已删除 API Key {args.key_id}")
    return EXIT_OK


def cmd_gateway_status(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        snapshot = api.get('/api/stats/overview')
    if as_json:
        _print_json(snapshot)
        return EXIT_OK
    for label, key in (('今日', 'today'), ('近 7 天', 'last7Days')):
        window = snapshot.get(key) or {}
        print(
            f"{label}：请求 {window.get('requests', 0)}，"
            f"输入 token {window.get('tokensIn', 0)}，输出 token {window.get('tokensOut', 0)}，"
            f"积分 {window.get('credits', 0)}"
        )
    print(f"统计时间：{snapshot.get('generatedAt', '-')}（仅汇总，不展示任何密钥明文）")
    return EXIT_OK


def cmd_accounts_export(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    if args.with_secrets and not args.confirm:
        print('错误：--with-secrets 必须同时给 --confirm（导出内容等同明文密码）', file=sys.stderr)
        return EXIT_ERROR
    query = (
        f'includeSecrets={str(bool(args.with_secrets)).lower()}'
        f'&confirm={str(bool(args.confirm)).lower()}'
    )
    with ApiClient(settings) as api:
        payload = api.get(f'/api/accounts/export?{query}')
    path = Path(args.out).expanduser()
    if path.parent and not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    count = len(payload.get('accounts') or [])
    if as_json:
        _print_json({'path': str(path), 'count': count, 'withSecrets': bool(args.with_secrets)})
    else:
        note = '（含明文凭据，仅限本机保存）' if args.with_secrets else ''
        print(f'已导出 {count} 个账号到 {path}{note}')
    return EXIT_OK


def cmd_accounts_import(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    path = Path(args.file).expanduser()
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except OSError as exc:
        print(f'无法读取文件：{exc}', file=sys.stderr)
        return EXIT_ERROR
    except ValueError:
        print('文件不是合法 JSON', file=sys.stderr)
        return EXIT_ERROR
    accounts = raw.get('accounts') if isinstance(raw, dict) else raw
    if not isinstance(accounts, list):
        print('文件缺少 accounts 数组', file=sys.stderr)
        return EXIT_ERROR
    with ApiClient(settings) as api:
        result = api.post(
            '/api/accounts/import',
            {'accounts': accounts, 'dryRun': not args.apply},
        )
    if as_json:
        _print_json(result)
        return EXIT_OK
    summary = result.get('summary') or {}
    mode = '实际导入' if args.apply else '预检（dry-run，未写库）'
    print(
        f'{mode}：create={summary.get("create", 0)} update={summary.get("update", 0)} '
        f'skip={summary.get("skip", 0)} invalid={summary.get("invalid", 0)}'
    )
    for item in result.get('results') or []:
        if item.get('status') in ('invalid', 'skip') and item.get('reason'):
            print(f"  #{item.get('index')} {item.get('status')}: {item.get('reason')}")
    return EXIT_OK


def cmd_accounts_rename(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        account = api.request('PATCH', f'/api/accounts/{args.account_id}', {'nickname': args.nickname})
    if as_json:
        _print_json(account)
    else:
        print(f"已改名 {account.get('id')} -> {account.get('nickname')}")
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


def cmd_clients(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        payload = api.get('/api/clients')
    if as_json:
        _print_json(payload)
        return EXIT_OK
    clients = payload.get('clients') or []
    print(f"sidecar={payload.get('sidecar', 'down')}  探测时间 {payload.get('probedAt') or '-'}")
    if not clients:
        print('没有客户端探测结果。')
        return EXIT_OK
    print(f"{'目标':<12} {'已安装':<6} {'运行中':<6} {'版本':<12} {'可切号':<6} 账号")
    for item in clients:
        print(
            f"{str(item.get('target', '-')):<12} "
            f"{('是' if item.get('installed') else '否'):<6} "
            f"{('是' if item.get('running') else '否'):<6} "
            f"{str(item.get('version') or '-'):<12} "
            f"{('是' if item.get('supported') else '否'):<6} "
            f"{item.get('accountId') or '-'}"
        )
    return EXIT_OK


def _switch_result_lines(result: dict[str, Any]) -> tuple[list[str], bool]:
    """把 job.result（含 sidecar 原始任务）压成人类可读行 + 是否全部成功。"""
    sidecar = result.get('sidecar') if isinstance(result.get('sidecar'), dict) else {}
    inner = sidecar.get('result') if isinstance(sidecar.get('result'), dict) else {}
    lines: list[str] = []
    ok = inner.get('ok')
    results = inner.get('results')
    if isinstance(results, list) and results:
        done = inner.get('doneCount')
        total = inner.get('totalCount')
        lines.append(f"五端结果：{done}/{total} 成功")
        all_done = True
        for item in results:
            if not isinstance(item, dict):
                continue
            status = str(item.get('status') or '-')
            if status != 'done':
                all_done = False
            detail = ''
            error = item.get('error')
            if isinstance(error, dict):
                detail = f"（{error.get('code')}：{error.get('message')}）"
            lines.append(f"  {item.get('target', '-'):<10} {status}{detail}")
        return lines, bool(ok) and all_done
    if inner:
        parts = [f"目标={inner.get('target') or result.get('target')}", f"ok={inner.get('ok')}"]
        for key in ('nickname', 'uidMasked', 'restart', 'clientClosed', 'restartRequired'):
            if key in inner:
                parts.append(f'{key}={inner.get(key)}')
        lines.append('  '.join(parts))
        return lines, ok is not False
    return [f"sidecar 任务：{sidecar.get('status') or '-'}"], sidecar.get('status') == 'done'


def cmd_switch(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    body = {
        'target': args.target,
        'accountId': args.account_id,
        'options': {'copySessions': bool(args.copy_sessions), 'restart': not args.no_restart},
    }
    with ApiClient(settings) as api:
        accepted = api.post('/api/switch', body)
        job_id = accepted.get('jobId', '')
        if not as_json:
            print(f'切号任务：{job_id}（等待完成…）')
        job = _wait_job(api, job_id, timeout=660.0)

    if as_json:
        _print_json({'job': job})
    if job.get('status') == 'error':
        error = job.get('error') or {}
        print(f"切号失败：{error.get('message') or job.get('message')}", file=sys.stderr)
        return EXIT_ERROR
    lines, ok = _switch_result_lines(job.get('result') or {})
    if not as_json:
        for line in lines:
            print(line)
    if job.get('status') != 'done':
        print(f"任务状态：{job.get('status')}", file=sys.stderr)
        return EXIT_ERROR
    if not ok:
        print('部分客户端切换失败（详见上面的结果）', file=sys.stderr)
        return EXIT_PARTIAL
    return EXIT_OK


def _ms_to_iso(value: Any) -> str:
    """epoch 毫秒 → 本地 ISO（sidecar 的 updatedAt 是毫秒）。"""
    from .ids import iso_from_epoch

    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return iso_from_epoch(float(value) / 1000.0)
    return '-'


def cmd_sessions_list(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    query = [f'client={args.client}', f'accountId={args.account}']
    if args.roots:
        query.append(f'roots={args.roots}')
    with ApiClient(settings) as api:
        payload = api.get(f'/api/sessions?{"&".join(query)}')
    if as_json:
        _print_json(payload)
        return EXIT_OK
    sessions = payload.get('sessions') or []
    source = payload.get('source') or {}
    print(
        f"client={source.get('client') or args.client}  account={source.get('accountId') or args.account}  "
        f"uid={source.get('uid') or '-'}  variant={source.get('variant') or '-'}  "
        f"共 {len(sessions)} 个会话"
    )
    skipped = payload.get('skipped')
    if skipped:
        print(f'（有 {skipped} 个工作区索引损坏，已跳过）', file=sys.stderr)
    if not sessions:
        print('没有会话。')
        return EXIT_OK
    print(f"{'会话 ID':<40} {'标题':<28} {'消息数':<6} {'字节':<10} 更新时间")
    for item in sessions:
        if not isinstance(item, dict):
            continue
        print(
            f"{str(item.get('id') or '-'):<40} {str(item.get('title') or '-'):<28} "
            f"{str(item.get('messageCount', '-')):<6} {str(item.get('bytes', '-')):<10} "
            f"{_ms_to_iso(item.get('updatedAt'))}"
        )
    return EXIT_OK


def cmd_sessions_copy(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    session_ids = [part.strip() for part in (args.sessions or '').split(',') if part.strip()]
    if not session_ids:
        print('错误：--sessions 不能为空', file=sys.stderr)
        return EXIT_ERROR
    body: dict[str, Any] = {
        'fromAccountId': args.from_account,
        'toAccountId': args.to_account,
        'client': args.client,
        'sessionIds': session_ids,
        'options': {'restart': not args.no_restart},
    }
    if args.roots:
        body['roots'] = [
            part.strip() for part in args.roots.replace(';', ',').split(',') if part.strip()
        ]
    with ApiClient(settings) as api:
        accepted = api.post('/api/sessions/copy', body)
        job_id = accepted.get('jobId', '')
        if not as_json:
            print(f'会话复制任务：{job_id}（等待完成…）')
        job = _wait_job(api, job_id, timeout=600.0)

    if as_json:
        _print_json({'job': job})
    if job.get('status') == 'error':
        error = job.get('error') or {}
        print(f"复制失败：{error.get('message') or job.get('message')}", file=sys.stderr)
        return EXIT_ERROR
    result = job.get('result') if isinstance(job.get('result'), dict) else {}
    sidecar = result.get('sidecar') if isinstance(result.get('sidecar'), dict) else {}
    inner = sidecar.get('result') if isinstance(sidecar.get('result'), dict) else {}
    copies = inner.get('copies') or []
    if not as_json:
        print(f"复制完成：成功 {inner.get('copiedCount', 0)}，失败 {inner.get('errorCount', 0)}")
        for item in copies:
            if not isinstance(item, dict):
                continue
            detail = ''
            error = item.get('error')
            if isinstance(error, dict):
                detail = f"（{error.get('code')}：{error.get('message')}）"
            print(
                f"  {item.get('sourceId', '-')} -> {item.get('newId') or '-'}  "
                f"{item.get('status', '-')}{detail}"
            )
        suggestion = result.get('linkSuggestion')
        if suggestion:
            print(f"关联建议：{json.dumps(suggestion, ensure_ascii=False)}")
    error_count = int(inner.get('errorCount') or 0)
    if error_count:
        print(f'部分失败：{error_count} 个会话复制失败', file=sys.stderr)
        return EXIT_PARTIAL
    return EXIT_OK


def cmd_rotate_status(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        payload = api.get('/api/rotate/status')
    if as_json:
        _print_json(payload)
        return EXIT_OK
    print(f"enabled={payload.get('enabled')}  strategy={payload.get('strategy')}")
    print(
        f"nextRunAt={payload.get('nextRunAt') or '-'}  "
        f"lastRunAt={payload.get('lastRunAt') or '-'}"
    )
    last = payload.get('lastResult') or {}
    if last:
        account = last.get('account') or {}
        line = f"上次结果：{last.get('status') or '-'}（{last.get('reason') or '-'}）"
        if account.get('id'):
            line += f"  account={account.get('id')} {account.get('uidMasked') or ''}"
        if 'restartRequired' in last:
            line += f"  restartRequired={last.get('restartRequired')}"
        print(line)
    return EXIT_OK


def cmd_rotate_run_now(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    with ApiClient(settings) as api:
        accepted = api.post('/api/rotate/run-now')
        job_id = accepted.get('jobId', '')
        if not as_json:
            print(f'轮换任务：{job_id}（等待完成…）')
        job = _wait_job(api, job_id, timeout=660.0)

    if as_json:
        _print_json({'job': job})
    if job.get('status') == 'error':
        error = job.get('error') or {}
        print(f"轮换失败：{error.get('message') or job.get('message')}", file=sys.stderr)
        return EXIT_ERROR
    result = job.get('result') or {}
    if not as_json:
        print(f"轮换结果：{result.get('status') or '-'}（{result.get('reason') or '-'}）")
        account = result.get('account') or {}
        if account.get('id'):
            print(
                f"  账号：{account.get('id')} {account.get('nickname') or '-'} "
                f"{account.get('uidMasked') or ''} 余额={account.get('remaining')}"
            )
        if result.get('restartRequired'):
            print('  CLI 需要重启后才生效（未自动重启）')
        if result.get('message'):
            print(f"  {result.get('message')}")
    return EXIT_OK


_LOG_MAX_BYTES = 5 * 1024 * 1024


def _serve_log_config(log_file: Path) -> dict[str, Any]:
    """uvicorn 日志同时写控制台与 `data/logs/ofa.log`，进程被结束也留现场。"""
    import uvicorn

    log_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        if log_file.exists() and log_file.stat().st_size > _LOG_MAX_BYTES:
            log_file.write_bytes(b'')
    except OSError:
        pass
    config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    config['handlers']['ofa_file'] = {
        'class': 'logging.FileHandler',
        'formatter': 'default',
        'filename': str(log_file),
        'encoding': 'utf-8',
    }
    for name in ('uvicorn.error', 'uvicorn.access'):
        logger = config['loggers'].setdefault(name, {'handlers': ['default'], 'level': 'INFO'})
        handlers = list(logger.get('handlers') or [])
        if 'ofa_file' not in handlers:
            handlers.append('ofa_file')
        logger['handlers'] = handlers
    # 应用自己的 ofa.* 日志：默认没有 handler，补一个文件输出
    config['loggers']['ofa'] = {
        'handlers': ['default', 'ofa_file'],
        'level': 'INFO',
        'propagate': False,
    }
    return config


def cmd_serve(args: argparse.Namespace, settings: Settings, as_json: bool) -> int:
    import uvicorn

    from .compat import install_windows_proactor_quiet
    from .main import create_app

    host = args.host or settings.host
    port = int(args.port or settings.port)
    resolved = dataclasses.replace(settings, host=host, port=port)
    install_windows_proactor_quiet()
    log_file = Path(resolved.data_dir) / 'logs' / 'ofa.log'
    payload = {
        'url': f'http://{host}:{port}',
        'dataDir': str(resolved.data_dir),
        'adminToken': bool(resolved.admin_token),
        'logFile': str(log_file),
    }
    try:
        lock = acquire_serve_lock(resolved.data_dir)
    except AlreadyRunning as exc:
        pid = f'（pid={exc.pid}）' if exc.pid else ''
        print(f'OFA 已在运行{pid}，无需重复启动：{payload["url"]}')
        return EXIT_OK

    try:
        if _port_in_use(host, port):
            print(f'无法启动：{host}:{port} 已被其他进程占用。先运行 `ofa stop` 或结束占用进程。')
            return EXIT_ERROR
        if as_json:
            _print_json(payload)
        else:
            print(f"OFA 服务启动中：{payload['url']}  数据目录：{payload['dataDir']}")
            print(f"管理端鉴权：{'OFA_ADMIN_TOKEN 已设置' if resolved.admin_token else '未设置（仅本机）'}")
            print(f"日志：{payload['logFile']}")
        uvicorn.run(create_app(resolved), host=host, port=port, log_config=_serve_log_config(log_file))
        return EXIT_OK
    finally:
        lock.release()


def _port_in_use(host: str, port: int) -> bool:
    import socket

    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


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

    rename = accounts_sub.add_parser('rename', help='修改账号昵称')
    rename.add_argument('account_id', help='账号 id（acc_...）')
    rename.add_argument('nickname', help='新昵称（1..40 字符）')

    export_cmd = accounts_sub.add_parser('export', help='导出账号（默认仅元数据）')
    export_cmd.add_argument('--out', required=True, help='输出 JSON 文件路径')
    export_cmd.add_argument('--with-secrets', action='store_true', help='包含明文凭据（危险）')
    export_cmd.add_argument('--confirm', action='store_true', help='确认导出明文凭据')

    import_cmd = accounts_sub.add_parser('import', help='导入账号（默认 dry-run）')
    import_cmd.add_argument('--file', required=True, help='导入 JSON 文件路径')
    import_cmd.add_argument('--apply', action='store_true', help='真正写库（缺省只预检）')

    credits = accounts_sub.add_parser('credits', help='刷新并查看积分')
    credits.add_argument('target', help='账号 id 或 all')

    checkin = accounts_sub.add_parser('checkin', help='仅签到（活跃上报需显式 active）')
    checkin.add_argument('target', nargs='?', default='all', help='账号 id 或 all（默认 all）')

    keys = sub.add_parser('keys', help='网关 API Key 管理')
    keys_sub = keys.add_subparsers(dest='keys_command', required=True)
    keys_list = keys_sub.add_parser('list', help='列出 Key（不显示明文）')
    keys_list.add_argument('--limit', type=int, default=50, help='条数（默认 50）')
    keys_create = keys_sub.add_parser('create', help='创建 Key（明文只显示一次）')
    keys_create.add_argument('--name', required=True, help='名称')
    keys_create.add_argument('--variant', choices=('cn', 'ai'), default=None, help='限定版本')
    keys_create.add_argument('--token-quota', type=int, default=None, help='token 配额')
    keys_delete = keys_sub.add_parser('delete', help='删除 Key')
    keys_delete.add_argument('key_id', help='Key id（key_...）')

    gateway = sub.add_parser('gateway', help='网关状态')
    gateway_sub = gateway.add_subparsers(dest='gateway_command', required=True)
    gateway_sub.add_parser('status', help='今日 / 近 7 天请求与用量汇总')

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

    sub.add_parser('clients', help='五端客户端探测')

    switch = sub.add_parser('switch', help='切换账号到客户端')
    switch.add_argument('target', choices=('workbuddy', 'ide', 'cli', 'vscode', 'jetbrains', 'all'))
    switch.add_argument('account_id', help='账号 id（acc_...）')
    switch.add_argument('--copy-sessions', action='store_true', help='同时请求复制会话')
    switch.add_argument('--no-restart', action='store_true', help='不重启客户端')

    sessions = sub.add_parser('sessions', help='会话枚举 / 复制（经 sidecar）')
    sessions_sub = sessions.add_subparsers(dest='sessions_command', required=True)
    sessions_list = sessions_sub.add_parser('list', help='列出会话')
    sessions_list.add_argument(
        '--client', required=True, choices=('workbuddy', 'ide', 'vscode'), help='客户端 target'
    )
    sessions_list.add_argument('--account', required=True, help='账号 id（uid/variant 由凭据解析）')
    sessions_list.add_argument('--roots', default=None, help='数据根覆盖（分号/逗号分隔，沙箱用）')
    sessions_copy = sessions_sub.add_parser('copy', help='复制会话到另一个账号')
    sessions_copy.add_argument('--from', dest='from_account', required=True, help='源账号 id')
    sessions_copy.add_argument('--to', dest='to_account', required=True, help='目标账号 id')
    sessions_copy.add_argument(
        '--client', required=True, choices=('workbuddy', 'ide', 'vscode'), help='客户端 target'
    )
    sessions_copy.add_argument('--sessions', required=True, help='会话 id，逗号分隔（不可为空）')
    sessions_copy.add_argument('--no-restart', action='store_true', help='复制后不重启客户端')
    sessions_copy.add_argument('--roots', default=None, help='数据根覆盖（分号/逗号分隔，沙箱用）')

    rotate = sub.add_parser('rotate', help='自动轮换（CodeBuddy CLI 默认账号）')
    rotate_sub = rotate.add_subparsers(dest='rotate_command', required=True)
    rotate_sub.add_parser('status', help='轮换状态与上次结果')
    rotate_sub.add_parser('run-now', help='立即执行一次轮换')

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
    ('accounts', 'rename'): cmd_accounts_rename,
    ('accounts', 'export'): cmd_accounts_export,
    ('accounts', 'import'): cmd_accounts_import,
    ('keys', 'list'): cmd_keys_list,
    ('keys', 'create'): cmd_keys_create,
    ('keys', 'delete'): cmd_keys_delete,
    ('gateway', 'status'): cmd_gateway_status,
    ('accounts', 'credits'): cmd_accounts_credits,
    ('accounts', 'checkin'): cmd_accounts_checkin,
    ('tasks', 'list'): cmd_tasks_list,
    ('settings', 'get'): cmd_settings_get,
    ('settings', 'set'): cmd_settings_set,
    ('clients', None): cmd_clients,
    ('switch', None): cmd_switch,
    ('sessions', 'list'): cmd_sessions_list,
    ('sessions', 'copy'): cmd_sessions_copy,
    ('rotate', 'status'): cmd_rotate_status,
    ('rotate', 'run-now'): cmd_rotate_run_now,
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

    sub_command = (
        getattr(args, 'accounts_command', None)
        or getattr(args, 'tasks_command', None)
        or getattr(args, 'settings_command', None)
        or getattr(args, 'sessions_command', None)
        or getattr(args, 'rotate_command', None)
        or getattr(args, 'tokenstats_command', None)
        or getattr(args, 'keys_command', None)
        or getattr(args, 'gateway_command', None)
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
