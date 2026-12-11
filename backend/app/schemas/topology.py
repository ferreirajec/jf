from pydantic import BaseModel, Field


class TopologyLinkOut(BaseModel):
    source_port: str | None
    target_port: str | None
    protocols: list[str]
    confirmed: bool


class TopologyEdgeOut(BaseModel):
    id: str
    source: str
    target: str
    links: list[TopologyLinkOut]


class TopologyNodeOut(BaseModel):
    id: str
    kind: str  # device | external
    label: str
    device_id: int | None = None
    management_ip: str | None = None
    vendor: str | None = None
    model: str | None = None
    device_type: str | None = None
    status: str | None = None
    health_status: str | None = None
    site: str | None = None
    platform: str | None = None
    description: str | None = None
    x: float | None = None
    y: float | None = None


class TopologyOut(BaseModel):
    nodes: list[TopologyNodeOut]
    edges: list[TopologyEdgeOut]
    sites: list[str]


class PositionIn(BaseModel):
    key: str = Field(min_length=1, max_length=300)
    x: float = Field(ge=-1_000_000, le=1_000_000)
    y: float = Field(ge=-1_000_000, le=1_000_000)


class PositionsIn(BaseModel):
    positions: list[PositionIn] = Field(max_length=5000)
