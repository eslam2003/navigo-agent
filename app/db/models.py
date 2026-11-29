"""Tables owned by Alembic (migrations/versions). LangGraph's checkpoint tables are created by
its own migrations in `app.db.migrate` and are not listed here."""

from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    DateTime,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
)

metadata = MetaData()

# Idempotency ledger: one row per (user, service, slot) key. `booking` is a Fernet token of the
# booking JSON (reference, slot, paid), set when state becomes "done".
bookings = Table(
    "bookings",
    metadata,
    Column("key", String(512), primary_key=True),
    Column("user_id", BigInteger, nullable=False),
    Column("state", String(16), nullable=False),  # in_progress | done
    Column("booking", LargeBinary, nullable=True),
    Column("claimed_at", DateTime(timezone=True), nullable=False),
    Column("completed_at", DateTime(timezone=True), nullable=True),
    Index("ix_bookings_user_id", "user_id"),
)

# Audit trail (security part 6): ids and scalar fields only, never secrets or message text.
audit_log = Table(
    "audit_log",
    metadata,
    # BIGINT identity on Postgres; INTEGER (rowid alias) on SQLite so tests autoincrement too.
    Column(
        "id",
        BigInteger().with_variant(Integer, "sqlite"),
        Identity(always=True),
        primary_key=True,
    ),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("event", String(64), nullable=False),
    Column("user_id", BigInteger, nullable=True),
    Column("fields", JSON, nullable=False),
    Index("ix_audit_log_ts", "ts"),
    Index("ix_audit_log_user_id", "user_id"),
)
