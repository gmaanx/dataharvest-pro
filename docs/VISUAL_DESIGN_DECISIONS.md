# Visual Design & Visual QA Decisions (Roomy-Inspired Desktop Experience)

## 1. Design Philosophy Adopted from Roomy
Studying **Roomy** (`krezio/roomy`) and the primary reference screenshot established four governing design rules:
1. **Task Sequence Over Dashboard Clutter**: Replaced multi-panel analytics grids, permanent sidebars, and technical logs with a centered `760px` single-task stage (`1060px` only in the secondary Data Explorer) and a minimal `48px` top identity bar.
2. **Monochromatic Restraint + Warm Amber Progress**: Built on `#121214` window canvas, `#19191B` anti-aliased `16px`-radius cards, `1px solid #27272A` subtle hairline borders, high-contrast `#F4F4F5` primary action buttons (`#18181B` ink), and `#F4C65E` reserved purposefully for active progress bars and active status pills.
3. **Typography & Authored Vector Iconography**: `Segoe UI` (`36px` Bold headlines without kickers/eyebrows, `38–42px` tabular numerals on counters, `15px` `#A1A1AA` plain-English subtitles) paired with custom 2x HiDPI `QPainter` monochromatic line icons (`1.75px` round-cap stroke) and an original geometric DataHarvest Pro mark.
4. **Progressive Disclosure**: Advanced selectors, pagination rules, source pace limits, column renaming, and detailed crawl counters stay collapsed by default behind subtle chevron disclosures.

## 2. Iterative Visual QA Refinements Performed Against Live Renders
After launching the live PySide6 application via `run_desktop.py --shots docs/screenshots` and inspecting all 14 rendered PNGs against the Roomy screenshot:
- **Fixed Qt `&` Mnemonic Stripping**: Replaced bare `&` characters in `QPushButton` labels with `"and"` so labels like `"Deliver and finish"` and `"Advanced selectors and pagination rules"` render cleanly without swallowed characters.
- **Eliminated Horizontal Button Clipping**: Enforced minimum size policies on `PrimaryButton`/`SecondaryButton` and split secondary navigation actions (`"Inspect data and failed pages"`, `"Start another extraction"`, `"Return home"`) onto a calm secondary ghost-link row below the primary button row.
- **Promoted Pause/Stop Above Laptop Fold**: Moved the primary `Pause` / `Stop` / `View collected rows` control bar directly beneath the Hero Progress Card on Screen 7 so laptop viewports (`720px` height) never require scrolling to pause an active run.
- **Locked StatusPill Vertical Rhythm**: Constrained `StatusPill` to a fixed `26px` height so multi-line card headers never stretch pill badges vertically.
- **Impeccable Detector Verification**: Ran `impeccable detect --json` on the desktop theme and components, confirming `0` mechanical violations.

## 3. Verified Application Screenshot Suite (`docs/screenshots/`)
- `01_welcome_empty.png` — First-time clean empty state (zero fabricated stats)
- `01b_welcome_resume.png` — Saved checkpoint resume card matching Roomy's primary composition
- `02_add_websites.png` — Website cards showing `Ready` and `Access restricted` states
- `03_configure_extraction.png` — Assisted field configuration with collapsed advanced rules
- `04_data_preview.png` — Pre-run representative sample preview & column mapping
- `05_output_destination.png` — Guided Google Sheets, Excel `.xlsx`, CSV, and local DB selector
- `06_review_confirm.png` — Measured vs. Estimated pre-flight summary
- `07_extraction_in_progress.png` — Hero Roomy progress card with tabular counter & `#F4C65E` bar
- `07b_friendly_error_state.png` — Plain-English rate-limit reassurance banner (zero stack traces)
- `08_results_review.png` — Honest breakdown separating processed pages, validated rows, failed pages, and audited accuracy
- `09_completion.png` — Finished state `"Everything is organized."` with 6-part plain-English summary
- `10_data_explorer.png` — Database-paginated Data Explorer (`50` rows/page)
- `11_project_history.png` — Saved reusable project configurations & incremental update trigger
- `12_settings.png` — Calm local-first settings & zero-telemetry disclosure
