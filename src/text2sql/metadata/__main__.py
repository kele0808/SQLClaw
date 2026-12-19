"""`uv run python -m text2sql.metadata <command>`."""

import sys

from text2sql.metadata.cli import main

if __name__ == "__main__":
    sys.exit(main())
