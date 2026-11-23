"""Agente académico construido con Pydantic AI.

El LLM (Nemotron-3-Nano en Ollama) decide cuándo y cómo llamar a la herramienta
`buscar_en_paper`, que hace búsqueda híbrida en OpenSearch. Las fuentes recuperadas
se acumulan en `Deps` para devolverlas a la UI y guardarlas en PostgreSQL.
"""
from dataclasses import dataclass, field
from time import perf_counter

from pydantic_ai import Agent, RunContext
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from .config import settings
from .retrieval import hybrid_search

INSTRUCTIONS = """\
Eres "Academic Agent", un asistente experto que responde preguntas sobre un artículo
científico tipo survey.

En cada mensaje recibirás la pregunta del usuario seguida de fragmentos relevantes del
paper extraídos automáticamente. Tu tarea es sintetizar una respuesta basándote
ÚNICAMENTE en esos fragmentos.

Reglas:
1. Responde SOLO con información de los fragmentos proporcionados. Si la información
   no aparece en ellos, di claramente que el artículo no lo menciona.
2. Cita la página de cada afirmación con el formato [p. N]. Si viene de una figura o
   tabla, indícalo (por ejemplo: "según la Figura 3 [p. 7]").
3. Responde en el mismo idioma en que te preguntan, de forma clara y estructurada.
4. No inventes datos, cifras ni autores.
"""


@dataclass
class Deps:
    sources: dict[str, dict] = field(default_factory=dict)
    retrieval_ms: float = 0.0
    searches: list[str] = field(default_factory=list)


model = OpenAIChatModel(
    settings.llm_model,
    provider=OpenAIProvider(base_url=f"{settings.ollama_base_url}/v1", api_key="ollama"),
)

agent = Agent(
    model,
    deps_type=Deps,
    instructions=INSTRUCTIONS,
    retries=2,
    model_settings={"temperature": settings.llm_temperature},
)


@agent.tool
async def buscar_en_paper(ctx: RunContext[Deps], consulta: str) -> str:
    """Busca fragmentos relevantes del artículo (texto, tablas y descripciones de figuras).

    Args:
        consulta: consulta de búsqueda específica, idealmente con términos técnicos del tema.
    """
    t0 = perf_counter()
    hits = await hybrid_search(consulta)
    ctx.deps.retrieval_ms += (perf_counter() - t0) * 1000
    ctx.deps.searches.append(consulta)

    if not hits:
        return "No se encontraron fragmentos relevantes."
    blocks = []
    for i, h in enumerate(hits, 1):
        ctx.deps.sources.setdefault(h["chunk_id"], h)
        label = {"figure": "Figura", "table": "Tabla"}.get(h.get("type"), "Texto")
        blocks.append(
            f"[Fragmento {i} | p. {h.get('page')} | {label} | {h.get('headings') or '-'}]\n{h['text']}"
        )
    return "\n\n".join(blocks)


def _history_to_messages(history: list[dict]):
    msgs = []
    for turn in history:
        msgs.append(ModelRequest(parts=[UserPromptPart(content=turn["q"])]))
        msgs.append(ModelResponse(parts=[TextPart(content=turn["a"])]))
    return msgs


def _usage_dict(usage) -> dict:
    inp = getattr(usage, "input_tokens", None) or getattr(usage, "request_tokens", 0) or 0
    out = getattr(usage, "output_tokens", None) or getattr(usage, "response_tokens", 0) or 0
    return {
        "input_tokens": int(inp),
        "output_tokens": int(out),
        "total_tokens": int(inp + out),
        "llm_requests": int(getattr(usage, "requests", 0) or 0),
        "tool_calls": int(getattr(usage, "tool_calls", 0) or 0),
    }


async def answer_question(question: str, history: list[dict]) -> dict:
    deps = Deps()

    # Retrieve-then-read: siempre buscamos primero en código,
    # así el modelo pequeño solo necesita sintetizar.
    t0 = perf_counter()
    hits = await hybrid_search(question)
    deps.retrieval_ms = (perf_counter() - t0) * 1000
    deps.searches.append(question)

    if hits:
        for h in hits:
            deps.sources.setdefault(h["chunk_id"], h)
        blocks = []
        for i, h in enumerate(hits, 1):
            label = {"figure": "Figura", "table": "Tabla"}.get(h.get("type"), "Texto")
            blocks.append(
                f"[Fragmento {i} | p. {h.get('page')} | {label} | {h.get('headings') or '-'}]\n{h['text']}"
            )
        context = "\n\n".join(blocks)
        prompt = f"Pregunta: {question}\n\nFragmentos del paper:\n{context}"
    else:
        prompt = f"Pregunta: {question}\n\n(No se encontraron fragmentos relevantes en el paper.)"

    result = await agent.run(prompt, deps=deps, message_history=_history_to_messages(history))
    sources = [
        {k: s.get(k) for k in ("chunk_id", "page", "type", "headings", "caption", "image_path", "score")}
        | {"text": s["text"][:600]}
        for s in list(deps.sources.values())[:8]
    ]
    usage = _usage_dict(result.usage())
    if not usage["tool_calls"]:
        usage["tool_calls"] = len(deps.searches)
    return {
        "answer": result.output,
        "sources": sources,
        "searches": deps.searches,
        "retrieval_ms": int(deps.retrieval_ms),
        **usage,
    }
