# PlanCloud Search Engine

A fast, Google-inspired hybrid search engine combining:

- **SQLite FTS5 + Porter Stemming** with weighted BM25 ranking
- **Iterative PageRank** authority scoring over the link graph (`d = 0.85`, 25 passes)
- **Polite BFS Web Crawler** with SSRF protection & `robots.txt` compliance
- **Private Workspace Indexing** (manual notes/docs + `.md`, `.txt`, `.html`, `.csv`, `.json` file uploads)
- **Optional Live Metasearch** against the public Wikipedia Search API (`Hybrid` and `Web` modes)
- **Google-style UI**: multi-color PlanCloud wordmark, pill search bar with autocomplete & voice input, *I'm Feeling Lucky*, vertical tabs (`All`, `Images`, `News`, `Docs`, `Notes`, `Web`), right-hand Knowledge Panel, App Launcher, light/dark mode, and classic numbered pagination.

## Run Locally

```bash
cd /home/antigravity/plancloud
uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

Then visit `http://localhost:8000`.

## Query Operators

| Operator | Example | Effect |
| --- | --- | --- |
| `"..."` | `"inverted index"` | Exact phrase match |
| `-term` | `search -legacy` | Exclude term |
| `site:` | `site:plancloud.dev` | Filter by domain |
| `type:` / `in:` | `type:docs bm25` | Filter by vertical tab |
| `tag:` | `tag:roadmap` | Filter by indexed tag |
| `after:` | `after:2026-12-01` | Published on or after date |

## Tests

```bash
python3 -m unittest discover -s tests -v
```
