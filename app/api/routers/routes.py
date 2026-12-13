import json
import secrets
from uuid import UUID
from fastapi import APIRouter, Depends, Header, HTTPException, UploadFile, File, Query
from fastapi.responses import StreamingResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.db.session import AsyncSessionLocal
from app.models.tables import User, Workspace, WorkspaceShare, Document, Chat, Message, Feedback, IngestionJob
from app.api.schemas import (
    WorkspaceCreate, WorkspaceUpdate, WorkspaceOut, DocumentUrlCreate, DocumentOut,
    ChatCreate, ChatUpdate, ChatOut, MessageSendRequest, StudyAidRequest, ShareCreateRequest, FeedbackCreate,
)
from app.services.chat import verify_workspace_owner, stream_chat_turn
from app.services.documents import create_uploaded_document, create_web_document, delete_document_and_assets
from app.services.source_render import render_highlighted_page
from app.services.study_aids import generate_study_aid
from app.core.security import check_rate_limit, SecurityValidationError
from app.workers.ingest import ingest_document_task

router = APIRouter(prefix="/api/v1")


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session


async def get_api_user(
    x_user_id: str = Header(..., alias="X-User-Id"),
    db: AsyncSession = Depends(get_db),
) -> User:
    try:
        user = await db.get(User, UUID(x_user_id))
    except Exception:
        user = None
    if not user:
        raise HTTPException(status_code=401, detail={"code": "UNAUTHORIZED", "message": "Invalid user header."})
    return user


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail={"code": "FORBIDDEN", "message": str(exc)})
    if isinstance(exc, SecurityValidationError):
        status = 429 if exc.code == "RATE_LIMITED" else 400
        raise HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message, "field": exc.field})
    raise HTTPException(status_code=500, detail={"code": "INTERNAL_ERROR", "message": str(exc)})


@router.get("/workspaces", response_model=list[WorkspaceOut])
async def list_workspaces(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    return (
        await db.execute(
            select(Workspace)
            .where(Workspace.owner_id == user.id)
            .order_by(Workspace.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()


@router.post("/workspaces", response_model=WorkspaceOut)
async def create_workspace(
    body: WorkspaceCreate,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    ws = Workspace(owner_id=user.id, name=body.name.strip())
    db.add(ws)
    await db.commit()
    await db.refresh(ws)
    return ws


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceOut)
async def rename_workspace(
    workspace_id: UUID,
    body: WorkspaceUpdate,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        ws = await verify_workspace_owner(db, workspace_id, user.id)
    except PermissionError as exc:
        _raise_http(exc)
    ws.name = body.name.strip()
    await db.commit()
    await db.refresh(ws)
    return ws


@router.get("/workspaces/{workspace_id}/documents", response_model=list[DocumentOut])
async def list_documents(
    workspace_id: UUID,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        await verify_workspace_owner(db, workspace_id, user.id)
    except PermissionError as exc:
        _raise_http(exc)
    return (
        await db.execute(
            select(Document)
            .where(Document.workspace_id == workspace_id)
            .order_by(Document.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()


@router.post("/workspaces/{workspace_id}/documents/upload", response_model=DocumentOut)
async def upload_document(
    workspace_id: UUID,
    file: UploadFile = File(...),
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        await check_rate_limit(f"rl:upload:{user.id}", limit=20, window_seconds=60)
        raw = await file.read()
        return await create_uploaded_document(db, user, workspace_id, file.filename or "upload.txt", raw)
    except Exception as exc:
        _raise_http(exc)


@router.post("/workspaces/{workspace_id}/documents/url", response_model=DocumentOut)
async def add_document_by_url(
    workspace_id: UUID,
    body: DocumentUrlCreate,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        await check_rate_limit(f"rl:upload:{user.id}", limit=20, window_seconds=60)
        return await create_web_document(db, user, workspace_id, body.url)
    except Exception as exc:
        _raise_http(exc)


@router.post("/workspaces/{workspace_id}/documents/{document_id}/retry")
async def retry_document(
    workspace_id: UUID,
    document_id: UUID,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    await verify_workspace_owner(db, workspace_id, user.id)
    doc = (
        await db.execute(select(Document).where(Document.id == document_id, Document.workspace_id == workspace_id))
    ).scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "Document not found."})
    doc.status = "QUEUED"
    doc.error_message = None
    await db.commit()
    ingest_document_task.delay(str(doc.id))
    return {"id": str(doc.id), "status": "QUEUED"}


@router.delete("/workspaces/{workspace_id}/documents/{document_id}")
async def delete_document(
    workspace_id: UUID,
    document_id: UUID,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    ok = await delete_document_and_assets(db, user, workspace_id, document_id)
    if not ok:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "Document not found."})
    return {"deleted": True}


@router.get("/workspaces/{workspace_id}/documents/{document_id}/pages/{page_number}.png")
async def get_highlighted_page_png(
    workspace_id: UUID,
    document_id: UUID,
    page_number: int,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    await verify_workspace_owner(db, workspace_id, user.id)
    doc = (
        await db.execute(select(Document).where(Document.id == document_id, Document.workspace_id == workspace_id))
    ).scalar_one_or_none()
    if not doc or doc.file_type != "pdf":
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "PDF page preview unavailable."})
    png = render_highlighted_page(doc.storage_key, page_number, bboxes=None)
    return Response(content=png, media_type="image/png")


@router.post("/workspaces/{workspace_id}/study-aids")
async def create_study_aid_endpoint(
    workspace_id: UUID,
    body: StudyAidRequest,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await generate_study_aid(db, user, workspace_id, body.aid_type, body.scope_document_ids)
    except Exception as exc:
        _raise_http(exc)


@router.post("/workspaces/{workspace_id}/shares")
async def create_workspace_share(
    workspace_id: UUID,
    body: ShareCreateRequest,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    await verify_workspace_owner(db, workspace_id, user.id)
    sh = WorkspaceShare(
        workspace_id=workspace_id,
        chat_id=body.chat_id,
        token=secrets.token_urlsafe(24),
        is_active=True,
    )
    db.add(sh)
    await db.commit()
    await db.refresh(sh)
    return {"id": str(sh.id), "token": sh.token, "url": f"{settings.APP_BASE_URL}/shared/{sh.token}"}


@router.delete("/workspaces/{workspace_id}/shares/{share_id}")
async def revoke_workspace_share(
    workspace_id: UUID,
    share_id: UUID,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    await verify_workspace_owner(db, workspace_id, user.id)
    sh = (
        await db.execute(
            select(WorkspaceShare).where(WorkspaceShare.id == share_id, WorkspaceShare.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if not sh:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "Share link not found."})
    sh.is_active = False
    await db.commit()
    return {"revoked": True}


@router.get("/shared/{token}")
async def read_shared_workspace(token: str, db: AsyncSession = Depends(get_db)):
    sh = (
        await db.execute(select(WorkspaceShare).where(WorkspaceShare.token == token, WorkspaceShare.is_active.is_(True)))
    ).scalar_one_or_none()
    if not sh:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "Share link invalid or revoked."})
    ws = await db.get(Workspace, sh.workspace_id)
    stmt = select(Chat).options(selectinload(Chat.messages).selectinload(Message.citations))
    stmt = stmt.where(Chat.id == sh.chat_id) if sh.chat_id else stmt.where(Chat.workspace_id == sh.workspace_id)
    chats = (await db.execute(stmt)).scalars().all()
    return {
        "workspace_name": ws.name if ws else "",
        "chats": [
            {
                "id": str(c.id),
                "title": c.title,
                "messages": [
                    {
                        "role": m.role,
                        "content": m.content,
                        "citations": [cit.snapshot_source for cit in m.citations],
                    }
                    for m in c.messages
                ],
            }
            for c in chats
        ],
    }


@router.get("/workspaces/{workspace_id}/chats", response_model=list[ChatOut])
async def list_chats(
    workspace_id: UUID,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    await verify_workspace_owner(db, workspace_id, user.id)
    return (
        await db.execute(
            select(Chat)
            .where(Chat.workspace_id == workspace_id)
            .order_by(Chat.updated_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()


@router.post("/workspaces/{workspace_id}/chats", response_model=ChatOut)
async def create_chat(
    workspace_id: UUID,
    body: ChatCreate,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    await verify_workspace_owner(db, workspace_id, user.id)
    chat = Chat(workspace_id=workspace_id, user_id=user.id, title=body.title)
    db.add(chat)
    await db.commit()
    await db.refresh(chat)
    return chat


@router.patch("/workspaces/{workspace_id}/chats/{chat_id}", response_model=ChatOut)
async def rename_chat(
    workspace_id: UUID,
    chat_id: UUID,
    body: ChatUpdate,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    await verify_workspace_owner(db, workspace_id, user.id)
    chat = (await db.execute(select(Chat).where(Chat.id == chat_id, Chat.workspace_id == workspace_id))).scalar_one_or_none()
    if not chat:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "Chat not found."})
    chat.title = body.title.strip()
    await db.commit()
    await db.refresh(chat)
    return chat


@router.delete("/workspaces/{workspace_id}/chats/{chat_id}")
async def delete_chat(
    workspace_id: UUID,
    chat_id: UUID,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    await verify_workspace_owner(db, workspace_id, user.id)
    chat = (await db.execute(select(Chat).where(Chat.id == chat_id, Chat.workspace_id == workspace_id))).scalar_one_or_none()
    if not chat:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "Chat not found."})
    await db.delete(chat)
    await db.commit()
    return {"deleted": True}


@router.post("/workspaces/{workspace_id}/chats/{chat_id}/messages")
async def send_chat_message_sse(
    workspace_id: UUID,
    chat_id: UUID,
    body: MessageSendRequest,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        await check_rate_limit(f"rl:chat:{user.id}", limit=30, window_seconds=60)
        await verify_workspace_owner(db, workspace_id, user.id)
    except Exception as exc:
        _raise_http(exc)

    async def event_stream():
        async for ev in stream_chat_turn(
            db, user, workspace_id, chat_id, body.question, body.scope_document_ids, compare_mode=body.compare_mode
        ):
            yield f"data: {json.dumps(ev)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.post("/workspaces/{workspace_id}/chats/{chat_id}/messages/{message_id}/regenerate")
async def regenerate_chat_message_sse(
    workspace_id: UUID,
    chat_id: UUID,
    message_id: UUID,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        await check_rate_limit(f"rl:chat:{user.id}", limit=30, window_seconds=60)
        await verify_workspace_owner(db, workspace_id, user.id)
    except Exception as exc:
        _raise_http(exc)

    async def event_stream():
        async for ev in stream_chat_turn(
            db, user, workspace_id, chat_id, regenerate_message_id=message_id
        ):
            yield f"data: {json.dumps(ev)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.post("/messages/{message_id}/feedback")
async def submit_feedback(
    message_id: UUID,
    body: FeedbackCreate,
    user: User = Depends(get_api_user),
    db: AsyncSession = Depends(get_db),
):
    msg = await db.get(Message, message_id)
    if not msg:
        raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "Message not found."})
    chat = await db.get(Chat, msg.chat_id)
    await verify_workspace_owner(db, chat.workspace_id, user.id)

    existing = (await db.execute(select(Feedback).where(Feedback.message_id == message_id))).scalar_one_or_none()
    if existing:
        existing.rating = body.rating
        existing.comment = body.comment
    else:
        db.add(Feedback(message_id=message_id, rating=body.rating, comment=body.comment))
    await db.commit()
    return {"saved": True}


@router.get("/admin/overview")
async def admin_overview(db: AsyncSession = Depends(get_db)):
    failed_jobs = (
        await db.execute(select(IngestionJob).where(IngestionJob.error.is_not(None)).order_by(IngestionJob.started_at.desc()).limit(20))
    ).scalars().all()
    down_feedback = (
        await db.execute(select(Feedback).where(Feedback.rating == -1).order_by(Feedback.created_at.desc()).limit(20))
    ).scalars().all()
    return {
        "failed_jobs": [{"id": str(j.id), "document_id": str(j.document_id), "stage": j.stage, "error": j.error} for j in failed_jobs],
        "negative_feedback": [{"message_id": str(f.message_id), "comment": f.comment} for f in down_feedback],
    }