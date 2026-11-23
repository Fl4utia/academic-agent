from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    session_id: str | None = None


class Source(BaseModel):
    chunk_id: str
    page: int | None = None
    type: str | None = None
    headings: str | None = None
    caption: str | None = None
    image_path: str | None = None
    score: float | None = None
    text: str


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    llm_requests: int = 0
    tool_calls: int = 0


class ChatResponse(BaseModel):
    id: int
    session_id: str
    answer: str
    sources: list[Source]
    usage: Usage
    latency_ms: int
    retrieval_ms: int
    cached: bool
    model: str


class FeedbackRequest(BaseModel):
    value: int = Field(ge=-1, le=1)
