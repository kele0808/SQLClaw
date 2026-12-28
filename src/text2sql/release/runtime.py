"""Runtime identity shared by candidate builders, evaluation workers and publishers."""

from dataclasses import dataclass

from text2sql.core.config import get_settings
from text2sql.llm.base import get_llm_provider
from text2sql.llm.prompts import prompt_version


@dataclass(frozen=True)
class RuntimeVersions:
    prompt_version: str
    model_version: str

    def matches(self, prompt: str | None, model: str | None) -> bool:
        return self.prompt_version == prompt and self.model_version == model


def current_versions() -> RuntimeVersions:
    # A configured model alias identifies the deployment contract, not remote weights.
    provider = get_llm_provider(get_settings())
    return RuntimeVersions(prompt_version(), f"{provider.name}:{provider.model}")
