from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, Field


class ErrorResponse(BaseModel):
    code: str
    message: str
    field: str | None = None


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class WorkspaceUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class WorkspaceOut(BaseModel):
    id: UUID
    name: str
    created_at: datetime


class DocumentUrlCreate(BaseModel):
    url: str


class DocumentOut(BaseModel):
    id: UUID
    filename: str
    file_type: str
    size_bytes: int
    status: str
    error_message: str | None = None
    page_count: int | None = None
    summary: str | None = None
    suggested_questions: list[str] | None = None
    created_at: datetime


class ChatCreate(BaseModel):
    title: str = "New chat"


class ChatUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ChatOut(BaseModel):
    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class MessageSendRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    scope_document_ids: list[str] | None = None
    compare_mode: bool = False


class StudyAidRequest(BaseModel):
    aid_type: str = Field(pattern="^(outline|flashcards|quiz)$")
    scope_document_ids: list[str] | None = None


class ShareCreateRequest(BaseModel):
    chat_id: UUID | None = None


class FeedbackCreate(BaseModel):
    rating: int = Field(ge=-1, le=1)
    comment: str | None = Field(default=None, max_length=1000)