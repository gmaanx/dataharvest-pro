"""Live Preflight Validation Service verifying robots.txt, PII policy, network latency, Google Sheets auth, and disk space."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
import shutil
import statistics
import time
from typing import Any

import httpx

from dataharvest.config import PlatformConfig, SiteConfig
from dataharvest.discovery import DiscoveryManager, detect_access_restriction, extract_origin
from dataharvest.security import CredentialSecurityError, resolve_google_credentials
from dataharvest.services.pii_guard import evaluate_source_pii_policy, is_local_or_synthetic_host
from dataharvest.sheets_sync import GoogleSheetsApiTransport, LocalInMemorySheetsTransport


GOOGLE_SHEETS_DISCOVERY_URL = "https://sheets.googleapis.com/$discovery/rest?version=v4"


@dataclass(slots=True)
class SourcePreflightCheck:
    site_id: str
    site_name: str
    target_url: str
    status: str  # PASS | WARN | BLOCKED
    pii_policy_allowed: bool = True
    pii_policy_code: str | None = None
    robots_allowed: bool = True
    robots_reason: str | None = None
    crawl_delay_s: float | None = None
    http_status: int | None = None
    server_header: str | None = None
    access_restriction: str | None = None
    measured_rtt_ms: float | None = None
    permitted_rps: float | None = None
    estimated_70k_hours: float | None = None
    summary: str = ""
    notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SheetsPreflightCheck:
    destination_type: str
    status: str  # PASS | WARN | BLOCKED | NOT_APPLICABLE
    credentials_configured: bool = False
    credential_source: str | None = None
    service_account_email: str | None = None
    api_discovery_reachable: bool | None = None
    api_discovery_rtt_ms: float | None = None
    spreadsheet_accessible: bool | None = None
    spreadsheet_title: str | None = None
    existing_tabs: list[str] = field(default_factory=list)
    summary: str = ""
    error_detail: str | None = None


@dataclass(slots=True)
class StoragePreflightCheck:
    status: str  # PASS | WARN | BLOCKED
    db_path: str
    free_disk_gb: float
    writable: bool
    summary: str


@dataclass(slots=True)
class PreflightReport:
    generated_at: str
    demo_mode: bool
    overall_status: str  # READY | READY_WITH_WARNINGS | BLOCKED
    can_start: bool
    sources: list[SourcePreflightCheck] = field(default_factory=list)
    sheets: SheetsPreflightCheck = field(
        default_factory=lambda: SheetsPreflightCheck(destination_type="csv", status="NOT_APPLICABLE")
    )
    storage: StoragePreflightCheck = field(
        default_factory=lambda: StoragePreflightCheck(
            status="PASS", db_path="", free_disk_gb=0.0, writable=True, summary=""
        )
    )
    observed_median_rtt_ms: float | None = None
    aggregate_permitted_rps: float | None = None
    estimated_runtime_expected_s: float | None = None
    estimated_runtime_70k_s: float | None = None
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


async def probe_single_source_preflight(
    site: SiteConfig,
    client: httpx.AsyncClient,
    discovery: DiscoveryManager,
    sample_probes: int = 2,
) -> SourcePreflightCheck:
    """Inspect access policy, robots.txt, PII guard, and real network latency for one source."""
    target_url = site.seed_urls[0] if site.seed_urls else (site.sitemap_url or site.base_url)
    check = SourcePreflightCheck(
        site_id=site.site_id,
        site_name=site.name,
        target_url=target_url,
        status="PASS",
    )

    pii_decision = evaluate_source_pii_policy(target_url)
    check.pii_policy_allowed = pii_decision.allowed
    check.pii_policy_code = pii_decision.code

    # Always inspect public /robots.txt first (non-identifying policy check, never fetches profiles)
    robots_url = f"{extract_origin(target_url)}/robots.txt"
    try:
        r_robots = await client.get(robots_url, headers={"User-Agent": discovery.user_agent}, timeout=10.0)
        check.server_header = r_robots.headers.get("server")
        if r_robots.headers.get("cf-mitigated"):
            check.notes.append(f"Cloudflare mitigation header present: {r_robots.headers.get('cf-mitigated')}")
    except httpx.HTTPError as exc:
        check.notes.append(f"robots.txt probe network note: {type(exc).__name__}")

    allowed, robots_reason, crawl_delay = await discovery.check_url_allowed(
        target_url,
        client=client,
        respect_robots_txt=site.respect_robots_txt,
        enforce_pii_guard=False,
    )
    check.robots_allowed = allowed
    check.robots_reason = robots_reason
    check.crawl_delay_s = crawl_delay

    if crawl_delay is not None and crawl_delay > 0:
        check.notes.append(f"robots.txt advertises Crawl-delay: {crawl_delay:g}s (max {1.0 / crawl_delay:.2f} req/s).")
    if check.server_header and "cloudflare" in check.server_header.lower():
        check.notes.append("Origin sits behind Cloudflare (anti-bot challenges may occur at scale).")

    if not pii_decision.allowed:
        check.status = "BLOCKED"
        check.summary = pii_decision.reason or "Blocked by sensitive-PII collection safeguard."
        if not allowed:
            check.notes.append(f"Also restricted by robots.txt ({robots_reason}).")
        return check

    if not allowed:
        check.status = "BLOCKED"
        check.summary = f"Blocked by target website robots.txt policy ({robots_reason})."
        return check

    # Authorized & robots-permitted source: perform lightweight live HTTP RTT probes
    rtts_ms: list[float] = []
    probes_to_run = max(1, min(sample_probes, 3))
    for i in range(probes_to_run):
        if i > 0 and crawl_delay:
            await asyncio.sleep(min(crawl_delay, 1.0))
        t0 = time.perf_counter()
        try:
            resp = await client.get(
                target_url,
                headers={"User-Agent": discovery.user_agent, **site.headers},
                timeout=min(site.request_timeout_s, 12.0),
            )
            rtt_ms = (time.perf_counter() - t0) * 1000.0
            rtts_ms.append(rtt_ms)
            check.http_status = resp.status_code
            check.server_header = resp.headers.get("server") or check.server_header
            hdrs_low = {k.lower(): v for k, v in resp.headers.items()}
            restr = detect_access_restriction(resp.status_code, resp.text, hdrs_low)
            if restr:
                check.access_restriction = restr
                check.status = "BLOCKED"
                check.summary = f"Access restricted ({restr}, HTTP {resp.status_code}). Will not bypass."
                return check
            if resp.status_code >= 400:
                check.status = "BLOCKED" if resp.status_code in (401, 403, 404) else "WARN"
                check.summary = f"Target returned HTTP {resp.status_code}."
                if check.status == "BLOCKED":
                    return check
        except httpx.HTTPError as exc:
            check.status = "BLOCKED"
            check.summary = f"Live HTTP probe failed ({type(exc).__name__}: {exc})."
            return check

    if rtts_ms:
        med_rtt_ms = round(statistics.median(rtts_ms), 2)
        check.measured_rtt_ms = med_rtt_ms
        rtt_s = max(0.01, med_rtt_ms / 1000.0)

        # Calculate conservative permitted throughput honoring Crawl-delay, site config, and observed live RTT
        robots_rps = (1.0 / crawl_delay) if (crawl_delay and crawl_delay > 0) else site.rate_limit_rps
        is_local = is_local_or_synthetic_host(pii_decision.hostname)
        eff_conc = min(site.max_concurrency, 32 if is_local else 6)
        observed_rps = eff_conc / rtt_s
        permitted_rps = round(max(0.05, min(site.rate_limit_rps, robots_rps, observed_rps)), 2)
        check.permitted_rps = permitted_rps
        check.estimated_70k_hours = round((70_000.0 / permitted_rps) / 3600.0, 2)

        if crawl_delay and crawl_delay >= 2.0:
            check.status = "WARN"
            check.summary = (
                f"Reachable (HTTP {check.http_status}, {med_rtt_ms:.0f} ms RTT), throttled to "
                f"{permitted_rps:.2f} pages/sec by robots.txt Crawl-delay."
            )
        else:
            check.status = "PASS"
            check.summary = (
                f"Authorized & reachable (HTTP {check.http_status}, {med_rtt_ms:.0f} ms RTT, "
                f"est. permitted pace {permitted_rps:.1f} pages/sec)."
            )

    return check


async def check_sheets_preflight(
    config: PlatformConfig,
    *,
    demo_mode: bool,
    destination_type: str,
    credentials_path: str | None = None,
    spreadsheet_id: str | None = None,
) -> SheetsPreflightCheck:
    """Validate real Google Sheets credentials, API discovery reachability, and target spreadsheet permissions."""
    if destination_type != "google_sheets":
        return SheetsPreflightCheck(
            destination_type=destination_type,
            status="NOT_APPLICABLE",
            summary=f"Output destination set to {destination_type.upper()} (local delivery; Google Sheets not required).",
        )

    if demo_mode:
        return SheetsPreflightCheck(
            destination_type="google_sheets",
            status="PASS",
            credentials_configured=False,
            spreadsheet_accessible=True,
            spreadsheet_title="Demo Synthetic Workbook (In-Memory Simulation)",
            summary="Demo Mode active: simulated local workbook will be used without touching Google Sheets.",
        )

    res = SheetsPreflightCheck(destination_type="google_sheets", status="BLOCKED")

    # 1. Verify real TLS reachability to Google Sheets v4 discovery endpoint
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        t0 = time.perf_counter()
        try:
            disc_resp = await client.get(GOOGLE_SHEETS_DISCOVERY_URL)
            res.api_discovery_rtt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            res.api_discovery_reachable = disc_resp.status_code == 200
        except httpx.HTTPError as exc:
            res.api_discovery_reachable = False
            res.error_detail = f"Google Sheets API endpoint unreachable: {type(exc).__name__}: {exc}"

    # 2. Validate real service account credentials (never substitute LocalInMemorySheetsTransport in production!)
    effective_cred_path = credentials_path or config.sheets.credentials_path
    try:
        loaded = resolve_google_credentials(
            env_var=config.sheets.credentials_env_var,
            explicit_path=effective_cred_path,
        )
        res.credentials_configured = True
        res.credential_source = loaded.source
        res.service_account_email = loaded.client_email
    except CredentialSecurityError as exc:
        res.credentials_configured = False
        res.status = "BLOCKED"
        res.error_detail = str(exc)
        api_note = (
            f"Google Sheets API is reachable ({res.api_discovery_rtt_ms:.0f} ms TLS RTT), "
            if res.api_discovery_reachable
            else "Google Sheets API could not be reached, "
        )
        res.summary = (
            f"{api_note}but no valid Google Service Account JSON key is configured. "
            "Configure a service-account key file or switch destination to Excel (.xlsx) / CSV."
        )
        return res

    # 3. Validate target Spreadsheet ID & live read permission via official Google Sheets API v4
    target_id = (spreadsheet_id or config.sheets.spreadsheet_id or "").strip()
    if not target_id or target_id.startswith(("local-", "demo-")):
        res.status = "BLOCKED"
        res.summary = "Credentials are valid, but a real Google Spreadsheet ID/URL is required."
        res.error_detail = f"Missing or placeholder spreadsheet_id: {target_id!r}"
        return res

    try:
        def _inspect_live() -> tuple[str, list[str]]:
            transport = GoogleSheetsApiTransport(
                credentials_env_var=config.sheets.credentials_env_var,
                credentials_path=effective_cred_path,
            )
            return transport.inspect_spreadsheet(target_id)

        title, tabs = await asyncio.to_thread(_inspect_live)
        res.spreadsheet_accessible = True
        res.spreadsheet_title = title
        res.existing_tabs = tabs
        res.status = "PASS"
        res.summary = (
            f"Authenticated as {res.service_account_email} -> Connected to live spreadsheet "
            f"'{title}' ({len(tabs)} worksheet tab(s))."
        )
    except Exception as exc:
        res.spreadsheet_accessible = False
        res.status = "BLOCKED"
        res.error_detail = str(exc)
        res.summary = (
            f"Google Sheets authentication or permission check failed for '{target_id}'. "
            f"Ensure the sheet is shared with {res.service_account_email} as Editor."
        )

    return res


def check_storage_preflight(db_path: str | Path, min_free_disk_mb: float = 50.0) -> StoragePreflightCheck:
    target = Path(db_path).resolve()
    parent = target.parent
    writable = True
    try:
        parent.mkdir(parents=True, exist_ok=True)
        probe_file = parent / ".dh_preflight_write_probe"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
    except OSError:
        writable = False

    free_gb = 0.0
    try:
        usage = shutil.disk_usage(parent)
        free_gb = round(usage.free / (1024 ** 3), 2)
        free_mb = usage.free / (1024 ** 2)
    except OSError:
        free_mb = 0.0

    if not writable:
        return StoragePreflightCheck(
            status="BLOCKED",
            db_path=str(target),
            free_disk_gb=free_gb,
            writable=False,
            summary=f"Storage directory is not writable: {parent}",
        )
    if min_free_disk_mb > 0 and free_mb < min_free_disk_mb:
        return StoragePreflightCheck(
            status="BLOCKED",
            db_path=str(target),
            free_disk_gb=free_gb,
            writable=True,
            summary=f"Insufficient disk space ({free_gb:.2f} GB free; requires at least {min_free_disk_mb:.0f} MB).",
        )
    return StoragePreflightCheck(
        status="PASS",
        db_path=str(target),
        free_disk_gb=free_gb,
        writable=True,
        summary=f"SQLite WAL storage ready ({free_gb:.1f} GB free on drive).",
    )


async def run_preflight_validation(
    config: PlatformConfig,
    *,
    demo_mode: bool = False,
    destination_type: str = "csv",
    credentials_path: str | None = None,
    spreadsheet_id: str | None = None,
    sample_probes: int = 2,
) -> PreflightReport:
    """Execute complete pre-launch validation across sources, Google Sheets API, and local storage."""
    enabled_sites = [s for s in config.sites if s.enabled]
    discovery = DiscoveryManager(user_agent=config.user_agent)

    source_checks: list[SourcePreflightCheck] = []
    async with httpx.AsyncClient(follow_redirects=True, timeout=12.0) as client:
        for site in enabled_sites:
            sc = await probe_single_source_preflight(
                site,
                client=client,
                discovery=discovery,
                sample_probes=sample_probes,
            )
            source_checks.append(sc)

    sheets_check = await check_sheets_preflight(
        config,
        demo_mode=demo_mode,
        destination_type=destination_type,
        credentials_path=credentials_path,
        spreadsheet_id=spreadsheet_id,
    )
    storage_check = check_storage_preflight(config.db_path, min_free_disk_mb=config.min_free_disk_mb)

    blockers: list[str] = []
    warnings: list[str] = []

    if not enabled_sites:
        blockers.append("No enabled websites configured.")

    usable_sources = [s for s in source_checks if s.status != "BLOCKED"]
    blocked_sources = [s for s in source_checks if s.status == "BLOCKED"]
    for bs in blocked_sources:
        blockers.append(f"{bs.site_name}: {bs.summary}")
    for ws in source_checks:
        if ws.status == "WARN":
            warnings.append(f"{ws.site_name}: {ws.summary}")

    if sheets_check.status == "BLOCKED":
        blockers.append(f"Google Sheets: {sheets_check.summary}")
    elif sheets_check.status == "WARN":
        warnings.append(f"Google Sheets: {sheets_check.summary}")

    if storage_check.status == "BLOCKED":
        blockers.append(f"Local Storage: {storage_check.summary}")

    # Only allow starting if storage is OK, output destination is not blocked, and at least one source is usable
    can_start = (
        storage_check.status != "BLOCKED"
        and sheets_check.status != "BLOCKED"
        and len(usable_sources) > 0
    )

    if not can_start:
        overall = "BLOCKED"
    elif blocked_sources or warnings:
        overall = "READY_WITH_WARNINGS"
    else:
        overall = "READY"

    rtts = [s.measured_rtt_ms for s in usable_sources if s.measured_rtt_ms is not None]
    rpss = [s.permitted_rps for s in usable_sources if s.permitted_rps is not None]
    med_rtt = round(statistics.median(rtts), 2) if rtts else None
    agg_rps = round(sum(rpss), 2) if rpss else None

    expected_counts = [
        s.expected_total_records for s in enabled_sites if s.expected_total_records is not None
    ]
    est_expected_s: float | None = None
    if agg_rps and agg_rps > 0 and expected_counts and len(expected_counts) == len(enabled_sites):
        est_expected_s = round(sum(expected_counts) / agg_rps, 1)

    est_70k_s = round(70_000.0 / agg_rps, 1) if (agg_rps and agg_rps > 0) else None

    return PreflightReport(
        generated_at=datetime.now(UTC).isoformat(),
        demo_mode=demo_mode,
        overall_status=overall,
        can_start=can_start,
        sources=source_checks,
        sheets=sheets_check,
        storage=storage_check,
        observed_median_rtt_ms=med_rtt,
        aggregate_permitted_rps=agg_rps,
        estimated_runtime_expected_s=est_expected_s,
        estimated_runtime_70k_s=est_70k_s,
        blockers=blockers,
        warnings=warnings,
    )
