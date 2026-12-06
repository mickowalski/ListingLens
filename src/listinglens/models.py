"""Select the model used by ListingLens agents from the environment."""

import os

from pydantic_ai.exceptions import UserError
from pydantic_ai.models import Model, infer_model


class ModelConfigurationError(ValueError):
    """The configured provider or model could not be loaded."""


def configured_model() -> Model:
    provider = os.environ.get("LISTINGLENS_MODEL_PROVIDER", "openai").strip().lower()
    model_name = os.environ.get("LISTINGLENS_MODEL", "").strip()
    if provider not in {"openai", "ollama"}:
        raise ModelConfigurationError("Set LISTINGLENS_MODEL_PROVIDER to openai or ollama.")
    if not model_name:
        raise ModelConfigurationError("Set LISTINGLENS_MODEL to a model available from your provider.")
    required_setting = {"openai": "OPENAI_API_KEY", "ollama": "OLLAMA_BASE_URL"}[provider]
    if not os.environ.get(required_setting, "").strip():
        raise ModelConfigurationError(f"Set {required_setting} to use the configured model provider.")

    try:
        return infer_model(f"{provider}:{model_name}")
    except (UserError, ValueError):
        raise ModelConfigurationError("Check the configured model name and provider connection settings.") from None
