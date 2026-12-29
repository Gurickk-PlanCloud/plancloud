"""Automated test suite for PlanCloud search engine backend & live FastAPI server."""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import uvicorn

from backend import database
from backend.main import app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class PlanCloudAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_dir = tempfile.TemporaryDirectory()
        os.environ["PLANCLOUD_DB"] = str(Path(cls.tmp_dir.name) / "test.db")
        database.init_db(seed=True)
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        config = uvicorn.Config(app, host="127.0.0.1", port=cls.port, log_level="error")
        cls.server = uvicorn.Server(config)
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"{cls.base}/api/health", timeout=1) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.should_exit = True
        cls.thread.join(timeout=5)
        os.environ.pop("PLANCLOUD_DB", None)
        cls.tmp_dir.cleanup()

    def _get(self, path: str, params: dict | None = None) -> tuple[int, str]:
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")

    def _req(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_health_and_seed(self) -> None:
        code, body = self._get("/api/health")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual(data["status"], "ok")
        self.assertGreaterEqual(data["documents"], 25)

    def test_ranked_search_and_knowledge_panel(self) -> None:
        code, body = self._get("/api/search", {"q": "bm25"})
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertGreater(data["total"], 0)
        self.assertIsNotNone(data["knowledge"])
        self.assertEqual(data["knowledge"]["title"], "Okapi BM25")
        self.assertIn("<mark>", data["results"][0]["snippet"].lower())

    def test_operators_site_type_phrase(self) -> None:
        code, body = self._get("/api/search", {"q": 'site:plancloud.dev type:docs "inverted index"'})
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertGreater(data["total"], 0)
        for item in data["results"]:
            self.assertIn("plancloud.dev", item["domain"])
            self.assertEqual(item["category"], "docs")

    def test_typo_did_you_mean(self) -> None:
        _, body = self._get("/api/search", {"q": "planclod"})
        data = json.loads(body)
        self.assertEqual(data["did_you_mean"], "plancloud")

    def test_suggest_autocomplete(self) -> None:
        _, body = self._get("/api/suggest", {"q": "plan"})
        data = json.loads(body)
        self.assertGreater(len(data["suggestions"]), 0)

    def test_document_crud_and_pagerank(self) -> None:
        code, created = self._req(
            "POST",
            "/api/documents",
            {
                "url": "note://workspace/test-custom-note",
                "title": "Zeppelin Cloud Rollout Plan",
                "category": "notes",
                "tags": "zeppelin, rollout",
                "body": "Detailed rollout steps for the zeppelin cloud launch checklist.",
            },
        )
        self.assertEqual(code, 201)
        doc_id = created["document"]["id"]

        _, body = self._get("/api/search", {"q": "zeppelin"})
        self.assertEqual(json.loads(body)["total"], 1)

        code, pr = self._req("POST", "/api/pagerank")
        self.assertEqual(code, 200)
        self.assertEqual(pr["status"], "recomputed")

        code, deleted = self._req("DELETE", f"/api/documents/{doc_id}")
        self.assertEqual(code, 200)
        self.assertTrue(deleted["deleted"])

        _, body = self._get("/api/search", {"q": "zeppelin"})
        self.assertEqual(json.loads(body)["total"], 0)

    def test_file_upload_markdown(self) -> None:
        boundary = "----PlanCloudTestBoundary"
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"category\"\r\n\r\nnotes\r\n",
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"tags\"\r\n\r\nquantum, uploaded\r\n",
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"quantum-guide.md\"\r\nContent-Type: text/markdown\r\n\r\n# Quantum Planning Guide\nThis guide covers quantum sprint planning.\r\n",
            f"--{boundary}--\r\n",
        ]
        payload = "".join(parts).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base}/api/upload",
            data=payload,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 201)
            doc = json.loads(resp.read().decode("utf-8"))["document"]
            self.assertEqual(doc["title"], "Quantum Planning Guide")

        _, body = self._get("/api/search", {"q": "quantum sprint"})
        self.assertEqual(json.loads(body)["total"], 1)

    def test_crawler_blocks_ssrf_loopback(self) -> None:
        code, res = self._req(
            "POST",
            "/api/crawl",
            {"url": f"{self.base}/api/health", "max_pages": 1, "max_depth": 0},
        )
        self.assertEqual(code, 200)
        self.assertEqual(res["job"]["pages_indexed"], 0)
        self.assertGreater(res["job"]["pages_failed"], 0)

    def test_frontend_and_images_served(self) -> None:
        code, html_body = self._get("/")
        self.assertEqual(code, 200)
        self.assertIn("PlanCloud", html_body)
        with urllib.request.urlopen(f"{self.base}/assets/plancloud_arch_diagram.jpg", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertGreater(len(resp.read()), 10_000)


if __name__ == "__main__":
    unittest.main()
