"""Check review dates against a Git tree without changing the working copy."""

import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from text2sql.semantic.loader import load_definitions
from text2sql.semantic.models import Reviewed, SemanticDefinitions


def _objects(defs: SemanticDefinitions) -> dict[str, Reviewed]:
    return {
        **{f"metric:{m.name}": m for m in defs.metrics},
        **{f"dimension:{d.name}": d for d in defs.dimensions},
        **{f"enum:{e.column}": e for e in defs.enums},
        **{f"example:{ex.id}": ex for ex in defs.examples},
    }


def stale_reviews(base: SemanticDefinitions | None, current: SemanticDefinitions) -> list[str]:
    previous = _objects(base) if base else {}
    stale = []
    for key, obj in _objects(current).items():
        old = previous.get(key)
        if obj.status != "VERIFIED" or obj == old:
            continue
        if (
            not obj.reviewed_at
            or not obj.owner
            or not obj.reviewer
            or obj.owner.strip().casefold() == obj.reviewer.strip().casefold()
            or (old and old.reviewed_at and old.reviewed_at >= obj.reviewed_at)
        ):
            stale.append(key)
    return sorted(stale)


def read_base(directory: Path, ref: str) -> SemanticDefinitions | None:
    git = shutil.which("git")
    if not git:
        raise ValueError("Git unavailable")

    def read(*args: str) -> bytes:
        try:
            return subprocess.check_output(  # noqa: S603 - explicit argv and resolved revision
                [git, *args], stderr=subprocess.DEVNULL, timeout=10
            )
        except subprocess.SubprocessError:
            raise ValueError("cannot read Git baseline") from None

    root = Path(read("rev-parse", "--show-toplevel").decode().strip())
    prefix = directory.resolve().relative_to(root)
    revision = read("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    files = read("ls-tree", "-rz", "--name-only", "--full-tree", revision, "--", prefix.as_posix())
    if not files:
        return None
    with TemporaryDirectory() as folder:
        for name in files.decode().split("\0"):
            if name.endswith(".yaml"):
                target = Path(folder) / Path(name).relative_to(prefix)
                if not target.resolve().is_relative_to(folder):
                    raise ValueError("invalid model path")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(read("show", f"{revision}:{name}"))
        return load_definitions(Path(folder))
