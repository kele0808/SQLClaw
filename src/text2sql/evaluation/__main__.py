"""`uv run python -m text2sql.evaluation <command>`."""

import sys

from text2sql.evaluation.cli import main

if __name__ == "__main__":
    sys.exit(main())
