# Known Limitations & Operational Disclosures

DataHarvest Pro prioritizes transparency, ethical compliance, and data integrity over exaggerated compatibility claims.

1. **Pending Authorized Live Client Target URLs & Cloud Credentials**:
   - All 70,000-row client 14-column schema acceptance tests (`980,000 / 980,000` verified cells) and `1,000`–`160,000` page performance benchmarks (`1,055–1,250 pages/sec`) were executed against local synthetic non-identifying fixture servers.
   - Synthetic local throughput **must not** be extrapolated into guaranteed live-website completion times; real-world speed depends on target server latency, `robots.txt` `Crawl-delay` directives, and polite per-domain rate limits.
   - Final live client acceptance for external targets remains `NOT VERIFIED` until authorized public client URLs and a live Google Service Account key are configured.
2. **Strict Compliance with Website Access Controls (`robots.txt`, Authentication, CAPTCHAs, Personal Data)**:
   - DataHarvest Pro strictly honors `robots.txt` (`Disallow` and `Crawl-delay`), HTTP `401`/`403` authentication boundaries, platform Terms of Service, and anti-bot/CAPTCHA gates (`BLOCKED_POLICY`). It never bypasses login walls, rate limits, or CAPTCHAs.
   - Many third-party social platforms (such as OnlyFans or Instagram profile pages) restrict unauthenticated automated scraping; production deployments must only extract from authorized public directories, official/authorized APIs, or customer-permitted feeds in compliance with applicable privacy and data-protection laws.
3. **Assisted Field Discovery Scope**:
   - Automatic field discovery works well on structured HTML cards/tables and JSON endpoints, while irregular or non-standard DOM layouts require configuring CSS selectors or registering a dedicated `WebsiteExtractionAdapter` subclass.
4. **Desktop Process Lifecycle**:
   - Minimizing the window keeps extraction running at full speed off the UI thread. Closing the window prompts to save a checkpoint and pause; DataHarvest Pro does not install hidden background services that run after the application exits.
5. **Google Sheets Platform Quotas & Cell Limits**:
   - Google Sheets enforces a `10,000,000`-cell limit per workbook and per-minute write request quotas (~60 writes/minute/user). DataHarvest Pro uses batched writes (`2,000–5,000` rows/call), sliding-window quota pacing, 10M-cell pre-checks, multi-tab rollover (`_Part2`, `_Part3`), and automatic `.xlsx` / `.csv` fail-safe fallback exports if the Google Sheets API is unavailable.
6. **Windows Packaging & SmartScreen**:
   - The portable executable (`dist\DataHarvestPro\DataHarvestPro.exe`) was built and tested on 64-bit Windows with Python 3.12. Because it is unsigned, Windows SmartScreen may show a *"More info -> Run anyway"* prompt when downloaded from the internet. Optional Playwright Chromium binaries (~330 MB) remain external unless JS SPA rendering is required.
