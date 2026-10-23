"""add avatar url to users

Revision ID: 0003_add_avatar_url
Revises: 0002_add_token_tables
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0003_add_avatar_url"
down_revision: Union[str, Sequence[str], None] = "0002_add_token_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("avatar_url", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "avatar_url")
