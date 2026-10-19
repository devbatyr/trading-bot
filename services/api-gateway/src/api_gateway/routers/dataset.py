"""Dataset export endpoint (JSONL stream, contract section 1)."""

from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse

from api_gateway.dataset_export import iter_export

router = APIRouter()


@router.get("/export")
def export_dataset(
    source: Literal["live", "replay", "all"] = "all",
    from_: Optional[date] = Query(None, alias="from"),
    to: Optional[date] = None,
    run_id: Optional[str] = None,
):
    """Labelled signals as JSONL ordered by signal_ts. ``run_id`` selects a replay run (default: newest finished)."""
    return StreamingResponse(iter_export(source, from_, to, run_id), media_type="application/x-ndjson")
