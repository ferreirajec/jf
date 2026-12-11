from datetime import datetime

from sqlalchemy import DateTime, Float, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class TopologyPosition(Base):
    """Where a node was placed on the topology map. ``key`` is the node id the API
    returns: ``device:<id>`` or ``external:<name>``."""

    __tablename__ = "topology_positions"

    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
