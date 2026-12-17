"""统一的异常类型，便于 CLI 与 GUI 输出可读的中文提示。"""

from __future__ import annotations


class CampusRunError(Exception):
    """所有可预期错误的基类；消息可直接展示给用户。"""
