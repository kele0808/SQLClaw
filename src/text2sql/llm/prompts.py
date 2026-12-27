"""Resolve the same prompt set in source checkouts and installed wheels."""

import hashlib
from pathlib import Path

import yaml

from text2sql.llm.base import LLMTask

_FILES: dict[LLMTask, str] = {
    "understand": "understanding.yaml",
    "edit_ir": "edit_ir.yaml",
    "fallback_sql": "fallback_sql.yaml",
    "repair_ir": "repair_ir.yaml",
    "repair_sql": "repair_sql.yaml",
    "explain": "explanation.yaml",
}
_PACKAGED = Path(__file__).with_name("prompt_files")
_ROOT = _PACKAGED if _PACKAGED.is_dir() else Path(__file__).resolve().parents[3] / "prompts"


def prompt_version(directory: Path = _ROOT) -> str:
    """Hash bytes in lexical order, independent of filesystem traversal."""
    files = sorted(directory.glob("*.yaml"))
    if not files or (directory == _ROOT and not set(_FILES.values()) <= {f.name for f in files}):
        raise ValueError("incomplete prompt set")
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.read_bytes())
    return "p_" + digest.hexdigest()[:12]


def load_prompt(task: LLMTask) -> str:
    data = yaml.safe_load((_ROOT / _FILES[task]).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("instructions"), str):
        raise ValueError("invalid prompt")
    return str(data["instructions"]).strip()
