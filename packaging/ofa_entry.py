"""PyInstaller 入口：冻结后的 `ofa.exe` 等价于 `python -m ofa.cli`。"""
from __future__ import annotations

import sys

from ofa.cli import main

if __name__ == '__main__':
    raise SystemExit(main())
