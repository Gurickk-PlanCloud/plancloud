"""FastAPI server for the PlanCloud search engine."""

from __future__ import annotations

import html
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import crawler, database, metasearch

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
ALLOWED_UPLOAD_EXTS = {".txt", ".md", ".markdown", ".html", ".htm", ".csv", ".json"}
MAX_UPLOAD_BYTES = 2_000_000


@asynccontextmanager
async def lifespan(_app: FastAPI):
    database.init_db(seed=True)
    yield


app = FastAPI(
    title="PlanCloud Search Engine API",
    version="1.0.0",
    description="Hybrid local FTS5 + PageRank + web crawler + live Wikipedia metasearch API.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class DocumentCreate(BaseModel):
    url: str = Field(..., min_length=3, max_length=500)
    title: str = Field(..., min_length=1, max_length=200)
    summary: str = Field(default="", max_length=500)
    body: str = Field(..., min_length=1, max_length=50_000)
    category: str = Field(default="notes")
    tags: str = Field(default="")
    image_url: str = Field(default="")
    published_at: str | None = Field(default=None)


class CrawlRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=500)
    max_pages: int = Field(default=5, ge=1, le=25)
    max_depth: int = Field(default=1, ge=0, le=2)
    same_domain_only: bool = Field(default=True)
    respect_robots: bool = Field(default=True)


@app.get("/api/health")
def health() -> dict[str, Any]:
    stats = database.get_stats()
    return {
        "status": "ok",
        "service": "PlanCloud",
        "version": "1.0.0",
        "documents": stats["total_documents"],
    }


@app.get("/api/search")
def search(
    q: str = Query(default="", max_length=300),
    category: str = Query(default="all"),
    sort: str = Query(default="relevance"),
    domain: str = Query(default=""),
    mode: str = Query(default="local"),  # local | hybrid | web
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=10, ge=1, le=50),
) -> dict[str, Any]:
    t0 = time.perf_counter()
    mode_low = mode.lower().strip()
    if mode_low not in ("local", "hybrid", "web"):
        mode_low = "local"

    local_res = database.search_index(
        raw_query=q,
        category=category,
        sort=sort,
        domain_filter=domain,
        page=page if mode_low == "local" else 1,
        per_page=per_page if mode_low == "local" else 50,
        log_query=True,
    )

    web_status = "disabled"
    web_message = ""
    web_results: list[dict[str, Any]] = []

    if mode_low in ("hybrid", "web") and q.strip() and local_res["active_category"] in ("all", "web"):
        meta = metasearch.search_wikipedia(q, limit=5 if mode_low == "hybrid" else 10)
        web_status = meta["status"]
        web_message = meta["message"]
        web_results = meta["results"]

    if mode_low == "web":
        merged = web_results
        total = len(merged)
        start = (page - 1) * per_page
        local_res["results"] = merged[start : start + per_page]
        local_res["total"] = total
        local_res["page"] = page
        local_res["per_page"] = per_page
        local_res["total_pages"] = max(1, (total + per_page - 1) // per_page) if total else 1
    elif mode_low == "hybrid":
        seen_urls = {r["url"] for r in local_res["results"]}
        extra_web = [w for w in web_results if w["url"] not in seen_urls]
        merged = list(local_res["results"]) + extra_web
        if sort == "newest":
            merged.sort(key=lambda d: (d["published_at"], d["score"]["total"]), reverse=True)
        elif sort == "title":
            merged.sort(key=lambda d: d["title"].lower())
        else:
            merged.sort(key=lambda d: d["score"]["total"], reverse=True)
        total = len(merged)
        start = (page - 1) * per_page
        local_res["results"] = merged[start : start + per_page]
        local_res["total"] = total
        local_res["page"] = page
        local_res["per_page"] = per_page
        local_res["total_pages"] = max(1, (total + per_page - 1) // per_page) if total else 1

    local_res["mode"] = mode_low
    local_res["web_status"] = web_status
    local_res["web_message"] = web_message
    local_res["duration_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    return local_res


@app.get("/api/suggest")
def suggest(q: str = Query(default="", max_length=120), limit: int = Query(default=8, ge=1, le=15)) -> dict[str, Any]:
    return {"query": q, "suggestions": database.suggest_queries(q, limit=limit)}


@app.get("/api/documents")
def list_docs(
    category: str = Query(default="all"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    docs, total = database.list_documents(category=category, limit=limit, offset=offset)
    return {"documents": docs, "total": total}


@app.get("/api/documents/{doc_id}")
def get_doc(doc_id: int) -> dict[str, Any]:
    doc = database.get_document_by_id(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


@app.post("/api/documents", status_code=201)
def create_doc(payload: DocumentCreate) -> dict[str, Any]:
    url = payload.url.strip()
    if not url.startswith(("http://", "https://", "note://", "local://")):
        slug = re.sub(r"[^a-z0-9-]+", "-", url.lower()).strip("-") or "untitled"
        url = f"note://workspace/{slug}"
    image_url = payload.image_url.strip()
    if image_url and not image_url.startswith(("http://", "https://", "/assets/")):
        raise HTTPException(status_code=400, detail="image_url must use http(s):// or /assets/")
    doc = database.upsert_document(
        url=url,
        title=payload.title,
        summary=payload.summary,
        body=payload.body,
        category=payload.category,
        tags=payload.tags,
        image_url=image_url,
        source="manual",
        published_at=payload.published_at,
    )
    database.recompute_pagerank()
    return {"document": doc, "status": "indexed"}


@app.delete("/api/documents/{doc_id}")
def remove_doc(doc_id: int) -> dict[str, Any]:
    deleted = database.delete_document(doc_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Document not found")
    return {"deleted": True, "id": doc_id}


@app.post("/api/upload", status_code=201)
async def upload_file(
    file: UploadFile = File(...),
    category: str = Form(default="notes"),
    tags: str = Form(default="uploaded"),
) -> dict[str, Any]:
    filename = Path(file.filename or "document.txt").name
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_UPLOAD_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_UPLOAD_EXTS))}",
        )
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 2 MB limit")
    text = raw.decode("utf-8", errors="ignore").strip()
    if not text:
        raise HTTPException(status_code=400, detail="File is empty")

    title = Path(filename).stem.replace("-", " ").replace("_", " ").strip().title() or filename
    if ext in (".html", ".htm"):
        extractor = crawler._PageExtractor(f"local://uploads/{filename}")
        extractor.feed(text)
        title = " ".join(extractor.title_parts).strip() or title
        body = " ".join(extractor.text_parts).strip() or re.sub(r"<[^>]+>", " ", text)
    elif ext in (".md", ".markdown"):
        m = re.match(r"^#\s+(.+)$", text, re.MULTILINE)
        if m:
            title = m.group(1).strip()
        body = re.sub(r"[#*_`>~-]+", " ", text)
        body = re.sub(r"\s+", " ", body).strip()
    else:
        body = re.sub(r"\s+", " ", text).strip()

    slug = re.sub(r"[^a-z0-9._-]+", "-", filename.lower()).strip("-")
    doc = database.upsert_document(
        url=f"local://uploads/{slug}",
        title=title[:180],
        summary=html.unescape(body[:210]),
        body=body[:50_000],
        category=category if category in ("web", "docs", "news", "images", "notes") else "notes",
        tags=tags or "uploaded",
        source="upload",
    )
    return {"document": doc, "status": "indexed"}


@app.post("/api/crawl")
def run_crawl(payload: CrawlRequest) -> dict[str, Any]:
    url = payload.url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    result = crawler.crawl_seed(
        seed_url=url,
        max_pages=payload.max_pages,
        max_depth=payload.max_depth,
        same_domain_only=payload.same_domain_only,
        respect_robots=payload.respect_robots,
    )
    return result


@app.get("/api/crawl/jobs")
def crawl_jobs() -> dict[str, Any]:
    return {"jobs": database.list_crawl_jobs(limit=20)}


@app.post("/api/pagerank")
def run_pagerank() -> dict[str, Any]:
    info = database.recompute_pagerank()
    return {"status": "recomputed", **info}


@app.get("/api/stats")
def stats() -> dict[str, Any]:
    return database.get_stats()


# Mount static frontend assets
assets_dir = FRONTEND_DIR / "assets"
if assets_dir.exists():
    app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")


@app.get("/")
def serve_index():
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.exists():
        return JSONResponse({"service": "PlanCloud", "message": "Frontend not built yet."})
    return FileResponse(str(index_file))


@app.get("/{path:path}")
def serve_static(path: str):
    target = (FRONTEND_DIR / path).resolve()
    try:
        target.relative_to(FRONTEND_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=403, detail="Forbidden")
    if target.is_file():
        return FileResponse(str(target))
    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    raise HTTPException(status_code=404, detail="Not found")
