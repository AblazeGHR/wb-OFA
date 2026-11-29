"""客户端日志限额扫描：把 CodeBuddy CLI 自己撞到的 429 折算成 (账号, 模型) 台账。

为什么需要它：`GET /api/rate-limits` 原先只看本网关转发的请求（`AccountPool.penalize`），
而 CLI 直连上游撞到 `quota_token_limit` 时网关毫无感知，卡片上就没有限额标识。这里
**只读**扫描本机客户端日志，把同一份台账补齐。

日志口径（`~/.codebuddy/logs/<YYYY-MM-DD>/*.log`，只读、不写、不改）：

- 鉴权行：`[AuthDoInitProbe] ... uid=<uuid>`。同一文件内 uid 取**此前最近一次**出现的值；
  429 行本身通常不带 uid，靠它归因。
- 限额行：JSON 里带 `"model"` 且命中 `quota_token_limit` / `"http_status_code":429` /
  `error_code":"6004"` 之一。取行内 `model` 与该行时间戳（`firstSeenAt`）。
- 官方重置文案：`将在 YYYY-MM-DD HH:MM:SS UTC+8 重置`，解析成 epoch 毫秒；没有就记
  `resetAt=0`，表示**未知**，保留 6 小时后丢弃（避免无限期挂着一条假限额）。
- 归因：只有能通过 `AccountStore.get_secrets()` + `payload.account_uid()` 映射到 OFA
  账号的 uid 才入账；未知 uid / 无 uid / 解密失败一律丢弃，**不猜**。

性能：文件先按字节粗筛（分块搜 needle），命中才逐行解析；解析也只 decode 候选行。
扫描结果缓存 30 秒，15 秒轮询不会反复读几十 MB；uid→accountId 映射缓存 5 分钟。

安全：不打印 uid/token，不写任何文件，只返回 `{accountId, model, resetAt, firstSeenAt,
hitCount}`。
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from ..sidecar.payload import account_uid

#: 默认日志根目录（真实客户端日志）。
DEFAULT_LOG_DIR = Path.home() / '.codebuddy' / 'logs'

#: 只看最近 2 天（按文件 mtime；日期子目录名再做一次粗筛）。
SCAN_WINDOW_SEC = 2 * 24 * 3600
#: 扫描结果缓存：15s 轮询不得每次重读几十 MB。
SCAN_TTL_SEC = 30.0
#: uid → accountId 映射缓存：解密凭据较贵，但也不能让新登录的账号 30s 内都归因不到。
UID_TTL_SEC = 300.0
#: `resetAt=0`（无官方重置时刻）的条目保留时长，从 `firstSeenAt` 起算。
UNKNOWN_RESET_KEEP_SEC = 6 * 3600

#: 字节粗筛：命中任意一个才逐行解析。`error_code":"6004"` 故意不带开头引号，
#: 兼容 `"error_code"` 与裸 key 两种 JSON 写法。
_NEEDLES = (b'quota_token_limit', b'"http_status_code":429', b'error_code":"6004')
_CHUNK_BYTES = 256 * 1024

_DATE_DIR = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_LINE_TS = re.compile(
    r'^\[(\d{4})/(\d{2})/(\d{2}) (\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?\]'
)
#: model 只接受真实模型 id 的字符集：日志里可能回显 grep 命令（`"model":"[^"`），
#: 那种正则片段不能当成模型名。
_MODEL = re.compile(r'"model"\s*:\s*"([A-Za-z0-9][A-Za-z0-9._:/-]{0,199})"')
_UID = re.compile(r'\buid=([0-9a-zA-Z_-]{8,64})')
_RESET_AT = re.compile(r'将在\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s*UTC\+8\s*重置')
_JSON_ID = re.compile(
    r'"(?:conversation_request_id|message_id|requestId)"\s*:\s*"([0-9a-fA-F-]{8,64})"'
)
_RESET_ID = re.compile(r'\(([0-9a-fA-F]{8,64})/')
_RESET_MARKER = '将在 '.encode('utf-8')

_UTC8 = timezone(timedelta(hours=8))


@dataclass
class _Hit:
    """一条已归因到账号的限额命中（扫描期中间形态）。"""

    account_id: str
    model: str
    first_seen_ms: int
    last_seen_ms: int
    reset_at_ms: int
    hits: int = 1


def _line_epoch_ms(line: str) -> int | None:
    """日志行首 `[YYYY/MM/DD HH:MM:SS.mmm]` → epoch 毫秒（按本机本地时区）。"""
    match = _LINE_TS.match(line)
    if match is None:
        return None
    year, month, day, hour, minute, second, frac = match.groups()
    micro = int((frac or '').ljust(6, '0') or 0)
    try:
        moment = datetime(
            int(year), int(month), int(day), int(hour), int(minute), int(second), micro
        ).astimezone()
    except ValueError:
        return None
    return int(moment.timestamp() * 1000)


def _reset_epoch_ms(line: str) -> int:
    """行内官方重置文案 → epoch 毫秒；没有/解析失败返回 0（未知）。"""
    match = _RESET_AT.search(line)
    if match is None:
        return 0
    try:
        moment = datetime.strptime(match.group(1), '%Y-%m-%d %H:%M:%S').replace(tzinfo=_UTC8)
    except ValueError:
        return 0
    return int(moment.timestamp() * 1000)


def _file_has_needle(path: Path) -> bool:
    """分块做字节粗筛；needle 跨块时用尾部重叠兜住。"""
    overlap = max(len(needle) for needle in _NEEDLES) - 1
    tail = b''
    try:
        with path.open('rb') as handle:
            while True:
                chunk = handle.read(_CHUNK_BYTES)
                if not chunk:
                    return False
                window = tail + chunk
                if any(needle in window for needle in _NEEDLES):
                    return True
                tail = window[-overlap:] if overlap else b''
    except OSError:
        return False


def _parse_file(path: Path) -> list[tuple[str, str, int, int]]:
    """逐行解析一个候选文件，返回 `(uid, model, first_seen_ms, reset_at_ms)`。

    429 行本身通常不带官方重置时刻；紧跟的 `[Interruption] ... 将在 ... 重置`
    行只带请求 id/消息 id，不带模型。这里按 id（或 5 秒内的最近事件）把两句
    关联起来，避免把明明能拿到的恢复时间退化成“未知”。

    只 decode 可能带 uid、限额判据或重置文案的行；其余行只做字节判断。
    uid 在同一文件内保持「最近一次」的值，供后续 429 行归因。
    """
    fallback_ms = 0
    try:
        fallback_ms = int(path.stat().st_mtime * 1000)
    except OSError:
        pass

    events: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    last_event: dict[str, Any] | None = None
    last_uid = ''
    try:
        handle = path.open('rb')
    except OSError:
        return []
    with handle:
        for raw in handle:
            has_uid = b'AuthDoInitProbe' in raw and b'uid=' in raw
            has_event = any(needle in raw for needle in _NEEDLES)
            has_reset = _RESET_MARKER in raw or b'will reset at ' in raw
            if not (has_uid or has_event or has_reset):
                continue
            line = raw.decode('utf-8', 'replace')
            line_ms = _line_epoch_ms(line) or fallback_ms

            if has_uid:
                match = _UID.search(line)
                if match is not None:
                    last_uid = match.group(1)

            if has_event and last_uid:
                model_match = _MODEL.search(line)
                if model_match is not None:
                    model = model_match.group(1).strip()
                    if model:
                        event = {
                            'uid': last_uid,
                            'model': model,
                            'first_seen_ms': line_ms,
                            'reset_at_ms': _reset_epoch_ms(line),
                        }
                        events.append(event)
                        last_event = event
                        for request_id in _JSON_ID.findall(line):
                            by_id[request_id] = event

            if has_reset:
                reset_at = _reset_epoch_ms(line)
                if reset_at:
                    targets = [by_id[rid] for rid in _RESET_ID.findall(line) if rid in by_id]
                    if not targets and last_event is not None:
                        # 文案行与 429 行通常同毫秒相邻；限制窗口防止误配到旧事件
                        if abs(line_ms - last_event['first_seen_ms']) <= 5_000:
                            targets = [last_event]
                    for target in targets:
                        target['reset_at_ms'] = max(target['reset_at_ms'], reset_at)

    return [
        (event['uid'], event['model'], event['first_seen_ms'], event['reset_at_ms'])
        for event in events
    ]


class LogLimitScanner:
    """只读扫描客户端日志并归因到 OFA 账号（带 30s 扫描缓存 / 5min uid 映射缓存）。"""

    def __init__(
        self,
        store: Any,
        *,
        log_dir: str | Path | None = None,
        clock: Callable[[], float] = time.time,
        scan_ttl_sec: float = SCAN_TTL_SEC,
        uid_ttl_sec: float = UID_TTL_SEC,
        unknown_reset_keep_sec: float = UNKNOWN_RESET_KEEP_SEC,
    ) -> None:
        self.store = store
        self.log_dir = Path(log_dir) if log_dir else DEFAULT_LOG_DIR
        self._clock = clock
        self._scan_ttl = float(scan_ttl_sec)
        self._uid_ttl = float(uid_ttl_sec)
        self._unknown_keep = float(unknown_reset_keep_sec)
        self._lock = threading.Lock()
        self._cached: list[dict[str, Any]] | None = None
        self._cached_at = 0.0
        self._uid_map: dict[str, str] | None = None
        self._uid_map_at = 0.0

    # ── 对外 ─────────────────────────────────────────────
    def scan(self) -> list[dict[str, Any]]:
        """当前仍生效的日志限额，形状与网关台账一致（按 accountId / resetAt 排序）。"""
        with self._lock:
            now = self._clock()
            if self._cached is not None and now - self._cached_at < self._scan_ttl:
                return _copy_rows(self._cached)
            rows = self._scan_once(now)
            self._cached = rows
            self._cached_at = now
            return _copy_rows(rows)

    def invalidate(self) -> None:
        """丢弃缓存（测试或账号库大改后调用）。"""
        with self._lock:
            self._cached = None
            self._cached_at = 0.0
            self._uid_map = None
            self._uid_map_at = 0.0

    # ── 扫描 ─────────────────────────────────────────────
    def _scan_once(self, now: float) -> list[dict[str, Any]]:
        raw: list[tuple[str, str, int, int]] = []
        for path in self._candidate_files(now):
            if not _file_has_needle(path):
                continue
            raw.extend(_parse_file(path))
        if not raw:
            return []
        uid_map = self._account_map(now)
        return self._aggregate(raw, uid_map, int(now * 1000))

    def _candidate_files(self, now: float) -> list[Path]:
        """最近 2 天、mtime 在窗口内的 `*.log`（根目录 + 日期子目录，只下一层）。"""
        root = self.log_dir
        if not root.is_dir():
            return []
        cutoff = now - SCAN_WINDOW_SEC
        floor_day = datetime.fromtimestamp(now).date() - timedelta(days=2)
        files: list[Path] = []
        try:
            entries = list(root.iterdir())
        except OSError:
            return []
        for entry in entries:
            try:
                if entry.is_file() and entry.suffix == '.log':
                    if entry.stat().st_mtime >= cutoff:
                        files.append(entry)
                elif (
                    entry.is_dir()
                    and _DATE_DIR.match(entry.name)
                    and entry.name >= floor_day.isoformat()
                ):
                    for path in entry.glob('*.log'):
                        if path.is_file() and path.stat().st_mtime >= cutoff:
                            files.append(path)
            except OSError:
                continue
        files.sort()
        return files

    # ── 归因 ─────────────────────────────────────────────
    def _account_map(self, now: float) -> dict[str, str]:
        """uid → accountId（5 分钟缓存；解密失败/无 uid 的账号跳过，不抛错）。"""
        if self._uid_map is not None and now - self._uid_map_at < self._uid_ttl:
            return self._uid_map
        mapping: dict[str, str] = {}
        try:
            rows = self.store.db.query('SELECT id FROM accounts')
        except Exception:  # noqa: BLE001 - 读账号库失败只影响归因，不拖垮接口
            rows = []
        for row in rows:
            account_id = str(row['id'])
            try:
                secrets = self.store.get_secrets(account_id)
            except Exception:  # noqa: BLE001 - DPAPI 解密失败等：跳过该账号
                continue
            if not secrets:
                continue
            uid = account_uid(secrets)
            if uid and uid not in mapping:
                mapping[uid] = account_id
        self._uid_map = mapping
        self._uid_map_at = now
        return mapping

    def _aggregate(
        self,
        raw: Iterable[tuple[str, str, int, int]],
        uid_map: dict[str, str],
        now_ms: int,
    ) -> list[dict[str, Any]]:
        """按 (accountId, model) 去重：resetAt 取最大、firstSeenAt 取最小、命中累加。"""
        if not uid_map:
            return []
        buckets: dict[tuple[str, str], _Hit] = {}
        for uid, model, first_seen, reset_at in raw:
            account_id = uid_map.get(uid)
            if not account_id:  # 归因不到就丢弃，不猜
                continue
            key = (account_id, model)
            hit = buckets.get(key)
            if hit is None:
                buckets[key] = _Hit(account_id, model, first_seen, first_seen, reset_at)
                continue
            hit.first_seen_ms = min(hit.first_seen_ms, first_seen)
            hit.last_seen_ms = max(hit.last_seen_ms, first_seen)
            hit.reset_at_ms = max(hit.reset_at_ms, reset_at)
            hit.hits += 1

        grouped: dict[str, list[dict[str, Any]]] = {}
        for hit in buckets.values():
            if not self._alive(hit, now_ms):
                continue
            grouped.setdefault(hit.account_id, []).append(
                {
                    'model': hit.model,
                    'resetAt': int(hit.reset_at_ms),
                    'firstSeenAt': int(hit.first_seen_ms),
                    'hitCount': hit.hits,
                }
            )
        accounts = [
            {'accountId': account_id, 'limited': sorted(entries, key=lambda e: (e['resetAt'], e['model']))}
            for account_id, entries in grouped.items()
            if entries
        ]
        accounts.sort(key=lambda row: row['accountId'])
        return accounts

    def _alive(self, hit: _Hit, now_ms: int) -> bool:
        if hit.reset_at_ms > now_ms:  # 已知未来重置时刻：保留
            return True
        if hit.reset_at_ms == 0:  # 未知：从最近一次命中起保留 6 小时（重复命中续命）
            return now_ms - hit.last_seen_ms <= self._unknown_keep * 1000
        return False  # 已知重置时刻已过


def _copy_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """返回副本，避免调用方改动缓存里的 dict。"""
    return [
        {'accountId': row['accountId'], 'limited': [dict(entry) for entry in row['limited']]}
        for row in rows
    ]


__all__ = ['DEFAULT_LOG_DIR', 'LogLimitScanner']
