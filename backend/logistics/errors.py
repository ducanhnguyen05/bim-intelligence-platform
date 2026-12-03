from __future__ import annotations


class LogisticsError(Exception):
    """A refused logistics operation: HTTP status, machine-readable code, message, and optional extra fields.

    Messages and extra fields must never carry commercial data (suppliers, references, prices): they are shown to
    whoever made the request, which can be a manager.
    """

    def __init__(self, status: int, code: str, detail: str, **extra):
        super().__init__(detail)
        self.status, self.code, self.detail, self.extra = status, code, detail, extra

    def body(self) -> dict:
        return {"code": self.code, "detail": self.detail, **self.extra}
