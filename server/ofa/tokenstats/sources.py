"""数据源定义与文件发现规则（只读）。

四个来源（与 wb-switch 的 `get_statistics` 对齐，国际版独立统计）：

| source | 根 | 形态 |
|---|---|---|
| `codebuddy-cli` | `~/.codebuddy/projects` | JSONL，一行一条消息 |
| `workbuddy` | `~/.workbuddy/projects` | 同上 |
| `workbuddy-ai` | `~/.workbuddy-ai/{projects,sessions}` | 同上（国际版只有 sessions） |
| `codebuddy-ide` | `%LOCALAPPDATA%/CodeBuddyExtension/Data` | `**/history/**/index.json` 的 `requests[].usage` |
| `vscode` | `%APPDATA%/{Code,Code - Insiders,Cursor,CodeBuddy CN,CodeBuddy}/User/globalStorage/tencent-cloud.coding-copilot/genie-history` | `<workspace>/conversations/**` 的会话 JSON（`requests[].usage`） |

`subagents/` 子目录被跳过：里面的日志是父会话的副本，计入会重复统计。

所有根都允许通过构造参数覆盖（测试只指向临时目录，绝不扫真实家目录）。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

log = logging.getLogger(__name__)

#: 扫描时跳过的目录名（副本/正文/备份，计进去会重复或泄露正文）。
SKIP_DIRS = frozenset({'subagents', 'messages', 'check-point', 'backups', 'Public'})

JSONL_KIND = 'jsonl'
IDE_KIND = 'ide_history'
GENIE_KIND = 'genie_history'


@dataclass(frozen=True)
class SourceSpec:
    """一个统计来源：固定 key + 若干根目录（合并成一个 source）。"""

    key: str
    kind: str
    roots: tuple[Path, ...]

    def existing_roots(self) -> list[Path]:
        return [root for root in self.roots if root.is_dir()]


def _local_app_data() -> Path | None:
    raw = (os.environ.get('LOCALAPPDATA') or '').strip()
    return Path(raw) if raw else None


def ide_data_roots(home: Path) -> tuple[Path, ...]:
    """CodeBuddy IDE（VS Code 系）历史目录候选。

    Windows 在 `%LOCALAPPDATA%/CodeBuddyExtension/Data`；其他平台按 XDG 约定兜底。
    """
    roots: list[Path] = []
    local = _local_app_data()
    if local is not None:
        roots.append(local / 'CodeBuddyExtension' / 'Data')
    xdg = (os.environ.get('XDG_DATA_HOME') or '').strip()
    base = Path(xdg) if xdg else home / '.local' / 'share'
    roots.append(base / 'CodeBuddyExtension' / 'Data')
    return tuple(dict.fromkeys(roots))


def _config_base(home: Path) -> Path:
    """VS Code 系产品的用户配置根：Windows 是 `%APPDATA%`，其它平台按 `~/.config`。"""
    raw = (os.environ.get('APPDATA') or '').strip()
    return Path(raw) if raw else home / '.config'


#: VS Code 系产品（含 CodeBuddy CN / 国际版这两个 VS Code 派生 IDE）的编辑者目录名。
VSCODE_PRODUCTS = ('Code', 'Code - Insiders', 'Cursor', 'CodeBuddy CN', 'CodeBuddy')
GENIE_DIR = Path('User') / 'globalStorage' / 'tencent-cloud.coding-copilot' / 'genie-history'


def vscode_history_roots(home: Path) -> tuple[Path, ...]:
    """genie-history 根候选（顺序固定；测试可整体注入）。"""
    base = _config_base(home)
    return tuple(dict.fromkeys(base / product / GENIE_DIR for product in VSCODE_PRODUCTS))


def default_sources(
    home: Path | None = None,
    *,
    ide_roots: Sequence[Path] | None = None,
    vscode_roots: Sequence[Path] | None = None,
) -> list[SourceSpec]:
    """默认五个来源。`home` / 根列表都可注入（测试用临时目录）。"""
    base = Path(home) if home is not None else Path.home()
    ide = tuple(ide_roots) if ide_roots is not None else ide_data_roots(base)
    genie = tuple(vscode_roots) if vscode_roots is not None else vscode_history_roots(base)
    return [
        SourceSpec('codebuddy-cli', JSONL_KIND, (base / '.codebuddy' / 'projects',)),
        SourceSpec('workbuddy', JSONL_KIND, (base / '.workbuddy' / 'projects',)),
        SourceSpec(
            'workbuddy-ai',
            JSONL_KIND,
            (base / '.workbuddy-ai' / 'projects', base / '.workbuddy-ai' / 'sessions'),
        ),
        SourceSpec('codebuddy-ide', IDE_KIND, ide),
        SourceSpec('vscode', GENIE_KIND, genie),
    ]


def iter_jsonl_files(root: Path, *, max_depth: int = 8) -> Iterable[Path]:
    """递归找 `.jsonl`（跳过 `SKIP_DIRS`，限制深度防软链接环）。"""
    if not root.is_dir():
        return
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth + 1 > max_depth or entry.name in SKIP_DIRS:
                        continue
                    stack.append((Path(entry.path), depth + 1))
                elif entry.is_file(follow_symlinks=False) and entry.name.endswith('.jsonl'):
                    yield Path(entry.path)
            except OSError:
                continue


def is_history_index(path: Path) -> bool:
    """`…/history/<workspace>/<conversation>/index.json`（与 wb-switch 同判据）。"""
    if path.name != 'index.json':
        return False
    ancestor = path.parent.parent.parent if path.parent.parent else None
    return ancestor is not None and ancestor.name == 'history'


def iter_ide_index_files(root: Path, *, max_depth: int = 8) -> Iterable[Path]:
    if not root.is_dir():
        return
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth + 1 > max_depth or entry.name in SKIP_DIRS:
                        continue
                    stack.append((Path(entry.path), depth + 1))
                elif entry.is_file(follow_symlinks=False) and entry.name == 'index.json':
                    path = Path(entry.path)
                    if is_history_index(path):
                        yield path
            except OSError:
                continue


def iter_genie_conversation_files(root: Path, *, max_depth: int = 8) -> Iterable[Path]:
    """`<root>/<workspace>/conversations/**` 下的会话 JSON 文件。

    本地实测：`conversations/<conversationId>/` 是目录（内容可能为空）；
    扩展还可能写成 `<conversationId>.json` 或归档文件。两种都收，按 `.json` 过滤，
    `backups/` 跳过（那是导出备份，计进去会重复）。
    """
    if not root.is_dir():
        return
    try:
        workspaces = [entry for entry in os.scandir(root) if entry.is_dir(follow_symlinks=False)]
    except OSError:
        return
    for workspace in workspaces:
        conversations = Path(workspace.path) / 'conversations'
        if not conversations.is_dir():
            continue
        stack: list[tuple[Path, int]] = [(conversations, 0)]
        while stack:
            current, depth = stack.pop()
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if depth + 1 > max_depth or entry.name in SKIP_DIRS or entry.name == 'backups':
                            continue
                        stack.append((Path(entry.path), depth + 1))
                    elif entry.is_file(follow_symlinks=False) and entry.name.endswith('.json'):
                        yield Path(entry.path)
                except OSError:
                    continue
