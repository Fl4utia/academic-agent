"""Configuración central leída de variables de entorno (.env)."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Infraestructura
    postgres_dsn: str = "postgresql://agent:agent@postgres:5432/agent"
    redis_url: str = "redis://redis:6379/0"
    opensearch_url: str = "http://opensearch:9200"
    opensearch_index: str = "paper_chunks"
    text_analyzer: str = "english"  # usa "spanish" si tu paper está en español

    # LLM de respuesta (Ollama, API compatible con OpenAI)
    ollama_base_url: str = "http://ollama:11434"
    llm_model: str = "qwen3:8b"
    llm_temperature: float = 0.2
    # "none" desactiva el modo <think> de qwen3 (más rápido). Vacío = no se envía.
    llm_reasoning_effort: str = "none"

    # LLM juez para la evaluación automática (distinto al que responde)
    judge_model: str = "qwen2.5:7b"

    # Embeddings (vLLM)
    embed_base_url: str = "http://vllm-embed:8000/v1"
    embed_model: str = "nvidia/Nemotron-3-Embed-1B-BF16"
    embed_query_prefix: str = "query: "    # lo pide la model card de Nemotron-3-Embed
    embed_doc_prefix: str = "passage: "
    embed_batch_size: int = 16

    # Modelo visión-lenguaje para describir figuras (solo en ingesta)
    vlm_base_url: str = "http://vllm-vlm:8000/v1"
    vlm_model: str = "Qwen/Qwen2.5-VL-7B-Instruct"

    # Reranker (vLLM)
    rerank_enabled: bool = False
    rerank_base_url: str = "http://vllm-rerank:8000"
    rerank_model: str = "nvidia/llama-nemotron-rerank-1b-v2"
    rerank_candidates: int = 10    # cuántos candidatos de la fusión RRF se reordenan
    rerank_max_chars: int = 800    # se trunca cada candidato (~200 tokens) para acotar latencia en CPU

    # Recuperación / agente
    retrieval_mode: str = "hybrid"  # bm25 | knn | hybrid
    top_k: int = 6
    candidates_k: int = 20
    history_turns: int = 6
    chunk_max_tokens: int = 512

    # Caché
    cache_ttl_seconds: int = 86400

    # Seguridad / rutas
    admin_token: str = "cambia-esto"
    data_dir: str = "/data"


settings = Settings()
