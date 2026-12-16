"""add quote-bot fields

Revision ID: b2c3d4e5f6a7
Revises: a8c9d0e1f2a3
Create Date: 2026-12-16 00:00:00.000000

Adds quote-bot compatible quote metadata (sticker file ids, per-chat/global
numbers, archived payload/authors/source, rating score) and the quote_votes
table used by the ported rating feature.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: str | None = "a8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("quotes"):
        # Fresh installs create every table from the models after migrations.
        return
    existing_cols = {c["name"] for c in insp.get_columns("quotes")}
    additions: list[tuple[str, sa.Column]] = [
        ("file_unique_id", sa.Column("file_unique_id", sa.String(128), nullable=True)),
        ("local_id", sa.Column("local_id", sa.BigInteger(), nullable=True)),
        ("global_id", sa.Column("global_id", sa.BigInteger(), nullable=True)),
        (
            "delivery",
            sa.Column(
                "delivery",
                sa.String(16),
                nullable=False,
                server_default=sa.text("'photo'"),
            ),
        ),
        ("payload", sa.Column("payload", sa.JSON(), nullable=True)),
        ("authors", sa.Column("authors", sa.JSON(), nullable=True)),
        ("message_count", sa.Column("message_count", sa.Integer(), nullable=True)),
        (
            "has_voice",
            sa.Column(
                "has_voice", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        ),
        (
            "has_media",
            sa.Column(
                "has_media", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        ),
        ("source", sa.Column("source", sa.JSON(), nullable=True)),
        (
            "rate_enabled",
            sa.Column(
                "rate_enabled", sa.Boolean(), nullable=False, server_default=sa.false()
            ),
        ),
        (
            "rate_score",
            sa.Column(
                "rate_score", sa.Integer(), nullable=False, server_default=sa.text("0")
            ),
        ),
        ("forgotten_at", sa.Column("forgotten_at", sa.DateTime(timezone=True), nullable=True)),
    ]
    for name, column in additions:
        if name not in existing_cols:
            op.add_column("quotes", column)

    existing_indexes = {idx["name"] for idx in insp.get_indexes("quotes")}
    if "ix_quotes_file_unique_id" not in existing_indexes:
        op.create_index("ix_quotes_file_unique_id", "quotes", ["file_unique_id"])
    if "ix_quotes_local_id" not in existing_indexes:
        op.create_index("ix_quotes_local_id", "quotes", ["local_id"])
    if "ix_quotes_global_id" not in existing_indexes:
        op.create_index("ix_quotes_global_id", "quotes", ["global_id"], unique=True)

    if not insp.has_table("quote_votes"):
        op.create_table(
            "quote_votes",
            sa.Column("quote_link", sa.String(256), nullable=False),
            sa.Column("user_id", sa.BigInteger(), nullable=False),
            sa.Column("value", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("(CURRENT_TIMESTAMP)"),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(
                ["quote_link"], ["quotes.link"], ondelete="CASCADE"
            ),
            sa.PrimaryKeyConstraint("quote_link", "user_id"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if insp.has_table("quote_votes"):
        op.drop_table("quote_votes")
    if not insp.has_table("quotes"):
        return
    existing_indexes = {idx["name"] for idx in insp.get_indexes("quotes")}
    for name in ("ix_quotes_global_id", "ix_quotes_local_id", "ix_quotes_file_unique_id"):
        if name in existing_indexes:
            op.drop_index(name, table_name="quotes")
    existing_cols = {c["name"] for c in insp.get_columns("quotes")}
    for name in (
        "forgotten_at",
        "rate_score",
        "rate_enabled",
        "source",
        "has_media",
        "has_voice",
        "message_count",
        "authors",
        "payload",
        "delivery",
        "global_id",
        "local_id",
        "file_unique_id",
    ):
        if name in existing_cols:
            op.drop_column("quotes", name)
