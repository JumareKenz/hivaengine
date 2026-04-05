#!/usr/bin/env python3
"""
Re-ingest all READY PDF documents through the fixed pipeline.

Deletes existing chunks (pgvector + Qdrant) for each PDF, then
re-runs the full extract → strip-front-matter → chunk → embed →
store pipeline with the corrected settings.

Usage:
    python reingest_pdfs.py [--dry-run]

Flags:
    --dry-run   Print what would happen without executing anything.

CRITICAL CONSTRAINTS:
    - Never deletes document metadata rows — only chunks.
    - Only touches documents with content_type = 'application/pdf'.
    - Fully idempotent (safe to run twice).
    - Stops per-document on missing file; continues to next.
"""

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Bootstrap: add the service root to sys.path so app.* imports resolve.
# ---------------------------------------------------------------------------
SERVICE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_ROOT))

# Set DATABASE_URL from .env if not already in environment
env_file = SERVICE_ROOT / ".env"
if env_file.exists():
    for raw in env_file.read_text().splitlines():
        raw = raw.strip()
        if raw and not raw.startswith("#") and "=" in raw:
            key, _, val = raw.partition("=")
            os.environ.setdefault(key.strip(), val.strip())

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("reingest_pdfs")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _locate_file(doc) -> Path | None:
    """
    Attempt to find the original file on disk.

    document_processor.py (API path) reads from bytes in-memory — no temp
    file is saved. document_tasks.py (Celery path) saves under:
        UPLOAD_DIR / {org_id} / {file_hash}_{filename}

    We check the Celery path. If not found, return None (file was never
    saved, or was cleaned up after successful processing).
    """
    from app.core.config import settings
    upload_root = Path(settings.UPLOAD_DIR)

    # Try to find file anywhere under UPLOAD_DIR matching the file hash prefix
    pattern = f"{doc.file_hash}_*"
    matches = list(upload_root.rglob(pattern))
    if matches:
        return matches[0]

    # Also try exact filename match under any org sub-directory
    for candidate in upload_root.rglob(doc.filename):
        return candidate

    return None


async def _delete_qdrant_points(org_id: str, document_id: str, dry_run: bool) -> int:
    """
    Delete all Qdrant points for this document from collection state_{org_id}.
    Returns count of deleted points (0 if collection not found).
    """
    from app.core.config import settings
    try:
        from qdrant_client import QdrantClient
        from qdrant_client.models import Filter, FieldCondition, MatchValue

        client = QdrantClient(host=settings.QDRANT_HOST, port=settings.QDRANT_PORT)
        collection_name = f"state_{org_id}"

        try:
            client.get_collection(collection_name)
        except Exception:
            return 0  # Collection doesn't exist yet — nothing to delete

        # Count first (for reporting)
        scroll_result = client.scroll(
            collection_name=collection_name,
            scroll_filter=Filter(
                must=[FieldCondition(key="document_id", match=MatchValue(value=str(document_id)))]
            ),
            limit=10000,
            with_payload=False,
            with_vectors=False,
        )
        point_ids = [p.id for p in scroll_result[0]]
        count = len(point_ids)

        if count == 0:
            return 0

        if not dry_run and point_ids:
            client.delete(
                collection_name=collection_name,
                points_selector=point_ids,
            )

        return count

    except Exception as exc:
        logger.error(
            "Qdrant delete failed for document %s in collection state_%s: %s",
            document_id, org_id, exc,
        )
        return 0


async def run(dry_run: bool) -> None:
    from sqlalchemy import select, delete, func
    from app.core.database import async_session
    from app.models.document import Document, DocumentChunk, DocumentStatus
    from app.models.chatbot import Chatbot

    # ------------------------------------------------------------------
    # STEP 1 — List all READY PDFs
    # ------------------------------------------------------------------
    async with async_session() as db:
        result = await db.execute(
            select(Document)
            .where(
                Document.content_type == "application/pdf",
                Document.status == DocumentStatus.READY,
            )
            .order_by(Document.created_at)
        )
        docs = result.scalars().all()

        # Fetch current chunk counts
        chunk_counts: dict[str, int] = {}
        for doc in docs:
            count_result = await db.execute(
                select(func.count(DocumentChunk.id)).where(
                    DocumentChunk.document_id == doc.id
                )
            )
            chunk_counts[str(doc.id)] = count_result.scalar() or 0

        # Resolve org_ids for Qdrant collection names
        org_ids: dict[str, str] = {}
        for doc in docs:
            chatbot_row = await db.execute(
                select(Chatbot.organization_id).where(Chatbot.id == doc.chatbot_id)
            )
            org_ids[str(doc.id)] = str(chatbot_row.scalar_one())

    if not docs:
        print("No READY PDF documents found. Nothing to do.")
        return

    print("\n" + "=" * 72)
    print(f"{'ID':36}  {'Filename':40}  {'Chunks':>6}  {'Size MB':>8}")
    print("-" * 72)
    for doc in docs:
        size_mb = doc.file_size / (1024 * 1024)
        print(
            f"{str(doc.id):36}  {doc.filename[:40]:40}  "
            f"{chunk_counts[str(doc.id)]:>6}  {size_mb:>8.2f}"
        )
    print("=" * 72)

    # ------------------------------------------------------------------
    # STEP 2 — Confirm
    # ------------------------------------------------------------------
    mode_label = " [DRY RUN — no changes will be made]" if dry_run else ""
    print(
        f"\nThe following {len(docs)} PDF document(s) will be re-ingested.{mode_label}\n"
        "Their current chunks will be deleted and replaced.\n"
    )

    if dry_run:
        print("DRY RUN complete. Remove --dry-run to execute.")
        return

    answer = input("Type YES to continue: ").strip()
    if answer != "YES":
        print("Aborted.")
        return

    # ------------------------------------------------------------------
    # STEP 3 — Re-ingest each document
    # ------------------------------------------------------------------
    from app.services.document_processor import process_document

    results = []

    for doc in docs:
        doc_id = str(doc.id)
        org_id = org_ids[doc_id]
        old_count = chunk_counts[doc_id]
        size_mb = doc.file_size / (1024 * 1024)

        logger.info("Re-ingesting %s (%.2f MB)...", doc.filename, size_mb)

        # Step 3a — Verify original file exists
        file_path = _locate_file(doc)
        if file_path is None:
            msg = (
                f"Original file not found on disk for '{doc.filename}'. "
                "The API upload path stores files in-memory only; the file "
                "was never persisted, or was cleaned up after processing. "
                "Re-upload the file via the API to re-ingest."
            )
            logger.error(msg)
            results.append({
                "filename": doc.filename,
                "old_chunks": old_count,
                "new_chunks": None,
                "status": "SKIPPED — file not on disk",
                "error": msg,
            })
            continue

        try:
            file_content = file_path.read_bytes()
        except OSError as exc:
            logger.error("Cannot read %s: %s", file_path, exc)
            results.append({
                "filename": doc.filename,
                "old_chunks": old_count,
                "new_chunks": None,
                "status": "SKIPPED — file unreadable",
                "error": str(exc),
            })
            continue

        try:
            async with async_session() as db:
                # Step 3b — Delete existing pgvector chunks
                await db.execute(
                    delete(DocumentChunk).where(DocumentChunk.document_id == doc.id)
                )
                await db.commit()

            # Step 3c — Delete Qdrant points
            deleted_qdrant = await _delete_qdrant_points(org_id, doc_id, dry_run=False)
            if deleted_qdrant:
                logger.info(
                    "Deleted %d Qdrant points for %s", deleted_qdrant, doc.filename
                )

            # Step 3d — Reset status to PENDING
            async with async_session() as db:
                await db.execute(
                    __import__("sqlalchemy", fromlist=["update"])
                    .update(Document)
                    .where(Document.id == doc.id)
                    .values(status=DocumentStatus.PENDING, chunk_count=0)
                )
                await db.commit()

            # Steps 3e/3f — Re-ingest using fixed pipeline
            await process_document(doc_id, file_content)

            # Step 3g — Fetch new chunk count
            async with async_session() as db:
                count_result = await db.execute(
                    select(func.count(DocumentChunk.id)).where(
                        DocumentChunk.document_id == doc.id
                    )
                )
                new_count = count_result.scalar() or 0

            logger.info(
                "%s: chunks %d → %d", doc.filename, old_count, new_count
            )
            results.append({
                "filename": doc.filename,
                "old_chunks": old_count,
                "new_chunks": new_count,
                "status": "SUCCESS",
                "error": None,
            })

        except Exception as exc:
            # Step 3h — Log error, mark FAILED, continue
            logger.exception("Re-ingestion failed for %s", doc.filename)
            try:
                async with async_session() as db:
                    from sqlalchemy import update as sa_update
                    await db.execute(
                        sa_update(Document)
                        .where(Document.id == doc.id)
                        .values(status=DocumentStatus.FAILED, error_message=str(exc)[:1000])
                    )
                    await db.commit()
            except Exception:
                pass
            results.append({
                "filename": doc.filename,
                "old_chunks": old_count,
                "new_chunks": None,
                "status": "FAILED",
                "error": str(exc),
            })

    # ------------------------------------------------------------------
    # STEP 4 — Summary report
    # ------------------------------------------------------------------
    print("\n" + "=" * 80)
    print(f"{'Filename':42}  {'Old':>5}  {'New':>5}  {'Status'}")
    print("-" * 80)
    for r in results:
        new = str(r["new_chunks"]) if r["new_chunks"] is not None else "—"
        err = f"  [{r['error'][:40]}]" if r["error"] else ""
        print(
            f"{r['filename'][:42]:42}  {r['old_chunks']:>5}  {new:>5}  "
            f"{r['status']}{err}"
        )
    print("=" * 80)

    succeeded = sum(1 for r in results if r["status"] == "SUCCESS")
    skipped = sum(1 for r in results if r["status"].startswith("SKIPPED"))
    failed = sum(1 for r in results if r["status"] == "FAILED")
    print(f"\nDone: {succeeded} succeeded, {skipped} skipped, {failed} failed.\n")

    if skipped:
        print(
            "NOTE: Skipped documents need to be re-uploaded via the API.\n"
            "The original files were processed in-memory and not persisted to disk.\n"
            "Upload each PDF again via POST /api/v1/chatbots/{id}/documents\n"
            "to trigger re-ingestion through the fixed pipeline.\n"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Re-ingest all READY PDF documents through the fixed pipeline."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would happen without executing anything.",
    )
    args = parser.parse_args()
    asyncio.run(run(dry_run=args.dry_run))


if __name__ == "__main__":
    main()
