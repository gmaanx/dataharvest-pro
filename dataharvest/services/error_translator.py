"""Customer-friendly plain-English error translator preserving redacted technical diagnostics separately."""

from __future__ import annotations

from dataclasses import dataclass

from dataharvest.logging_utils import redact_sensitive


@dataclass(frozen=True, slots=True)
class FriendlyError:
    what_happened: str
    data_safety: str
    what_to_do_next: str
    technical_detail: str
    variant: str = "error"  # error | amber


def translate_error(error: Exception | str, saved_records_count: int | None = None) -> FriendlyError:
    """Translate technical exceptions or status codes into calm, actionable plain-English guidance."""
    raw_text = str(error)
    sanitized_tech = str(redact_sensitive(raw_text))
    upper = sanitized_tech.upper()

    safety_msg = (
        f"Your {saved_records_count:,} collected records are safely saved on your computer."
        if saved_records_count and saved_records_count > 0
        else "Your saved project settings and any previously collected records remain safe."
    )

    if "429" in upper or "RATE_LIMIT" in upper:
        return FriendlyError(
            what_happened="This website needs us to slow down. We'll wait and try again.",
            data_safety=safety_msg,
            what_to_do_next="No action is needed — DataHarvest Pro automatically pauses and resumes at a gentler pace.",
            technical_detail=sanitized_tech,
            variant="amber",
        )

    if any(tok in upper for tok in ("CREDENTIAL", "GOOGLE_AUTH", "SERVICE_ACCOUNT", "UNAUTHENTICATED", "PERMISSION_DENIED")):
        return FriendlyError(
            what_happened="Your Google Sheets connection needs attention. Reconnect your account to continue.",
            data_safety=safety_msg,
            what_to_do_next="Select a valid Google Service Account JSON file, share your target spreadsheet with its email address, and click Test connection.",
            technical_detail=sanitized_tech,
            variant="error",
        )

    if "EXCEEDS GOOGLE SHEETS WORKBOOK LIMIT" in upper or "CAPACITY" in upper:
        return FriendlyError(
            what_happened="This dataset is too large for a single Google Sheets workbook (10 million cell limit).",
            data_safety=safety_msg,
            what_to_do_next="Export directly to Excel (.xlsx) or CSV, or connect a fresh spreadsheet for remaining websites.",
            technical_detail=sanitized_tech,
            variant="amber",
        )

    if any(tok in upper for tok in ("STRUCTURE_EMPTY_PAGES", "STRUCTURE_VALIDATION_DRIFT", "SELECTOR", "NO RECORDS FOUND")):
        return FriendlyError(
            what_happened="This website may have changed. Review the extraction fields before continuing.",
            data_safety=safety_msg,
            what_to_do_next="Open Configure Extraction or run a fresh Preview to adjust the field mappings for this website.",
            technical_detail=sanitized_tech,
            variant="amber",
        )

    if any(tok in upper for tok in ("ROBOTS_TXT", "CAPTCHA", "ANTIBOT", "HTTP_401", "HTTP_403", "FORBIDDEN")):
        return FriendlyError(
            what_happened="This website restricts automated access (robots.txt, sign-in, or human verification).",
            data_safety=safety_msg,
            what_to_do_next="DataHarvest Pro respects website rules and will not bypass restrictions. Only publicly permitted pages can be collected.",
            technical_detail=sanitized_tech,
            variant="amber",
        )

    if "INSUFFICIENT_DISK_SPACE" in upper or "NO SPACE LEFT" in upper:
        return FriendlyError(
            what_happened="Your storage drive is running low on free space, so we paused safely.",
            data_safety=safety_msg,
            what_to_do_next="Free up disk space or pick a different storage folder in Settings, then resume your extraction.",
            technical_detail=sanitized_tech,
            variant="error",
        )

    if "PLAYWRIGHT" in upper and ("EXECUTABLE" in upper or "INSTALL" in upper):
        return FriendlyError(
            what_happened="This website requires browser rendering, and the optional Chromium engine is not installed yet.",
            data_safety=safety_msg,
            what_to_do_next="Standard HTML and JSON websites still work normally. Install Playwright Chromium if you need JavaScript-rendered pages.",
            technical_detail=sanitized_tech,
            variant="amber",
        )

    if any(tok in upper for tok in ("TIMEOUT", "NETWORK_ERROR", "CONNECTION", "HTTP_50", "503", "502")):
        return FriendlyError(
            what_happened="We couldn't reach this website right now due to a temporary connection issue.",
            data_safety=safety_msg,
            what_to_do_next="Check your internet connection or click Retry failed pages once the website is reachable again.",
            technical_detail=sanitized_tech,
            variant="amber",
        )

    return FriendlyError(
        what_happened="Something interrupted this step before it could finish.",
        data_safety=safety_msg,
        what_to_do_next="Review your settings and try again, or open Technical details to copy safe diagnostics.",
        technical_detail=sanitized_tech,
        variant="error",
    )
