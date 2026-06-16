"""Add HNSW index, 768-dim embedding column, INDEXING_PARTIAL status, tsvector GIN index.

Revision ID: 008
Revises: 007
"""

from typing import Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "008"
down_revision: Union[str, None] = "007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Add INDEXING_PARTIAL to the document status enum
    op.execute("ALTER TYPE documentstatus ADD VALUE IF NOT EXISTS 'indexing_partial'")

    # 2. Drop old 384-dim embedding column (pgvector store was empty; no data loss)
    #    and replace with 768-dim to match BAAI/bge-base-en-v1.5.
    #    We use raw SQL because pgvector types need special handling.
    op.execute("ALTER TABLE document_chunks DROP COLUMN IF EXISTS embedding")
    op.execute(
        "ALTER TABLE document_chunks "
        "ADD COLUMN embedding vector(768)"
    )

    # 3. Create HNSW index for approximate nearest-neighbour search.
    #    CONCURRENTLY not allowed inside a transaction block, so we use
    #    the non-concurrent form here (table is empty during migration).
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chunks_embedding_hnsw "
        "ON document_chunks "
        "USING hnsw (embedding vector_cosine_ops) "
        "WITH (m = 16, ef_construction = 64)"
    )

    # 4. Ensure GIN index exists for tsvector BM25 search
    #    (may already exist from model __table_args__, but guard with IF NOT EXISTS)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chunks_search_vector_gin "
        "ON document_chunks "
        "USING gin (search_vector)"
    )

    # 5. Btree index on chatbot_id for filtered scans
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_chunks_chatbot_id "
        "ON document_chunks (chatbot_id)"
    )

    # 6. Add qdrant_indexed boolean column so we can track Qdrant write state
    op.execute(
        "ALTER TABLE document_chunks "
        "ADD COLUMN IF NOT EXISTS qdrant_indexed boolean NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_chunks_embedding_hnsw")
    op.execute("DROP INDEX IF EXISTS ix_chunks_search_vector_gin")
    op.execute("DROP INDEX IF EXISTS ix_chunks_chatbot_id")
    op.execute("ALTER TABLE document_chunks DROP COLUMN IF EXISTS qdrant_indexed")
    op.execute("ALTER TABLE document_chunks DROP COLUMN IF EXISTS embedding")
    op.execute("ALTER TABLE document_chunks ADD COLUMN embedding vector(384)")
