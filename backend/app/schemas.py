"""Modelos Pydantic de la API y de la salida tipada del agente."""
from typing import Literal

from pydantic import BaseModel, Field


class AgentAnswer(BaseModel):
    """Salida tipada del agente (la produce la función de salida de Pydantic AI)."""
    answer: str = Field(description="Respuesta en Markdown con citas [p. N]")
    answerable: bool = Field(description="False si el artículo no contiene la información")
    cited_pages: list[int] = Field(default_factory=list, description="Páginas citadas en la respuesta")


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=64)


class Source(BaseModel):
    chunk_id: str
    page: int | None = None
    pages: list[int] = []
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


class Timings(BaseModel):
    latency_ms: int = 0
    retrieval_ms: int = 0
    embed_ms: int = 0
    search_ms: int = 0
    rerank_ms: int = 0
    llm_ms: int = 0
    ttft_ms: int | None = None


class ChatResponse(BaseModel):
    id: int
    session_id: str
    answer: str
    answerable: bool
    cited_pages: list[int]
    searches: list[str]
    sources: list[Source]
    usage: Usage
    timings: Timings
    latency_ms: int
    retrieval_ms: int
    cached: bool
    model: str


class FeedbackRequest(BaseModel):
    value: Literal[-1, 1]


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    mode: Literal["bm25", "knn", "hybrid"] = "hybrid"
    rerank: bool = False
    top_k: int = Field(default=6, ge=1, le=50)
