"""facebook marketplace settings, geo cache and apify usage

Revision ID: 8f2c1a7b9d43
Revises: c6d4d4750a77
Create Date: 2026-12-09 12:30:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
import sqlmodel


revision = '8f2c1a7b9d43'
down_revision = 'c6d4d4750a77'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('settings', schema=None) as batch_op:
        batch_op.add_column(sa.Column('fb_default_plz', sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default=sa.text("''")))
        batch_op.add_column(sa.Column('fb_mode', sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default=sa.text("'auto'")))
        batch_op.add_column(sa.Column('apify_token', sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default=sa.text("''")))
        batch_op.add_column(sa.Column('apify_actor', sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default=sa.text("'apify/facebook-marketplace-scraper'")))
        batch_op.add_column(sa.Column('apify_max_items_per_run', sa.Integer(), nullable=False, server_default=sa.text('24')))
        batch_op.add_column(sa.Column('apify_max_runs_per_day', sa.Integer(), nullable=False, server_default=sa.text('48')))
        batch_op.add_column(sa.Column('seller_hash_salt', sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default=sa.text("''")))

    op.create_table('geo_cache',
    sa.Column('key', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('page_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('lat', sa.Float(), nullable=False),
    sa.Column('lng', sa.Float(), nullable=False),
    sa.Column('label', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('fetched_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('key')
    )
    with op.batch_alter_table('geo_cache', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_geo_cache_fetched_at'), ['fetched_at'], unique=False)

    op.create_table('apify_usage',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('day', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('runs', sa.Integer(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('day', name='uq_apify_usage_day')
    )
    with op.batch_alter_table('apify_usage', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_apify_usage_day'), ['day'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('apify_usage', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_apify_usage_day'))

    op.drop_table('apify_usage')

    with op.batch_alter_table('geo_cache', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_geo_cache_fetched_at'))

    op.drop_table('geo_cache')

    with op.batch_alter_table('settings', schema=None) as batch_op:
        batch_op.drop_column('seller_hash_salt')
        batch_op.drop_column('apify_max_runs_per_day')
        batch_op.drop_column('apify_max_items_per_run')
        batch_op.drop_column('apify_actor')
        batch_op.drop_column('apify_token')
        batch_op.drop_column('fb_mode')
        batch_op.drop_column('fb_default_plz')
