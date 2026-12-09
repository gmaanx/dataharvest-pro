# Known Limitations & Operational Disclosures

DataHarvest Pro prioritizes transparency and data integrity over exaggerated compatibility claims.

1. **Pending Real Client Website URLs & Schemas**:
   - Because the initial client's four production URLs and target field list have not yet been supplied, extraction throughput and accuracy benchmarks (`3,780 records/sec` across 70,000 synthetic ground-truth records) reflect controlled local synthetic benchmarks — **not** guaranteed real-world internet throughput. Real-world speed is governed by each target website's network latency, `robots.txt` `Crawl-delay`, and polite rate limits.
2. **Respect for Access Controls (`robots.txt`, Authentication, CAPTCHAs)**:
   - DataHarvest Pro strictly respects `robots.txt`, HTTP `401`/`403` authentication boundaries, and anti-bot/CAPTCHA challenges. Websites gating their content behind login walls or CAPTCHAs cannot be extracted automatically.
3. **Assisted Field Discovery Scope**:
   - Automatic field suggestion works reliably on structured HTML listings/tables and JSON arrays, but highly irregular or deeply obfuscated DOM markup requires manual CSS selector adjustment on Screen 3.
4. **Desktop Background Execution Behavior**:
   - Extraction workers run inside the desktop application process (or via the CLI worker) off the UI thread. Minimizing the window continues extraction normally; **closing** the application pauses and saves a checkpoint rather than running hidden background daemons after exit.
5. **Google Sheets Platform Limits**:
   - Google Sheets enforces a 10,000,000-cell ceiling per workbook and per-minute write quotas (~60 write requests/minute/user). DataHarvest Pro uses large batched writes (2,000–5,000 rows/request) and pre-checks cell capacity, offering multi-tab overflow splitting and direct `.xlsx` / `.csv` exports for multi-million-row workloads.
6. **Windows Packaging & SmartScreen**:
   - The portable Windows executable (`dist\DataHarvestPro\DataHarvestPro.exe`) was built and verified on the Windows 64-bit Python 3.12 build workstation. It has not yet been tested on an isolated clean Windows VM without system VC++ redistributables, and because it is not code-signed with a commercial Authenticode certificate, Windows SmartScreen displays a standard *"More info -> Run anyway"* prompt on first launch from internet downloads.
   - Optional Playwright Chromium binaries (~330 MB) are kept external to keep the portable desktop utility compact; standard HTML and JSON websites work immediately without Chromium.
