"""feed sync: saved feed URLs and the history of their runs

Revision ID: a3d9e6f1c4b8
Revises: f2c8a5d1e7b9
Create Date: 2026-12-01 18:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a3d9e6f1c4b8'
down_revision = 'f2c8a5d1e7b9'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'import_feeds',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('agency_id', sa.String(length=36), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('url', sa.String(length=2000), nullable=False),
        sa.Column('format', sa.String(length=20), nullable=False),
        sa.Column('source', sa.String(length=60), nullable=False),
        sa.Column('mapping', sa.JSON(), nullable=True),
        sa.Column('publish', sa.Boolean(), nullable=False),
        sa.Column('archive_missing', sa.Boolean(), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('last_run_at', sa.DateTime(), nullable=True),
        sa.Column('running_since', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['agency_id'], ['agencies.id']),
        sa.ForeignKeyConstraint(['created_by'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('agency_id', 'source', name='uq_import_feed_source'),
    )
    op.create_index('ix_import_feeds_agency_id', 'import_feeds', ['agency_id'])
    op.create_index('ix_import_feeds_last_run_at', 'import_feeds', ['last_run_at'])
    op.create_table(
        'import_runs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('feed_id', sa.String(length=36), nullable=False),
        sa.Column('trigger', sa.String(length=10), nullable=False),
        sa.Column('status', sa.String(length=10), nullable=False),
        sa.Column('counts', sa.JSON(), nullable=True),
        sa.Column('errors', sa.JSON(), nullable=True),
        sa.Column('message', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['feed_id'], ['import_feeds.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_import_runs_feed_id', 'import_runs', ['feed_id'])
    op.create_index('ix_import_runs_created_at', 'import_runs', ['created_at'])


def downgrade():
    op.drop_table('import_runs')
    op.drop_table('import_feeds')
