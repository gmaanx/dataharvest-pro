"""Client-specific 14-column profile schema and synthetic non-identifying 70,000-row fixture generator.

All synthetic fixture records strictly use reserved RFC 2606 / RFC 6761 domains (.example.invalid,
.example.org, .example.com) and fictitious +1-555-01xx numbers — never real personal data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from dataharvest.config import FieldRule, InvalidFieldPolicy, PaginationRule, PlatformConfig, SheetsSyncConfig, SiteConfig


CLIENT_14_COLUMNS: tuple[str, ...] = (
    "Source Website",
    "City",
    "Profile URL",
    "Name",
    "Email",
    "Phone Number",
    "Personal Website",
    "OnlyFans Link",
    "OnlyFans Likes",
    "Instagram Link",
    "Instagram Followers",
    "Other Social Links",
    "Other Profile Data",
    "Date Scraped",
)


SYNTHETIC_CITIES: tuple[str, ...] = (
    "Austin",
    "Montréal",
    "São Paulo",
    "München",
    "Đà Nẵng",
    "東京",
    "Zürich",
    "Łódź",
    "Seattle",
    "Melbourne",
)

SYNTHETIC_FIRST_NAMES: tuple[str, ...] = (
    "Alex",
    "Élodie",
    "Mateo",
    "Renée",
    "Sora",
    "Linh",
    "Łukasz",
    "Chloé",
    "Jürgen",
    "Avery",
)

SYNTHETIC_LAST_NAMES: tuple[str, ...] = (
    "Fixture",
    "Synthetic",
    "Sample",
    "Mockwell",
    "Testova",
    "Benchford",
    "Placeholder",
    "Demo",
)


def build_client_14col_field_rules(
    source_label: str | None = None,
    optional_invalid_policy: InvalidFieldPolicy = "nullify_field",
) -> list[FieldRule]:
    """Return explicit FieldRule definitions matching the exact 14 client columns and order."""
    return [
        FieldRule(name="Source Website", static_value=source_label, field_type="str", required=True),
        FieldRule(name="City", field_type="str", required=False),
        FieldRule(name="Profile URL", field_type="url", required=True),
        FieldRule(name="Name", field_type="str", required=True),
        FieldRule(name="Email", field_type="email", required=False, on_invalid=optional_invalid_policy),
        FieldRule(name="Phone Number", field_type="phone", required=False, on_invalid=optional_invalid_policy),
        FieldRule(name="Personal Website", field_type="url", required=False, on_invalid=optional_invalid_policy),
        FieldRule(name="OnlyFans Link", field_type="url", required=False, on_invalid=optional_invalid_policy),
        FieldRule(
            name="OnlyFans Likes",
            field_type="compact_int",
            required=False,
            min_value=0.0,
            on_invalid=optional_invalid_policy,
        ),
        FieldRule(name="Instagram Link", field_type="url", required=False, on_invalid=optional_invalid_policy),
        FieldRule(
            name="Instagram Followers",
            field_type="compact_int",
            required=False,
            min_value=0.0,
            on_invalid=optional_invalid_policy,
        ),
        FieldRule(name="Other Social Links", field_type="str", required=False),
        FieldRule(name="Other Profile Data", field_type="str", required=False),
        FieldRule(name="Date Scraped", field_type="iso_date", required=True),
    ]


@dataclass(slots=True)
class ClientSyntheticSpec:
    """Distribution for the 70,000-row 3-source synthetic client schema dataset."""

    alpha_count: int = 24_000
    beta_count: int = 26_000
    gamma_count: int = 20_000

    alpha_page_size: int = 50
    beta_page_size: int = 100
    gamma_page_size: int = 50

    inject_duplicates: bool = True
    inject_malformed_required: int = 12
    scrape_date: str = "2026-12-10"

    @property
    def total_valid_unique(self) -> int:
        return self.alpha_count + self.beta_count + self.gamma_count


@dataclass(slots=True)
class ClientSyntheticDataset:
    spec: ClientSyntheticSpec
    source_raw_items: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Keyed by (site_id, normalized Profile URL) -> exact expected 14-column normalized dictionary
    ground_truth: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    complete_records_count: int = 0
    incomplete_records_count: int = 0
    unavailable_metric_records_count: int = 0
    malformed_optional_records_count: int = 0
    malformed_required_injected: int = 0
    duplicates_injected: int = 0


def generate_client_70k_synthetic_dataset(
    base_url: str = "http://127.0.0.1:18900",
    spec: ClientSyntheticSpec | None = None,
) -> ClientSyntheticDataset:
    """Generate 70,000 synthetic non-identifying profile records across 3 sources with known ground truth."""
    s = spec or ClientSyntheticSpec()
    ds = ClientSyntheticDataset(spec=s)

    sources = [
        ("source_alpha", "Alpha Directory (Synthetic)", "alpha", s.alpha_count),
        ("source_beta", "Beta Creator API (Synthetic)", "beta", s.beta_count),
        ("source_gamma", "Gamma Showcase (Synthetic)", "gamma", s.gamma_count),
    ]

    g_idx = 0
    for site_id, source_label, slug_prefix, count in sources:
        items: list[dict[str, Any]] = []
        for local_i in range(1, count + 1):
            g_idx += 1
            slug = f"{slug_prefix}-fixture-{local_i:06d}"
            profile_url = f"{base_url}/{slug_prefix}/profiles/{slug}"

            fname = SYNTHETIC_FIRST_NAMES[g_idx % len(SYNTHETIC_FIRST_NAMES)]
            lname = SYNTHETIC_LAST_NAMES[(g_idx // 5) % len(SYNTHETIC_LAST_NAMES)]
            clean_name = f"{fname} {lname} #{local_i}"

            # Category 1: Missing optional fields on ~20% of records (incomplete records — never fabricated!)
            is_incomplete = False
            has_unavailable = False
            has_malformed_opt = False

            if g_idx % 12 == 0:
                clean_city = None
                raw_city = ""
                is_incomplete = True
            else:
                clean_city = SYNTHETIC_CITIES[g_idx % len(SYNTHETIC_CITIES)]
                raw_city = f"  {clean_city}  "

            # Email: missing (10%), malformed optional (2%), valid synthetic .example.invalid (88%)
            if g_idx % 10 == 0:
                clean_email = None
                raw_email = None
                is_incomplete = True
            elif g_idx % 50 == 1:
                clean_email = None
                raw_email = f"malformed@@{slug}..invalid"
                has_malformed_opt = True
            else:
                clean_email = f"{slug}@directory.example.invalid"
                raw_email = f"mailto:{slug.upper()}@Directory.Example.Invalid"

            # Phone: fictitious +1 (555) 01xx range ONLY
            if g_idx % 8 == 0:
                clean_phone = None
                raw_phone = "N/A"
                has_unavailable = True
            elif g_idx % 67 == 0:
                clean_phone = None
                raw_phone = "call-extension-abc"
                has_malformed_opt = True
            else:
                last_two = 10 + (g_idx % 89)
                clean_phone = f"+1 (555) 01{last_two:02d}"
                raw_phone = f"  {clean_phone}  "

            # Personal Website
            if g_idx % 6 == 0:
                clean_web = None
                raw_web = None
                is_incomplete = True
            elif g_idx % 83 == 0:
                clean_web = None
                raw_web = "javascript:void(0)"
                has_malformed_opt = True
            else:
                clean_web = f"https://{slug}.example.org/"
                raw_web = f"https://{slug}.example.org/?utm_source=directory"

            # Synthetic tier-1 social link & likes (using reserved .example.invalid domain)
            if g_idx % 5 == 0:
                clean_of_link = None
                raw_of_link = None
                clean_of_likes = None
                raw_of_likes: Any = None
                is_incomplete = True
            else:
                clean_of_link = f"https://of-fixture.example.invalid/{slug}"
                raw_of_link = clean_of_link
                if g_idx % 15 == 1:
                    # Explicitly unavailable external metric -> must stay None/empty, NEVER 0!
                    clean_of_likes = None
                    raw_of_likes = "Private"
                    has_unavailable = True
                elif g_idx % 97 == 0:
                    clean_of_likes = None
                    raw_of_likes = "-450"
                    has_malformed_opt = True
                elif g_idx % 4 == 0:
                    # Shorthand K format: 14.5K -> 14500
                    k_tenths = 12 + (g_idx % 800)
                    clean_of_likes = k_tenths * 100
                    raw_of_likes = f"{k_tenths / 10:.1f}K"
                else:
                    clean_of_likes = 250 + (g_idx * 17) % 95_000
                    raw_of_likes = f"{clean_of_likes:,}"

            # Synthetic Instagram-style fixture link & followers (using reserved .example.invalid domain)
            if g_idx % 7 == 0:
                clean_ig_link = None
                raw_ig_link = None
                clean_ig_followers = None
                raw_ig_followers: Any = None
                is_incomplete = True
            else:
                clean_ig_link = f"https://ig-fixture.example.invalid/{slug}"
                raw_ig_link = clean_ig_link
                if g_idx % 14 == 1:
                    clean_ig_followers = None
                    raw_ig_followers = "Unavailable"
                    has_unavailable = True
                elif g_idx % 9 == 0:
                    # Shorthand M format: 1.25M -> 1250000
                    m_hundredths = 105 + (g_idx % 350)
                    clean_ig_followers = m_hundredths * 10_000
                    raw_ig_followers = f"{m_hundredths / 100:.2f}M"
                else:
                    clean_ig_followers = 1_200 + (g_idx * 29) % 450_000
                    raw_ig_followers = f"{clean_ig_followers:,}"

            if g_idx % 9 == 0:
                clean_other_social = None
                raw_other_social = ""
                is_incomplete = True
            else:
                clean_other_social = f"https://social-a.example.invalid/{slug} | https://social-b.example.invalid/{slug}"
                raw_other_social = f"  {clean_other_social}  "

            if g_idx % 11 == 0:
                clean_other_data = None
                raw_other_data = None
                is_incomplete = True
            else:
                clean_other_data = f"Category: Digital Arts & Media | Verified: Yes | Tier {(g_idx % 3) + 1}"
                raw_other_data = f"Category: Digital Arts &amp; Media   | Verified: Yes | Tier {(g_idx % 3) + 1}"

            expected_row = {
                "Source Website": source_label,
                "City": clean_city,
                "Profile URL": profile_url,
                "Name": clean_name,
                "Email": clean_email,
                "Phone Number": clean_phone,
                "Personal Website": clean_web,
                "OnlyFans Link": clean_of_link,
                "OnlyFans Likes": clean_of_likes,
                "Instagram Link": clean_ig_link,
                "Instagram Followers": clean_ig_followers,
                "Other Social Links": clean_other_social,
                "Other Profile Data": clean_other_data,
                "Date Scraped": s.scrape_date,
            }
            ds.ground_truth[(site_id, profile_url)] = expected_row

            if has_malformed_opt:
                ds.malformed_optional_records_count += 1
            elif has_unavailable:
                ds.unavailable_metric_records_count += 1
            elif is_incomplete:
                ds.incomplete_records_count += 1
            else:
                ds.complete_records_count += 1

            items.append(
                {
                    "slug": slug,
                    "source_label": source_label,
                    "profile_url": profile_url,
                    "city_raw": raw_city,
                    "name_raw": f"  {clean_name}  ",
                    "email_raw": raw_email,
                    "phone_raw": raw_phone,
                    "website_raw": raw_web,
                    "of_link_raw": raw_of_link,
                    "of_likes_raw": raw_of_likes,
                    "ig_link_raw": raw_ig_link,
                    "ig_followers_raw": raw_ig_followers,
                    "other_social_raw": raw_other_social,
                    "other_data_raw": raw_other_data,
                    "date_scraped": s.scrape_date,
                }
            )

        if s.inject_duplicates and len(items) >= 40:
            step = max(40, len(items) // 50)
            dups = [dict(items[idx]) for idx in range(0, len(items), step)]
            items.extend(dups)
            ds.duplicates_injected += len(dups)

        ds.source_raw_items[site_id] = items

    # Inject malformed required-field records into source_alpha (missing required Name / invalid Profile URL)
    if s.inject_malformed_required > 0 and "source_alpha" in ds.source_raw_items:
        for b_i in range(1, s.inject_malformed_required + 1):
            ds.source_raw_items["source_alpha"].append(
                {
                    "slug": f"corrupt-{b_i}",
                    "source_label": "Alpha Directory (Synthetic)",
                    "profile_url": f"{base_url}/alpha/profiles/corrupt-{b_i}" if b_i % 2 == 0 else "javascript:bad_url()",
                    "city_raw": "Austin",
                    "name_raw": "",  # Missing required Name -> must quarantine!
                    "email_raw": "invalid-email",
                    "phone_raw": None,
                    "website_raw": None,
                    "of_link_raw": None,
                    "of_likes_raw": "-999",
                    "ig_link_raw": None,
                    "ig_followers_raw": None,
                    "other_social_raw": None,
                    "other_data_raw": "Corrupt synthetic test fixture",
                    "date_scraped": s.scrape_date,
                }
            )
            ds.malformed_required_injected += 1

    return ds


def build_client_3source_platform_config(
    base_url: str,
    db_path: str,
    log_dir: str,
    export_dir: str,
    rate_limit_rps: float = 10_000.0,
) -> PlatformConfig:
    """Build a PlatformConfig targeting the 3 independent source adapters with the exact 14 client columns."""
    sites = [
        SiteConfig(
            site_id="source_alpha",
            name="Alpha Directory (Synthetic)",
            adapter_type="source_alpha_directory",
            fetcher_type="httpx",
            base_url=base_url,
            seed_urls=[f"{base_url}/alpha/directory?page=1"],
            unique_key_fields=["Profile URL"],
            rate_limit_rps=rate_limit_rps,
            max_concurrency=32,
            sheet_tab_name="Alpha_Profiles",
            pagination=PaginationRule(mode="next_selector", next_selector="a.alpha-next"),
            fields=build_client_14col_field_rules("Alpha Directory (Synthetic)"),
        ),
        SiteConfig(
            site_id="source_beta",
            name="Beta Creator API (Synthetic)",
            adapter_type="source_beta_api",
            fetcher_type="httpx",
            base_url=base_url,
            seed_urls=[f"{base_url}/beta/api/v1/profiles?cursor=0"],
            unique_key_fields=["Profile URL"],
            rate_limit_rps=rate_limit_rps,
            max_concurrency=32,
            sheet_tab_name="Beta_Profiles",
            pagination=PaginationRule(mode="json_cursor", json_next_path="meta.next_cursor", cursor_param="cursor"),
            fields=build_client_14col_field_rules("Beta Creator API (Synthetic)"),
        ),
        SiteConfig(
            site_id="source_gamma",
            name="Gamma Showcase (Synthetic)",
            adapter_type="source_gamma_hybrid",
            fetcher_type="httpx",
            base_url=base_url,
            seed_urls=[],
            sitemap_url=f"{base_url}/gamma/sitemap.xml",
            unique_key_fields=["Profile URL"],
            rate_limit_rps=rate_limit_rps,
            max_concurrency=32,
            sheet_tab_name="Gamma_Profiles",
            pagination=PaginationRule(mode="none"),
            fields=build_client_14col_field_rules("Gamma Showcase (Synthetic)"),
        ),
    ]

    return PlatformConfig(
        db_path=db_path,
        log_dir=log_dir,
        export_dir=export_dir,
        global_max_concurrency=96,
        db_batch_size=1000,
        sites=sites,
        sheets=SheetsSyncConfig(
            enabled=True,
            spreadsheet_id="client-70k-profiles-workbook",
            batch_size=5000,
            ordered_columns=list(CLIENT_14_COLUMNS),
            unique_key_column="Profile URL",
            include_metadata_columns=False,
        ),
    )
