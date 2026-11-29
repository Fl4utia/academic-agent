"""Agente académico construido con Pydantic AI.

- El LLM (Ollama) decide cuándo y con qué consulta llamar a la herramienta
  `buscar_en_paper` (búsqueda híbrida en OpenSearch). Puede llamarla varias veces.
- La salida es tipada: `TextOutput(construir_respuesta)` convierte el texto final en un
  `AgentAnswer` (respuesta, ¿se puede responder con el paper?, páginas citadas) y
  valida reglas de grounding; si no se cumplen lanza `ModelRetry` para que el modelo
  lo corrija (p. ej. respondió sin buscar o sin citar páginas).
- Se usa `agent.iter()` para emitir eventos en streaming (búsquedas, fuentes y tokens)
  hacia la UI mediante Server-Sent Events.
"""
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from time import perf_counter

from pydantic_ai import Agent, ModelRetry, RunContext, TextOutput
from pydantic_ai.messages import (
    ModelRequest, ModelResponse, PartDeltaEvent, PartStartEvent, TextPart, TextPartDelta,
    UserPromptPart,
)
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import UsageLimits

from .config import settings
from .retrieval import RetrievalError, SearchTrace, search
from .schemas import AgentAnswer

NOT_FOUND = "[NO_ENCONTRADO]"

INSTRUCTIONS = f"""\
Eres "Academic Agent", un asistente que responde preguntas sobre UN artículo científico
(NPFC-Test, un dataset multimodal con EEG, señales fisiológicas, codificación facial y
autorreportes). Solo sabes lo que devuelve la herramienta `buscar_en_paper`.

Procedimiento:
1. Antes de responder SIEMPRE llama a `buscar_en_paper`. El artículo está en inglés:
   escribe la consulta en inglés, con los términos técnicos clave. Si los fragmentos no
   bastan, vuelve a buscar con otra consulta (máximo 3 búsquedas).
2. Responde ÚNICAMENTE con información de los fragmentos recuperados. No inventes datos,
   cifras, autores ni resultados. Si preguntan qué significa una sigla, busca su
   definición (p. ej. "NPFC stands for" o "abbreviations").
3. Cita la página de cada afirmación con el formato [p. N]. Si viene de una tabla o
   figura, indícalo (por ejemplo: "según la Tabla 2 [p. 5]").
4. Si los fragmentos no contienen la respuesta, empieza tu respuesta exactamente con
   {NOT_FOUND} y explica en una frase que el artículo no aborda ese tema.
5. Responde en el idioma de la pregunta, de forma clara y breve (viñetas si ayuda).
"""


@dataclass
class Deps:
    sources: dict[str, dict] = field(default_factory=dict)
    traces: list[SearchTrace] = field(default_factory=list)

    @property
    def searches(self) -> list[str]:
        return [t.query for t in self.traces]

    def total(self, attr: str) -> int:
        return int(sum(getattr(t, attr) for t in self.traces))


def construir_respuesta(ctx: RunContext[Deps], text: str) -> AgentAnswer:
    """Función de salida: texto del LLM -> AgentAnswer validado."""
    text = text.strip()
    answerable = NOT_FOUND not in text
    clean = text.replace(NOT_FOUND, "").strip() or "El artículo no aborda ese tema."
    pages = sorted({int(p) for p in re.findall(r"\[p\.?\s*(\d+)", clean)})
    if not ctx.deps.traces:
        raise ModelRetry("No buscaste en el artículo. Llama primero a `buscar_en_paper`.")
    if answerable and not pages and ctx.deps.sources:
        raise ModelRetry(
            "Tu respuesta no cita páginas. Reescríbela citando cada afirmación con [p. N], "
            f"o empieza con {NOT_FOUND} si los fragmentos no contienen la respuesta."
        )
    return AgentAnswer(answer=clean, answerable=answerable, cited_pages=pages)


_model_settings = {"temperature": settings.llm_temperature}
if settings.llm_reasoning_effort:
    _model_settings["openai_reasoning_effort"] = settings.llm_reasoning_effort

model = OpenAIChatModel(
    settings.llm_model,
    provider=OpenAIProvider(base_url=f"{settings.ollama_base_url}/v1", api_key="ollama"),
)

agent = Agent(
    model,
    deps_type=Deps,
    output_type=TextOutput(construir_respuesta),
    instructions=INSTRUCTIONS,
    retries=2,
    model_settings=_model_settings,
)


def _label(h: dict) -> str:
    return {"figure": "Figura", "table": "Tabla"}.get(h.get("type"), "Texto")


def _pages(h: dict) -> str:
    """'p. 11-12' si el fragmento cruza páginas, para que el LLM cite la correcta."""
    pages = h.get("pages") or ([h["page"]] if h.get("page") else [])
    if not pages:
        return "p. ?"
    return f"p. {pages[0]}" if len(pages) == 1 else f"pp. {pages[0]}-{pages[-1]}"


@agent.tool(retries=1)
async def buscar_en_paper(ctx: RunContext[Deps], consulta: str) -> str:
    """Busca fragmentos relevantes del artículo (texto, tablas y descripciones de figuras).

    Args:
        consulta: consulta de búsqueda en inglés con los términos técnicos clave.
    """
    consulta = consulta.strip()
    if not consulta:
        raise ModelRetry("La consulta está vacía; escribe términos de búsqueda.")
    if len(ctx.deps.traces) >= 3:
        return "Ya hiciste 3 búsquedas. Responde con lo que tienes."
    try:
        trace = await search(consulta)
    except RetrievalError as exc:
        # Error de infraestructura: se le informa al modelo para que no invente.
        return f"ERROR: la búsqueda falló ({exc}). Indica al usuario que no se pudo consultar el artículo."
    ctx.deps.traces.append(trace)
    if not trace.hits:
        return "No se encontraron fragmentos relevantes."
    blocks = []
    for i, h in enumerate(trace.hits, 1):
        ctx.deps.sources.setdefault(h["chunk_id"], h)
        blocks.append(
            f"[Fragmento {i} | {_pages(h)} | {_label(h)} | {h.get('headings') or '-'}]\n{h['text']}"
        )
    return "\n\n".join(blocks)


def _history_to_messages(history: list[dict]):
    msgs = []
    for turn in history:
        msgs.append(ModelRequest(parts=[UserPromptPart(content=turn["q"])]))
        msgs.append(ModelResponse(parts=[TextPart(content=turn["a"])]))
    return msgs


def _public_source(s: dict) -> dict:
    return ({k: s.get(k) for k in ("chunk_id", "page", "pages", "type", "headings", "caption", "image_path", "score")}
            | {"text": s["text"][:600]})


async def stream_answer(question: str, history: list[dict]) -> AsyncIterator[dict]:
    """Ejecuta el agente y va emitiendo eventos: search, sources, token, reset y final."""
    deps = Deps()
    t0 = perf_counter()
    ttft = None
    streamed_text = False
    seen_traces = 0

    async with agent.iter(question, deps=deps, message_history=_history_to_messages(history),
                          usage_limits=UsageLimits(request_limit=8)) as run:
        async for node in run:
            if Agent.is_model_request_node(node):
                if streamed_text:  # el modelo reintenta: la UI debe borrar el texto previo
                    yield {"type": "reset"}
                    streamed_text = False
                async with node.stream(run.ctx) as stream:
                    async for ev in stream:
                        delta = None
                        if isinstance(ev, PartStartEvent) and isinstance(ev.part, TextPart):
                            delta = ev.part.content
                        elif isinstance(ev, PartDeltaEvent) and isinstance(ev.delta, TextPartDelta):
                            delta = ev.delta.content_delta
                        if delta:
                            if ttft is None:
                                ttft = (perf_counter() - t0) * 1000
                            streamed_text = True
                            yield {"type": "token", "text": delta}
            elif Agent.is_call_tools_node(node):
                for part in node.model_response.parts:
                    if getattr(part, "tool_name", None) == "buscar_en_paper":
                        yield {"type": "search", "query": part.args_as_dict().get("consulta", "")}
            # tras ejecutar herramientas, emitimos las fuentes nuevas
            if len(deps.traces) > seen_traces:
                seen_traces = len(deps.traces)
                yield {"type": "sources", "sources": [_public_source(s) for s in deps.sources.values()][:8]}

        output: AgentAnswer = run.result.output
        usage = run.usage() if callable(run.usage) else run.usage

    elapsed = (perf_counter() - t0) * 1000
    retrieval_ms = deps.total("embed_ms") + deps.total("search_ms") + deps.total("rerank_ms")
    inp, out = int(usage.input_tokens or 0), int(usage.output_tokens or 0)
    yield {"type": "final", "result": {
        "answer": output.answer,
        "answerable": output.answerable,
        "cited_pages": output.cited_pages,
        "sources": [_public_source(s) for s in deps.sources.values()][:8],
        "searches": deps.searches,
        "traces": [{"query": t.query, "mode": t.mode, "reranked": t.reranked,
                    "embed_ms": int(t.embed_ms), "embed_cache_hit": t.embed_cache_hit,
                    "search_ms": int(t.search_ms), "rerank_ms": int(t.rerank_ms),
                    "hits": len(t.hits)} for t in deps.traces],
        "input_tokens": inp, "output_tokens": out, "total_tokens": inp + out,
        "llm_requests": int(usage.requests or 0), "tool_calls": len(deps.traces),
        "retrieval_ms": int(retrieval_ms), "embed_ms": deps.total("embed_ms"),
        "search_ms": deps.total("search_ms"), "rerank_ms": deps.total("rerank_ms"),
        "llm_ms": int(max(elapsed - retrieval_ms, 0)), "ttft_ms": int(ttft) if ttft else None,
    }}


async def answer_question(question: str, history: list[dict]) -> dict:
    """Versión sin streaming (la usa POST /api/chat)."""
    final = None
    async for ev in stream_answer(question, history):
        if ev["type"] == "final":
            final = ev["result"]
    return final
