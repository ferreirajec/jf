from datetime import datetime

from pydantic import BaseModel, ConfigDict


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    at: datetime
    user_id: int | None
    username: str | None
    role: str | None
    action: str
    method: str
    path: str
    status_code: int
    outcome: str
    target_type: str | None
    target_id: int | None
    target_name: str | None
    detail: dict
    source_ip: str | None
    user_agent: str | None
    request_id: str | None


class AuditList(BaseModel):
    items: list[AuditEventOut]
    total: int
