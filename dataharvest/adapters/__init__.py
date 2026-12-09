"""Website-specific extraction adapters."""

from dataharvest.adapters.base import ParseResult, RawExtractedRecord, WebsiteExtractionAdapter
from dataharvest.adapters.configurable_html import ConfigurableHtmlAdapter
from dataharvest.adapters.js_spa import JsSpaAdapter
from dataharvest.adapters.json_api import JsonApiAdapter
from dataharvest.adapters.registry import AdapterRegistry

__all__ = [
    "AdapterRegistry",
    "ConfigurableHtmlAdapter",
    "JsSpaAdapter",
    "JsonApiAdapter",
    "ParseResult",
    "RawExtractedRecord",
    "WebsiteExtractionAdapter",
]
