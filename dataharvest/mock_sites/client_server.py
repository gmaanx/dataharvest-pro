"""Async local fixture server hosting 3 independent synthetic sources + scale & fault-injection endpoints.

Strictly serves synthetic, non-identifying RFC 2606 / 6761 fixture records (.example.invalid,
.example.org, +1-555-01xx) for the 14-column client schema acceptance suite and 1k–160k page benchmarks.
"""

from __future__ import annotations

import asyncio
import html
import json
import math
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

from dataharvest.config import PaginationRule, PlatformConfig, SheetsSyncConfig, SiteConfig
from dataharvest.schema_client import (
    CLIENT_14_COLUMNS,
    SYNTHETIC_CITIES,
    SYNTHETIC_FIRST_NAMES,
    SYNTHETIC_LAST_NAMES,
    ClientSyntheticDataset,
    ClientSyntheticSpec,
    build_client_14col_field_rules,
    generate_client_70k_synthetic_dataset,
)


@dataclass(slots=True)
class ClientChaosConfig:
    """Fault-injection configuration for testing network drops, 429/503, timeouts, malformed responses, and drift."""

    robots_crawl_delay_s: float | None = None
    disallow_paths: list[str] = field(default_factory=lambda: ["/admin-restricted"])
    rate_limit_every_n_requests: int = 0
    rate_limit_retry_after_s: float = 0.05
    fail_503_once_paths: set[str] = field(default_factory=set)
    drop_connection_once_paths: set[str] = field(default_factory=set)
    timeout_once_paths: set[str] = field(default_factory=set)
    timeout_sleep_s: float = 1.5
    malformed_body_paths: set[str] = field(default_factory=set)
    structure_drift_sources: set[str] = field(default_factory=set)
    corrupt_jsonld_slugs: set[str] = field(default_factory=set)


def _esc(val: Any) -> str:
    if val is None:
        return ""
    return html.escape(str(val), quote=True)


def _procedural_profile_dict(source_prefix: str, source_label: str, idx: int, base_url: str) -> dict[str, Any]:
    """Generate a deterministic, non-identifying 14-field raw fixture item in O(1) memory."""
    slug = f"{source_prefix}-scale-{idx:06d}"
    profile_url = f"{base_url}/{source_prefix}/scale-profile/{idx}"
    fname = SYNTHETIC_FIRST_NAMES[idx % len(SYNTHETIC_FIRST_NAMES)]
    lname = SYNTHETIC_LAST_NAMES[(idx // 7) % len(SYNTHETIC_LAST_NAMES)]
    city = None if (idx % 12 == 0) else SYNTHETIC_CITIES[idx % len(SYNTHETIC_CITIES)]
    email = None if (idx % 10 == 0) else f"mailto:{slug}@directory.example.invalid"
    phone = "N/A" if (idx % 9 == 0) else f"+1 (555) 01{10 + (idx % 89):02d}"
    website = None if (idx % 8 == 0) else f"https://{slug}.example.org/"
    of_link = None if (idx % 5 == 0) else f"https://of-fixture.example.invalid/{slug}"
    of_likes = None if of_link is None else ("Private" if idx % 15 == 1 else f"{(12 + (idx % 400)) / 10:.1f}K")
    ig_link = None if (idx % 7 == 0) else f"https://ig-fixture.example.invalid/{slug}"
    ig_followers = None if ig_link is None else ("Unavailable" if idx % 14 == 1 else f"{1500 + (idx * 19) % 250000:,}")
    other_social = None if (idx % 6 == 0) else f"https://social.example.invalid/{slug}"
    other_data = f"Category: Synthetic Benchmark | Tier {(idx % 3) + 1}"

    return {
        "slug": slug,
        "source_label": source_label,
        "profile_url": profile_url,
        "city_raw": city,
        "name_raw": f"{fname} {lname} #{idx}",
        "email_raw": email,
        "phone_raw": phone,
        "website_raw": website,
        "of_link_raw": of_link,
        "of_likes_raw": of_likes,
        "ig_link_raw": ig_link,
        "ig_followers_raw": ig_followers,
        "other_social_raw": other_social,
        "other_data_raw": other_data,
        "date_scraped": "2026-12-10",
    }


class ClientSourcesMockServer:
    """Local HTTP server hosting Alpha (HTML Directory), Beta (REST JSON API), and Gamma (Sitemap + HTML/JSON-LD)."""

    def __init__(
        self,
        spec: ClientSyntheticSpec | None = None,
        chaos: ClientChaosConfig | None = None,
        procedural_pages: tuple[int, int, int] | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.spec = spec or ClientSyntheticSpec()
        self.chaos = chaos or ClientChaosConfig()
        self.procedural_pages = procedural_pages  # (alpha_pages, beta_pages, gamma_pages)
        self.host = host
        self.port = port
        self.base_url: str = ""
        self.dataset: ClientSyntheticDataset | None = None
        self._slug_index: dict[str, dict[str, Any]] = {}
        self.request_counter = 0
        self._failed_503_seen: set[str] = set()
        self._dropped_seen: set[str] = set()
        self._timeout_seen: set[str] = set()
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    def _build_app(self) -> web.Application:
        app = web.Application(middlewares=[self._chaos_middleware])
        app.router.add_get("/robots.txt", self._handle_robots)
        app.router.add_get("/admin-restricted", self._handle_restricted)

        # Source 1: Alpha HTML Directory + Detail + Scale endpoints
        app.router.add_get("/alpha/directory", self._handle_alpha_directory)
        app.router.add_get("/alpha/profiles/{slug}", self._handle_alpha_detail)
        app.router.add_get("/alpha/scale-sitemap.xml", self._handle_alpha_scale_sitemap_index)
        app.router.add_get("/alpha/scale-sitemap-{shard}.xml", self._handle_alpha_scale_sitemap_shard)
        app.router.add_get("/alpha/scale-profile/{idx}", self._handle_alpha_scale_profile)

        # Source 2: Beta Cursor-Paginated JSON API + Scale endpoints
        app.router.add_get("/beta/api/v1/profiles", self._handle_beta_api_list)
        app.router.add_get("/beta/api/v1/profile/{slug}", self._handle_beta_api_detail)
        app.router.add_get("/beta/scale-sitemap.xml", self._handle_beta_scale_sitemap_index)
        app.router.add_get("/beta/scale-sitemap-{shard}.xml", self._handle_beta_scale_sitemap_shard)
        app.router.add_get("/beta/scale-profile/{idx}", self._handle_beta_scale_profile)

        # Source 3: Gamma Sitemap + Hybrid HTML/JSON-LD Showcase + Scale endpoints
        app.router.add_get("/gamma/sitemap.xml", self._handle_gamma_sitemap_root)
        app.router.add_get("/gamma/sitemap-{shard}.xml", self._handle_gamma_sitemap_shard)
        app.router.add_get("/gamma/showcase", self._handle_gamma_showcase)
        app.router.add_get("/gamma/profiles/{slug}", self._handle_gamma_profile)
        app.router.add_get("/gamma/scale-sitemap.xml", self._handle_gamma_scale_sitemap_index)
        app.router.add_get("/gamma/scale-sitemap-{shard}.xml", self._handle_gamma_scale_sitemap_shard)
        app.router.add_get("/gamma/scale-profile/{idx}", self._handle_gamma_scale_profile)
        return app

    @web.middleware
    async def _chaos_middleware(self, request: web.Request, handler: Any) -> web.StreamResponse:
        if request.path != "/robots.txt":
            self.request_counter += 1
            path_qs = request.rel_url.path_qs

            if path_qs in self.chaos.drop_connection_once_paths or request.path in self.chaos.drop_connection_once_paths:
                key = path_qs if path_qs in self.chaos.drop_connection_once_paths else request.path
                if key not in self._dropped_seen:
                    self._dropped_seen.add(key)
                    if request.transport is not None:
                        request.transport.abort()
                    raise ConnectionResetError("Simulated socket connection drop")

            if path_qs in self.chaos.timeout_once_paths or request.path in self.chaos.timeout_once_paths:
                key = path_qs if path_qs in self.chaos.timeout_once_paths else request.path
                if key not in self._timeout_seen:
                    self._timeout_seen.add(key)
                    await asyncio.sleep(self.chaos.timeout_sleep_s)

            if path_qs in self.chaos.fail_503_once_paths or request.path in self.chaos.fail_503_once_paths:
                key = path_qs if path_qs in self.chaos.fail_503_once_paths else request.path
                if key not in self._failed_503_seen:
                    self._failed_503_seen.add(key)
                    return web.Response(status=503, text="Simulated 503 Service Unavailable")

            if path_qs in self.chaos.malformed_body_paths or request.path in self.chaos.malformed_body_paths:
                return web.Response(status=200, text="{{not_valid_json_or_html_payload<<<", content_type="text/plain")

            if (
                self.chaos.rate_limit_every_n_requests > 0
                and self.request_counter % self.chaos.rate_limit_every_n_requests == 0
            ):
                return web.Response(
                    status=429,
                    text="Too Many Requests",
                    headers={"Retry-After": str(self.chaos.rate_limit_retry_after_s)},
                )

        return await handler(request)

    async def start(self) -> str:
        app = self._build_app()
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port)
        await self._site.start()
        sockets = self._site._server.sockets  # type: ignore[union-attr]
        bound_port = sockets[0].getsockname()[1]
        self.port = bound_port
        self.base_url = f"http://{self.host}:{bound_port}"

        if self.procedural_pages is None:
            self.dataset = generate_client_70k_synthetic_dataset(base_url=self.base_url, spec=self.spec)
            self._slug_index.clear()
            for items in self.dataset.source_raw_items.values():
                for item in items:
                    self._slug_index[item["slug"]] = item
        return self.base_url

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def _handle_robots(self, _request: web.Request) -> web.Response:
        lines = ["User-agent: *"]
        for d_path in self.chaos.disallow_paths:
            lines.append(f"Disallow: {d_path}")
        if self.chaos.robots_crawl_delay_s is not None:
            lines.append(f"Crawl-delay: {self.chaos.robots_crawl_delay_s}")
        return web.Response(text="\n".join(lines) + "\n", content_type="text/plain")

    async def _handle_restricted(self, _request: web.Request) -> web.Response:
        return web.Response(status=403, text="Forbidden by policy")

    # ---------------- Source 1: Alpha HTML Directory ----------------

    def _render_alpha_card_html(self, item: dict[str, Any], tag: str = "article", elem_id: str = "") -> str:
        id_attr = f' id="{elem_id}"' if elem_id else ' class="alpha-card"'
        parts = [
            f'<{tag}{id_attr} data-source="{_esc(item["source_label"])}">',
            f'<a class="alpha-profile-url" href="{_esc(item["profile_url"])}">Profile</a>',
            f'<h2 class="alpha-name">{_esc(item["name_raw"])}</h2>',
        ]
        if item.get("city_raw") is not None:
            parts.append(f'<span class="alpha-city">{_esc(item["city_raw"])}</span>')
        if item.get("email_raw") is not None:
            em = str(item["email_raw"])
            if em.lower().startswith("mailto:"):
                parts.append(f'<a class="alpha-email" href="{_esc(em)}">Email</a>')
            else:
                parts.append(f'<span class="alpha-email">{_esc(em)}</span>')
        if item.get("phone_raw") is not None:
            parts.append(f'<span class="alpha-phone">{_esc(item["phone_raw"])}</span>')
        if item.get("website_raw") is not None:
            parts.append(f'<a class="alpha-website" href="{_esc(item["website_raw"])}">Website</a>')
        if item.get("of_link_raw") is not None:
            parts.append(f'<a class="alpha-of-link" href="{_esc(item["of_link_raw"])}">OF</a>')
        if item.get("of_likes_raw") is not None:
            parts.append(f'<span class="alpha-of-likes">{_esc(item["of_likes_raw"])}</span>')
        if item.get("ig_link_raw") is not None:
            parts.append(f'<a class="alpha-ig-link" href="{_esc(item["ig_link_raw"])}">IG</a>')
        if item.get("ig_followers_raw") is not None:
            parts.append(f'<span class="alpha-ig-followers">{_esc(item["ig_followers_raw"])}</span>')
        if item.get("other_social_raw") is not None:
            parts.append(f'<div class="alpha-other-social">{_esc(item["other_social_raw"])}</div>')
        if item.get("other_data_raw") is not None:
            raw_od = str(item["other_data_raw"])
            parts.append(f'<div class="alpha-other-data">{raw_od}</div>')
        parts.append(f'<time class="alpha-scraped-at" datetime="{_esc(item["date_scraped"])}">{_esc(item["date_scraped"])}</time>')
        parts.append(f"</{tag}>")
        return "".join(parts)

    async def _handle_alpha_directory(self, request: web.Request) -> web.Response:
        if "source_alpha" in self.chaos.structure_drift_sources:
            return web.Response(
                text="<html><body><div class='redesigned-unknown-layout'>Changed layout</div></body></html>",
                content_type="text/html",
            )
        assert self.dataset is not None
        items = self.dataset.source_raw_items.get("source_alpha", [])
        page_size = max(1, self.spec.alpha_page_size)
        try:
            page = max(1, int(request.query.get("page", "1")))
        except ValueError:
            page = 1
        start = (page - 1) * page_size
        end = start + page_size
        batch = items[start:end]
        cards = "".join(self._render_alpha_card_html(it) for it in batch)
        next_link = (
            f'<a class="alpha-next" href="/alpha/directory?page={page + 1}&utm_source=dir">Next</a>'
            if end < len(items)
            else ""
        )
        body = f"<html><body><section id='alpha-directory'>{cards}</section>{next_link}</body></html>"
        return web.Response(text=body, content_type="text/html")

    async def _handle_alpha_detail(self, request: web.Request) -> web.Response:
        if "source_alpha" in self.chaos.structure_drift_sources:
            return web.Response(text="<html><body><div>Drifted detail</div></body></html>", content_type="text/html")
        slug = request.match_info["slug"]
        item = self._slug_index.get(slug)
        if item is None:
            return web.Response(status=404, text="Not Found")
        card = self._render_alpha_card_html(item, tag="article", elem_id="alpha-profile-detail")
        return web.Response(text=f"<html><body>{card}</body></html>", content_type="text/html")

    # ---------------- Source 2: Beta REST JSON API ----------------

    def _item_to_beta_json(self, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "source_website": item["source_label"],
            "profile_url": item["profile_url"],
            "display_name": item["name_raw"],
            "city": item["city_raw"],
            "contact": {
                "email": item["email_raw"],
                "phone": item["phone_raw"],
                "website": item["website_raw"],
            },
            "socials": {
                "onlyfans_url": item["of_link_raw"],
                "instagram_url": item["ig_link_raw"],
                "other_links": item["other_social_raw"],
            },
            "metrics": {
                "onlyfans_likes": item["of_likes_raw"],
                "instagram_followers": item["ig_followers_raw"],
            },
            "bio_summary": item["other_data_raw"],
            "scraped_at": item["date_scraped"],
        }

    async def _handle_beta_api_list(self, request: web.Request) -> web.Response:
        if "source_beta" in self.chaos.structure_drift_sources:
            return web.json_response({"unexpected_schema_v9": []})
        assert self.dataset is not None
        items = self.dataset.source_raw_items.get("source_beta", [])
        page_size = max(1, self.spec.beta_page_size)
        try:
            cursor = max(0, int(request.query.get("cursor", "0")))
        except ValueError:
            cursor = 0
        end = cursor + page_size
        batch = [self._item_to_beta_json(it) for it in items[cursor:end]]
        next_cursor = str(end) if end < len(items) else None
        return web.json_response({"data": {"profiles": batch}, "meta": {"next_cursor": next_cursor}})

    async def _handle_beta_api_detail(self, request: web.Request) -> web.Response:
        slug = request.match_info["slug"]
        item = self._slug_index.get(slug)
        if item is None:
            return web.Response(status=404, text="Not Found")
        return web.json_response({"data": {"profile": self._item_to_beta_json(item)}})

    # ---------------- Source 3: Gamma Sitemap + Hybrid HTML/JSON-LD ----------------

    def _render_gamma_unit_html(self, item: dict[str, Any], wrapper_tag: str = "main", wrapper_id: str = "gamma-profile") -> str:
        attr = f'id="{wrapper_id}"' if wrapper_id else 'class="gamma-item"'
        slug = item["slug"]
        if slug in self.chaos.corrupt_jsonld_slugs:
            ld_str = '{"onlyfans": BROKEN_JSON_LD'
        else:
            ld_str = json.dumps(
                {
                    "@context": "https://schema.org",
                    "@type": "ProfilePage",
                    "onlyfans": {"url": item["of_link_raw"], "likes": item["of_likes_raw"]},
                    "instagram": {"url": item["ig_link_raw"], "followers": item["ig_followers_raw"]},
                }
            )
        parts = [
            f'<{wrapper_tag} {attr} data-source="{_esc(item["source_label"])}">',
            f'<a class="gamma-canonical" href="{_esc(item["profile_url"])}">Canonical</a>',
            f'<h1 class="gamma-name">{_esc(item["name_raw"])}</h1>',
        ]
        if item.get("city_raw") is not None:
            parts.append(f'<span class="gamma-city">{_esc(item["city_raw"])}</span>')
        if item.get("email_raw") is not None:
            em = str(item["email_raw"])
            if em.lower().startswith("mailto:"):
                parts.append(f'<a class="gamma-email" href="{_esc(em)}">Contact</a>')
            else:
                parts.append(f'<span class="gamma-email">{_esc(em)}</span>')
        if item.get("phone_raw") is not None:
            parts.append(f'<span class="gamma-phone">{_esc(item["phone_raw"])}</span>')
        if item.get("website_raw") is not None:
            parts.append(f'<a class="gamma-web" href="{_esc(item["website_raw"])}">Site</a>')
        if item.get("other_social_raw") is not None:
            parts.append(f'<div class="gamma-other-social">{_esc(item["other_social_raw"])}</div>')
        if item.get("other_data_raw") is not None:
            parts.append(f'<div class="gamma-other-data">{str(item["other_data_raw"])}</div>')
        parts.append(f'<meta class="gamma-scraped" content="{_esc(item["date_scraped"])}" />')
        parts.append(f'<script type="application/ld+json" class="gamma-social-jsonld">{ld_str}</script>')
        parts.append(f"</{wrapper_tag}>")
        return "".join(parts)

    async def _handle_gamma_sitemap_root(self, _request: web.Request) -> web.Response:
        assert self.dataset is not None
        items = self.dataset.source_raw_items.get("source_gamma", [])
        shard_size = 5000
        num_shards = max(1, math.ceil(len(items) / shard_size))
        locs = "".join(
            f"<sitemap><loc>{self.base_url}/gamma/sitemap-{s}.xml</loc></sitemap>"
            for s in range(1, num_shards + 1)
        )
        xml = f'<?xml version="1.0" encoding="UTF-8"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</sitemapindex>'
        return web.Response(text=xml, content_type="application/xml")

    async def _handle_gamma_sitemap_shard(self, request: web.Request) -> web.Response:
        assert self.dataset is not None
        items = self.dataset.source_raw_items.get("source_gamma", [])
        shard = max(1, int(request.match_info["shard"]))
        shard_size = 5000
        batch = items[(shard - 1) * shard_size : shard * shard_size]
        urls = "".join(f"<url><loc>{self.base_url}/gamma/profiles/{it['slug']}</loc></url>" for it in batch)
        xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
        return web.Response(text=xml, content_type="application/xml")

    async def _handle_gamma_showcase(self, request: web.Request) -> web.Response:
        if "source_gamma" in self.chaos.structure_drift_sources:
            return web.Response(text="<html><body><div>Gamma drifted</div></body></html>", content_type="text/html")
        assert self.dataset is not None
        items = self.dataset.source_raw_items.get("source_gamma", [])
        page_size = max(1, self.spec.gamma_page_size)
        try:
            page = max(1, int(request.query.get("page", "1")))
        except ValueError:
            page = 1
        start = (page - 1) * page_size
        end = start + page_size
        batch = items[start:end]
        units = "".join(self._render_gamma_unit_html(it, wrapper_tag="div", wrapper_id="") for it in batch)
        next_link = f'<a class="gamma-next" href="/gamma/showcase?page={page + 1}">Next</a>' if end < len(items) else ""
        return web.Response(
            text=f"<html><body><section id='gamma-showcase'>{units}</section>{next_link}</body></html>",
            content_type="text/html",
        )

    async def _handle_gamma_profile(self, request: web.Request) -> web.Response:
        if "source_gamma" in self.chaos.structure_drift_sources:
            return web.Response(text="<html><body><div>Gamma drifted</div></body></html>", content_type="text/html")
        slug = request.match_info["slug"]
        item = self._slug_index.get(slug)
        if item is None:
            return web.Response(status=404, text="Not Found")
        unit = self._render_gamma_unit_html(item, wrapper_tag="main", wrapper_id="gamma-profile")
        return web.Response(text=f"<html><body>{unit}</body></html>", content_type="text/html")

    # ---------------- Procedural 1k / 10k / 70k / 160k Single-Page Scale Endpoints ----------------

    def _render_scale_sitemap_index(self, prefix: str, total_count: int) -> web.Response:
        shard_size = 10_000
        num_shards = max(1, math.ceil(total_count / shard_size))
        locs = "".join(
            f"<sitemap><loc>{self.base_url}/{prefix}/scale-sitemap-{s}.xml</loc></sitemap>"
            for s in range(1, num_shards + 1)
        )
        xml = f'<?xml version="1.0" encoding="UTF-8"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</sitemapindex>'
        return web.Response(text=xml, content_type="application/xml")

    def _render_scale_sitemap_shard(self, prefix: str, total_count: int, shard: int) -> web.Response:
        shard_size = 10_000
        start = (shard - 1) * shard_size + 1
        end = min(total_count, shard * shard_size)
        urls = "".join(
            f"<url><loc>{self.base_url}/{prefix}/scale-profile/{i}</loc></url>"
            for i in range(start, end + 1)
        )
        xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
        return web.Response(text=xml, content_type="application/xml")

    async def _handle_alpha_scale_sitemap_index(self, _req: web.Request) -> web.Response:
        total = self.procedural_pages[0] if self.procedural_pages else 0
        return self._render_scale_sitemap_index("alpha", total)

    async def _handle_alpha_scale_sitemap_shard(self, req: web.Request) -> web.Response:
        total = self.procedural_pages[0] if self.procedural_pages else 0
        return self._render_scale_sitemap_shard("alpha", total, int(req.match_info["shard"]))

    async def _handle_alpha_scale_profile(self, req: web.Request) -> web.Response:
        idx = int(req.match_info["idx"])
        item = _procedural_profile_dict("alpha", "Alpha Directory (Synthetic)", idx, self.base_url)
        card = self._render_alpha_card_html(item, tag="article", elem_id="alpha-profile-detail")
        return web.Response(text=f"<html><body>{card}</body></html>", content_type="text/html")

    async def _handle_beta_scale_sitemap_index(self, _req: web.Request) -> web.Response:
        total = self.procedural_pages[1] if self.procedural_pages else 0
        return self._render_scale_sitemap_index("beta", total)

    async def _handle_beta_scale_sitemap_shard(self, req: web.Request) -> web.Response:
        total = self.procedural_pages[1] if self.procedural_pages else 0
        return self._render_scale_sitemap_shard("beta", total, int(req.match_info["shard"]))

    async def _handle_beta_scale_profile(self, req: web.Request) -> web.Response:
        idx = int(req.match_info["idx"])
        item = _procedural_profile_dict("beta", "Beta Creator API (Synthetic)", idx, self.base_url)
        return web.json_response({"data": {"profile": self._item_to_beta_json(item)}})

    async def _handle_gamma_scale_sitemap_index(self, _req: web.Request) -> web.Response:
        total = self.procedural_pages[2] if self.procedural_pages else 0
        return self._render_scale_sitemap_index("gamma", total)

    async def _handle_gamma_scale_sitemap_shard(self, req: web.Request) -> web.Response:
        total = self.procedural_pages[2] if self.procedural_pages else 0
        return self._render_scale_sitemap_shard("gamma", total, int(req.match_info["shard"]))

    async def _handle_gamma_scale_profile(self, req: web.Request) -> web.Response:
        idx = int(req.match_info["idx"])
        item = _procedural_profile_dict("gamma", "Gamma Showcase (Synthetic)", idx, self.base_url)
        unit = self._render_gamma_unit_html(item, wrapper_tag="main", wrapper_id="gamma-profile")
        return web.Response(text=f"<html><body>{unit}</body></html>", content_type="text/html")


def build_procedural_scale_platform_config(
    base_url: str,
    db_path: str,
    log_dir: str,
    export_dir: str,
    counts: tuple[int, int, int],
    concurrency: int = 128,
    db_batch_size: int = 1000,
) -> PlatformConfig:
    """Build a 3-source PlatformConfig where every single record is 1 dedicated HTTP page."""
    n_alpha, n_beta, n_gamma = counts
    per_site_conc = max(16, min(256, concurrency // 2))
    sites = [
        SiteConfig(
            site_id="source_alpha",
            name="Alpha Directory (Synthetic)",
            adapter_type="source_alpha_directory",
            fetcher_type="httpx",
            base_url=base_url,
            sitemap_url=f"{base_url}/alpha/scale-sitemap.xml",
            unique_key_fields=["Profile URL"],
            rate_limit_rps=50_000.0,
            max_concurrency=per_site_conc,
            expected_total_records=n_alpha,
            sheet_tab_name="Alpha_Profiles",
            pagination=PaginationRule(mode="none"),
            fields=build_client_14col_field_rules("Alpha Directory (Synthetic)"),
        ),
        SiteConfig(
            site_id="source_beta",
            name="Beta Creator API (Synthetic)",
            adapter_type="source_beta_api",
            fetcher_type="httpx",
            base_url=base_url,
            sitemap_url=f"{base_url}/beta/scale-sitemap.xml",
            unique_key_fields=["Profile URL"],
            rate_limit_rps=50_000.0,
            max_concurrency=per_site_conc,
            expected_total_records=n_beta,
            sheet_tab_name="Beta_Profiles",
            pagination=PaginationRule(mode="none"),
            fields=build_client_14col_field_rules("Beta Creator API (Synthetic)"),
        ),
        SiteConfig(
            site_id="source_gamma",
            name="Gamma Showcase (Synthetic)",
            adapter_type="source_gamma_hybrid",
            fetcher_type="httpx",
            base_url=base_url,
            sitemap_url=f"{base_url}/gamma/scale-sitemap.xml",
            unique_key_fields=["Profile URL"],
            rate_limit_rps=50_000.0,
            max_concurrency=per_site_conc,
            expected_total_records=n_gamma,
            sheet_tab_name="Gamma_Profiles",
            pagination=PaginationRule(mode="none"),
            fields=build_client_14col_field_rules("Gamma Showcase (Synthetic)"),
        ),
    ]
    return PlatformConfig(
        db_path=db_path,
        log_dir=log_dir,
        export_dir=export_dir,
        global_max_concurrency=concurrency,
        db_batch_size=db_batch_size,
        checkpoint_interval_pages=1000,
        sites=sites,
        sheets=SheetsSyncConfig(
            enabled=True,
            spreadsheet_id="scale-benchmark-workbook",
            batch_size=5000,
            ordered_columns=list(CLIENT_14_COLUMNS),
            unique_key_column="Profile URL",
            include_metadata_columns=False,
        ),
    )
