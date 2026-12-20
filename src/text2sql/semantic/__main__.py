"""`uv run python -m text2sql.semantic <command>`."""

import sys

from text2sql.semantic.cli import main

if __name__ == "__main__":
    sys.exit(main())
