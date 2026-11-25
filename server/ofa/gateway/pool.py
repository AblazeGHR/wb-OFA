"""账号池：选号、冷却、会话粘性、单账号并发上限。

设计取舍（对齐只读参考 `workbuddy2api/internal/pool`，但按本项目的规模裁剪）：

- **权重**：`1 + credits/最高积分 × 10 + 闲置补偿(小时 × 0.5，上限 5)`，再按权重随机抽签。
  只按积分排序会让低积分账号永远轮不到（积分是消耗品，留着也会过期）；纯随机又会
  在账号数量少时反复打同一个号。随机抽签 + 闲置补偿是参考实现验证过的折中。
- **冷却**：软限流（429 / soft_rate）短冷却，积分耗尽（402 / hard_credit）长冷却，
  session 失效（401 + 12153）单独一档；未冷却的账号永远优先。
- **兜底**：全部账号都在冷却时，取「最早到期」的那个再用一次（宁可赌一次自愈，
  也不给客户端直接 503）——除非该账号被管理员禁用/凭据过期，那类永不参与。
- **粘性**：同一会话（会话键 = 客户端会话头或首条用户消息的哈希）在 TTL 内回到同一
  账号，避免多账号交替导致上游侧会话/缓存失效。
- **并发**：单账号在途数上限 `gateway_max_inflight`，超过就跳过该号。
- **模型限额台账**：软限流（429 / `soft_rate`）带 `model` 时，按 (账号, 模型) 留痕
  ——首次命中时刻、预计解锁时刻、命中次数，由 `rate_limits()` 对外提供（管理端
  `GET /api/rate-limits` 用它显示「N 个模型受限」）。**只记经本网关转发的请求**：
  客户端（CLI / IDE）自己直连上游产生的限额不经过 `penalize()`，因此不在台账里。
  台账与冷却一样只存内存，进程重启即清；它不参与选号（`model_blocked` 的
  `model_cooldowns` 才是会影响选号的模型级负缓存）。

线程/协程安全：所有可变状态都在 `threading.RLock` 内读写，临界区里**不做 I/O**
（DB 快照在加锁前取好），因此 async 代码里直接调用不会阻塞事件循环的其它任务。
"""
from __future__ import annotations

import logging
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

from ..config import Settings
from . import upstream

log = logging.getLogger(__name__)

#: 只有这些状态可被选号；`disabled / expired / need_relogin` 永不参与。
ROUTABLE_STATUS = 'active'

#: 权重公式常量（参考实现 `weightOf` 的三因子裁剪版）。
CREDITS_WEIGHT = 10.0
IDLE_WEIGHT_PER_HOUR = 0.5
IDLE_WEIGHT_MAX = 5.0

#: 冷却时长（秒），按错误分类。
COOLDOWN_SECONDS = {
    upstream.KIND_SOFT_RATE: 60.0,
    upstream.KIND_HARD_CREDIT: 3600.0,
    upstream.KIND_SESSION_DEAD: 1800.0,
    upstream.KIND_ACCOUNT_FAULT: 900.0,
    upstream.KIND_WAF_BLOCK: 120.0,
    upstream.KIND_SERVER: 30.0,
    upstream.KIND_NOT_FOUND: 30.0,
    upstream.KIND_TIMEOUT: 15.0,
    upstream.KIND_TRANSPORT: 15.0,
    upstream.KIND_CLIENT: 10.0,
}
#: 这些分类不罚账号（请求本身的问题，换号也不会好）。
NO_PENALTY_KINDS = frozenset(
    {
        upstream.KIND_PROMPT_TOO_LONG,
        upstream.KIND_CONTENT_BLOCKED,
        upstream.KIND_BAD_PARAMS,
        upstream.KIND_MODEL_BLOCKED,
    }
)

REASON_STICKY = 'sticky'
REASON_WEIGHTED = 'weighted'
REASON_FALLBACK = 'cooldown_fallback'


class NoAccountAvailable(RuntimeError):
    """没有可用账号。`detail` 是给人看的原因摘要（不含 token/uid）。"""

    def __init__(self, detail: str, *, excluded: int = 0) -> None:
        super().__init__(detail)
        self.detail = detail
        self.excluded = excluded


@dataclass(frozen=True)
class Selection:
    """一次选号结果。`reason` 会被写进日志，便于回答「为什么选它」。"""

    account_id: str
    variant: str
    reason: str
    weight: float
    credits: int | None
    nickname: str = ''
    uid_masked: str = ''

    @property
    def label(self) -> str:
        """日志用标签：昵称 + 掩码 uid，绝不含完整 uid。"""
        return f'{self.account_id}({self.nickname or "-"}/{self.uid_masked or "-"})'


@dataclass
class _ModelEvent:
    """单 (账号, 模型) 的软限流留痕。对外字段是 `firstSeenAt` / `resetAt` / `hitCount`。

    `first_seen` / `reset_at` 与池内其它时刻同刻度（默认 `time.monotonic`），**不是** epoch；
    `AccountPool.rate_limits()` 读的时候按「距现在还剩多少秒」平移到墙上时钟。
    """

    first_seen: float
    reset_at: float
    hit_count: int = 1


@dataclass
class _AccountState:
    """单账号可变状态（只在池锁内读写）。"""

    cooldown_until: float = 0.0
    cooldown_kind: str = ''
    cooldown_reason: str = ''
    inflight: int = 0
    last_used: float = 0.0
    failures: int = 0
    last_error: str = ''
    model_cooldowns: dict[str, float] = field(default_factory=dict)
    #: model -> 软限流留痕（只做展示台账，不参与选号；过期条目在 `rate_limits()` 读取时清理）。
    model_events: dict[str, _ModelEvent] = field(default_factory=dict)

    def cooling(self, now: float) -> bool:
        return self.cooldown_until > now


class AccountPool:
    """账号池。`store` 只需提供 `list_gateway_accounts()` 与 `set_status()`。"""

    def __init__(
        self,
        store: Any,
        settings: Settings,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self._clock = clock
        #: 墙上时钟（epoch 秒）。只用于把池内相对时刻换算成 `rate_limits()` 的毫秒时间戳，
        #: 判断冷却/是否过期一律用 `_clock`（monotonic，测试可注入）。
        self._wall_clock = wall_clock
        self._rng = rng or random.Random()
        self._lock = threading.RLock()
        self._states: dict[str, _AccountState] = {}
        # session_key -> (account_id, expires_at)
        self._sticky: dict[str, tuple[str, float]] = {}
        self._selections: list[dict[str, Any]] = []

    # ── 状态 ─────────────────────────────────────────────
    def _state(self, account_id: str) -> _AccountState:
        state = self._states.get(account_id)
        if state is None:
            state = _AccountState()
            self._states[account_id] = state
        return state

    def snapshot(self) -> dict[str, Any]:
        """调试快照：冷却中的账号、在途数、粘性映射大小（不含凭据）。"""
        now = self._clock()
        with self._lock:
            cooling = {
                account_id: {
                    'kind': state.cooldown_kind,
                    'remainingSec': round(max(0.0, state.cooldown_until - now), 1),
                    'reason': state.cooldown_reason,
                    'failures': state.failures,
                }
                for account_id, state in self._states.items()
                if state.cooling(now)
            }
            return {
                'accounts': len(self._states),
                'cooling': cooling,
                'inflight': {
                    account_id: state.inflight
                    for account_id, state in self._states.items()
                    if state.inflight
                },
                'sticky': len(self._sticky),
                'recentSelections': list(self._selections[-20:]),
            }

    def last_selections(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._selections[-limit:])

    def reset(self) -> None:
        """清空内存状态（测试与「重置池子」运维动作用）。"""
        with self._lock:
            self._states.clear()
            self._sticky.clear()
            self._selections.clear()

    # ── 模型限额台账 ──────────────────────────────────────
    def rate_limits(self) -> list[dict[str, Any]]:
        """当前仍生效的「按 (账号, 模型) 软限流」台账（线程安全的只读快照）。

        返回 `[{accountId, limited: [{model, resetAt, firstSeenAt, hitCount}]}]`：

        - `resetAt` / `firstSeenAt` 是 **epoch 毫秒**（前端直接与 `Date.now()` 比，不用再解析
          ISO），由池内相对时刻按「距现在多少秒」平移得到；
        - 只含 `resetAt > now` 的条目，并在读取时把过期条目从内存里清掉（台账不会无限膨胀）；
        - 账号按 `accountId` 升序；账号内按 `resetAt` 升序（最早解锁的最有行动价值），
          同一时刻按模型名排序保证输出稳定；
        - 没有任何生效限额时返回空列表（调用方无需区分 `null` 与 `[]`）。

        口径：只包含**经本网关转发**时观察到的 429 / `soft_rate`。客户端（CLI / IDE）
        自己直连上游产生的限额不经过 `penalize()`，因此不会出现在这里。
        """
        now = self._clock()
        wall_ms = int(self._wall_clock() * 1000)
        accounts: list[dict[str, Any]] = []
        with self._lock:
            for account_id, state in self._states.items():
                if not state.model_events:
                    continue
                expired = [
                    name for name, event in state.model_events.items() if event.reset_at <= now
                ]
                for model in expired:
                    state.model_events.pop(model, None)
                if not state.model_events:
                    continue
                limited = [
                    {
                        'model': model,
                        'resetAt': _to_epoch_ms(event.reset_at, now, wall_ms),
                        'firstSeenAt': _to_epoch_ms(event.first_seen, now, wall_ms),
                        'hitCount': int(event.hit_count),
                    }
                    for model, event in state.model_events.items()
                ]
                limited.sort(key=lambda item: (item['resetAt'], item['model']))
                accounts.append({'accountId': account_id, 'limited': limited})
        accounts.sort(key=lambda item: item['accountId'])
        return accounts

    # ── 选号 ─────────────────────────────────────────────
    def acquire(
        self,
        *,
        session_key: str = '',
        variant: str | None = None,
        model: str = '',
        exclude: Iterable[str] = (),
    ) -> Selection:
        """挑一个账号并占用一个在途名额。没有候选时抛 `NoAccountAvailable`。"""
        accounts = self.store.list_gateway_accounts()
        now = self._clock()
        excluded = set(exclude)
        skipped: dict[str, int] = {}

        def reject(kind: str) -> None:
            skipped[kind] = skipped.get(kind, 0) + 1

        candidates: list[dict[str, Any]] = []
        with self._lock:
            for account in accounts:
                state = self._states.get(account['id'])
                if state is not None:
                    # 惰性清理过期的模型级冷却，防止 map 无限膨胀。
                    expired = [key for key, until in state.model_cooldowns.items() if until <= now]
                    for key in expired:
                        state.model_cooldowns.pop(key, None)
                if account['id'] in excluded:
                    reject('tried')
                    continue
                if account['status'] != ROUTABLE_STATUS:
                    reject(str(account['status']))
                    continue
                if variant and account['variant'] != variant:
                    reject('variant')
                    continue
                if state is not None and state.cooling(now):
                    reject('cooling')
                    continue
                if state is not None and model and state.model_cooldowns.get(model, 0.0) > now:
                    reject('model_cooling')
                    continue
                if (
                    state is not None
                    and self.settings.gateway_max_inflight > 0
                    and state.inflight >= self.settings.gateway_max_inflight
                ):
                    reject('inflight')
                    continue
                candidates.append(account)

            ceiling = max(
                (item.get('credits_remaining') or 0 for item in candidates if item.get('credits_remaining')),
                default=0,
            )

            if not candidates:
                fallback = self._fallback(accounts, excluded, variant, model, now)
                if fallback is not None:
                    selection = self._occupy(fallback, REASON_FALLBACK, 1.0, now)
                    self._record(selection)
                    return selection
                raise NoAccountAvailable(_skip_summary(skipped), excluded=len(excluded))

            stickied = self._sticky_candidate(session_key, candidates, now)
            if stickied is not None:
                state = self._state(stickied['id'])
                weight = self._weight(stickied, ceiling, now)
                selection = self._occupy(stickied, REASON_STICKY, weight, now)
                state.last_used = now
                self._refresh_sticky(session_key, stickied['id'], now)
                self._record(selection)
                return selection

            weights = [(account, self._weight(account, ceiling, now)) for account in candidates]
            chosen, weight = self._weighted_pick(weights)
            selection = self._occupy(chosen, REASON_WEIGHTED, weight, now)
            self._states[chosen['id']].last_used = now
            if session_key:
                self._refresh_sticky(session_key, chosen['id'], now)
            self._record(selection)
            return selection

    def _occupy(self, account: Mapping[str, Any], reason: str, weight: float, now: float) -> Selection:
        state = self._state(str(account['id']))
        state.inflight += 1
        return Selection(
            account_id=str(account['id']),
            variant=str(account['variant']),
            reason=reason,
            weight=round(weight, 3),
            credits=account.get('credits_remaining'),
            nickname=str(account.get('nickname') or ''),
            uid_masked=str(account.get('uid_masked') or ''),
        )

    def _fallback(
        self,
        accounts: Iterable[Mapping[str, Any]],
        excluded: set[str],
        variant: str | None,
        model: str,
        now: float,
    ) -> Mapping[str, Any] | None:
        """全冷却兜底：取最早解冻的可用账号（禁用/过期不参与）。"""
        best: Mapping[str, Any] | None = None
        best_until = float('inf')
        for account in accounts:
            if account['id'] in excluded or account['status'] != ROUTABLE_STATUS:
                continue
            if variant and account['variant'] != variant:
                continue
            state = self._states.get(account['id'])
            if state is None:
                # 无状态 = 从没被用过 = 没冷却也没在途；既然没进候选，只可能是被
                # 状态/variant/排除集挡掉，这里不再兜底（否则等于绕过限制）。
                continue
            if model and state.model_cooldowns.get(model, 0.0) > now:
                continue
            if (
                self.settings.gateway_max_inflight > 0
                and state.inflight >= self.settings.gateway_max_inflight
            ):
                continue
            if state.cooldown_until < best_until:
                best_until = state.cooldown_until
                best = account
        return best

    def _sticky_candidate(
        self, session_key: str, candidates: list[Mapping[str, Any]], now: float
    ) -> Mapping[str, Any] | None:
        if not session_key:
            return None
        entry = self._sticky.get(session_key)
        if entry is None:
            return None
        account_id, expires_at = entry
        if expires_at <= now:
            self._sticky.pop(session_key, None)
            return None
        for account in candidates:
            if account['id'] == account_id:
                return account
        return None

    def _refresh_sticky(self, session_key: str, account_id: str, now: float) -> None:
        if not session_key:
            return
        self._sticky[session_key] = (account_id, now + max(0, self.settings.gateway_sticky_ttl_sec))

    def _weight(self, account: Mapping[str, Any], ceiling: int | float, now: float) -> float:
        weight = 1.0
        credits = account.get('credits_remaining')
        if isinstance(credits, (int, float)) and ceiling > 0:
            weight += float(credits) / float(ceiling) * CREDITS_WEIGHT
        state = self._states.get(str(account['id']))
        last_used = state.last_used if state is not None else 0.0
        if last_used <= 0:
            weight += IDLE_WEIGHT_MAX  # 从未用过 → 满分闲置补偿
        else:
            hours = max(0.0, now - last_used) / 3600.0
            weight += min(hours * IDLE_WEIGHT_PER_HOUR, IDLE_WEIGHT_MAX)
        return weight

    def _weighted_pick(self, weights: list[tuple[Mapping[str, Any], float]]) -> tuple[Mapping[str, Any], float]:
        total = sum(max(weight, 0.0001) for _, weight in weights)
        point = self._rng.random() * total
        accumulated = 0.0
        for account, weight in weights:
            accumulated += max(weight, 0.0001)
            if point <= accumulated:
                return account, weight
        return weights[-1]

    def _record(self, selection: Selection) -> None:
        self._selections.append(
            {
                'accountId': selection.account_id,
                'variant': selection.variant,
                'reason': selection.reason,
                'weight': selection.weight,
                'credits': selection.credits,
            }
        )
        if len(self._selections) > 200:
            del self._selections[: len(self._selections) - 200]
        log.info(
            '选号 account=%s variant=%s reason=%s weight=%s credits=%s',
            selection.label,
            selection.variant,
            selection.reason,
            selection.weight,
            selection.credits,
        )

    # ── 归还 / 惩罚 ───────────────────────────────────────
    def release(self, account_id: str, *, ok: bool = True) -> None:
        """归还在途名额。`ok=False` 时只减计数，冷却由 `penalize()` 决定。"""
        with self._lock:
            state = self._states.get(account_id)
            if state is not None and state.inflight > 0:
                state.inflight -= 1
            if ok and state is not None:
                state.failures = 0
                state.last_error = ''

    def penalize(
        self,
        account_id: str,
        kind: str,
        *,
        retry_after: float | None = None,
        model: str = '',
        status: str | None = None,
        reason: str = '',
    ) -> float:
        """按错误分类给账号上冷却，返回冷却秒数（0 表示不罚）。

        `status` 非空时同步把账号状态写库（如 session 失效 → `need_relogin`），
        这样管理端列表能立刻看到「该重新登录了」。

        `model_blocked`（上游 11102「该后端无此模型」）只做 (账号, 模型) 负缓存：
        账号本身是健康的，换模型还能用，不能整号冷却。

        `kind=soft_rate` 且 `model` 非空时**额外**记一条模型限额台账（见 `rate_limits()`）；
        `model` 为空只冷却账号、不记台账（无法归因到具体模型）。
        """
        now = self._clock()
        if kind == upstream.KIND_MODEL_BLOCKED:
            if not model:
                return 0.0
            seconds = max(COOLDOWN_SECONDS.get(kind, 300.0), 300.0)
            with self._lock:
                self._state(account_id).model_cooldowns[model] = now + seconds
            log.info('模型级冷却 account=%s model=%s seconds=%.0f', account_id, model, seconds)
            return seconds
        if kind in NO_PENALTY_KINDS:
            return 0.0
        base = COOLDOWN_SECONDS.get(kind, 30.0)
        if kind == upstream.KIND_SOFT_RATE:
            base = max(base, float(self.settings.gateway_soft_cooldown_sec))
            if retry_after:
                base = max(base, min(float(retry_after), 900.0))
        elif kind == upstream.KIND_HARD_CREDIT:
            base = max(base, float(self.settings.gateway_hard_cooldown_sec))
        elif kind == upstream.KIND_SESSION_DEAD:
            base = max(base, float(self.settings.gateway_session_cooldown_sec))
        with self._lock:
            state = self._state(account_id)
            state.failures += 1
            # 连续失败指数退避，但不超过该分类基准的 4 倍。
            seconds = min(base * (2 ** min(state.failures - 1, 2)), base * 4)
            state.cooldown_until = max(state.cooldown_until, now + seconds)
            state.cooldown_kind = kind
            state.cooldown_reason = (reason or kind)[:200]
            state.last_error = (reason or kind)[:200]
            if kind == upstream.KIND_SOFT_RATE and model:
                # 限额台账：只有「软限流 + 知道是哪个模型」才留痕，其余分类不进台账。
                self._record_model_event(state, model, now, seconds)
            for key, (account, _) in list(self._sticky.items()):
                if account == account_id:
                    self._sticky.pop(key, None)
        if status:
            try:
                self.store.set_status(account_id, status)
            except Exception:  # noqa: BLE001 - 状态写库失败不能拖垮请求路径
                log.warning('账号状态写库失败 account=%s status=%s', account_id, status)
        log.info(
            '账号冷却 account=%s kind=%s seconds=%.0f status=%s',
            account_id,
            kind,
            seconds,
            status or '-',
        )
        return seconds

    def _record_model_event(
        self, state: _AccountState, model: str, now: float, seconds: float
    ) -> None:
        """记一次「该账号该模型被软限流」：解冻时刻取最大、首次命中取最小、命中次数累加。

        上一条已经过期（`reset_at <= now`，说明限额早已解除）时**视为新窗口**：
        `firstSeenAt` 与 `hitCount` 重新开始。否则界面会拿到一个几天前的「首次受限」
        和一个跨窗口累加的次数，两个数都失去意义。
        """
        reset_at = now + seconds
        event = state.model_events.get(model)
        if event is None or event.reset_at <= now:
            state.model_events[model] = _ModelEvent(first_seen=now, reset_at=reset_at, hit_count=1)
            return
        event.first_seen = min(event.first_seen, now)
        event.reset_at = max(event.reset_at, reset_at)
        event.hit_count += 1


def _to_epoch_ms(moment: float, now: float, wall_ms: int) -> int:
    """池内刻度 → epoch 毫秒：按「距现在还有多少秒」平移到墙上时钟。"""
    return wall_ms + int(round((moment - now) * 1000.0))


def _skip_summary(skipped: Mapping[str, int]) -> str:
    if not skipped:
        return 'no account in pool'
    return ', '.join(f'{key}={value}' for key, value in sorted(skipped.items()))
