"""call reviews written by an LLM after each call

Revision ID: 7a3e9c1d5b20
Revises: 2c1f3e7eb40c
Create Date: 2026-12-09 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '7a3e9c1d5b20'
down_revision: Union[str, Sequence[str], None] = '2c1f3e7eb40c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OUTCOMES = "'booked', 'not_booked', 'cancelled', 'status_inquiry', 'emergency', 'handoff', 'abandoned', 'failed'"
SENTIMENTS = "'positive', 'neutral', 'frustrated', 'distressed'"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'call_reviews',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('call_id', sa.Uuid(), nullable=False),
        sa.Column('provider', sa.String(length=16), nullable=False),
        sa.Column('model', sa.String(length=64), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('outcome', sa.String(length=24), nullable=False),
        sa.Column('sentiment', sa.String(length=16), nullable=False),
        sa.Column('quality_score', sa.SmallInteger(), nullable=False),
        sa.Column('details', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint(f"outcome IN ({OUTCOMES})", name=op.f('ck_call_reviews_outcome')),
        sa.CheckConstraint(f"sentiment IN ({SENTIMENTS})", name=op.f('ck_call_reviews_sentiment')),
        sa.CheckConstraint('quality_score BETWEEN 0 AND 100', name=op.f('ck_call_reviews_quality_score')),
        sa.ForeignKeyConstraint(['call_id'], ['calls.id'], name=op.f('fk_call_reviews_call_id_calls'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_call_reviews')),
        sa.UniqueConstraint('call_id', name=op.f('uq_call_reviews_call_id')),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('call_reviews')
