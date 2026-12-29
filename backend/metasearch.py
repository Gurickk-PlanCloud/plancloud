"""Optional live public metasearch adapter (Wikipedia Search API) with offline fallback."""

from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
from typing import Any

USER_AGENT = "PlanCloudSearch/1.0 (+https://plancloud.dev)"


def search_wikipedia(query: str, limit: int = 5, timeout: float = 3.5) -> dict[str, Any]:
    """Query the public Wikipedia Search API cleanly; degrade gracefully if offline."""
    clean_q = re.sub(r'\b(site|type|in|tag|after):\S+', "", query).strip()
    clean_q = re.sub(r'-\S+', "", clean_q).strip()
    if not clean_q:
        return {"results": [], "status": "skipped", "message": "No web query terms"}

    params = urllib.parse.urlencode(
        {
            "action": "query",
            "list": "search",
            "format": "json",
            "utf8": "1",
            "srlimit": str(max(1, min(10, limit))),
            "srsearch": clean_q,
        }
    )
    url = f"https://en.wikipedia.org/w/api.php?{params}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception as exc:
        return {
            "results": [],
            "status": "offline",
            "message": f"Live web metasearch unavailable ({type(exc).__name__}); showing local PlanCloud index.",
        }

    items = payload.get("query", {}).get("search", [])
    results: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        title = str(item.get("title", "")).strip()
        raw_snippet = str(item.get("snippet", ""))
        # Strip HTML tags except <span class="searchmatch"> which we convert to <mark>
        safe_snip = re.sub(r'<span class="searchmatch">(.*?)</span>', r"[[MARK]]\1[[/MARK]]", raw_snippet)
        safe_snip = re.sub(r"<[^>]+>", "", safe_snip)
        safe_snip = html.escape(html.unescape(safe_snip))
        safe_snip = safe_snip.replace("[[MARK]]", "<mark>").replace("[[/MARK]]", "</mark>")

        page_url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
        ts = str(item.get("timestamp", ""))[:10]
        results.append(
            {
                "id": f"wiki-{item.get('pageid', idx)}",
                "url": page_url,
                "domain": "en.wikipedia.org",
                "title": title,
                "title_html": html.escape(title),
                "summary": re.sub(r"<[^>]+>", "", safe_snip),
                "snippet": safe_snip + "…",
                "body": re.sub(r"<[^>]+>", "", safe_snip),
                "category": "web",
                "tags": ["wikipedia", "live-web"],
                "image_url": "",
                "source": "wikipedia",
                "origin": "web",
                "pagerank": 0.92,
                "word_count": int(item.get("wordcount", 0)),
                "published_at": ts or "2026-01-01",
                "score": {
                    "total": round(4.0 - idx * 0.25, 3),
                    "bm25": round(2.5 - idx * 0.2, 3),
                    "authority": 1.29,
                    "freshness": 0.21,
                    "title_bonus": 0.0,
                },
            }
        )
    return {
        "results": results,
        "status": "online",
        "message": f"Fetched {len(results)} live Wikipedia results",
    }
