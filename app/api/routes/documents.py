"""Document preview routes: resolve a cited chunk back to its source file."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.dependencies import get_container
from app.config.settings import get_settings
from app.retrieval.chunking import document_id_from_path
from app.retrieval.ingest import category_for_stem
from app.retrieval.unstructured_parser import list_knowledge_files, parse_path
from app.services.container import AppContainer

router = APIRouter(prefix="/documents", tags=["documents"])


class DocumentDetail(BaseModel):
    chunk_id: str
    document_id: str
    title: str
    section: str | None
    chunk_content: str
    full_text: str
    source_file: str


def _resolve(chunk_id: str) -> DocumentDetail | None:
    settings = get_settings()
    directory = Path(settings.knowledge_dir)
    files = list_knowledge_files(directory)
    for path in files:
        document_id = document_id_from_path(path)
        if not chunk_id.startswith(document_id + "_"):
            continue
        category = category_for_stem(path.stem)
        chunks = parse_path(
            path,
            document_id=document_id,
            title=path.stem,
            category=category,
            settings=settings,
        )
        match = next((c for c in chunks if c.chunk_id == chunk_id), None)
        if match is None:
            continue
        try:
            full_text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            full_text = match.content
        return DocumentDetail(
            chunk_id=chunk_id,
            document_id=document_id,
            title=path.stem,
            section=match.section,
            chunk_content=match.content,
            full_text=full_text,
            source_file=path.name,
        )
    return None


@router.get("/{chunk_id}", response_model=DocumentDetail)
async def get_document(
    chunk_id: str,
    container: AppContainer = Depends(get_container),
) -> DocumentDetail:
    """Return the source document for a cited chunk, for the preview panel."""
    detail = await __import__("asyncio").to_thread(_resolve, chunk_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="chunk not found")
    return detail
