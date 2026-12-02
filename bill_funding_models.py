"""Confirmed set-asides against individual bill occurrences."""
from datetime import datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class BillSetAside(Base):
    __tablename__ = "bill_set_asides"
    __table_args__ = (
        CheckConstraint("amount_cents > 0 AND kept_cents >= 0 AND kept_cents <= amount_cents",
                        name="ck_bill_set_aside_amount"),
        CheckConstraint("(transfer_id IS NULL AND kept_cents = amount_cents) OR "
                        "(transfer_id IS NOT NULL AND kept_cents < amount_cents)",
                        name="ck_bill_set_aside_transfer"),
        Index("ix_bill_set_asides_released", "released_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bill_key: Mapped[str] = mapped_column(String(100))
    bill_name: Mapped[str] = mapped_column(String(200))
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("payment_accounts.id", ondelete="RESTRICT"))
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    kept_cents: Mapped[int] = mapped_column(BigInteger)
    transfer_id: Mapped[int | None] = mapped_column(ForeignKey("account_transfers.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime)
