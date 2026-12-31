"""One durable admission window per HTTP operation and client."""

from dataclasses import dataclass

from fastapi import HTTPException, Request

from app.modules.identity.admission import admit, admit_recovery_login


@dataclass(frozen=True)
class RequestLimit:
    operation: str
    limit: int
    window_s: float = 60

    def __post_init__(self) -> None:
        if not self.operation or self.limit < 1 or self.window_s <= 0:
            raise ValueError("A named operation and positive limits are required")

    def __call__(self, request: Request) -> None:
        client = request.client.host if request.client else "unknown"
        if getattr(request.state, "restore_recovery_login", False):
            allowed = admit_recovery_login(client, self.limit, self.window_s)
        else:
            allowed = admit(self.operation, client, self.limit, self.window_s)
        if not allowed:
            raise HTTPException(status_code=429, detail="rate_limited")
