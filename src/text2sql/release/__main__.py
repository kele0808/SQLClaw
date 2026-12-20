"""`uv run python -m text2sql.release <command>`."""

import sys

from text2sql.release.cli import main

if __name__ == "__main__":
    sys.exit(main())
