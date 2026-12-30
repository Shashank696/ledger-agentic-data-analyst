"""FastAPI routes for uploads, datasets, chat, and SSE streaming."""

from functools import lru_cache
import json
import logging
from typing import Any, Dict, List, Optional
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.agent.graph import run_analyst_agent, stream_analyst_agent
from app.core.cache import query_cache
from app.core.config import get_settings
from app.core.schemas import (
    ChatMessageOut,
    ChatRequest,
    ChatResponse,
    ColumnMeta,
    DataQualityReport,
    DatasetResponse,
    DatasetSummary,
    SessionHistoryResponse,
    TablePreview,
)
from app.db.connection import (
    check_db_health,
    check_readonly_health,
    get_write_engine,
    get_write_session,
)
from app.db.models import ChatMessage, ChatSession, Dataset
from app.tools.ingestion import ingest_file, inspect_uploaded_structure, list_excel_sheets
from app.tools.sql_executor import clear_table_permission_cache, execute_readonly_sql
from app.tools.verifier import is_error_refusal_text

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/health")
def health_check():
    settings = get_settings()
    db_status = check_db_health()
    ro_status = check_readonly_health()
    all_ok = db_status["status"] == "ok" and ro_status["status"] == "ok"
    return {
        "status": "ok" if all_ok else "degraded",
        "app": settings.app_name,
        "db": db_status,
        "readonly_db": ro_status,
        "separate_db_roles": settings.uses_separate_db_roles,
        "llm_configured": bool(settings.gemini_api_key or settings.groq_api_key),
        "llm_model": settings.llm_model,
    }


@lru_cache(maxsize=2)
def _get_genai_audio_client(api_key: str):
    from google import genai
    return genai.Client(api_key=api_key)


@lru_cache(maxsize=2)
def _get_groq_audio_client(api_key: str):
    from groq import Groq
    return Groq(api_key=api_key)


@router.post("/transcribe")
async def transcribe_voice(file: UploadFile = File(...)):
    """Transcribe English, Gujarati, or Gujlish audio (Gemini native audio primary -> Groq whisper-large-v3 fallback)."""
    settings = get_settings()
    if not settings.gemini_api_key and not settings.groq_api_key:
        raise HTTPException(
            status_code=503,
            detail="Voice transcription requires GEMINI_API_KEY or GROQ_API_KEY in backend/.env.",
        )

    audio_bytes = await file.read()
    if not audio_bytes or len(audio_bytes) < 500:
        raise HTTPException(status_code=400, detail="Recording was too short or empty. Please speak and try again.")
    if len(audio_bytes) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Audio recording exceeds 10 MB limit.")

    filename = file.filename or "voice.webm"
    mime_type = (file.content_type or "audio/webm").split(";")[0].strip()
    if mime_type not in ("audio/webm", "audio/mp4", "audio/ogg", "audio/wav", "audio/mpeg"):
        mime_type = "audio/mp4" if filename.endswith(".mp4") else "audio/webm"

    errors: list[str] = []
    text_out = ""

    # 1. Primary: Cached Gemini native audio client (fast keep-alive + strong Gujarati/Gujlish)
    if settings.gemini_api_key:
        try:
            from google.genai import types

            client = _get_genai_audio_client(settings.gemini_api_key)
            prompt = (
                "Transcribe verbatim (English, Gujarati script, or mixed Gujlish). "
                "Output ONLY the text, or EMPTY if silent."
            )
            response = client.models.generate_content(
                model=settings.llm_model,
                contents=[
                    prompt,
                    types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                ],
                config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=120),
            )
            candidate = (getattr(response, "text", None) or "").strip()
            if candidate and candidate.upper() != "EMPTY":
                text_out = candidate
        except Exception as exc:
            logger.warning("Gemini audio transcription failed, falling back to Groq whisper-large-v3: %s", exc)
            errors.append(f"gemini: {exc}")

    # 2. Fallback: Cached Groq FULL whisper-large-v3
    if not text_out and settings.groq_api_key:
        try:
            groq_client = _get_groq_audio_client(settings.groq_api_key)
            result = groq_client.audio.transcriptions.create(
                file=(filename, audio_bytes),
                model="whisper-large-v3",
                temperature=0.0,
                prompt="Gujarati, English, or Gujlish data query. કુલ વેચાણ અને નફો કેટલો છે? top 5 sales.",
                response_format="json",
            )
            text_out = (getattr(result, "text", None) or "").strip()
        except Exception as exc:
            logger.warning("Groq whisper-large-v3 transcription failed: %s", exc)
            errors.append(f"groq: {exc}")

    low = text_out.lower().strip(" .!,")
    silence_phrases = {
        "", "empty", "thank you", "thanks", "thanks for watching", "you", "bye",
        "subtitles by", "આભાર",
    }
    if low in silence_phrases:
        detail = (
            "No clear speech heard — please speak clearly near your microphone and try again."
            if not errors
            else f"Voice transcription failed: {' | '.join(errors)}"
        )
        raise HTTPException(status_code=400, detail=detail)

    return {"text": text_out}


@router.post("/upload/sheets")
async def get_excel_sheets(file: UploadFile = File(...)):
    filename = file.filename or ""
    if not filename.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(status_code=400, detail="Only .xlsx and .xls files have sheets.")
    content = await file.read()
    try:
        sheets = list_excel_sheets(content)
        return {"filename": filename, "sheets": sheets}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to read Excel sheets: {exc}")


@router.post("/upload/inspect")
async def inspect_upload_file(
    file: UploadFile = File(...),
    sheet_name: Optional[str] = Form(default=None),
):
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename.")
    content = await file.read()
    try:
        return inspect_uploaded_structure(content, file.filename, sheet_name=sheet_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to inspect file: {exc}")


@router.post("/upload", response_model=DatasetResponse)
async def upload_dataset(
    file: UploadFile = File(...),
    sheet_name: Optional[str] = Form(default=None),
    block_id: Optional[str] = Form(default=None),
    db: Session = Depends(get_write_session),
):
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename.")
    content = await file.read()
    try:
        result = ingest_file(content, file.filename, sheet_name=sheet_name, block_id=block_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Ingestion failed for %s", file.filename)
        raise HTTPException(status_code=500, detail=f"Failed to ingest dataset: {exc}")

    columns_payload = [c.model_dump() for c in result["columns"]]
    quality_payload = result["quality_report"].model_dump()

    ds = Dataset(
        id=result["id"],
        table_name=result["table_name"],
        original_filename=result["original_filename"],
        row_count=result["row_count"],
        column_schema_json={"columns": columns_payload},
        quality_report_json=quality_payload,
        suggested_questions_json=result["suggested_questions"],
    )
    db.add(ds)
    db.commit()
    db.refresh(ds)

    return DatasetResponse(
        id=ds.id,
        table_name=ds.table_name,
        original_filename=ds.original_filename,
        row_count=ds.row_count,
        columns=result["columns"],
        quality_report=result["quality_report"],
        preview_rows=result["preview_rows"],
        suggested_questions=result["suggested_questions"],
        available_sheets=result["available_sheets"],
        created_at=ds.created_at,
    )


@router.get("/datasets", response_model=List[DatasetSummary])
def list_datasets(db: Session = Depends(get_write_session)):
    rows = db.query(Dataset).order_by(Dataset.created_at.desc()).all()
    summaries = []
    for ds in rows:
        cols = (ds.column_schema_json or {}).get("columns", [])
        summaries.append(
            DatasetSummary(
                id=ds.id,
                table_name=ds.table_name,
                original_filename=ds.original_filename,
                row_count=ds.row_count,
                column_count=len(cols),
                created_at=ds.created_at,
            )
        )
    return summaries


@router.get("/datasets/{dataset_id}", response_model=DatasetResponse)
def get_dataset(dataset_id: str, db: Session = Depends(get_write_session)):
    ds = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    cols_raw = (ds.column_schema_json or {}).get("columns", [])
    columns = [ColumnMeta(**c) for c in cols_raw]
    quality = DataQualityReport(**(ds.quality_report_json or {
        "total_rows": ds.row_count,
        "total_columns": len(columns),
        "duplicate_rows": 0,
        "columns_with_nulls": 0,
        "detected_encoding": "unknown",
    }))

    preview_rows: List[Dict[str, Any]] = []
    try:
        _df, preview, _sql = execute_readonly_sql(
            f'SELECT * FROM "{ds.table_name}" LIMIT 5', ds.table_name, max_rows=5
        )
        preview_rows = preview.rows
    except Exception as exc:
        logger.warning("Could not fetch preview for %s: %s", ds.table_name, exc)

    return DatasetResponse(
        id=ds.id,
        table_name=ds.table_name,
        original_filename=ds.original_filename,
        row_count=ds.row_count,
        columns=columns,
        quality_report=quality,
        preview_rows=preview_rows,
        suggested_questions=ds.suggested_questions_json or [],
        available_sheets=[],
        created_at=ds.created_at,
    )


@router.patch("/datasets/{dataset_id}/columns/{column_name}")
def toggle_column_identifier(
    dataset_id: str,
    column_name: str,
    is_identifier: bool,
    db: Session = Depends(get_write_session),
):
    ds = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    schema_obj = dict(ds.column_schema_json or {})
    cols = [dict(c) for c in schema_obj.get("columns", [])]
    found = False
    for c in cols:
        if c.get("name") == column_name:
            c["is_identifier"] = bool(is_identifier)
            found = True
            break
    if not found:
        raise HTTPException(status_code=404, detail=f"Column '{column_name}' not found.")

    schema_obj["columns"] = cols
    ds.column_schema_json = schema_obj
    db.commit()
    query_cache.invalidate_dataset(dataset_id)
    return {"dataset_id": dataset_id, "column": column_name, "is_identifier": bool(is_identifier)}


@router.delete("/datasets/{dataset_id}")
def delete_dataset(dataset_id: str, db: Session = Depends(get_write_session)):
    ds = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    table_name = ds.table_name
    if table_name.startswith("dataset_"):
        try:
            db.execute(text(f'DROP TABLE IF EXISTS "{table_name}"'))
        except Exception as exc:
            logger.warning("Failed dropping table %s: %s", table_name, exc)
    db.delete(ds)
    db.commit()
    query_cache.invalidate_dataset(dataset_id)
    clear_table_permission_cache(table_name)

    return {"deleted": True, "dataset_id": dataset_id}


def _get_or_create_session(db: Session, dataset_id: str, session_id: Optional[str]) -> ChatSession:
    if session_id:
        existing = (
            db.query(ChatSession)
            .filter(ChatSession.id == session_id, ChatSession.dataset_id == dataset_id)
            .first()
        )
        if existing:
            return existing
    new_session = ChatSession(id=session_id or str(uuid.uuid4()), dataset_id=dataset_id)
    db.add(new_session)
    db.commit()
    db.refresh(new_session)
    return new_session


def _load_history(db: Session, session_id: str, limit: int = 8) -> List[Dict[str, str]]:
    msgs = (
        db.query(ChatMessage)
        .filter(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at.desc())
        .limit(limit)
        .all()
    )
    msgs.reverse()
    # Filter out old transient DB/permission error replies so they never poison future turns
    return [
        {"role": m.role, "content": m.content}
        for m in msgs
        if not (m.role == "assistant" and is_error_refusal_text(m.content))
    ]


def _prepare_agent_state(db: Session, req: ChatRequest) -> tuple[Dataset, ChatSession, dict]:
    ds = db.query(Dataset).filter(Dataset.id == req.dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found.")

    session = _get_or_create_session(db, ds.id, req.session_id)
    history = _load_history(db, session.id)

    cols = [ColumnMeta(**c) for c in (ds.column_schema_json or {}).get("columns", [])]
    dialect = get_write_engine().dialect.name
    initial_state = {
        "dataset_id": ds.id,
        "table_name": ds.table_name,
        "filename": ds.original_filename,
        "row_count": ds.row_count,
        "dialect": dialect,
        "detected_layout": (ds.quality_report_json or {}).get("detected_layout", "vertical"),
        "columns": cols,
        "chat_history": history,
        "user_message": req.message,
    }
    return ds, session, initial_state


def _persist_assistant_message(
    db: Session,
    session_id: str,
    dataset_id: str,
    state: dict,
    user_message: Optional[str] = None,
) -> ChatResponse:
    preview: Optional[TablePreview] = state.get("table_preview")
    route = state.get("route") or "direct"
    answer = state.get("answer") or "I could not generate an answer."
    sql_or_code = state.get("sql_or_code")
    plotly_json = state.get("plotly_json")
    retries = int(state.get("retries", 0))
    latency_ms = int(state.get("latency_ms", 0))
    warning = state.get("warning")
    confidence = state.get("confidence") or "high"
    verification_note = state.get("verification_note")
    if is_error_refusal_text(answer):
        confidence = "check"
        verification_note = verification_note or "Error reply — not verified."
    is_cached = bool(state.get("cached", False))

    # Batch user + assistant insert into ONE DB commit to cut cross-region latency in half
    if user_message is not None:
        db.add(ChatMessage(session_id=session_id, role="user", content=user_message))

    msg = ChatMessage(
        session_id=session_id,
        role="assistant",
        content=answer,
        route=route,
        sql_or_code=sql_or_code,
        table_preview_json=preview.model_dump() if preview else None,
        plotly_json=plotly_json,
        retries=retries,
        latency_ms=latency_ms,
    )
    db.add(msg)
    db.commit()

    return ChatResponse(
        session_id=session_id,
        dataset_id=dataset_id,
        route=route,
        answer=answer,
        sql_or_code=sql_or_code,
        table_preview=preview,
        plotly_json=plotly_json,
        retries=retries,
        latency_ms=latency_ms,
        warning=warning,
        confidence=confidence,  # type: ignore[arg-type]
        verification_note=verification_note,
        cached=is_cached,
    )


@router.post("/chat", response_model=ChatResponse)
def chat_with_dataset(req: ChatRequest, db: Session = Depends(get_write_session)):
    ds, session, initial_state = _prepare_agent_state(db, req)
    cached_state = query_cache.get(ds.id, req.message)
    if cached_state is not None:
        cached_state["cached"] = True
        cached_state["latency_ms"] = 5
        return _persist_assistant_message(db, session.id, ds.id, cached_state, user_message=req.message)

    try:
        final_state = run_analyst_agent(initial_state)
    except Exception as exc:
        logger.exception("Agent failed for dataset %s", ds.id)
        raise HTTPException(status_code=500, detail=str(exc))

    if (
        final_state.get("confidence") in ("high", "medium")
        and not final_state.get("last_error")
        and not is_error_refusal_text(final_state.get("answer") or "")
    ):
        query_cache.set(ds.id, req.message, final_state)
    return _persist_assistant_message(db, session.id, ds.id, final_state, user_message=req.message)


@router.post("/chat/stream")
def chat_stream(req: ChatRequest, db: Session = Depends(get_write_session)):
    ds, session, initial_state = _prepare_agent_state(db, req)
    cached_state = query_cache.get(ds.id, req.message)

    def event_generator():
        if cached_state is not None:
            hit = dict(cached_state)
            hit["cached"] = True
            hit["latency_ms"] = 5
            resp = _persist_assistant_message(db, session.id, ds.id, hit, user_message=req.message)
            yield f"data: {json.dumps({'type': 'result', 'payload': resp.model_dump()})}\n\n"
            return
        try:
            for item in stream_analyst_agent(initial_state):
                if item["type"] == "status":
                    yield f"data: {json.dumps(item)}\n\n"
                elif item["type"] == "final":
                    st = item["state"]
                    if (
                        st.get("confidence") in ("high", "medium")
                        and not st.get("last_error")
                        and not is_error_refusal_text(st.get("answer") or "")
                    ):
                        query_cache.set(ds.id, req.message, st)
                    resp = _persist_assistant_message(db, session.id, ds.id, st, user_message=req.message)
                    yield f"data: {json.dumps({'type': 'result', 'payload': resp.model_dump()})}\n\n"
        except Exception as exc:
            logger.exception("Streaming agent failed")
            yield f"data: {json.dumps({'type': 'error', 'message': str(exc)})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.get("/sessions/{session_id}", response_model=SessionHistoryResponse)
def get_session_history(session_id: str, db: Session = Depends(get_write_session)):
    session = db.query(ChatSession).filter(ChatSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")

    messages = [
        ChatMessageOut(
            id=m.id,
            role=m.role,  # type: ignore[arg-type]
            content=m.content,
            route=m.route,
            sql_or_code=m.sql_or_code,
            table_preview=TablePreview(**m.table_preview_json) if m.table_preview_json else None,
            plotly_json=m.plotly_json,
            created_at=m.created_at,
        )
        for m in session.messages
    ]
    return SessionHistoryResponse(
        session_id=session.id,
        dataset_id=session.dataset_id,
        messages=messages,
    )
