"""Registry mapping SiteConfig definitions to WebsiteExtractionAdapter implementations."""

from __future__ import annotations

from typing import Type

from dataharvest.adapters.base import WebsiteExtractionAdapter
from dataharvest.adapters.configurable_html import ConfigurableHtmlAdapter
from dataharvest.adapters.js_spa import JsSpaAdapter
from dataharvest.adapters.json_api import JsonApiAdapter
from dataharvest.config import SiteConfig


class AdapterRegistry:
    """Extensible registry for website extraction adapters."""

    _custom_adapters: dict[str, Type[WebsiteExtractionAdapter]] = {}

    @classmethod
    def register(cls, key: str, adapter_cls: Type[WebsiteExtractionAdapter]) -> None:
        """Register a custom WebsiteExtractionAdapter by site_id or adapter_type."""
        cls._custom_adapters[key] = adapter_cls

    @classmethod
    def create(cls, site_config: SiteConfig) -> WebsiteExtractionAdapter:
        if site_config.site_id in cls._custom_adapters:
            return cls._custom_adapters[site_config.site_id](site_config)
        if site_config.adapter_type in cls._custom_adapters:
            return cls._custom_adapters[site_config.adapter_type](site_config)

        if site_config.adapter_type in ("static_html", "paginated_html"):
            return ConfigurableHtmlAdapter(site_config)
        if site_config.adapter_type == "json_api":
            return JsonApiAdapter(site_config)
        if site_config.adapter_type == "js_spa":
            return JsSpaAdapter(site_config)
        raise ValueError(f"Unknown adapter_type: {site_config.adapter_type!r}")
