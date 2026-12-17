"""quick food barcodes, barcode scanning setting

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-17
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("quick_foods", sa.Column("barcode", sa.String(14), nullable=True))
    op.create_index("ix_quick_foods_barcode", "quick_foods", ["barcode"], unique=True)
    op.add_column("app_settings", sa.Column("barcode_scan", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.drop_column("barcode_scan")
    op.drop_index("ix_quick_foods_barcode", table_name="quick_foods")
    with op.batch_alter_table("quick_foods") as batch:
        batch.drop_column("barcode")
