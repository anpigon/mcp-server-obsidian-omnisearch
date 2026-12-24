import os

# The FastMCP() constructor no longer accepts log_level (fastmcp 3+). The
# environment variable works with old and new releases, but it must be set
# before fastmcp is imported. A value set by the user wins.
os.environ.setdefault("FASTMCP_LOG_LEVEL", "ERROR")

from .server import serve  # noqa: E402


def main():
    import sys

    if len(sys.argv) < 2:
        print("Usage: python server.py <obsidian_vault_path>")
        sys.exit(1)

    obsidian_vault_path = sys.argv[1]
    serve(obsidian_vault_path)


if __name__ == "__main__":
    main()
