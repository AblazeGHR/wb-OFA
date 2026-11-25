"""Token 统计测试的公共构造器（只写临时目录，绝不碰真实家目录）。"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Iterable

from ofa.tokenstats.sources import JSONL_KIND, SourceSpec


def now_ms() -> int:
    return int(time.time() * 1000)


def cli_record(
    ts: int,
    *,
    input_tokens: int = 100,
    output_tokens: int = 20,
    read: int = 0,
    write: int = 0,
    model: str = 'glm-5.2',
    session: str = 'sess-1',
    cwd: str = '/workspace/example-project',
    prompt: str | None = None,
    usage_path: str = 'message',
) -> dict[str, Any]:
    """造一条 CodeBuddy CLI 形态的记录（字段名与真实日志一致）。"""
    usage = {
        'input_tokens': input_tokens,
        'output_tokens': output_tokens,
    }
    if read:
        usage['cache_read_input_tokens'] = read
    if write:
        usage['cache_write_input_tokens'] = write
    record: dict[str, Any] = {
        'timestamp': ts,
        'sessionId': session,
        'cwd': cwd,
        'model': model,
        'message': {'role': 'assistant'},
    }
    if prompt is not None:
        record['message']['content'] = prompt
    if usage_path == 'message':
        record['message']['usage'] = usage
    elif usage_path == 'provider':
        record['providerData'] = {'usage': usage, 'model': model}
        record.pop('model', None)
    else:
        record['usage'] = usage
    return record


def write_jsonl(path: Path, records: Iterable[dict[str, Any] | str], *, trailing_newline: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [record if isinstance(record, str) else json.dumps(record, ensure_ascii=False) for record in records]
    text = '\n'.join(lines)
    if trailing_newline and text:
        text += '\n'
    path.write_text(text, encoding='utf-8')
    return path


def cli_spec(root: Path, key: str = 'codebuddy-cli') -> SourceSpec:
    return SourceSpec(key, JSONL_KIND, (root,))
