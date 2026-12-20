"""Read repository-owned definitions with stable ordering and explicit top-level keys."""

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from text2sql.semantic.models import SemanticDefinitions, SemanticIssue, SemanticLoadError
from text2sql.semantic.validation import build_semantic_model as build_semantic_model


def _read(path: Path, key: str | None = None) -> Any:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or key and set(value) != {key}:
        raise ValueError(f"invalid wrapper in {path.name}")
    return value[key] if key else value


def load_definitions(semantic_dir: Path) -> SemanticDefinitions:
    try:
        data = {
            key: _read(semantic_dir / f"{key}.yaml", key)
            for key in ("model", "columns", "enums", "terms")
        }
        data["defaults"] = _read(semantic_dir / "defaults.yaml")
        for key in ("metric", "dimension", "example"):
            items = []
            for path in sorted((semantic_dir / f"{key}s").glob("*.yaml")):
                obj = _read(path, key)
                if not isinstance(obj, dict):
                    raise ValueError(f"invalid {path.name}")
                if key == "example" and obj.get("id") != path.stem:
                    raise SemanticLoadError(
                        (SemanticIssue("EXAMPLE", path.stem, "EXAMPLE_ID", "filename mismatch"),)
                    )
                items.append(obj)
            data[f"{key}s"] = items
        return SemanticDefinitions.model_validate(data)
    except (yaml.YAMLError, ValueError, OSError) as exc:
        detail = "invalid semantic YAML"
        if isinstance(exc, ValidationError):
            detail = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors())
        elif isinstance(exc, OSError):
            detail = str(exc.filename)
        raise SemanticLoadError(
            (SemanticIssue("DEFAULTS", semantic_dir.name, "INVALID_YAML", detail),)
        ) from exc
