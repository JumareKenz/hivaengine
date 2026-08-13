"""Ingest the real DHIS2 export through HIVADOX's actual upload path."""
import asyncio
import io
import sys
import uuid

from app.core import bootstrap  # noqa: F401
from app.api.v2 import data_uploads as du
from app.api.v2.data_uploads import upload_tabular_dataset
from app.core.database import async_session
from app.core.dataset_queries import list_dataset_columns
from app.core.graph_state import UserContext
from app.models.structured_dataset import StructuredDataset
from fastapi import UploadFile

PATH = "/tmp/dhis_2025.csv"


async def main(org):
    data = open(PATH, "rb").read()
    print(f"uploading {len(data)/1e6:.1f} MB as org {org}")
    admin = UserContext(user_id="dhis-ingest", tenant_id=org, roles=["org_admin"])
    up = UploadFile(filename="dhis2_service_delivery_2025.csv", file=io.BytesIO(data))
    before = set(du._background_ingestion_tasks)
    async with async_session() as db:
        r = await upload_tabular_dataset(
            file=up, display_name="DHIS2 Service Delivery 2025", user=admin, db=db
        )
    print("dataset_id:", r.dataset_id, "— waiting for background ingestion…")
    await asyncio.gather(*(du._background_ingestion_tasks - before))

    async with async_session() as s:
        d = await s.get(StructuredDataset, uuid.UUID(r.dataset_id))
        cols = await list_dataset_columns(s, d.dataset_id)
    print(f"status={d.status} rows={d.row_count} report_type={d.report_type}")
    print(f"long-format detection: metric_name_column={d.metric_name_column!r} "
          f"metric_value_column={d.metric_value_column!r}")
    print(f"org_unit_column={d.org_unit_column!r}")
    for c in cols:
        print(f"  {c.column_name!r:20} type={c.inferred_type:8} class={c.classification:20} "
              f"transform={c.transform_strategy:14} unit={c.unit!r} label={c.semantic_label!r}")
    if d.error_message:
        print("ERROR:", d.error_message)
    print("\nDATASET_ID=" + r.dataset_id)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else f"dhis-real-{uuid.uuid4()}"))
