"""SQLite FTS5 search index, query parser, PageRank, and curated seed data for PlanCloud."""

from __future__ import annotations

import difflib
import html
import json
import math
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "plancloud.db"

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "he", "in", "is", "it", "its", "of", "on", "that", "the", "to", "was",
    "were", "will", "with", "this", "what", "how", "why", "who", "when",
}

CATEGORIES = ("all", "web", "docs", "news", "images", "notes")


def get_db_path() -> Path:
    return Path(os.environ.get("PLANCLOUD_DB", str(DEFAULT_DB_PATH)))


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def extract_domain(url: str) -> str:
    if url.startswith("note://") or url.startswith("local://"):
        return "workspace.local"
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host or "plancloud.local"


@contextmanager
def get_conn():
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(seed: bool = True) -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT UNIQUE NOT NULL,
                domain TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                body TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'web',
                tags TEXT NOT NULL DEFAULT '',
                image_url TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'seed',
                pagerank REAL NOT NULL DEFAULT 0.15,
                word_count INTEGER NOT NULL DEFAULT 0,
                published_at TEXT NOT NULL,
                crawled_at TEXT NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
                title,
                summary,
                body,
                tags,
                domain,
                content='documents',
                content_rowid='id',
                tokenize='porter unicode61'
            );

            CREATE TRIGGER IF NOT EXISTS documents_ai AFTER INSERT ON documents BEGIN
                INSERT INTO documents_fts(rowid, title, summary, body, tags, domain)
                VALUES (new.id, new.title, new.summary, new.body, new.tags, new.domain);
            END;

            CREATE TRIGGER IF NOT EXISTS documents_ad AFTER DELETE ON documents BEGIN
                INSERT INTO documents_fts(documents_fts, rowid, title, summary, body, tags, domain)
                VALUES ('delete', old.id, old.title, old.summary, old.body, old.tags, old.domain);
            END;

            CREATE TRIGGER IF NOT EXISTS documents_au AFTER UPDATE ON documents BEGIN
                INSERT INTO documents_fts(documents_fts, rowid, title, summary, body, tags, domain)
                VALUES ('delete', old.id, old.title, old.summary, old.body, old.tags, old.domain);
                INSERT INTO documents_fts(rowid, title, summary, body, tags, domain)
                VALUES (new.id, new.title, new.summary, new.body, new.tags, new.domain);
            END;

            CREATE TABLE IF NOT EXISTS links (
                source_url TEXT NOT NULL,
                target_url TEXT NOT NULL,
                PRIMARY KEY (source_url, target_url)
            );

            CREATE TABLE IF NOT EXISTS crawl_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                seed_url TEXT NOT NULL,
                max_pages INTEGER NOT NULL DEFAULT 5,
                max_depth INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'completed',
                pages_indexed INTEGER NOT NULL DEFAULT 0,
                pages_failed INTEGER NOT NULL DEFAULT 0,
                log TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                finished_at TEXT
            );

            CREATE TABLE IF NOT EXISTS query_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'all',
                result_count INTEGER NOT NULL DEFAULT 0,
                duration_ms REAL NOT NULL DEFAULT 0.0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS knowledge_entities (
                slug TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                subtitle TEXT NOT NULL,
                description TEXT NOT NULL,
                category TEXT NOT NULL,
                url TEXT NOT NULL DEFAULT '',
                image_url TEXT NOT NULL DEFAULT '',
                triggers TEXT NOT NULL DEFAULT '[]',
                facts TEXT NOT NULL DEFAULT '[]',
                related_queries TEXT NOT NULL DEFAULT '[]'
            );

            CREATE INDEX IF NOT EXISTS idx_docs_category ON documents(category);
            CREATE INDEX IF NOT EXISTS idx_docs_domain ON documents(domain);
            CREATE INDEX IF NOT EXISTS idx_docs_published ON documents(published_at);
            CREATE INDEX IF NOT EXISTS idx_query_logs_created ON query_logs(created_at);
            """
        )
        if seed:
            count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            if count == 0:
                _seed_database(conn)


def _seed_database(conn: sqlite3.Connection) -> None:
    now = utc_now_iso()
    for doc in SEED_DOCUMENTS:
        domain = extract_domain(doc["url"])
        wc = len(doc["body"].split())
        conn.execute(
            """
            INSERT OR IGNORE INTO documents
            (url, domain, title, summary, body, category, tags, image_url, source, pagerank, word_count, published_at, crawled_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'seed', 0.15, ?, ?, ?)
            """,
            (
                doc["url"],
                domain,
                doc["title"],
                doc["summary"],
                doc["body"],
                doc["category"],
                doc["tags"],
                doc.get("image_url", ""),
                wc,
                doc["published_at"],
                now,
            ),
        )
    for src, dst in SEED_LINKS:
        conn.execute(
            "INSERT OR IGNORE INTO links (source_url, target_url) VALUES (?, ?)",
            (src, dst),
        )
    for ent in SEED_ENTITIES:
        conn.execute(
            """
            INSERT OR REPLACE INTO knowledge_entities
            (slug, title, subtitle, description, category, url, image_url, triggers, facts, related_queries)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ent["slug"],
                ent["title"],
                ent["subtitle"],
                ent["description"],
                ent["category"],
                ent["url"],
                ent.get("image_url", ""),
                json.dumps(ent["triggers"]),
                json.dumps(ent["facts"]),
                json.dumps(ent["related_queries"]),
            ),
        )
    recompute_pagerank(conn)


def upsert_document(
    url: str,
    title: str,
    summary: str,
    body: str,
    category: str = "web",
    tags: str = "",
    image_url: str = "",
    source: str = "manual",
    published_at: str | None = None,
    outbound_links: list[str] | None = None,
) -> dict[str, Any]:
    clean_url = url.strip()
    clean_title = title.strip() or clean_url
    clean_body = body.strip()
    clean_summary = summary.strip() or _auto_summary(clean_body)
    clean_cat = category.lower().strip()
    if clean_cat not in ("web", "docs", "news", "images", "notes"):
        clean_cat = "web"
    clean_tags = ", ".join(
        dict.fromkeys(t.strip().lower() for t in tags.split(",") if t.strip())
    )
    domain = extract_domain(clean_url)
    pub = (published_at or utc_now_iso()[:10]).strip()[:10]
    now = utc_now_iso()
    wc = len(clean_body.split())

    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM documents WHERE url = ?", (clean_url,)
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE documents
                SET domain=?, title=?, summary=?, body=?, category=?, tags=?,
                    image_url=?, source=?, word_count=?, published_at=?, crawled_at=?
                WHERE id=?
                """,
                (
                    domain, clean_title, clean_summary, clean_body, clean_cat,
                    clean_tags, image_url.strip(), source, wc, pub, now, existing["id"],
                ),
            )
            doc_id = existing["id"]
        else:
            cur = conn.execute(
                """
                INSERT INTO documents
                (url, domain, title, summary, body, category, tags, image_url, source, pagerank, word_count, published_at, crawled_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0.15, ?, ?, ?)
                """,
                (
                    clean_url, domain, clean_title, clean_summary, clean_body,
                    clean_cat, clean_tags, image_url.strip(), source, wc, pub, now,
                ),
            )
            doc_id = cur.lastrowid

        if outbound_links:
            conn.execute("DELETE FROM links WHERE source_url = ?", (clean_url,))
            for target in dict.fromkeys(outbound_links[:80]):
                if target != clean_url:
                    conn.execute(
                        "INSERT OR IGNORE INTO links (source_url, target_url) VALUES (?, ?)",
                        (clean_url, target),
                    )
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return _row_to_doc(row)


def delete_document(doc_id: int) -> bool:
    with get_conn() as conn:
        row = conn.execute("SELECT url FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM links WHERE source_url = ? OR target_url = ?", (row["url"], row["url"]))
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        return True


def list_documents(category: str = "all", limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    with get_conn() as conn:
        if category and category != "all":
            total = conn.execute("SELECT COUNT(*) FROM documents WHERE category = ?", (category,)).fetchone()[0]
            rows = conn.execute(
                "SELECT * FROM documents WHERE category = ? ORDER BY pagerank DESC, crawled_at DESC LIMIT ? OFFSET ?",
                (category, limit, offset),
            ).fetchall()
        else:
            total = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
            rows = conn.execute(
                "SELECT * FROM documents ORDER BY pagerank DESC, crawled_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [_row_to_doc(r) for r in rows], total


def get_document_by_id(doc_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return _row_to_doc(row) if row else None


def recompute_pagerank(conn: sqlite3.Connection | None = None, damping: float = 0.85, iterations: int = 25) -> dict[str, Any]:
    """Iterative PageRank over the internal links graph."""
    def _run(c: sqlite3.Connection) -> dict[str, Any]:
        docs = c.execute("SELECT id, url FROM documents").fetchall()
        if not docs:
            return {"nodes": 0, "edges": 0, "iterations": 0}
        urls = [d["url"] for d in docs]
        url_set = set(urls)
        n = len(urls)
        edges = c.execute("SELECT source_url, target_url FROM links").fetchall()
        outgoing: dict[str, list[str]] = {u: [] for u in urls}
        incoming: dict[str, list[str]] = {u: [] for u in urls}
        edge_count = 0
        for e in edges:
            src, dst = e["source_url"], e["target_url"]
            if src in url_set and dst in url_set and src != dst:
                outgoing[src].append(dst)
                incoming[dst].append(src)
                edge_count += 1

        ranks = {u: 1.0 / n for u in urls}
        for _ in range(iterations):
            dangling_mass = sum(ranks[u] for u in urls if not outgoing[u])
            new_ranks = {}
            base = (1.0 - damping) / n + damping * (dangling_mass / n)
            for u in urls:
                in_sum = sum(ranks[src] / len(outgoing[src]) for src in incoming[u])
                new_ranks[u] = base + damping * in_sum
            ranks = new_ranks

        # Normalize to intuitive 0.10 - 1.00 authority scale
        max_r = max(ranks.values()) or 1.0
        for u, r in ranks.items():
            norm_score = round(0.15 + 0.85 * (r / max_r), 4)
            c.execute("UPDATE documents SET pagerank = ? WHERE url = ?", (norm_score, u))
        return {"nodes": n, "edges": edge_count, "iterations": iterations}

    if conn is not None:
        return _run(conn)
    with get_conn() as c:
        return _run(c)


def parse_query(raw_query: str) -> dict[str, Any]:
    """Parse search operators: phrases, -exclude, site:, type:/in:, tag:, after:."""
    text = raw_query.strip()
    phrases: list[str] = []
    excludes: list[str] = []
    sites: list[str] = []
    tags: list[str] = []
    doc_type: str | None = None
    after_date: str | None = None

    def _pull_phrase(match: re.Match[str]) -> str:
        p = match.group(1).strip()
        if p:
            phrases.append(p)
        return " "

    remainder = re.sub(r'"([^"]+)"', _pull_phrase, text)
    terms: list[str] = []
    for tok in remainder.split():
        low = tok.lower()
        if low.startswith("site:") and len(tok) > 5:
            sites.append(low[5:].strip())
        elif (low.startswith("type:") or low.startswith("in:")) and ":" in low:
            val = low.split(":", 1)[1].strip()
            if val in ("web", "docs", "news", "images", "notes", "all"):
                doc_type = val
        elif low.startswith("tag:") and len(tok) > 4:
            tags.append(low[4:].strip())
        elif low.startswith("after:") and len(tok) > 6:
            after_date = low[6:].strip()
        elif tok.startswith("-") and len(tok) > 1:
            clean = re.sub(r"[^\w]", "", tok[1:])
            if clean:
                excludes.append(clean.lower())
        else:
            clean = re.sub(r"[^\w'-]", "", tok)
            if clean:
                terms.append(clean)

    return {
        "raw": raw_query,
        "terms": terms,
        "phrases": phrases,
        "excludes": excludes,
        "sites": sites,
        "tags": tags,
        "type": doc_type,
        "after": after_date,
    }


def _build_fts_match(parsed: dict[str, Any]) -> str:
    parts: list[str] = []
    for p in parsed["phrases"]:
        safe = p.replace('"', " ").strip()
        if safe:
            parts.append(f'"{safe}"')
    for t in parsed["terms"]:
        safe = re.sub(r"[^\w]", "", t)
        if not safe:
            continue
        # Use prefix match for words >= 3 chars for snappier search
        if len(safe) >= 3:
            parts.append(f'"{safe}"*')
        else:
            parts.append(f'"{safe}"')
    if not parts:
        return ""
    match_expr = " AND ".join(parts)
    for ex in parsed["excludes"]:
        safe_ex = re.sub(r"[^\w]", "", ex)
        if safe_ex:
            match_expr += f' NOT "{safe_ex}"'
    return match_expr


def _freshness_score(published_at: str) -> float:
    try:
        dt = datetime.strptime(published_at[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        days = max(0, (datetime.now(timezone.utc) - dt).days)
        return round(math.exp(-days / 365.0), 4)
    except Exception:
        return 0.4


def _auto_summary(text: str, max_len: int = 210) -> str:
    collapsed = re.sub(r"\s+", " ", text).strip()
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1].rsplit(" ", 1)[0] + "…"


def make_snippet(text: str, highlight_terms: list[str], max_len: int = 210) -> str:
    """Create a keyword-centered, HTML-safe snippet with <mark> highlights."""
    clean_text = re.sub(r"\s+", " ", text).strip()
    if not clean_text:
        return ""
    if not highlight_terms:
        escaped = html.escape(clean_text[:max_len])
        return escaped + ("…" if len(clean_text) > max_len else "")

    low = clean_text.lower()
    best_pos = -1
    for term in highlight_terms:
        idx = low.find(term.lower())
        if idx != -1 and (best_pos == -1 or idx < best_pos):
            best_pos = idx

    if best_pos == -1:
        start = 0
    else:
        start = max(0, best_pos - 60)
        if start > 0:
            sp = clean_text.find(" ", start)
            if sp != -1 and sp < best_pos:
                start = sp + 1

    window = clean_text[start : start + max_len]
    if start + max_len < len(clean_text):
        last_sp = window.rfind(" ")
        if last_sp > max_len // 2:
            window = window[:last_sp]
    prefix = "…" if start > 0 else ""
    suffix = "…" if start + len(window) < len(clean_text) else ""

    escaped = html.escape(window)
    ordered = sorted(set(t for t in highlight_terms if len(t) >= 2), key=len, reverse=True)
    if ordered:
        pattern = re.compile(
            "(" + "|".join(re.escape(html.escape(t)) for t in ordered) + ")",
            re.IGNORECASE,
        )
        escaped = pattern.sub(r"<mark>\1</mark>", escaped)
    return f"{prefix}{escaped}{suffix}"


def _row_to_doc(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "url": row["url"],
        "domain": row["domain"],
        "title": row["title"],
        "summary": row["summary"],
        "body": row["body"],
        "category": row["category"],
        "tags": [t.strip() for t in (row["tags"] or "").split(",") if t.strip()],
        "image_url": row["image_url"] or "",
        "source": row["source"],
        "pagerank": round(float(row["pagerank"]), 4),
        "word_count": int(row["word_count"]),
        "published_at": row["published_at"],
        "crawled_at": row["crawled_at"],
    }


def _find_suggestion(conn: sqlite3.Connection, terms: list[str]) -> str | None:
    if not terms:
        return None
    vocab: set[str] = set()
    rows = conn.execute("SELECT title, tags FROM documents").fetchall()
    for r in rows:
        for w in re.findall(r"[a-zA-Z]{3,}", f"{r['title']} {r['tags']}"):
            vocab.add(w.lower())
    ent_rows = conn.execute("SELECT title, triggers FROM knowledge_entities").fetchall()
    for e in ent_rows:
        for w in re.findall(r"[a-zA-Z]{3,}", e["title"]):
            vocab.add(w.lower())
        try:
            for tr in json.loads(e["triggers"]):
                for w in re.findall(r"[a-zA-Z]{3,}", tr):
                    vocab.add(w.lower())
        except Exception:
            pass

    corrected: list[str] = []
    changed = False
    for t in terms:
        low = t.lower()
        if low in vocab or len(low) < 3:
            corrected.append(t)
            continue
        matches = difflib.get_close_matches(low, vocab, n=1, cutoff=0.72)
        if matches and matches[0] != low:
            corrected.append(matches[0])
            changed = True
        else:
            corrected.append(t)
    return " ".join(corrected) if changed else None


def find_knowledge_entity(raw_query: str) -> dict[str, Any] | None:
    q = raw_query.strip().lower()
    if not q:
        return None
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM knowledge_entities").fetchall()
        for r in rows:
            triggers = json.loads(r["triggers"] or "[]")
            title_low = r["title"].lower()
            if q == title_low or q in [t.lower() for t in triggers]:
                return _row_to_entity(r)
        for r in rows:
            triggers = json.loads(r["triggers"] or "[]")
            if any(t.lower() in q and len(t) >= 4 for t in triggers):
                return _row_to_entity(r)
    return None


def _row_to_entity(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "slug": r["slug"],
        "title": r["title"],
        "subtitle": r["subtitle"],
        "description": r["description"],
        "category": r["category"],
        "url": r["url"],
        "image_url": r["image_url"],
        "facts": json.loads(r["facts"] or "[]"),
        "related_queries": json.loads(r["related_queries"] or "[]"),
    }


def search_index(
    raw_query: str,
    category: str = "all",
    sort: str = "relevance",
    domain_filter: str = "",
    page: int = 1,
    per_page: int = 10,
    log_query: bool = True,
) -> dict[str, Any]:
    import time

    t0 = time.perf_counter()
    parsed = parse_query(raw_query)
    active_category = parsed["type"] or (category.lower() if category else "all")
    if active_category not in CATEGORIES:
        active_category = "all"

    fts_expr = _build_fts_match(parsed)
    highlight_terms = parsed["phrases"] + parsed["terms"]
    where_clauses: list[str] = []
    params: list[Any] = []

    if active_category != "all":
        where_clauses.append("d.category = ?")
        params.append(active_category)
    if domain_filter.strip():
        where_clauses.append("LOWER(d.domain) LIKE ?")
        params.append(f"%{domain_filter.strip().lower()}%")
    for s in parsed["sites"]:
        where_clauses.append("LOWER(d.domain) LIKE ?")
        params.append(f"%{s}%")
    for tag in parsed["tags"]:
        where_clauses.append("LOWER(d.tags) LIKE ?")
        params.append(f"%{tag}%")
    if parsed["after"]:
        where_clauses.append("d.published_at >= ?")
        params.append(parsed["after"][:10])

    with get_conn() as conn:
        rows: list[sqlite3.Row] = []
        used_or_fallback = False

        if fts_expr:
            sql = """
                SELECT d.*, bm25(documents_fts, 8.0, 4.0, 1.0, 3.5, 2.0) AS raw_bm25
                FROM documents_fts
                JOIN documents d ON d.id = documents_fts.rowid
                WHERE documents_fts MATCH ?
            """
            if where_clauses:
                sql += " AND " + " AND ".join(where_clauses)
            rows = conn.execute(sql, [fts_expr, *params]).fetchall()

            # Soften AND -> OR if zero matches and multiple terms exist
            if not rows and len(parsed["terms"]) > 1:
                or_terms = []
                for t in parsed["terms"]:
                    cleaned = re.sub(r"[^\w]", "", t)
                    if cleaned:
                        or_terms.append(f'"{cleaned}"*' if len(cleaned) >= 3 else f'"{cleaned}"')
                if or_terms:
                    or_expr = " OR ".join(or_terms)
                    rows = conn.execute(sql, [or_expr, *params]).fetchall()
                    used_or_fallback = bool(rows)
        else:
            sql = "SELECT d.*, 0.0 AS raw_bm25 FROM documents d"
            if where_clauses:
                sql += " WHERE " + " AND ".join(where_clauses)
            rows = conn.execute(sql, params).fetchall()

        # Apply strict exclusions for non-FTS queries too
        if parsed["excludes"] and not fts_expr:
            rows = [
                r for r in rows
                if all(
                    ex not in f"{r['title']} {r['summary']} {r['body']} {r['tags']}".lower()
                    for ex in parsed["excludes"]
                )
            ]

        scored: list[dict[str, Any]] = []
        q_low = " ".join(parsed["terms"] + parsed["phrases"]).lower().strip()
        facets_domain: dict[str, int] = {}
        facets_cat: dict[str, int] = {}

        for r in rows:
            doc = _row_to_doc(r)
            facets_domain[doc["domain"]] = facets_domain.get(doc["domain"], 0) + 1
            facets_cat[doc["category"]] = facets_cat.get(doc["category"], 0) + 1

            bm25_pos = max(0.0, -float(r["raw_bm25"]))
            authority = doc["pagerank"]
            freshness = _freshness_score(doc["published_at"])
            title_bonus = 0.0
            if q_low:
                tl = doc["title"].lower()
                if tl == q_low:
                    title_bonus = 4.0
                elif q_low in tl:
                    title_bonus = 2.2
                elif all(t.lower() in tl for t in parsed["terms"]):
                    title_bonus = 1.4

            total_score = round(
                bm25_pos + (authority * 1.4) + (freshness * 0.45) + title_bonus, 3
            )
            doc["snippet"] = make_snippet(
                f"{doc['summary']} {doc['body']}", highlight_terms, 215
            )
            doc["title_html"] = _highlight_title(doc["title"], highlight_terms)
            doc["score"] = {
                "total": total_score,
                "bm25": round(bm25_pos, 3),
                "authority": round(authority * 1.4, 3),
                "freshness": round(freshness * 0.45, 3),
                "title_bonus": round(title_bonus, 3),
            }
            doc["origin"] = "local"
            scored.append(doc)

        if sort == "newest":
            scored.sort(key=lambda d: (d["published_at"], d["score"]["total"]), reverse=True)
        elif sort == "title":
            scored.sort(key=lambda d: d["title"].lower())
        else:
            scored.sort(key=lambda d: (d["score"]["total"], d["pagerank"]), reverse=True)

        total = len(scored)
        page = max(1, page)
        per_page = max(1, min(50, per_page))
        start = (page - 1) * per_page
        page_items = scored[start : start + per_page]

        suggestion = None
        if (total == 0 or used_or_fallback) and parsed["terms"]:
            suggestion = _find_suggestion(conn, parsed["terms"])

        # Compute per-category counts ignoring active category filter
        category_counts = {"all": 0, "web": 0, "docs": 0, "news": 0, "images": 0, "notes": 0}
        if fts_expr:
            c_rows = conn.execute(
                """
                SELECT d.category, COUNT(*) AS cnt
                FROM documents_fts
                JOIN documents d ON d.id = documents_fts.rowid
                WHERE documents_fts MATCH ?
                GROUP BY d.category
                """,
                [fts_expr],
            ).fetchall()
        else:
            c_rows = conn.execute("SELECT category, COUNT(*) AS cnt FROM documents GROUP BY category").fetchall()
        for cr in c_rows:
            cat_key = cr["category"]
            if cat_key in category_counts:
                category_counts[cat_key] = cr["cnt"]
                category_counts["all"] += cr["cnt"]

        duration_ms = round((time.perf_counter() - t0) * 1000, 2)
        if log_query and raw_query.strip():
            conn.execute(
                "INSERT INTO query_logs (query, category, result_count, duration_ms, created_at) VALUES (?, ?, ?, ?, ?)",
                (raw_query.strip(), active_category, total, duration_ms, utc_now_iso()),
            )

    top_domains = sorted(facets_domain.items(), key=lambda x: (-x[1], x[0]))[:10]
    return {
        "query": raw_query,
        "parsed": parsed,
        "active_category": active_category,
        "sort": sort,
        "total": total,
        "page": page,
        "per_page": per_page,
        "total_pages": max(1, math.ceil(total / per_page)) if total else 1,
        "duration_ms": duration_ms,
        "did_you_mean": suggestion,
        "used_or_fallback": used_or_fallback,
        "results": page_items,
        "facets": {
            "categories": category_counts,
            "domains": [{"domain": d, "count": c} for d, c in top_domains],
        },
        "knowledge": find_knowledge_entity(raw_query),
    }


def _highlight_title(title: str, terms: list[str]) -> str:
    escaped = html.escape(title)
    ordered = sorted(set(t for t in terms if len(t) >= 2), key=len, reverse=True)
    if not ordered:
        return escaped
    pattern = re.compile(
        "(" + "|".join(re.escape(html.escape(t)) for t in ordered) + ")",
        re.IGNORECASE,
    )
    return pattern.sub(r"<mark>\1</mark>", escaped)


def suggest_queries(prefix: str, limit: int = 8) -> list[dict[str, str]]:
    p = prefix.strip().lower()
    suggestions: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(text: str, kind: str) -> None:
        key = text.strip().lower()
        if key and key not in seen and len(suggestions) < limit:
            seen.add(key)
            suggestions.append({"text": text.strip(), "kind": kind})

    with get_conn() as conn:
        # Recent/popular history
        h_rows = conn.execute(
            """
            SELECT query, COUNT(*) AS cnt
            FROM query_logs
            WHERE (? = '' OR LOWER(query) LIKE ?)
            GROUP BY LOWER(query)
            ORDER BY cnt DESC, MAX(id) DESC
            LIMIT 5
            """,
            (p, f"{p}%"),
        ).fetchall()
        for r in h_rows:
            _add(r["query"], "history")

        # Knowledge entity triggers & titles
        e_rows = conn.execute("SELECT title, triggers FROM knowledge_entities").fetchall()
        for e in e_rows:
            if not p or p in e["title"].lower():
                _add(e["title"], "topic")
            if p:
                for tr in json.loads(e["triggers"] or "[]"):
                    if tr.lower().startswith(p):
                        _add(tr, "topic")

        # Document titles & tags
        d_rows = conn.execute(
            "SELECT title, tags FROM documents ORDER BY pagerank DESC"
        ).fetchall()
        for d in d_rows:
            if p and p in d["title"].lower():
                _add(d["title"], "document")
            for tag in (d["tags"] or "").split(","):
                t = tag.strip()
                if t and (not p or t.lower().startswith(p)):
                    _add(t, "tag")

        # Helpful operator hints
        if p.startswith("site:") or p.startswith("type:") or p.startswith("tag:"):
            for op in ("type:docs", "type:news", "type:images", "type:notes", "site:plancloud.dev", "site:docs.python.org"):
                if op.startswith(p):
                    _add(op, "operator")

    return suggestions


def get_stats() -> dict[str, Any]:
    with get_conn() as conn:
        total_docs = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        total_words = conn.execute("SELECT COALESCE(SUM(word_count), 0) FROM documents").fetchone()[0]
        total_links = conn.execute("SELECT COUNT(*) FROM links").fetchone()[0]
        total_queries = conn.execute("SELECT COUNT(*) FROM query_logs").fetchone()[0]
        avg_latency = conn.execute("SELECT COALESCE(AVG(duration_ms), 0) FROM query_logs").fetchone()[0]
        by_cat = {
            r["category"]: r["cnt"]
            for r in conn.execute("SELECT category, COUNT(*) AS cnt FROM documents GROUP BY category").fetchall()
        }
        by_source = {
            r["source"]: r["cnt"]
            for r in conn.execute("SELECT source, COUNT(*) AS cnt FROM documents GROUP BY source").fetchall()
        }
        top_domains = [
            {"domain": r["domain"], "count": r["cnt"]}
            for r in conn.execute(
                "SELECT domain, COUNT(*) AS cnt FROM documents GROUP BY domain ORDER BY cnt DESC, domain ASC LIMIT 8"
            ).fetchall()
        ]
        top_queries = [
            {"query": r["query"], "count": r["cnt"]}
            for r in conn.execute(
                "SELECT query, COUNT(*) AS cnt FROM query_logs GROUP BY LOWER(query) ORDER BY cnt DESC LIMIT 8"
            ).fetchall()
        ]
        recent_jobs = [
            {
                "id": r["id"],
                "seed_url": r["seed_url"],
                "status": r["status"],
                "pages_indexed": r["pages_indexed"],
                "pages_failed": r["pages_failed"],
                "created_at": r["created_at"],
                "finished_at": r["finished_at"],
                "log": json.loads(r["log"] or "[]"),
            }
            for r in conn.execute("SELECT * FROM crawl_jobs ORDER BY id DESC LIMIT 10").fetchall()
        ]
    return {
        "total_documents": total_docs,
        "total_words": total_words,
        "total_links": total_links,
        "total_queries": total_queries,
        "avg_latency_ms": round(float(avg_latency), 2),
        "by_category": by_cat,
        "by_source": by_source,
        "top_domains": top_domains,
        "top_queries": top_queries,
        "recent_crawl_jobs": recent_jobs,
    }


def record_crawl_job(
    seed_url: str,
    max_pages: int,
    max_depth: int,
    status: str,
    pages_indexed: int,
    pages_failed: int,
    log: list[str],
    started_at: str,
) -> dict[str, Any]:
    finished_at = utc_now_iso()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO crawl_jobs
            (seed_url, max_pages, max_depth, status, pages_indexed, pages_failed, log, created_at, finished_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (seed_url, max_pages, max_depth, status, pages_indexed, pages_failed, json.dumps(log), started_at, finished_at),
        )
        job_id = cur.lastrowid
    return {
        "id": job_id,
        "seed_url": seed_url,
        "status": status,
        "pages_indexed": pages_indexed,
        "pages_failed": pages_failed,
        "log": log,
        "created_at": started_at,
        "finished_at": finished_at,
    }


def list_crawl_jobs(limit: int = 20) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM crawl_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [
            {
                "id": r["id"],
                "seed_url": r["seed_url"],
                "max_pages": r["max_pages"],
                "max_depth": r["max_depth"],
                "status": r["status"],
                "pages_indexed": r["pages_indexed"],
                "pages_failed": r["pages_failed"],
                "log": json.loads(r["log"] or "[]"),
                "created_at": r["created_at"],
                "finished_at": r["finished_at"],
            }
            for r in rows
        ]


# ---------------------------------------------------------------------------
# Curated starter corpus & knowledge graph (works brilliantly out of the box)
# ---------------------------------------------------------------------------

SEED_DOCUMENTS: list[dict[str, Any]] = [
    {
        "url": "https://plancloud.dev/overview",
        "title": "PlanCloud — Unified Search Engine Architecture",
        "summary": "Overview of PlanCloud's hybrid search stack combining SQLite FTS5 BM25 ranking, link-based PageRank authority, real-time web crawling, and private workspace indexing.",
        "body": "PlanCloud is a fast, transparent search engine built for both public web discovery and private knowledge bases. Every document is tokenized with Porter stemming inside SQLite FTS5 and scored by a composite formula combining weighted BM25 relevance, iterative PageRank link authority, document freshness, and exact title matching. Searchers can combine natural language with power operators like site:, type:, tag:, after:, quoted exact phrases, and minus exclusions. PlanCloud supports hybrid metasearch with optional live Wikipedia results alongside your local index.",
        "category": "web",
        "tags": "plancloud, search-engine, architecture, bm25, pagerank",
        "published_at": "2026-12-20",
    },
    {
        "url": "https://plancloud.dev/docs/query-operators",
        "title": "Query Operators & Advanced Search Syntax",
        "summary": "Master PlanCloud search operators including exact phrase quotes, exclusions, site:domain filters, type:vertical filters, tag:labels, and after:date constraints.",
        "body": "PlanCloud parses search queries into structured filters before executing against the FTS5 inverted index. Wrap words in double quotes for exact phrase matching, such as \"inverted index\". Prefix a term with a minus sign like -legacy to exclude matching documents. Use site:docs.python.org to limit results to one domain, type:docs or in:notes to target a vertical tab, tag:architecture to match curated tags, and after:2026-01-01 to return fresher content. Operators can be combined freely in a single query.",
        "category": "docs",
        "tags": "plancloud, operators, syntax, query-parser, documentation",
        "published_at": "2026-12-19",
    },
    {
        "url": "https://plancloud.dev/docs/ranking-formula",
        "title": "How PlanCloud Ranks Search Results",
        "summary": "Technical specification of PlanCloud's scoring pipeline: weighted BM25 field scores, damping-factor PageRank, exponential freshness decay, and title boost.",
        "body": "Every result in PlanCloud displays an inspectable score breakdown. The relevance base uses SQLite FTS5 BM25 with field weights: title (8.0), summary (4.0), tags (3.5), domain (2.0), and body (1.0). Link authority is computed iteratively with PageRank using damping factor d=0.85 across 25 iterations over the crawled link graph, then normalized and weighted at 1.4. Freshness applies an exponential decay curve exp(-days/365) weighted at 0.45 so timely news and updated docs surface cleanly without burying evergreen references.",
        "category": "docs",
        "tags": "ranking, bm25, pagerank, relevance, algorithm, documentation",
        "published_at": "2026-12-18",
    },
    {
        "url": "https://plancloud.dev/docs/crawler-guide",
        "title": "Polite Web Crawler & robots.txt Guide",
        "summary": "Configure PlanCloud's breadth-first crawler with depth limits, robots.txt compliance, SSRF protection, and automatic content extraction.",
        "body": "PlanCloud includes a built-in breadth-first web crawler written with Python standard libraries. Before fetching a page, the crawler validates the URL scheme, resolves the host to block private, loopback, and link-local IP ranges against SSRF attacks, and consults robots.txt rules. It extracts the HTML title, meta description, clean readable body text, outbound links for the PageRank graph, and OpenGraph image metadata. Each crawl run logs indexed pages, skipped URLs, and errors into the crawl_jobs table.",
        "category": "docs",
        "tags": "crawler, robots-txt, security, ssrf, indexing, documentation",
        "published_at": "2026-12-15",
    },
    {
        "url": "https://plancloud.dev/docs/rest-api",
        "title": "PlanCloud REST API Reference",
        "summary": "Complete reference for /api/search, /api/suggest, /api/crawl, /api/documents, /api/upload, /api/pagerank, and /api/stats endpoints.",
        "body": "The FastAPI backend exposes clean JSON endpoints. GET /api/search accepts q, category, sort, domain, mode (hybrid, local, web), page, and per_page. GET /api/suggest returns live prefix suggestions from search history, topic entities, document titles, and tags. POST /api/crawl launches a bounded crawl job and automatically recomputes PageRank. POST /api/documents indexes manual notes or articles, POST /api/upload ingests .txt, .md, and .html files, and GET /api/stats surfaces corpus metrics and top search queries.",
        "category": "docs",
        "tags": "api, fastapi, rest, json, integration, documentation",
        "published_at": "2026-12-17",
    },
    {
        "url": "https://plancloud.dev/news/v1-launch",
        "title": "PlanCloud 1.0 Launches with Hybrid Local + Web Search",
        "summary": "PlanCloud debuts its unified search experience blending instant FTS5 local indexing, real-time crawling, private notes search, and live Wikipedia metasearch.",
        "body": "Today marks the release of PlanCloud 1.0, an open, inspectable search engine built to cut through cluttered result pages. Teams and solo builders can spin up a private search index in seconds, crawl trusted documentation sites, upload internal Markdown specs, and still fall back seamlessly to live public knowledge snippets when needed. Version 1.0 also introduces light and dark themes, keyboard navigation, instant autocomplete, and a transparent score breakdown popover on every result card.",
        "category": "news",
        "tags": "plancloud, launch, release, hybrid-search, news",
        "published_at": "2026-12-21",
    },
    {
        "url": "https://plancloud.dev/images/cloud-architecture-diagram",
        "title": "PlanCloud Cloud Architecture Blueprint",
        "summary": "Minimalist isometric illustration of distributed cloud nodes, API routing, search index shards, and storage replication.",
        "body": "Visual architectural blueprint illustrating interconnected glass compute nodes, load balancers, distributed search index replicas, and low-latency cache layers in a clean cerulean daylight palette. Ideal reference diagram for system design reviews and cloud planning workshops.",
        "category": "images",
        "tags": "architecture, cloud, diagram, blueprint, infrastructure, design",
        "image_url": "/assets/plancloud_arch_diagram.jpg",
        "published_at": "2026-12-19",
    },
    {
        "url": "https://plancloud.dev/images/inverted-index-graph",
        "title": "Inverted Index & Knowledge Graph Visualization",
        "summary": "Editorial graphic showing document cards flowing into linked semantic entity nodes inside a modern search engine.",
        "body": "Clean graphic representation of how a search engine transforms unstructured web pages and Markdown documents into an inverted token index connected to a PageRank-weighted knowledge graph. Highlights posting lists, tokenization pipelines, and entity linking arcs.",
        "category": "images",
        "tags": "index, graph, visualization, search-engine, pagerank, diagram",
        "image_url": "/assets/plancloud_search_index.jpg",
        "published_at": "2026-12-18",
    },
    {
        "url": "https://plancloud.dev/images/planning-workspace",
        "title": "Minimalist Product Planning Workspace",
        "summary": "Daylight studio view of wireframes, roadmap sketches, and laptop setup for focused technical planning.",
        "body": "Serene editorial workspace photography featuring paper UI wireframes, architectural notebook sketches, and a clean desk layout in soft morning light. Useful inspiration for product planning, design sprints, and quiet deep-work documentation sessions.",
        "category": "images",
        "tags": "planning, workspace, wireframe, design, productivity, studio",
        "image_url": "/assets/plancloud_planning_desk.jpg",
        "published_at": "2026-12-16",
    },
    {
        "url": "https://plancloud.dev/images/horizon-above-clouds",
        "title": "Morning Horizon Above Cumulus Clouds",
        "summary": "Crisp aerial photography of sunlit cumulus clouds and cerulean sky evoking calm clarity and cloud scale.",
        "body": "High-altitude aerial horizon photograph above sunlit white cumulus cloud banks under a pale cerulean morning sky. Represents the PlanCloud visual identity: airy, calm, reliable, and built for clear discovery at any scale.",
        "category": "images",
        "tags": "cloud, sky, horizon, photography, branding, minimalist",
        "image_url": "/assets/plancloud_sky_horizon.jpg",
        "published_at": "2026-12-14",
    },
    {
        "url": "https://docs.python.org/3/library/sqlite3.html",
        "title": "sqlite3 — DB-API 2.0 Interface for SQLite Databases",
        "summary": "Official Python standard library documentation for SQLite connections, WAL journaling, transactions, and FTS5 full-text search.",
        "body": "SQLite is a C library providing a lightweight disk-based database requiring no separate server process. Python's sqlite3 module supports full-text search via the FTS5 virtual table extension, enabling BM25 ranking, Porter stemming, prefix queries, and phrase matching directly inside embedded applications. Enable PRAGMA journal_mode=WAL for concurrent readers and fast writes in web backends.",
        "category": "docs",
        "tags": "python, sqlite, fts5, database, backend, documentation",
        "published_at": "2026-11-28",
    },
    {
        "url": "https://fastapi.tiangolo.com/",
        "title": "FastAPI — High-Performance Python Web Framework",
        "summary": "Modern, fast web framework for building APIs with Python type hints, Pydantic validation, and automatic OpenAPI documentation.",
        "body": "FastAPI builds on Starlette and Pydantic to deliver async-capable REST APIs with automatic request validation, serialization, and interactive OpenAPI docs. It is widely used for search gateways, ML inference services, and developer tools because endpoints stay concise, typed, and fast under high concurrency.",
        "category": "docs",
        "tags": "fastapi, python, api, pydantic, web-framework, backend",
        "published_at": "2026-11-20",
    },
    {
        "url": "https://sqlite.org/fts5.html",
        "title": "SQLite FTS5 Extension — Full-Text Search Guide",
        "summary": "Deep dive into FTS5 virtual tables, tokenizers, custom BM25 column weights, auxiliary highlight() and snippet() functions.",
        "body": "FTS5 is an SQLite virtual table module that provides full-text search functionality to database applications. Unlike naive LIKE queries, FTS5 maintains an inverted index of tokens mapped to document positions, supporting boolean AND/OR/NOT logic, phrase queries, prefix matching with *, and the built-in bm25() relevance ranking function with per-column weights.",
        "category": "docs",
        "tags": "sqlite, fts5, bm25, search-engine, inverted-index, database",
        "published_at": "2026-11-12",
    },
    {
        "url": "https://cloud.google.com/architecture",
        "title": "Cloud Architecture Center — Reference Patterns",
        "summary": "Proven reference architectures for resilient cloud systems, microservices, observability, and disaster recovery.",
        "body": "Explore scalable cloud architecture patterns covering multi-region load balancing, zero-trust networking, event-driven pipelines, distributed caching, and cost-efficient storage tiers. Teams designing modern search or planning platforms combine stateless API servers with replicated read stores and automated canary deployments.",
        "category": "web",
        "tags": "cloud, architecture, distributed-systems, reliability, infrastructure",
        "published_at": "2026-11-05",
    },
    {
        "url": "https://developer.mozilla.org/en-US/docs/Web/CSS",
        "title": "MDN CSS Reference — Layout, Grid, and Design Tokens",
        "summary": "Comprehensive documentation for CSS custom properties, Flexbox, Grid, responsive typography, and accessible color contrast.",
        "body": "Modern CSS enables resilient, zero-dependency design systems using custom properties (:root variables), CSS Grid for fluid responsive layouts, prefers-color-scheme and data-theme toggles, backdrop-filter translucency, and smooth transitions. Good search interfaces keep typography legible, focus rings visible, and visual noise minimal.",
        "category": "docs",
        "tags": "css, frontend, design-system, responsive, web, mdn",
        "published_at": "2026-10-22",
    },
    {
        "url": "https://en.wikipedia.org/wiki/PageRank",
        "title": "PageRank Algorithm — Link Graph Authority Analysis",
        "summary": "How iterative random-walk probability measures the relative importance of pages inside a directed hyperlink graph.",
        "body": "PageRank assigns a numerical authority score to every node in a link graph based on both the quantity and quality of incoming links. A damping factor (commonly 0.85) models a random surfer who occasionally jumps to any document uniformly at random. Dangling nodes with zero outgoing links redistribute their rank evenly across the corpus so total probability remains conserved.",
        "category": "web",
        "tags": "pagerank, algorithm, graph, search-engine, ranking, mathematics",
        "published_at": "2026-09-18",
    },
    {
        "url": "https://en.wikipedia.org/wiki/Okapi_BM25",
        "title": "Okapi BM25 — Probabilistic Relevance Ranking",
        "summary": "Understanding term frequency saturation, inverse document frequency, and document length normalization in BM25.",
        "body": "Okapi BM25 is the gold-standard lexical ranking function used by modern search engines. Unlike raw TF-IDF, BM25 applies diminishing returns (saturation controlled by k1) when a query term repeats many times inside one document, and normalizes for document length (controlled by b) so concise, focused pages compete fairly against massive articles.",
        "category": "web",
        "tags": "bm25, information-retrieval, ranking, search-engine, tfidf",
        "published_at": "2026-09-10",
    },
    {
        "url": "https://engineering.example/blog/distributed-crawling-lessons",
        "title": "Lessons from Building a Respectful Web Crawler",
        "summary": "Practical patterns for URL canonicalization, deduplication, crawl politeness delays, and avoiding spider traps.",
        "body": "Reliable crawlers normalize URLs by stripping fragments, lowercasing hostnames, and sorting harmless tracking parameters. Always enforce per-host rate limits, respect robots.txt directives, cap BFS crawl depth, detect infinite calendar or query-string traps, and validate resolved IP addresses against private network ranges before connecting.",
        "category": "web",
        "tags": "crawler, engineering, robots-txt, canonicalization, security",
        "published_at": "2026-10-30",
    },
    {
        "url": "https://news.ycombinator.example/search-resurgence-2026",
        "title": "The Resurgence of Independent & Personal Search Engines",
        "summary": "Why developers are building focused, ad-free local and hybrid search indexes for documentation, research, and team planning.",
        "body": "In 2026, small independent search engines are thriving alongside giant commercial indexes. Engineers increasingly want fast, ad-free recall over their own curated web bookmarks, API references, Markdown notes, and architecture decision records—paired with optional live public web lookups whenever a question ventures outside the local graph.",
        "category": "news",
        "tags": "search-engine, indie-web, privacy, news, trends",
        "published_at": "2026-12-12",
    },
    {
        "url": "https://techdaily.example/2026/hybrid-lexical-semantic-search",
        "title": "Why Hybrid Search Beats Pure Vector Search for Exact Queries",
        "summary": "Industry benchmarks show BM25 lexical matching remains essential for error codes, identifiers, filenames, and domain operators.",
        "body": "Engineering teams adopting search platforms have rediscovered that pure embedding similarity often misses exact version strings, UUIDs, API flags, and acronyms. Combining weighted BM25 lexical retrieval with structured metadata filters, link authority, and entity panels produces sharper, more predictable results with sub-10ms latency on CPU.",
        "category": "news",
        "tags": "bm25, hybrid-search, benchmark, news, engineering",
        "published_at": "2026-12-08",
    },
    {
        "url": "https://cloudweekly.example/2026/sqlite-edge-search",
        "title": "Edge-First Search: Running SQLite FTS5 at Sub-5ms Latency",
        "summary": "How compact single-file indexes power lightning-fast documentation sites, desktop apps, and collaborative planning tools.",
        "body": "With WAL journaling and memory-mapped reads, SQLite FTS5 routinely serves tens of thousands of documents in under 5 milliseconds without running a separate JVM cluster. Zero-ops single-file backups make it ideal for local-first workspaces, product roadmaps, and self-hosted knowledge portals.",
        "category": "news",
        "tags": "sqlite, fts5, performance, edge, cloud, news",
        "published_at": "2026-12-04",
    },
    {
        "url": "https://news.designreview.example/calm-search-interfaces",
        "title": "Designing Calm, High-Signal Search Interfaces",
        "summary": "How clean hierarchy, restrained color palettes, instant autocomplete, and keyboard-first flows improve daily research speed.",
        "body": "Great search interfaces disappear behind the query. Product designers recommend generous vertical rhythm, crisp typographic hierarchy between URL breadcrumbs, titles, and snippets, clear active filter tabs, instant keyboard shortcuts (/ to focus, arrows to step), and unobtrusive dark mode support that preserves contrast ratios above WCAG AA.",
        "category": "news",
        "tags": "design, ui, ux, search-interface, accessibility, news",
        "published_at": "2026-11-29",
    },
    {
        "url": "note://workspace/q1-2027-roadmap",
        "title": "Q1 2027 PlanCloud Roadmap & Milestones",
        "summary": "Internal planning note outlining semantic reranking, scheduled recrawls, browser extension clipping, and team workspaces.",
        "body": "Milestone 1 (January): Add scheduled background recrawls with ETag/If-Modified-Since caching so unchanged pages skip reparsing. Milestone 2 (February): Optional vector embedding reranker blended via Reciprocal Rank Fusion alongside BM25. Milestone 3 (March): One-click browser clipper extension, shared team collections, and exportable JSON/CSV index snapshots.",
        "category": "notes",
        "tags": "roadmap, planning, plancloud, milestones, notes",
        "published_at": "2026-12-20",
    },
    {
        "url": "note://workspace/search-quality-checklist",
        "title": "Search Quality Evaluation Checklist",
        "summary": "Personal engineering checklist for testing recall, precision@5, typo tolerance, operator parsing, and snippet readability.",
        "body": "Before shipping ranking tweaks: 1) Test single-word head queries and multi-word tail queries. 2) Verify exact phrases in quotes outrank scattered terms. 3) Confirm negative exclusions remove false positives. 4) Measure precision@5 and mean reciprocal rank (MRR) across a golden test set of 30 queries. 5) Check empty-state Did-You-Mean suggestions and XSS safety in <mark> snippets.",
        "category": "notes",
        "tags": "quality, evaluation, testing, search-engine, checklist, notes",
        "published_at": "2026-12-16",
    },
    {
        "url": "note://workspace/meeting-notes-architecture",
        "title": "Architecture Review Notes — Index Sharding & Backups",
        "summary": "Summary of trade-offs between single-node SQLite FTS5 WAL mode, read replicas, and snapshot backups for PlanCloud.",
        "body": "Decision: stay on a single SQLite FTS5 database up to 500k documents to avoid operational overhead. Enable WAL mode with busy_timeout=15s and hourly VACUUM INTO snapshots compressed to object storage. If multi-tenant write throughput exceeds 1k docs/sec, partition into per-workspace SQLite shards routed by tenant ID.",
        "category": "notes",
        "tags": "architecture, sqlite, backups, planning, notes, meeting",
        "published_at": "2026-12-10",
    },
    {
        "url": "note://workspace/branding-guidelines",
        "title": "PlanCloud Brand & Visual Identity Notes",
        "summary": "Color tokens, typography direction, tone of voice, and logo concept for PlanCloud's calm daylight search experience.",
        "body": "PlanCloud pairs a crisp sky-cerulean accent (#0284c7 / #38bdf8 in dark mode) with neutral slate inks and subtle frosted depth. Tone of voice is concise, helpful, and transparent—never noisy or gimmicky. The cloud-prism emblem symbolizes structured planning elevated to fast, calm discovery.",
        "category": "notes",
        "tags": "brand, design, colors, typography, plancloud, notes",
        "published_at": "2026-12-06",
    },
    {
        "url": "https://productplan.example/guides/okrs-and-roadmaps",
        "title": "Connecting Quarterly Roadmaps to Measurable OKRs",
        "summary": "Practical guide for structuring outcome-driven product roadmaps without turning planning docs into rigid feature lists.",
        "body": "Effective cloud and product teams organize roadmaps around Now, Next, and Later horizons anchored to clear customer outcomes. Pair each objective with 2-3 quantifiable key results, review progress biweekly, and archive decisions in searchable notes so future contributors understand the context behind every trade-off.",
        "category": "web",
        "tags": "planning, roadmap, okr, product-management, strategy",
        "published_at": "2026-11-18",
    },
    {
        "url": "https://webperf.example/guides/instant-autocomplete",
        "title": "Building Zero-Jank Instant Search & Autocomplete",
        "summary": "Debouncing, AbortController request cancellation, keyboard roving tabindex, and optimistic UI patterns for fast search bars.",
        "body": "Keep search boxes responsive by debouncing live keystroke requests at 120-180ms, cancelling stale fetches with AbortController so older responses never overwrite newer queries, and supporting ArrowUp, ArrowDown, Enter, and Escape inside the suggestion listbox. Adding a global '/' shortcut lets power users jump straight into search.",
        "category": "docs",
        "tags": "javascript, frontend, autocomplete, performance, ux, documentation",
        "published_at": "2026-11-24",
    },
    {
        "url": "https://security.example/guides/safe-html-snippets",
        "title": "Preventing XSS in Search Result Highlighting",
        "summary": "Always escape raw text before inserting <mark> tags, sanitize crawled URLs, and validate schemes against javascript: payloads.",
        "body": "Search result rendering is a classic XSS surface because crawled pages contain untrusted strings. Escape all title, URL, and snippet text before wrapping matched terms in <mark> elements. Only allow http://, https://, note://, and local:// URLs when rendering clickable result links, and block internal network IPs during crawling.",
        "category": "docs",
        "tags": "security, xss, sanitizer, crawler, web, documentation",
        "published_at": "2026-11-15",
    },
    {
        "url": "https://news.oss.example/2026/zero-dependency-tools",
        "title": "Developers Embrace Lightweight Zero-Dependency Web Apps",
        "summary": "Why standard-library backends and clean vanilla CSS/JS frontends ship faster and remain maintainable for years.",
        "body": "Across startups and internal tools teams, engineers are simplifying sprawling build pipelines in favor of compact Python/Go APIs paired with modern vanilla CSS custom properties and ES modules. Fewer moving parts mean instant startup, predictable debugging, and effortless self-hosting.",
        "category": "news",
        "tags": "open-source, javascript, css, python, simplicity, news",
        "published_at": "2026-12-01",
    },
    {
        "url": "https://designsystems.example/color/accessible-dark-mode",
        "title": "Crafting Accessible Dark Mode Without Harsh Contrast",
        "summary": "Use layered charcoal surfaces, slightly desaturated accents, and soft off-white ink instead of pure #000000 and neon purple.",
        "body": "Comfortable dark themes elevate cards subtly through luminance steps rather than heavy drop shadows. Reserve pure black sparingly and avoid oversaturated neon accents on dark backgrounds; calm sky blues, warm slates, and crisp 4.5:1+ contrast ratios keep long reading sessions restful.",
        "category": "web",
        "tags": "dark-mode, design-system, accessibility, css, contrast",
        "published_at": "2026-11-08",
    },
    {
        "url": "https://info.example/guides/information-retrieval-101",
        "title": "Information Retrieval 101: Tokenization to Ranking",
        "summary": "Step-by-step primer covering text normalization, Porter stemming, stopword handling, posting lists, and evaluation metrics.",
        "body": "Every search engine follows three core stages: acquisition (crawling or ingesting documents), indexing (tokenizing, stemming, and building inverted posting lists), and querying (parsing operators, scoring candidates via BM25 and PageRank, and generating highlighted snippets). Understanding these foundations helps tune relevance for any domain.",
        "category": "web",
        "tags": "information-retrieval, search-engine, stemming, tokenization, guide",
        "published_at": "2026-10-14",
    },
]

SEED_LINKS: list[tuple[str, str]] = [
    ("https://plancloud.dev/overview", "https://plancloud.dev/docs/query-operators"),
    ("https://plancloud.dev/overview", "https://plancloud.dev/docs/ranking-formula"),
    ("https://plancloud.dev/overview", "https://plancloud.dev/docs/crawler-guide"),
    ("https://plancloud.dev/overview", "https://plancloud.dev/docs/rest-api"),
    ("https://plancloud.dev/overview", "https://plancloud.dev/news/v1-launch"),
    ("https://plancloud.dev/overview", "https://plancloud.dev/images/cloud-architecture-diagram"),
    ("https://plancloud.dev/news/v1-launch", "https://plancloud.dev/overview"),
    ("https://plancloud.dev/news/v1-launch", "https://plancloud.dev/docs/query-operators"),
    ("https://plancloud.dev/docs/ranking-formula", "https://en.wikipedia.org/wiki/Okapi_BM25"),
    ("https://plancloud.dev/docs/ranking-formula", "https://en.wikipedia.org/wiki/PageRank"),
    ("https://plancloud.dev/docs/ranking-formula", "https://sqlite.org/fts5.html"),
    ("https://plancloud.dev/docs/crawler-guide", "https://security.example/guides/safe-html-snippets"),
    ("https://plancloud.dev/docs/crawler-guide", "https://engineering.example/blog/distributed-crawling-lessons"),
    ("https://plancloud.dev/docs/rest-api", "https://fastapi.tiangolo.com/"),
    ("https://plancloud.dev/docs/rest-api", "https://docs.python.org/3/library/sqlite3.html"),
    ("https://docs.python.org/3/library/sqlite3.html", "https://sqlite.org/fts5.html"),
    ("https://info.example/guides/information-retrieval-101", "https://en.wikipedia.org/wiki/Okapi_BM25"),
    ("https://info.example/guides/information-retrieval-101", "https://en.wikipedia.org/wiki/PageRank"),
    ("https://info.example/guides/information-retrieval-101", "https://plancloud.dev/docs/ranking-formula"),
    ("https://techdaily.example/2026/hybrid-lexical-semantic-search", "https://en.wikipedia.org/wiki/Okapi_BM25"),
    ("https://techdaily.example/2026/hybrid-lexical-semantic-search", "https://plancloud.dev/overview"),
    ("https://cloudweekly.example/2026/sqlite-edge-search", "https://sqlite.org/fts5.html"),
    ("https://cloudweekly.example/2026/sqlite-edge-search", "https://plancloud.dev/overview"),
    ("https://news.designreview.example/calm-search-interfaces", "https://designsystems.example/color/accessible-dark-mode"),
    ("https://news.designreview.example/calm-search-interfaces", "https://webperf.example/guides/instant-autocomplete"),
    ("note://workspace/q1-2027-roadmap", "https://plancloud.dev/overview"),
    ("note://workspace/search-quality-checklist", "https://plancloud.dev/docs/ranking-formula"),
    ("note://workspace/branding-guidelines", "https://plancloud.dev/images/horizon-above-clouds"),
    ("https://plancloud.dev/images/inverted-index-graph", "https://plancloud.dev/docs/ranking-formula"),
    ("https://plancloud.dev/images/cloud-architecture-diagram", "https://cloud.google.com/architecture"),
]

SEED_ENTITIES: list[dict[str, Any]] = [
    {
        "slug": "plancloud",
        "title": "PlanCloud",
        "subtitle": "Hybrid Search Engine & Knowledge Index",
        "description": "PlanCloud combines SQLite FTS5 BM25 lexical ranking, iterative PageRank link authority, a polite breadth-first web crawler, private notes/file ingestion, and optional live Wikipedia metasearch in one calm, transparent interface.",
        "category": "Search Platform",
        "url": "https://plancloud.dev/overview",
        "image_url": "/assets/plancloud_sky_horizon.jpg",
        "triggers": ["plancloud", "plan cloud", "plancloud search", "search engine"],
        "facts": [
            {"label": "Engine", "value": "SQLite FTS5 + Porter Stemmer"},
            {"label": "Ranking", "value": "BM25 + PageRank + Freshness"},
            {"label": "Backend", "value": "Python 3.12 & FastAPI"},
            {"label": "Modes", "value": "Hybrid, Local Index, Live Web"},
        ],
        "related_queries": ["type:docs", "ranking formula", "crawler guide", "q1 2027 roadmap"],
    },
    {
        "slug": "bm25",
        "title": "Okapi BM25",
        "subtitle": "Probabilistic Search Ranking Function",
        "description": "A bag-of-words retrieval function that scores documents by matching query terms with inverse document frequency weighting, term-frequency saturation, and length normalization.",
        "category": "Information Retrieval",
        "url": "https://en.wikipedia.org/wiki/Okapi_BM25",
        "image_url": "/assets/plancloud_search_index.jpg",
        "triggers": ["bm25", "okapi bm25", "ranking", "ranking formula"],
        "facts": [
            {"label": "Field Weights", "value": "Title 8 · Summary 4 · Tags 3.5"},
            {"label": "Used In", "value": "SQLite FTS5, Lucene, PlanCloud"},
            {"label": "Complexity", "value": "Fast inverted-index lookup"},
        ],
        "related_queries": ["pagerank", "sqlite fts5", "hybrid search", "information retrieval"],
    },
    {
        "slug": "pagerank",
        "title": "PageRank",
        "subtitle": "Link Graph Authority Algorithm",
        "description": "Computes document importance recursively from the structure of incoming and outgoing hyperlinks across the crawled corpus using a damping factor random-walk model.",
        "category": "Graph Algorithm",
        "url": "https://en.wikipedia.org/wiki/PageRank",
        "image_url": "/assets/plancloud_search_index.jpg",
        "triggers": ["pagerank", "page rank", "link graph", "authority"],
        "facts": [
            {"label": "Damping Factor", "value": "d = 0.85"},
            {"label": "Iterations", "value": "25 passes per recompute"},
            {"label": "Role in PlanCloud", "value": "Tie-breaker & quality signal"},
        ],
        "related_queries": ["bm25", "crawler guide", "cloud architecture"],
    },
    {
        "slug": "sqlite-fts5",
        "title": "SQLite FTS5",
        "subtitle": "Embedded Full-Text Search Virtual Table",
        "description": "Built-in SQLite extension maintaining an inverted index with Porter stemming, prefix queries, phrase matching, boolean logic, and weighted BM25 scoring with zero external servers.",
        "category": "Database Technology",
        "url": "https://sqlite.org/fts5.html",
        "image_url": "/assets/plancloud_arch_diagram.jpg",
        "triggers": ["sqlite", "fts5", "sqlite fts5", "inverted index"],
        "facts": [
            {"label": "Tokenizer", "value": "porter unicode61"},
            {"label": "Journal Mode", "value": "WAL (concurrent reads)"},
            {"label": "Typical Latency", "value": "< 5 ms locally"},
        ],
        "related_queries": ["bm25", "python sqlite3", "edge-first search"],
    },
    {
        "slug": "cloud-architecture",
        "title": "Cloud Architecture",
        "subtitle": "Distributed Systems & Planning Patterns",
        "description": "Reference blueprint for designing resilient, observable, and scalable cloud applications combining clean stateless APIs, replicated storage, edge caching, and automated rollouts.",
        "category": "Engineering",
        "url": "https://cloud.google.com/architecture",
        "image_url": "/assets/plancloud_arch_diagram.jpg",
        "triggers": ["cloud architecture", "cloud", "architecture", "distributed systems"],
        "facts": [
            {"label": "Pillars", "value": "Reliability · Security · Speed"},
            {"label": "Storage", "value": "WAL + Snapshot Replication"},
            {"label": "API Layer", "value": "Stateless FastAPI Workers"},
        ],
        "related_queries": ["planning workspace", "roadmap", "type:images cloud"],
    },
]
