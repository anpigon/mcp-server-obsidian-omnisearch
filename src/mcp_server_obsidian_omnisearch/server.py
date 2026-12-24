from fastmcp import FastMCP
from pathlib import Path
from urllib.parse import quote
import requests
import os


def resolve_note_path(vault_path: str, filepath: str) -> Path:
    """Resolve filepath and make sure it is a readable note inside the vault.

    Symlinks and ".." are resolved before checking. Hidden files and folders
    (.obsidian, .git, .trash, ...) are not notes. Every rejection raises the
    same error so that it reveals nothing about what exists on disk.
    """
    try:
        vault = Path(os.path.realpath(vault_path))
        note = Path(os.path.realpath(os.path.join(vault, filepath)))
        parts = note.relative_to(vault).parts  # ValueError if outside
        if not any(part.startswith(".") for part in parts) and note.is_file():
            return note
    except (OSError, ValueError):
        pass
    raise ValueError("Not a readable note inside the vault.")


def serve(obsidian_vault_path: str):
    # Search results must stay valid for read_note, which resolves relative
    # paths against the vault rather than the working directory.
    obsidian_vault_path = os.path.join(os.getcwd(), obsidian_vault_path)
    mcp = FastMCP("obsidian-omnisearch", log_level="ERROR")

    @mcp.tool()
    def obsidian_notes_search(query: str):
        """Search Obsidian(옵시디언) notes and return absolute paths to the matching notes.
        The returned paths can be used with the read_note tool to view the note contents.
        """
        try:
            search_url: str = "http://localhost:51361/search?q={query}"
            response = requests.get(search_url.format(query=quote(query)))
            response.raise_for_status()  # Raise an exception for bad status codes
            json_response = response.json()
            sorted_results = sorted(
                json_response, key=lambda x: x["score"], reverse=True
            )
            return [
                f"<title>{item['basename']}</title>\n"
                f"<excerpt>{item['excerpt']}</excerpt>\n"
                f"<score>{item['score']}</score>\n"
                f"<filepath>{os.path.join(obsidian_vault_path, item['path'].lstrip('/'))}</filepath>"
                for item in sorted_results
            ]

        except Exception:
            return []

    @mcp.tool()
    def read_note(filepath: str):
        """Read and return the contents of an Obsidian note inside the vault."""
        note = resolve_note_path(obsidian_vault_path, filepath)
        with open(note, "r", encoding="utf-8") as f:
            content = f.read()
        return content

    mcp.run()
