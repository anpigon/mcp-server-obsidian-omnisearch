from fastmcp import FastMCP
from pathlib import Path
from urllib.parse import quote
import requests
import os
import stat

REJECTED = "Not a readable note inside the vault."


def resolve_note_path(vault_path: str, filepath: str) -> tuple[Path, Path]:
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
            return vault, note
    except (OSError, ValueError):
        pass
    raise ValueError(REJECTED)


def open_checked_note(vault: Path, note: Path) -> int:
    """Open a path returned by resolve_note_path and return its descriptor.

    That path contains no symlinks, so one found now was swapped in after the
    check. Each component is opened relative to its parent without following
    links. Windows has no dir_fd support and opens the path directly.
    """
    if os.open not in os.supports_dir_fd:
        return os.open(note, os.O_RDONLY)

    *folders, name = note.relative_to(vault).parts
    directory = os.open(vault, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for folder in folders:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            child = os.open(folder, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        # O_NONBLOCK: do not hang if a FIFO was swapped in.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        return os.open(name, flags, dir_fd=directory)
    finally:
        os.close(directory)


def read_vault_note(vault_path: str, filepath: str) -> str:
    vault, note = resolve_note_path(vault_path, filepath)
    try:
        descriptor = open_checked_note(vault, note)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError(REJECTED)
            with open(descriptor, encoding="utf-8", closefd=False) as f:
                return f.read()
        finally:
            os.close(descriptor)
    except OSError:
        raise ValueError(REJECTED) from None


def serve(obsidian_vault_path: str):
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
            # Absolute even if the vault argument is relative, because
            # read_note resolves relative paths against the vault.
            vault = os.path.join(os.getcwd(), obsidian_vault_path)
            return [
                f"<title>{item['basename']}</title>\n"
                f"<excerpt>{item['excerpt']}</excerpt>\n"
                f"<score>{item['score']}</score>\n"
                f"<filepath>{os.path.join(vault, item['path'].lstrip('/'))}</filepath>"
                for item in sorted_results
            ]

        except Exception:
            return []

    @mcp.tool()
    def read_note(filepath: str):
        """Read and return the contents of an Obsidian note inside the vault."""
        return read_vault_note(obsidian_vault_path, filepath)

    mcp.run()
