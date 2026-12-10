"""Configuration schemas for DataHarvest Pro using Pydantic v2."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator


FieldType = Literal["str", "int", "float", "bool", "url", "iso_date", "email", "phone", "compact_int"]
InvalidFieldPolicy = Literal["reject_record", "nullify_field"]
AdapterType = Literal[
    "static_html",
    "paginated_html",
    "json_api",
    "js_spa",
    "source_alpha_directory",
    "source_beta_api",
    "source_gamma_hybrid",
]
FetcherType = Literal["httpx", "scrapy", "playwright_auto", "playwright_always"]
ParserEngine = Literal["selectolax", "bs4"]
PaginationMode = Literal["none", "next_selector", "json_cursor", "page_param"]


class FieldRule(BaseModel):
    """Declarative extraction and validation rule for a single field."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1)
    selector: str | None = None
    attribute: str | None = None
    static_value: Any = None
    field_type: FieldType = "str"
    required: bool = False
    on_invalid: InvalidFieldPolicy = "reject_record"
    min_value: float | None = None
    max_value: float | None = None
    pattern: str | None = None


class PaginationRule(BaseModel):
    """Pagination discovery strategy for listing pages or API endpoints."""

    model_config = ConfigDict(extra="forbid")

    mode: PaginationMode = "none"
    next_selector: str | None = None
    next_attribute: str = "href"
    json_next_path: str | None = None
    cursor_param: str = "cursor"
    page_param: str = "page"
    max_pages: int = Field(default=250_000, ge=1)


class SiteConfig(BaseModel):
    """Complete declarative configuration for a target website."""

    model_config = ConfigDict(extra="forbid")

    site_id: str = Field(..., pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(..., min_length=1)
    enabled: bool = True
    adapter_type: AdapterType | str = Field(default="static_html", min_length=1)
    fetcher_type: FetcherType = "httpx"
    parser_engine: ParserEngine = "selectolax"
    base_url: str = Field(..., min_length=4)
    seed_urls: list[str] = Field(default_factory=list)
    sitemap_url: str | None = None
    respect_robots_txt: bool = True
    item_container_selector: str | None = None
    detail_link_selector: str | None = None
    detail_link_attribute: str = "href"
    wait_for_selector: str | None = None
    unique_key_fields: list[str] = Field(default_factory=lambda: ["external_id"])
    fields: list[FieldRule] = Field(default_factory=list)
    pagination: PaginationRule = Field(default_factory=PaginationRule)
    rate_limit_rps: float = Field(default=25.0, gt=0.0)
    max_concurrency: int = Field(default=16, ge=1, le=512)
    request_timeout_s: float = Field(default=15.0, gt=0.1)
    max_retries: int = Field(default=3, ge=0, le=20)
    headers: dict[str, str] = Field(default_factory=dict)
    expected_total_records: int | None = None
    sheet_tab_name: str | None = None

    @field_validator("unique_key_fields")
    @classmethod
    def _ensure_non_empty_keys(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("unique_key_fields must contain at least one field name")
        return value

    def effective_sheet_tab(self) -> str:
        return self.sheet_tab_name or self.site_id[:95]


class SheetsSyncConfig(BaseModel):
    """Google Sheets synchronization settings."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    spreadsheet_id: str | None = None
    credentials_env_var: str = "DATAHARVEST_SHEETS_CREDENTIALS_PATH"
    credentials_path: str | None = None
    target_worksheet_name: str | None = None
    batch_size: int = Field(default=2000, ge=1, le=10000)
    max_batch_payload_bytes: int = Field(default=2_000_000, ge=16_384, le=8_000_000)
    max_rows_per_tab: int = Field(default=250_000, ge=10, le=2_000_000)
    max_retries: int = Field(default=5, ge=0, le=15)
    base_backoff_s: float = Field(default=0.5, gt=0.0)
    max_backoff_s: float = Field(default=30.0, gt=0.0)
    summary_tab_name: str = "Quality_Summary"
    sync_during_extraction: bool = False
    column_mapping: dict[str, str] = Field(default_factory=dict)
    ordered_columns: list[str] | None = None
    unique_key_column: str | None = None
    include_metadata_columns: bool = True
    quota_writes_per_minute: int = Field(default=55, ge=5, le=600)


class PlatformConfig(BaseModel):
    """Root configuration for DataHarvest Pro."""

    model_config = ConfigDict(extra="forbid")

    db_path: str = "data/dataharvest.db"
    log_dir: str = "logs"
    export_dir: str = "exports"
    user_agent: str = "DataHarvestPro/1.0 (+https://dataharvest.local/policy)"
    global_max_concurrency: int = Field(default=64, ge=1, le=1024)
    db_batch_size: int = Field(default=500, ge=1, le=10000)
    checkpoint_interval_pages: int = Field(default=100, ge=1)
    lease_timeout_s: int = Field(default=120, ge=5)
    min_free_disk_mb: float = Field(default=50.0, ge=0.0)
    empty_page_warning_threshold: int = Field(default=8, ge=2)
    pause_on_broken_adapter: bool = False
    sites: list[SiteConfig] = Field(default_factory=list)
    sheets: SheetsSyncConfig = Field(default_factory=SheetsSyncConfig)

    @classmethod
    def from_file(cls, path: str | Path) -> PlatformConfig:
        file_path = Path(path)
        raw_text = file_path.read_text(encoding="utf-8")
        if file_path.suffix.lower() in {".yaml", ".yml"}:
            payload: dict[str, Any] = yaml.safe_load(raw_text) or {}
        else:
            payload = json.loads(raw_text)
        return cls.model_validate(payload)

    def to_yaml(self, path: str | Path) -> None:
        file_path = Path(path)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        payload = self.model_dump(mode="json")
        file_path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
