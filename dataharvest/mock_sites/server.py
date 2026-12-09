"""High-speed async local HTTP server hosting 4 heterogeneous mock websites + chaos/policy hooks."""

from __future__ import annotations

import hashlib
import html
import json
import math
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

from dataharvest.mock_sites.ground_truth import (
    GeneratedMockDataset,
    MockDatasetSpec,
    generate_ground_truth_dataset,
)


@dataclass(slots=True)
class ChaosConfig:
    """Configurable fault injection for testing retries, rate limits, network drops, and policy blocks."""

    robots_crawl_delay_s: float | None = None
    rate_limit_every_n_requests: int = 0
    rate_limit_retry_after_s: float = 0.1
    fail_503_once_paths: set[str] = field(default_factory=set)
    drop_connection_once_paths: set[str] = field(default_factory=set)


class MockWebsitesServer:
    """Hosts four distinct local mock websites:
    - Site 1 (/site1/...): Static HTML catalog pages discovered via XML sitemap, with ETag/304 support
    - Site 2 (/site2/...): Paginated HTML directory table with next-page links & tracking query params
    - Site 3 (/site3/...): Cursor-paginated REST JSON API
    - Site 4 (/site4/...): Client-side JavaScript-rendered SPA (empty static shell hydrated via JS fetch)
    Plus /robots.txt, /private/secret (disallowed), /auth-wall (401), and /captcha-challenge (CAPTCHA gate).
    """

    def __init__(
        self,
        dataset: GeneratedMockDataset | None = None,
        chaos: ChaosConfig | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.dataset = dataset or generate_ground_truth_dataset(MockDatasetSpec())
        self.chaos = chaos or ChaosConfig()
        self.host = host
        self.port = port
        self.request_counter = 0
        self._failed_once_seen: set[str] = set()
        self._dropped_once_seen: set[str] = set()
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self.base_url: str = ""

    def _build_app(self) -> web.Application:
        app = web.Application(middlewares=[self._chaos_middleware])
        app.router.add_get("/robots.txt", self._handle_robots)
        app.router.add_get("/private/secret", self._handle_private_disallowed)
        app.router.add_get("/auth-wall", self._handle_auth_wall)
        app.router.add_get("/captcha-challenge", self._handle_captcha_gate)

        # Site 1: Static HTML catalog + XML sitemap
        app.router.add_get("/site1/sitemap.xml", self._handle_site1_sitemap)
        app.router.add_get("/site1/catalog/page-{page_num}.html", self._handle_site1_page)

        # Site 2: Paginated HTML table
        app.router.add_get("/site2/table", self._handle_site2_table)

        # Site 3: Cursor-paginated JSON API
        app.router.add_get("/site3/api/items", self._handle_site3_api)

        # Site 4: JS-rendered SPA shell + internal JSON hydration endpoint
        app.router.add_get("/site4/spa", self._handle_site4_spa_shell)
        app.router.add_get("/site4/hydration-payload", self._handle_site4_hydration_data)
        return app

    @web.middleware
    async def _chaos_middleware(self, request: web.Request, handler: Any) -> web.StreamResponse:
        if request.path != "/robots.txt":
            self.request_counter += 1

            path_and_q = request.rel_url.path_qs
            if (
                path_and_q in self.chaos.drop_connection_once_paths
                or request.path in self.chaos.drop_connection_once_paths
            ):
                key = path_and_q if path_and_q in self.chaos.drop_connection_once_paths else request.path
                if key not in self._dropped_once_seen:
                    self._dropped_once_seen.add(key)
                    transport = request.transport
                    if transport is not None:
                        transport.abort()
                    raise ConnectionResetError("Simulated TCP connection drop")

            if (
                path_and_q in self.chaos.fail_503_once_paths
                or request.path in self.chaos.fail_503_once_paths
            ):
                key = path_and_q if path_and_q in self.chaos.fail_503_once_paths else request.path
                if key not in self._failed_once_seen:
                    self._failed_once_seen.add(key)
                    return web.Response(status=503, text="Simulated transient 503 Service Unavailable")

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
        self._site = web.TCPSite(self._runner, host=self.host, port=self.port)
        await self._site.start()
        assert self._site._server is not None
        sockets = self._site._server.sockets
        actual_port = sockets[0].getsockname()[1]
        self.port = actual_port
        self.base_url = f"http://{self.host}:{actual_port}"
        return self.base_url

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    # ------------------------------------------------------------------
    # Policy & Robots handlers
    # ------------------------------------------------------------------
    async def _handle_robots(self, request: web.Request) -> web.Response:
        lines = [
            "User-agent: *",
            "Disallow: /private/",
            "Disallow: /admin/",
        ]
        if self.chaos.robots_crawl_delay_s is not None:
            lines.append(f"Crawl-delay: {self.chaos.robots_crawl_delay_s}")
        return web.Response(text="\n".join(lines) + "\n", content_type="text/plain")

    async def _handle_private_disallowed(self, request: web.Request) -> web.Response:
        return web.Response(text="<html><body>Should never be fetched when robots.txt enabled</body></html>", content_type="text/html")

    async def _handle_auth_wall(self, request: web.Request) -> web.Response:
        return web.Response(status=401, text="Authentication Required")

    async def _handle_captcha_gate(self, request: web.Request) -> web.Response:
        body = (
            "<html><head><title>Just a moment...</title></head>"
            "<body><div class='cf-turnstile'>Please verify you are human to continue.</div></body></html>"
        )
        return web.Response(status=200, text=body, content_type="text/html")

    # ------------------------------------------------------------------
    # Site 1: Static HTML Catalog + XML Sitemap + ETag/304
    # ------------------------------------------------------------------
    async def _handle_site1_sitemap(self, request: web.Request) -> web.Response:
        items = self.dataset.site_records.get("site1_static_catalog", [])
        ps = self.dataset.spec.site1_page_size
        total_pages = max(1, math.ceil(len(items) / ps)) if items else 0
        locs = "\n".join(
            f"  <url><loc>{self.base_url}/site1/catalog/page-{p}.html</loc></url>"
            for p in range(1, total_pages + 1)
        )
        xml = f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{locs}\n</urlset>'
        return web.Response(text=xml, content_type="application/xml")

    async def _handle_site1_page(self, request: web.Request) -> web.Response:
        try:
            page_num = int(request.match_info["page_num"])
        except ValueError:
            return web.Response(status=404, text="Not Found")

        items = self.dataset.site_records.get("site1_static_catalog", [])
        ps = self.dataset.spec.site1_page_size
        start = (page_num - 1) * ps
        page_slice = items[start : start + ps]
        if not page_slice:
            return web.Response(status=404, text="Page Out of Range")

        etag = f'"site1-p{page_num}-n{len(page_slice)}"'
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers={"ETag": etag})

        cards_html: list[str] = []
        for rec in page_slice:
            price_span = (
                f'<span class="price">{html.escape(rec["price_str"])}</span>'
                if rec["price_str"] is not None
                else ""
            )
            rating_span = (
                f'<span class="rating">{html.escape(rec["rating_str"])}</span>'
                if rec["rating_str"] is not None
                else ""
            )
            cards_html.append(
                f'<article class="catalog-card">'
                f'<span class="ext-id">{html.escape(rec["external_id"])}</span>'
                f'<h2 class="title">{html.escape(rec["title_raw"])}</h2>'
                f'<span class="category">{html.escape(rec["category"])}</span>'
                f"{price_span}{rating_span}"
                f'<span class="stock">{html.escape(rec["in_stock_str"])}</span>'
                f'<time class="pub-date" datetime="{rec["published_date"]}">{rec["published_date"]}</time>'
                f"</article>"
            )

        doc = f"<!DOCTYPE html><html><body><section id='catalog'>{''.join(cards_html)}</section></body></html>"
        return web.Response(text=doc, content_type="text/html", headers={"ETag": etag})

    # ------------------------------------------------------------------
    # Site 2: Paginated HTML Directory Table
    # ------------------------------------------------------------------
    async def _handle_site2_table(self, request: web.Request) -> web.Response:
        try:
            page_num = int(request.query.get("page", "1"))
        except ValueError:
            return web.Response(status=400, text="Bad Page")

        items = self.dataset.site_records.get("site2_paginated_table", [])
        ps = self.dataset.spec.site2_page_size
        start = (page_num - 1) * ps
        page_slice = items[start : start + ps]
        if not page_slice:
            return web.Response(status=404, text="Empty Page")

        etag = f'"site2-p{page_num}-n{len(page_slice)}"'
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers={"ETag": etag})

        rows_html: list[str] = []
        for rec in page_slice:
            p_txt = html.escape(rec["price_str"]) if rec["price_str"] is not None else ""
            r_txt = html.escape(rec["rating_str"]) if rec["rating_str"] is not None else ""
            rows_html.append(
                f'<tr class="record-row">'
                f'<td class="c-id">{html.escape(rec["external_id"])}</td>'
                f'<td class="c-title">{html.escape(rec["title_raw"])}</td>'
                f'<td class="c-cat">{html.escape(rec["category"])}</td>'
                f'<td class="c-price">{p_txt}</td>'
                f'<td class="c-rating">{r_txt}</td>'
                f'<td class="c-stock">{html.escape(rec["in_stock_str"])}</td>'
                f'<td class="c-date">{rec["published_date"]}</td>'
                f"</tr>"
            )

        has_next = (start + ps) < len(items)
        next_link = (
            f'<a class="next-page" href="/site2/table?page={page_num + 1}&utm_source=table_nav">Next Page</a>'
            if has_next
            else ""
        )
        doc = (
            f"<!DOCTYPE html><html><body>"
            f"<table id='directory'><tbody>{''.join(rows_html)}</tbody></table>"
            f"<nav>{next_link}</nav></body></html>"
        )
        return web.Response(text=doc, content_type="text/html", headers={"ETag": etag})

    # ------------------------------------------------------------------
    # Site 3: Cursor-Paginated REST JSON API
    # ------------------------------------------------------------------
    async def _handle_site3_api(self, request: web.Request) -> web.Response:
        try:
            cursor = int(request.query.get("cursor", "0"))
        except ValueError:
            return web.json_response({"error": "invalid_cursor"}, status=400)

        items = self.dataset.site_records.get("site3_json_api", [])
        ps = self.dataset.spec.site3_page_size
        page_slice = items[cursor : cursor + ps]

        etag = f'"site3-c{cursor}-n{len(page_slice)}"'
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers={"ETag": etag})

        api_records = [
            {
                "id": rec["external_id"],
                "meta": {
                    "title": rec["title_raw"],
                    "category": rec["category"],
                    "published_at": rec["published_date"],
                },
                "commercial": {
                    "price_usd": rec["price_num"] if rec["price_num"] is not None else rec["price_str"],
                    "available": rec["in_stock_bool"],
                },
                "review": {
                    "score": rec["rating_num"] if rec["rating_num"] is not None else rec["rating_str"],
                },
            }
            for rec in page_slice
        ]

        next_cursor = str(cursor + ps) if (cursor + ps) < len(items) else None
        payload = {
            "data": {"records": api_records},
            "pagination": {"next_cursor": next_cursor, "count": len(api_records)},
        }
        return web.Response(
            text=json.dumps(payload, ensure_ascii=False),
            content_type="application/json",
            headers={"ETag": etag},
        )

    # ------------------------------------------------------------------
    # Site 4: Client-Side JavaScript-Rendered SPA
    # ------------------------------------------------------------------
    async def _handle_site4_spa_shell(self, request: web.Request) -> web.Response:
        page_num = request.query.get("page", "1")
        # Notice: static HTML has ZERO records — records only exist after browser executes JS!
        shell = f"""<!DOCTYPE html>
<html>
<head><title>Site 4 Reactive SPA</title></head>
<body>
  <div id="spa-root" data-ssr="false">Loading dynamic client application...</div>
  <script>
    (async function() {{
      const resp = await fetch('/site4/hydration-payload?page={html.escape(page_num)}');
      const payload = await resp.json();
      const root = document.getElementById('spa-root');
      root.innerHTML = '';
      for (const item of payload.items) {{
        const div = document.createElement('div');
        div.className = 'spa-record';
        div.innerHTML =
          '<span class="spa-id">' + item.external_id + '</span>' +
          '<h3 class="spa-title"></h3>' +
          '<span class="spa-cat">' + item.category + '</span>' +
          (item.price_str !== null ? '<span class="spa-price">' + item.price_str + '</span>' : '') +
          (item.rating_str !== null ? '<span class="spa-rating">' + item.rating_str + '</span>' : '') +
          '<span class="spa-stock">' + item.in_stock_str + '</span>' +
          '<span class="spa-date">' + item.published_date + '</span>';
        div.querySelector('.spa-title').textContent = item.title_raw;
        root.appendChild(div);
      }}
      if (payload.next_page_url) {{
        const a = document.createElement('a');
        a.id = 'spa-next-link';
        a.href = payload.next_page_url;
        a.textContent = 'Next';
        document.body.appendChild(a);
      }}
    }})();
  </script>
</body>
</html>"""
        return web.Response(text=shell, content_type="text/html")

    async def _handle_site4_hydration_data(self, request: web.Request) -> web.Response:
        try:
            page_num = int(request.query.get("page", "1"))
        except ValueError:
            return web.json_response({"items": [], "next_page_url": None})

        items = self.dataset.site_records.get("site4_js_spa", [])
        ps = self.dataset.spec.site4_page_size
        start = (page_num - 1) * ps
        page_slice = items[start : start + ps]
        next_url = f"/site4/spa?page={page_num + 1}" if (start + ps) < len(items) else None
        return web.json_response({"items": page_slice, "next_page_url": next_url})


def build_mock_platform_config(
    base_url: str,
    db_path: str,
    log_dir: str,
    spec: MockDatasetSpec,
    rate_limit_rps: float = 5000.0,
) -> dict[str, Any]:
    """Build a PlatformConfig dict bound to a running MockWebsitesServer base_url."""
    common_fields_site1 = [
        {"name": "external_id", "selector": "span.ext-id", "field_type": "str", "required": True},
        {"name": "title", "selector": "h2.title", "field_type": "str", "required": True},
        {"name": "category", "selector": "span.category", "field_type": "str", "required": True},
        {"name": "price", "selector": "span.price", "field_type": "float", "required": False, "min_value": 0.0},
        {"name": "rating", "selector": "span.rating", "field_type": "float", "required": False, "min_value": 0.0, "max_value": 5.0},
        {"name": "in_stock", "selector": "span.stock", "field_type": "bool", "required": True},
        {"name": "published_date", "selector": "time.pub-date", "attribute": "datetime", "field_type": "iso_date", "required": True},
    ]
    common_fields_site2 = [
        {"name": "external_id", "selector": "td.c-id", "field_type": "str", "required": True},
        {"name": "title", "selector": "td.c-title", "field_type": "str", "required": True},
        {"name": "category", "selector": "td.c-cat", "field_type": "str", "required": True},
        {"name": "price", "selector": "td.c-price", "field_type": "float", "required": False, "min_value": 0.0},
        {"name": "rating", "selector": "td.c-rating", "field_type": "float", "required": False, "min_value": 0.0, "max_value": 5.0},
        {"name": "in_stock", "selector": "td.c-stock", "field_type": "bool", "required": True},
        {"name": "published_date", "selector": "td.c-date", "field_type": "iso_date", "required": True},
    ]
    common_fields_site3 = [
        {"name": "external_id", "selector": "id", "field_type": "str", "required": True},
        {"name": "title", "selector": "meta.title", "field_type": "str", "required": True},
        {"name": "category", "selector": "meta.category", "field_type": "str", "required": True},
        {"name": "price", "selector": "commercial.price_usd", "field_type": "float", "required": False, "min_value": 0.0},
        {"name": "rating", "selector": "review.score", "field_type": "float", "required": False, "min_value": 0.0, "max_value": 5.0},
        {"name": "in_stock", "selector": "commercial.available", "field_type": "bool", "required": True},
        {"name": "published_date", "selector": "meta.published_at", "field_type": "iso_date", "required": True},
    ]
    common_fields_site4 = [
        {"name": "external_id", "selector": "span.spa-id", "field_type": "str", "required": True},
        {"name": "title", "selector": "h3.spa-title", "field_type": "str", "required": True},
        {"name": "category", "selector": "span.spa-cat", "field_type": "str", "required": True},
        {"name": "price", "selector": "span.spa-price", "field_type": "float", "required": False, "min_value": 0.0},
        {"name": "rating", "selector": "span.spa-rating", "field_type": "float", "required": False, "min_value": 0.0, "max_value": 5.0},
        {"name": "in_stock", "selector": "span.spa-stock", "field_type": "bool", "required": True},
        {"name": "published_date", "selector": "span.spa-date", "field_type": "iso_date", "required": True},
    ]

    sites: list[dict[str, Any]] = []
    if spec.site1_count > 0:
        sites.append(
            {
                "site_id": "site1_static_catalog",
                "name": "Mock Site 1 — Static HTML Catalog",
                "enabled": True,
                "adapter_type": "static_html",
                "fetcher_type": "httpx",
                "parser_engine": "selectolax",
                "base_url": base_url,
                "seed_urls": [],
                "sitemap_url": f"{base_url}/site1/sitemap.xml",
                "respect_robots_txt": True,
                "item_container_selector": "article.catalog-card",
                "unique_key_fields": ["external_id"],
                "rate_limit_rps": rate_limit_rps,
                "max_concurrency": 32,
                "expected_total_records": spec.site1_count,
                "sheet_tab_name": "Site1_Static",
                "pagination": {"mode": "none"},
                "fields": common_fields_site1,
            }
        )
    if spec.site2_count > 0:
        sites.append(
            {
                "site_id": "site2_paginated_table",
                "name": "Mock Site 2 — Paginated HTML Table",
                "enabled": True,
                "adapter_type": "paginated_html",
                "fetcher_type": "httpx",
                "parser_engine": "selectolax",
                "base_url": base_url,
                "seed_urls": [f"{base_url}/site2/table?page=1"],
                "respect_robots_txt": True,
                "item_container_selector": "table#directory tbody tr.record-row",
                "unique_key_fields": ["external_id"],
                "rate_limit_rps": rate_limit_rps,
                "max_concurrency": 24,
                "expected_total_records": spec.site2_count,
                "sheet_tab_name": "Site2_Paginated",
                "pagination": {"mode": "next_selector", "next_selector": "a.next-page", "next_attribute": "href"},
                "fields": common_fields_site2,
            }
        )
    if spec.site3_count > 0:
        sites.append(
            {
                "site_id": "site3_json_api",
                "name": "Mock Site 3 — JSON API",
                "enabled": True,
                "adapter_type": "json_api",
                "fetcher_type": "httpx",
                "base_url": base_url,
                "seed_urls": [f"{base_url}/site3/api/items?cursor=0"],
                "respect_robots_txt": True,
                "item_container_selector": "data.records",
                "unique_key_fields": ["external_id"],
                "rate_limit_rps": rate_limit_rps,
                "max_concurrency": 24,
                "expected_total_records": spec.site3_count,
                "sheet_tab_name": "Site3_JSON_API",
                "pagination": {"mode": "json_cursor", "json_next_path": "pagination.next_cursor", "cursor_param": "cursor"},
                "fields": common_fields_site3,
            }
        )
    if spec.site4_count > 0:
        sites.append(
            {
                "site_id": "site4_js_spa",
                "name": "Mock Site 4 — JS SPA",
                "enabled": True,
                "adapter_type": "js_spa",
                "fetcher_type": "playwright_auto",
                "parser_engine": "selectolax",
                "base_url": base_url,
                "seed_urls": [f"{base_url}/site4/spa?page=1"],
                "respect_robots_txt": True,
                "item_container_selector": "div.spa-record",
                "wait_for_selector": "div.spa-record",
                "unique_key_fields": ["external_id"],
                "rate_limit_rps": min(rate_limit_rps, 500.0),
                "max_concurrency": 4,
                "expected_total_records": spec.site4_count,
                "sheet_tab_name": "Site4_JS_SPA",
                "pagination": {"mode": "next_selector", "next_selector": "a#spa-next-link", "next_attribute": "href"},
                "fields": common_fields_site4,
            }
        )

    return {
        "db_path": db_path,
        "log_dir": log_dir,
        "global_max_concurrency": 64,
        "db_batch_size": 1000,
        "sheets": {
            "enabled": True,
            "spreadsheet_id": "test-70k-spreadsheet",
            "batch_size": 5000,
            "max_retries": 5,
            "base_backoff_s": 0.05,
            "max_backoff_s": 1.0,
        },
        "sites": sites,
    }
