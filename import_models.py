"""Private saved bank evidence, immutable review outcomes, and balance effects."""
from datetime import date, datetime, timezone
from uuid import uuid4

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DuplicatePattern(Base):
    __tablename__ = 'duplicate_patterns'
    __table_args__ = (UniqueConstraint('account_id', 'pair', name='uq_duplicate_pair'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey('payment_accounts.id'))
    pair: Mapped[str] = mapped_column(Text)


class ImportBatch(Base):
    __tablename__ = 'import_batches'
    __table_args__ = (UniqueConstraint('account_id', 'file_digest', name='uq_import_account_file'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey('payment_accounts.id', ondelete='RESTRICT'))
    filename: Mapped[str] = mapped_column(String(255))
    file_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class ImportMovement(Base):
    __tablename__ = 'import_movements'
    __table_args__ = (
        CheckConstraint("kind IN ('transaction','transfer')", name='ck_import_movement_kind'),
        CheckConstraint("kind != 'transfer' OR (source_id IS NOT NULL AND destination_id IS NOT NULL AND source_id != destination_id AND amount_cents > 0)", name='ck_import_transfer_ends'),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    kind: Mapped[str] = mapped_column(String(16))
    movement_date: Mapped[date] = mapped_column(Date)
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey('payment_accounts.id', ondelete='RESTRICT'))
    source_id: Mapped[str | None] = mapped_column(String(36), ForeignKey('payment_accounts.id', ondelete='RESTRICT'))
    destination_id: Mapped[str | None] = mapped_column(String(36), ForeignKey('payment_accounts.id', ondelete='RESTRICT'))
    manual_transfer_id: Mapped[int | None] = mapped_column(Integer, ForeignKey('account_transfers.id', ondelete='RESTRICT'), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class ImportRow(Base):
    __tablename__ = 'import_rows'
    __table_args__ = (
        UniqueConstraint('batch_id', 'row_number', name='uq_import_batch_row'),
        CheckConstraint("state IN ('pending','applied','included','matched','duplicate')", name='ck_import_row_state'),
        CheckConstraint("(state = 'pending' AND movement_id IS NULL AND reviewed_at IS NULL AND decision_json IS NULL AND duplicate_of_id IS NULL) OR (state != 'pending' AND movement_id IS NOT NULL AND reviewed_at IS NOT NULL AND decision_json IS NOT NULL)", name='ck_import_review_complete'),
        CheckConstraint("(state = 'duplicate' AND duplicate_of_id IS NOT NULL AND duplicate_of_id != id) OR (state != 'duplicate' AND duplicate_of_id IS NULL)", name='ck_import_duplicate_link'),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(String(36), ForeignKey('import_batches.id', ondelete='RESTRICT'))
    row_number: Mapped[int] = mapped_column(Integer)
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    evidence_json: Mapped[str] = mapped_column(Text)
    bank_posted: Mapped[bool] = mapped_column(Boolean)
    state: Mapped[str] = mapped_column(String(16), default='pending', server_default='pending')
    movement_id: Mapped[str | None] = mapped_column(String(36), ForeignKey('import_movements.id', ondelete='RESTRICT'))
    duplicate_of_id: Mapped[int | None] = mapped_column(Integer, ForeignKey('import_rows.id', ondelete='RESTRICT'))
    decision_json: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)


class ImportReviewReopen(Base):
    __tablename__ = 'import_review_reopens'

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    row_id: Mapped[int] = mapped_column(ForeignKey('import_rows.id', ondelete='RESTRICT'))
    previous_review_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class ImportEffect(Base):
    __tablename__ = 'import_effects'
    __table_args__ = (
        UniqueConstraint('movement_id', 'account_id', name='uq_import_movement_account'),
        CheckConstraint("outcome IN ('applied','included')", name='ck_import_effect_outcome'),
        CheckConstraint("(outcome = 'applied' AND after_balance_id IS NOT NULL AND delta_cents != 0) OR (outcome = 'included' AND after_balance_id IS NULL)", name='ck_import_effect_snapshot'),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    movement_id: Mapped[str] = mapped_column(String(36), ForeignKey('import_movements.id', ondelete='RESTRICT'))
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey('payment_accounts.id', ondelete='RESTRICT'))
    delta_cents: Mapped[int] = mapped_column(BigInteger)
    outcome: Mapped[str] = mapped_column(String(16))
    anchor_balance_id: Mapped[int] = mapped_column(Integer, ForeignKey('account_balances.id', ondelete='RESTRICT'))
    before_balance_id: Mapped[int] = mapped_column(Integer, ForeignKey('account_balances.id', ondelete='RESTRICT'))
    after_balance_id: Mapped[int | None] = mapped_column(Integer, ForeignKey('account_balances.id', ondelete='RESTRICT'))


class SavedImportSheetPost(Base):
    """Pin each approved movement's destination before attempting a Sheets write."""
    __tablename__ = 'saved_import_sheet_posts'
    movement_id: Mapped[str] = mapped_column(ForeignKey('import_movements.id', ondelete='RESTRICT'), primary_key=True)
    row_id: Mapped[int] = mapped_column(ForeignKey('import_rows.id', ondelete='RESTRICT'))
    workbook_id: Mapped[str] = mapped_column(String(255))
    worksheet: Mapped[str] = mapped_column(String(16))
    category: Mapped[str] = mapped_column(String(200))
    outcome: Mapped[str | None] = mapped_column(String(16))


class RoundupRouting(Base):
    __tablename__ = 'roundup_routing'
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    effective_date: Mapped[date] = mapped_column(Date, unique=True)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey('payment_accounts.id', ondelete='RESTRICT'))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class StatementBalance(Base):
    __tablename__ = 'statement_balances'
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(String(36), ForeignKey('import_batches.id', ondelete='RESTRICT'), unique=True)
    row_id: Mapped[int] = mapped_column(Integer, ForeignKey('import_rows.id', ondelete='RESTRICT'))
    before_balance_id: Mapped[int | None] = mapped_column(Integer, ForeignKey('account_balances.id', ondelete='RESTRICT'))
    after_balance_id: Mapped[int] = mapped_column(Integer, ForeignKey('account_balances.id', ondelete='RESTRICT'), unique=True)
    protected_override: Mapped[bool] = mapped_column(Boolean, default=False)
    protected_purpose: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
