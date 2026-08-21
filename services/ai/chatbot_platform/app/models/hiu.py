"""HIU (Hiva Intelligence Unit) ledger — the real-time usage/billing balance.

chatbot_platform is the sole owner of this table (see services/ai/shared/hiu/__init__.py's
docstring for why: cross-service reads/writes go through the internal HTTP API in
app/api/internal/hiu.py, not a shared database connection). No relationship back to
Organization is declared here on purpose — org_id is a plain string, not a FK, since a caller
(admin_chat) presents whatever org_id it resolved from its own auth path, and this table must
not assume it is always the authoritative source of what orgs exist.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, DateTime, Integer, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class HiuBalance(Base):
    __tablename__ = "hiu_balances"

    org_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    balance: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class HiuTransaction(Base):
    """Append-only ledger of every balance change — never updated or deleted, only inserted.
    balance_after is denormalized (recorded at write time, not recomputed) so a transaction row
    is a self-contained audit record even if this table is queried independently of
    hiu_balances — the same reconciliation posture any real billing ledger needs."""

    __tablename__ = "hiu_transactions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    delta: Mapped[int] = mapped_column(Integer, nullable=False)  # negative = debit, positive = credit
    balance_after: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    scope: Mapped[str | None] = mapped_column(String(50), nullable=True)  # set for debits, null for credits
    reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
