"""Unified AI providers router & smart switcher facade.

Exposes the single-source routing implementation from providers_client cleanly
without duplicating logic across modules.
"""
from .providers_client import (
    ALL_SMART_PROVIDERS,
    BETTER_MODE_PROVIDERS,
    DEFAULT_PROVIDER_BY_MODE,
    ENHANCEMENT_PROVIDERS,
    FAST_MODE_PROVIDERS,
    ProviderUnavailable,
    enhance_image,
    get_available_models,
    get_mode_model_matrix,
    route_ai,
    smart_switch_status,
    sync_available_models,
)

__all__ = [
    "ALL_SMART_PROVIDERS",
    "BETTER_MODE_PROVIDERS",
    "DEFAULT_PROVIDER_BY_MODE",
    "ENHANCEMENT_PROVIDERS",
    "FAST_MODE_PROVIDERS",
    "ProviderUnavailable",
    "enhance_image",
    "get_available_models",
    "get_mode_model_matrix",
    "route_ai",
    "smart_switch_status",
    "sync_available_models",
]
