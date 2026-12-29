"""
File utilities router — stateless helpers that don't touch the DB.
"""

import asyncio
import base64
import functools
import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app.auth import SessionInfo, get_current_session
from app.models.schemas.files import FilePreviewResponse, PdfInfoResponse
from app.services.shared.file import file_service
from app.utils.pdf_utils import (
    PDF_RENDER_TIMEOUT_SECONDS,
    get_pdf_page_count,
    render_pdf_thumbnails,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/files", tags=["Files"])


@router.post("/pdf-info", response_model=PdfInfoResponse)
async def get_pdf_info(
    file: UploadFile = File(...),
    pdf_password: str | None = Form(None, description="Password for an encrypted PDF"),
    _session: SessionInfo = Depends(get_current_session),
) -> PdfInfoResponse:
    """Return page count + low-resolution thumbnails for a PDF.

    For the page-selector UI before /extract. Read into memory and discarded.
    """
    filename = file.filename or ""
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported by this endpoint")

    file_bytes, _ = await file_service.validate_and_read(file)

    loop = asyncio.get_running_loop()

    page_count = await loop.run_in_executor(
        None, functools.partial(get_pdf_page_count, file_bytes, pdf_password)
    )

    try:
        raw_thumbnails: list[bytes] = await asyncio.wait_for(
            loop.run_in_executor(
                None, functools.partial(render_pdf_thumbnails, file_bytes, password=pdf_password)
            ),
            timeout=PDF_RENDER_TIMEOUT_SECONDS,
        )
    except TimeoutError as exc:
        raise HTTPException(
            status_code=422, detail="PDF rendering timed out — the file may be malformed."
        ) from exc

    thumbnails = [f"data:image/png;base64,{base64.b64encode(t).decode()}" for t in raw_thumbnails]

    return PdfInfoResponse(page_count=page_count, thumbnails=thumbnails)


@router.post("/preview", response_model=FilePreviewResponse)
async def get_file_preview(
    file: UploadFile = File(...),
    _session: SessionInfo = Depends(get_current_session),
) -> FilePreviewResponse:
    """Return a browser-renderable data URL for an image file.

    For formats the browser cannot decode in <img> (notably HEIC/HEIF): validate_and_read
    converts HEIC to JPEG, so the bytes are always renderable. Never persisted.
    """
    filename = (file.filename or "").lower()
    if filename.endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Use /pdf-info for PDF files, not /preview")

    file_bytes, out_name = await file_service.validate_and_read(file)

    # HEIC becomes .jpg after conversion.
    ext = out_name.lower().rsplit(".", 1)[-1] if "." in out_name else "jpeg"
    mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"

    data_url = f"data:{mime};base64,{base64.b64encode(file_bytes).decode()}"
    return FilePreviewResponse(data_url=data_url)
