"""`uv run python -m text2sql.graph <command>`."""

import sys

from text2sql.graph.cli import main

if __name__ == "__main__":
    sys.exit(main())
