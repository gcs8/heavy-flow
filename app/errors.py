from __future__ import annotations


class Refused(Exception):
    """The question is invalid or too expensive. Nothing was asked of ClickHouse for it."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class QueryFailed(Exception):
    """ClickHouse did not answer. This is never the same as an empty answer."""

    def __init__(self, code: str, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
