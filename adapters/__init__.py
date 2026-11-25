"""Result adapters. Importing this package registers every shipped one."""

from . import osaid_review_result, trio_harness  # noqa: F401
from .base import Result, ResultAdapter, adapter_keys, get_adapter, register_adapter

__all__ = ["Result", "ResultAdapter", "adapter_keys", "get_adapter", "register_adapter"]
