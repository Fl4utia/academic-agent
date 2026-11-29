"""Ingesta del paper: Docling -> chunks + figuras descritas por Qwen2.5-VL -> embeddings -> OpenSearch.

Uso (dentro del contenedor `ingest`):
    python -m app.ingest /data/papers/mi_survey.pdf --recreate
"""
import argparse
import base64
import io
import json
import logging
import os
import re
from pathlib import Path

import httpx
import psycopg
import redis
from opensearchpy import OpenSearch
from opensearchpy.helpers import bulk

from .config import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ingest")

PROCESSED = Path(settings.data_dir) / "processed"
FIGURES = PROCESSED / "figures"

FIGURE_PROMPT = (
    "You are describing a figure from a scientific survey paper so it can be retrieved by a "
    "search engine. Describe precisely what the figure shows: type of chart/diagram, axes, "
    "components, labels, numbers, trends and the main takeaway. Transcribe any visible text. "
    "Be factual and concise (max 200 words)."
)


# ------------------------------------------------------------------ Docling
def convert(pdf: Path):
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    opts = PdfPipelineOptions()
    opts.do_table_structure = True
    opts.generate_picture_images = True
    opts.images_scale = 2.0
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
    log.info("Convirtiendo %s con Docling (la primera vez descarga modelos de Hugging Face)...", pdf.name)
    return converter.convert(str(pdf)).document


def make_chunker():
    from docling.chunking import HybridChunker
    try:  # API nueva de docling-core
        from docling_core.transforms.chunker.tokenizer.huggingface import HuggingFaceTokenizer
        from transformers import AutoTokenizer
        tok = HuggingFaceTokenizer(
            tokenizer=AutoTokenizer.from_pretrained(settings.embed_model, trust_remote_code=True),
            max_tokens=settings.chunk_max_tokens,
        )
        return HybridChunker(tokenizer=tok, merge_peers=True)
    except Exception as exc:
        log.warning("Tokenizer del modelo de embeddings no disponible (%s); uso el default.", exc)
        return HybridChunker(max_tokens=settings.chunk_max_tokens, merge_peers=True)


def text_chunks(doc, doc_name: str) -> list[dict]:
    """Chunking jerárquico: HybridChunker respeta secciones y guarda encabezados y páginas.

    Las tablas se indexan aparte (ver table_chunks) para conservar su caption y estructura,
    así que aquí se omiten los chunks que solo contienen tablas.
    """
    chunker = make_chunker()
    out = []
    for i, ch in enumerate(chunker.chunk(dl_doc=doc)):
        labels = {str(getattr(it, "label", "")).lower() for it in ch.meta.doc_items}
        if labels and all("table" in l for l in labels):
            continue
        pages = sorted({p.page_no for it in ch.meta.doc_items for p in (it.prov or [])})
        headings = ch.meta.headings or []
        out.append({
            "chunk_id": f"{doc_name}-t{i}",
            "doc": doc_name,
            "type": "text",
            "text": chunker.contextualize(chunk=ch),
            "headings": " > ".join(headings),
            "section": headings[0] if headings else "",
            "caption": "",
            "page": pages[0] if pages else None,
            "pages": pages,
            "image_path": None,
        })
    return out


def table_chunks(doc, doc_name: str) -> list[dict]:
    """Cada tabla como un chunk: caption + tabla en Markdown (Docling TableFormer)."""
    out = []
    for i, tbl in enumerate(doc.tables):
        page = tbl.prov[0].page_no if tbl.prov else None
        caption = tbl.caption_text(doc) or ""
        try:
            md = tbl.export_to_markdown(doc=doc)
        except TypeError:
            md = tbl.export_to_markdown()
        out.append({
            "chunk_id": f"{doc_name}-tab{i}",
            "doc": doc_name,
            "type": "table",
            "text": f"[Tabla, página {page}]\nCaption: {caption}\n{md}",
            "headings": caption,
            "section": "",
            "caption": caption,
            "page": page,
            "pages": [page] if page else [],
            "image_path": None,
        })
    return out


def describe_image(client: httpx.Client, img) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    resp = client.post(f"{settings.vlm_base_url}/chat/completions", json={
        "model": settings.vlm_model,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            {"type": "text", "text": FIGURE_PROMPT},
        ]}],
        "max_tokens": 400, "temperature": 0.1,
    })
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"].strip()


def figure_chunks(doc, doc_name: str, client: httpx.Client, use_vlm: bool) -> list[dict]:
    FIGURES.mkdir(parents=True, exist_ok=True)
    out = []
    for i, pic in enumerate(doc.pictures):
        img = pic.get_image(doc)
        if img is None or img.width < 120 or img.height < 120:  # descarta íconos/logos
            continue
        page = pic.prov[0].page_no if pic.prov else None
        caption = pic.caption_text(doc) or ""
        fname = f"{doc_name}-fig{i}.png"
        img.save(FIGURES / fname)
        description = ""
        if use_vlm:
            try:
                description = describe_image(client, img)
                log.info("Figura %s (p. %s) descrita", i, page)
            except Exception as exc:
                log.warning("No pude describir figura %s: %s", i, exc)
        if not caption and not description:
            continue
        out.append({
            "chunk_id": f"{doc_name}-f{i}",
            "doc": doc_name,
            "type": "figure",
            "text": f"[Figura, página {page}]\nCaption: {caption}\nDescripción: {description}".strip(),
            "headings": caption,
            "section": "",
            "caption": caption,
            "page": page,
            "pages": [page] if page else [],
            "image_path": fname,
        })
    return out


# ------------------------------------------------------------- Embeddings
def embed_texts(client: httpx.Client, texts: list[str]) -> list[list[float]]:
    vecs = []
    bs = settings.embed_batch_size
    for i in range(0, len(texts), bs):
        batch = [settings.embed_doc_prefix + t for t in texts[i:i + bs]]
        resp = client.post(f"{settings.embed_base_url}/embeddings",
                           json={"model": settings.embed_model, "input": batch})
        resp.raise_for_status()
        data = sorted(resp.json()["data"], key=lambda d: d["index"])
        vecs.extend(d["embedding"] for d in data)
        log.info("Embeddings %d/%d", min(i + bs, len(texts)), len(texts))
    return vecs


# ------------------------------------------------------------- OpenSearch
def ensure_index(os_client: OpenSearch, dim: int, recreate: bool):
    idx = settings.opensearch_index
    if recreate and os_client.indices.exists(index=idx):
        os_client.indices.delete(index=idx)
        log.info("Índice %s eliminado", idx)
    if os_client.indices.exists(index=idx):
        return
    os_client.indices.create(index=idx, body={
        "settings": {"index": {"knn": True, "number_of_shards": 1, "number_of_replicas": 0}},
        "mappings": {"properties": {
            "chunk_id": {"type": "keyword"},
            "doc": {"type": "keyword"},
            "type": {"type": "keyword"},
            "text": {"type": "text", "analyzer": settings.text_analyzer},
            "headings": {"type": "text", "analyzer": settings.text_analyzer},
            "section": {"type": "keyword"},
            "caption": {"type": "text", "analyzer": settings.text_analyzer},
            "page": {"type": "integer"},
            "pages": {"type": "integer"},
            "image_path": {"type": "keyword"},
            "embedding": {"type": "knn_vector", "dimension": dim,
                          "method": {"name": "hnsw", "space_type": "cosinesimil", "engine": "lucene"}},
        }},
    })
    log.info("Índice %s creado (dim=%d)", idx, dim)


def save_document(meta: dict):
    with psycopg.connect(settings.postgres_dsn) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS documents (
                id SERIAL PRIMARY KEY, filename TEXT UNIQUE NOT NULL, title TEXT, pages INT,
                chunks INT, figures INT, tables INT, ingested_at TIMESTAMPTZ DEFAULT now())
        """)
        conn.execute("""
            INSERT INTO documents (filename, title, pages, chunks, figures, tables)
            VALUES (%(filename)s, %(title)s, %(pages)s, %(chunks)s, %(figures)s, %(tables)s)
            ON CONFLICT (filename) DO UPDATE SET title = EXCLUDED.title, pages = EXCLUDED.pages,
                chunks = EXCLUDED.chunks, figures = EXCLUDED.figures, tables = EXCLUDED.tables,
                ingested_at = now()
        """, meta)


def clear_answer_cache():
    r = redis.from_url(settings.redis_url)
    n = 0
    for key in r.scan_iter("answer:*"):
        r.delete(key)
        n += 1
    log.info("Caché de respuestas invalidada (%d claves)", n)


# ------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Ingesta de papers a OpenSearch")
    ap.add_argument("pdfs", nargs="+", type=Path)
    ap.add_argument("--recreate", action="store_true", help="borra y recrea el índice")
    ap.add_argument("--no-vlm", action="store_true", help="no describir figuras con Qwen2.5-VL")
    ap.add_argument("--if-empty", action="store_true",
                    help="no hace nada si el índice ya tiene documentos (para `docker compose up`)")
    args = ap.parse_args()

    os_client = OpenSearch(hosts=[settings.opensearch_url], use_ssl=False, verify_certs=False)
    if args.if_empty and os_client.indices.exists(index=settings.opensearch_index) \
            and os_client.count(index=settings.opensearch_index)["count"] > 0:
        log.info("El índice %s ya tiene datos; omito la ingesta.", settings.opensearch_index)
        return
    pdfs = []
    for p in args.pdfs:
        pdfs.extend(sorted(p.glob("*.pdf")) if p.is_dir() else [p])
    if not pdfs:
        raise SystemExit("No encontré PDFs para ingerir.")
    client = httpx.Client(timeout=300)
    PROCESSED.mkdir(parents=True, exist_ok=True)
    first = True

    for pdf in pdfs:
        doc_name = re.sub(r"[^a-zA-Z0-9_-]", "_", pdf.stem)[:60]
        doc = convert(pdf)
        (PROCESSED / f"{doc_name}.md").write_text(doc.export_to_markdown(), encoding="utf-8")

        chunks = text_chunks(doc, doc_name)
        tables = table_chunks(doc, doc_name)
        figs = figure_chunks(doc, doc_name, client, use_vlm=not args.no_vlm)
        all_chunks = chunks + tables + figs
        log.info("%s: %d chunks de texto, %d tablas, %d figuras", pdf.name, len(chunks), len(tables), len(figs))

        vecs = embed_texts(client, [c["text"] for c in all_chunks])
        ensure_index(os_client, len(vecs[0]), recreate=args.recreate and first)
        first = False

        actions = [{"_index": settings.opensearch_index, "_id": c["chunk_id"], **c, "embedding": v}
                   for c, v in zip(all_chunks, vecs)]
        ok, _ = bulk(os_client, actions, refresh=True)
        log.info("Indexados %d documentos en OpenSearch", ok)

        (PROCESSED / f"{doc_name}.chunks.json").write_text(
            json.dumps(all_chunks, ensure_ascii=False, indent=1), encoding="utf-8")
        save_document({
            "filename": pdf.name, "title": doc_name,
            "pages": len(doc.pages) if hasattr(doc, "pages") else None,
            "chunks": len(all_chunks), "figures": len(figs), "tables": len(tables),
        })

    clear_answer_cache()
    log.info("Listo ✅")


if __name__ == "__main__":
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    main()
