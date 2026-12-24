"""Drive the real server over stdio with a throwaway vault.

Run: uv run --frozen python -m unittest discover -s tests -v
Set SERVER_PYTHON to test another installation, e.g. a freshly built wheel.
"""

import asyncio
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_server_obsidian_omnisearch import server

OMNISEARCH_PORT = 51361  # hard-coded in server.py
SECRET = "OUTSIDE-SECRET-CONTENT"


def call_tools(vault, calls, cwd=None):
    """Return [(is_error, texts)] for each (tool, arguments) call."""

    async def run():
        params = StdioServerParameters(
            command=os.environ.get("SERVER_PYTHON", sys.executable),
            args=["-m", "mcp_server_obsidian_omnisearch", str(vault)],
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                results = []
                for name, arguments in calls:
                    result = await session.call_tool(name, arguments)
                    results.append((result.isError, [c.text for c in result.content]))
                return results

    previous = os.getcwd()
    os.chdir(cwd or previous)  # the server inherits our working directory
    try:
        return asyncio.run(asyncio.wait_for(run(), 30))
    finally:
        os.chdir(previous)


def read_note(vault, *paths):
    return call_tools(vault, [("read_note", {"filepath": str(p)}) for p in paths])


class ReadNoteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.vault = self.tmp / "vault"
        self.outside = self.tmp / "outside"
        self.sibling = self.tmp / "vault-evil"
        for directory in (
            self.vault / "폴더",
            self.vault / ".obsidian",
            self.outside,
            self.sibling,
        ):
            directory.mkdir(parents=True)

        (self.vault / "note.md").write_text("hello", encoding="utf-8")
        (self.vault / "폴더" / "한글 노트.md").write_text(
            "안녕하세요", encoding="utf-8"
        )
        (self.vault / ".obsidian" / "data.json").write_text(SECRET, encoding="utf-8")
        (self.vault / ".hidden.md").write_text(SECRET, encoding="utf-8")
        (self.outside / "secret.md").write_text(SECRET, encoding="utf-8")
        (self.sibling / "secret.md").write_text(SECRET, encoding="utf-8")
        (self.vault / "link.md").symlink_to(self.outside / "secret.md")
        (self.vault / "linked-folder").symlink_to(self.outside)
        (self.vault / "settings.md").symlink_to(self.vault / ".obsidian" / "data.json")
        (self.vault / "alias.md").symlink_to(self.vault / "note.md")

    def assert_rejected(self, *paths):
        results = read_note(self.vault, *paths)
        for path, (is_error, texts) in zip(paths, results):
            with self.subTest(path=str(path)):
                self.assertTrue(is_error, texts)
                self.assertNotIn(SECRET, "".join(texts))
        return results

    def test_reads_notes_inside_vault(self):
        results = read_note(
            self.vault,
            self.vault / "note.md",
            "note.md",
            self.vault / "폴더" / "한글 노트.md",
            "폴더/../note.md",
            self.vault / "alias.md",
        )
        expected = ["hello", "hello", "안녕하세요", "hello", "hello"]
        self.assertEqual(results, [(False, [text]) for text in expected])

    def test_rejects_paths_outside_vault(self):
        self.assert_rejected(
            self.outside / "secret.md",
            "../outside/secret.md",
            f"{self.vault}/../outside/secret.md",
            self.sibling / "secret.md",
            "../vault-evil/secret.md",
            self.vault / "link.md",
            self.vault / "linked-folder" / "secret.md",
        )

    def test_rejects_hidden_files(self):
        self.assert_rejected(".obsidian/data.json", ".hidden.md", "settings.md")

    def test_errors_do_not_reveal_what_exists(self):
        results = self.assert_rejected(
            self.outside / "secret.md",
            self.outside / "missing.md",
            self.outside,
            "missing.md",
            "폴더",
            "",
            "bad\0name.md",
        )
        self.assertEqual(len({tuple(texts) for _, texts in results}), 1, results)

    @unittest.skipIf(
        os.name == "nt" or os.geteuid() == 0, "needs POSIX permissions as non-root"
    )
    def test_unreadable_note_looks_like_any_other_rejection(self):
        (self.vault / "locked.md").write_text("hello", encoding="utf-8")
        (self.vault / "locked.md").chmod(0)
        results = self.assert_rejected("locked.md", "missing.md")
        self.assertEqual(results[0], results[1])

    @unittest.skipIf(os.name == "nt", "no dir_fd support on Windows")
    def test_link_swapped_in_after_the_check_is_not_followed(self):
        (self.outside / "한글 노트.md").write_text(SECRET, encoding="utf-8")
        check = server.resolve_note_path

        def swap(target, replacement):
            def check_then_swap(*args):
                checked = check(*args)
                target.rename(self.tmp / "moved-away")
                target.symlink_to(replacement)
                return checked

            return check_then_swap

        for path, target, replacement in (
            ("note.md", self.vault / "note.md", self.outside / "secret.md"),
            ("폴더/한글 노트.md", self.vault / "폴더", self.outside),
        ):
            with self.subTest(path=path):
                with mock.patch.object(
                    server, "resolve_note_path", swap(target, replacement)
                ):
                    with self.assertRaisesRegex(ValueError, "Not a readable note"):
                        server.read_vault_note(str(self.vault), path)
                (self.tmp / "moved-away").rename(self.tmp / f"old-{target.name}")

    def test_vault_given_through_symlink(self):
        link = self.tmp / "vault-link"
        link.symlink_to(self.vault)
        results = read_note(link, link / "note.md", self.vault / "note.md")
        self.assertEqual(results, [(False, ["hello"])] * 2)


class SearchThenReadTest(unittest.TestCase):
    def setUp(self):
        # Never query a real Omnisearch: skip if anything already answers.
        try:
            socket.create_connection(("localhost", OMNISEARCH_PORT), 1).close()
        except OSError:
            pass
        else:
            self.skipTest(f"port {OMNISEARCH_PORT} is in use")

        hit = {
            "score": 1,
            "basename": "한글 노트",
            "excerpt": "",
            "path": "/폴더/한글 노트.md",
        }
        body = json.dumps([hit]).encode()

        class FakeOmnisearch(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", OMNISEARCH_PORT), FakeOmnisearch)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "vault" / "폴더").mkdir(parents=True)
        (self.tmp / "vault" / "폴더" / "한글 노트.md").write_text(
            "안녕", encoding="utf-8"
        )

    def check(self, vault, cwd=None):
        query = ("obsidian_notes_search", {"query": "한글"})
        [(_, texts)] = call_tools(vault, [query], cwd)
        path = "".join(texts).split("<filepath>")[1].split("</filepath>")[0]
        self.assertTrue(os.path.isabs(path), path)
        results = call_tools(vault, [("read_note", {"filepath": path})], cwd)
        self.assertEqual(results, [(False, ["안녕"])])

    def test_absolute_vault_path(self):
        self.check(self.tmp / "vault")

    def test_relative_vault_path(self):
        self.check("vault", cwd=self.tmp)


if __name__ == "__main__":
    unittest.main()
