"""Start the real server over stdio and call both tools.

Run: uv run --frozen python -m unittest discover -s tests -v
Set SERVER_PYTHON to test another installation, e.g. a freshly built wheel.
"""

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_PYTHON = os.environ.get("SERVER_PYTHON", sys.executable)
OMNISEARCH_PORT = 51361  # hard-coded in server.py
HIT = '[{"score": 1, "basename": "노트", "excerpt": "", "path": "/노트.md"}]'


class FakeOmnisearch(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(HIT.encode())

    def log_message(self, *args):
        pass


class StartupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name)
        (self.vault / "노트.md").write_text("안녕", encoding="utf-8")

    def test_exits_cleanly_when_client_disconnects(self):
        result = subprocess.run(
            [SERVER_PYTHON, "-m", "mcp_server_obsidian_omnisearch", str(self.vault)],
            input="",
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_calls_both_tools(self):
        # Never query a real Omnisearch: skip if anything already answers.
        try:
            socket.create_connection(("localhost", OMNISEARCH_PORT), 1).close()
        except OSError:
            pass
        else:
            self.skipTest(f"port {OMNISEARCH_PORT} is in use")

        server = HTTPServer(("127.0.0.1", OMNISEARCH_PORT), FakeOmnisearch)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        async def run():
            params = StdioServerParameters(
                command=SERVER_PYTHON,
                args=["-m", "mcp_server_obsidian_omnisearch", str(self.vault)],
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    search = await session.call_tool(
                        "obsidian_notes_search", {"query": "노트"}
                    )
                    note = await session.call_tool(
                        "read_note", {"filepath": str(self.vault / "노트.md")}
                    )
                    return search, note

        search, note = asyncio.run(asyncio.wait_for(run(), 60))
        self.assertIn("<title>노트</title>", "".join(c.text for c in search.content))
        self.assertEqual([c.text for c in note.content], ["안녕"])


if __name__ == "__main__":
    unittest.main()
