"""Robust HTML scraper and stock parser tailored for hmtwatches.in.

Key HMT-specific safeguards:
1. Extracts stable numeric product IDs from clean `/product-<id>-<slug>` URLs or
   in-page controls (`add_cart`, `update_product_details_cart`), rather than
   relying on HMT's rotating encrypted `product_overview?id=...` URLs.
2. Strips `<header>`, `<footer>`, `<nav>`, comparison/quick-view modals, and
   related-product carousels before checking availability — preventing the
   sitewide dummy "Product Quick View -> Add To Cart" modal from causing
   false-positive restock alerts on sold-out watches.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, Tag

from .config import HMT_BASE_URL, USER_AGENTS

PRODUCT_ID_URL_RE = re.compile(r"/product-(\d+)(?:-|/|$)", re.IGNORECASE)
PRODUCT_ID_JS_RE = re.compile(
    r"(?:add_cart|update_product_details_cart|notify_me|product_id)\s*[\(\[:=]\s*['\"]?(\d{2,6})",
    re.IGNORECASE,
)
PRICE_RE = re.compile(r"(?:MRP|RS\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", re.IGNORECASE)
PROD_QTY_RE = re.compile(r"\bvar\s+prodQty\s*=\s*(?:parseInt\s*\(\s*)?['\"]?(\d+)['\"]?\s*\)?", re.IGNORECASE)
PROD_MAX_ORD_QTY_RE = re.compile(
    r"\bvar\s+prodMaxOrdQtry\s*=\s*(?:parseInt\s*\(\s*)?['\"]?(\d+)['\"]?\s*\)?", re.IGNORECASE
)
PROD_IN_STOCK_RE = re.compile(r"\bvar\s+prodInStock\s*=\s*['\"](yes|no|true|false)['\"]", re.IGNORECASE)

EXCLUDE_CONTAINER_KEYWORDS = (
    "quickview",
    "quick-view",
    "quick_view",
    "productcompare",
    "product-compare",
    "product_compare",
    "comparemodal",
    "related-product",
    "related_product",
    "relatedproduct",
    "footer",
    "header",
    "navbar",
    "breadcrumb",
    "modal",
    "megamenu",
    "mega-menu",
    "cart-drawer",
    "minicart",
    "mini-cart",
)


@dataclass
class ParsedWatch:
    url: str
    product_id: Optional[str] = None
    name: Optional[str] = None
    status: str = "unknown"  # in_stock | out_of_stock | coming_soon | unknown
    price: Optional[float] = None
    available_qty: Optional[int] = None
    max_order_qty: Optional[int] = None
    model_no: Optional[str] = None
    collection: Optional[str] = None
    movement: Optional[str] = None
    dial_color: Optional[str] = None
    case_width: Optional[str] = None
    image_url: Optional[str] = None
    reason: str = ""
    http_status: Optional[int] = None
    latency_ms: Optional[int] = None
    error: Optional[str] = None
    rate_limited: bool = False
    retry_after_sec: Optional[int] = None


@dataclass
class CatalogItem:
    product_id: Optional[str]
    name: str
    url: str
    price: Optional[float] = None
    status: str = "unknown"
    image_url: Optional[str] = None


@dataclass
class CatalogScanResult:
    source_url: str
    items: list[CatalogItem] = field(default_factory=list)
    error: Optional[str] = None
    http_status: Optional[int] = None
    latency_ms: Optional[int] = None
    rate_limited: bool = False
    retry_after_sec: Optional[int] = None


def parse_retry_after(header_value: Optional[str], max_sec: int = 14400) -> Optional[int]:
    """Parse HTTP Retry-After header (seconds or HTTP-date), clamped to max_sec."""
    if not header_value:
        return None
    raw = header_value.strip()
    if raw.isdigit():
        return max(30, min(max_sec, int(raw)))
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = int((dt - datetime.now(timezone.utc)).total_seconds())
        if delta > 0:
            return max(30, min(max_sec, delta))
    except Exception:
        return None
    return None


def sticky_user_agent(route_key: str, rotate_per_route: bool = True) -> str:
    """Assign a consistent browser User-Agent per route/proxy IP."""
    if not rotate_per_route:
        return USER_AGENTS[0]
    digest = hashlib.sha256(route_key.encode("utf-8")).digest()
    return USER_AGENTS[digest[0] % len(USER_AGENTS)]


def is_challenge_response(status_code: int, body: str) -> bool:
    """Detect WAF/CAPTCHA challenge pages so polling backs off instead of retrying."""
    if status_code not in (403, 429, 503):
        return False
    low = body[:6000].lower()
    markers = (
        "cf-challenge",
        "cf-turnstile",
        "attention required",
        "just a moment...",
        "verify you are human",
        "g-recaptcha",
        "hcaptcha",
    )
    return any(m in low for m in markers)



def extract_product_id_from_url(url: str) -> Optional[str]:
    match = PRODUCT_ID_URL_RE.search(url)
    if match:
        return match.group(1)
    return None


def validate_hmt_url(url: str) -> str:
    cleaned = url.strip()
    if not cleaned.startswith(("http://", "https://")):
        cleaned = "https://" + cleaned
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must start with http:// or https://")
    host = (parsed.hostname or "").lower()
    if not (host == "hmtwatches.in" or host.endswith(".hmtwatches.in")):
        raise ValueError("URL must be from hmtwatches.in (e.g. https://www.hmtwatches.in/product-1098-...)")
    return cleaned


def _parse_price(text: str) -> Optional[float]:
    match = PRICE_RE.search(text)
    if not match:
        return None
    raw = match.group(1).replace(",", "")
    try:
        value = float(raw)
        return value if value > 0 else None
    except ValueError:
        return None


def _is_excluded_element(tag: Tag) -> bool:
    for node in [tag, *tag.parents]:
        if not isinstance(node, Tag):
            continue
        if node.name in ("footer", "header", "nav", "script", "style", "noscript"):
            return True
        classes = " ".join(node.get("class") or []).lower()
        el_id = str(node.get("id") or "").lower()
        combined = f"{classes} {el_id}"
        if any(kw in combined for kw in EXCLUDE_CONTAINER_KEYWORDS):
            return True
        if node.get("role") == "dialog":
            return True
        if node.get("aria-hidden") == "true" and ("modal" in combined or "popup" in combined):
            return True
    return False


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _extract_specs(soup_scope: Tag) -> dict[str, str]:
    specs: dict[str, str] = {}
    wanted = {
        "model no": "model_no",
        "model no.": "model_no",
        "collection": "collection",
        "movement": "movement",
        "dial color": "dial_color",
        "case width": "case_width",
        "case width (3h-9h)": "case_width",
    }

    # Table rows (<th>/<td> or 2x <td>)
    for row in soup_scope.find_all("tr"):
        cells = row.find_all(["th", "td"])
        if len(cells) >= 2:
            k = _clean_text(cells[0].get_text(" ")).lower().rstrip(":")
            v = _clean_text(cells[1].get_text(" "))
            if k in wanted and v:
                specs.setdefault(wanted[k], v)

    # Definition lists (<dt>/<dd>)
    for dt in soup_scope.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd:
            k = _clean_text(dt.get_text(" ")).lower().rstrip(":")
            v = _clean_text(dd.get_text(" "))
            if k in wanted and v:
                specs.setdefault(wanted[k], v)

    # Bullet/list pairs (<li><span>Label</span><span>Value</span></li>)
    for li in soup_scope.find_all("li"):
        parts = [_clean_text(el.get_text(" ")) for el in li.find_all(["span", "strong", "b", "label", "p"], recursive=False)]
        if len(parts) >= 2:
            k = parts[0].lower().rstrip(":")
            v = parts[1]
            if k in wanted and v and v.lower() != k:
                specs.setdefault(wanted[k], v)

    # Fallback: line-by-line scan for "Label\nValue"
    lines = [_clean_text(ln) for ln in soup_scope.get_text("\n").splitlines()]
    lines = [ln for ln in lines if ln]
    for idx, line in enumerate(lines[:-1]):
        key = line.lower().rstrip(":")
        if key in wanted and wanted[key] not in specs:
            candidate = lines[idx + 1]
            if len(candidate) <= 80 and candidate.lower().rstrip(":") not in wanted:
                specs[wanted[key]] = candidate

    return specs


def _select_main_product_container(raw_soup: BeautifulSoup) -> BeautifulSoup:
    """Create a sanitized copy with global header/footer/modals/related products stripped."""
    soup = BeautifulSoup(str(raw_soup), "html.parser")
    for tag in list(soup.find_all(True)):
        if tag.decomposed:
            continue
        if _is_excluded_element(tag):
            tag.decompose()
    return soup


def _extract_stock_js_vars(raw_soup: BeautifulSoup) -> tuple[Optional[int], Optional[int], Optional[str]]:
    """Extract HMT's inline JS stock counters (prodQty, prodMaxOrdQtry, prodInStock)."""
    available_qty: Optional[int] = None
    max_order_qty: Optional[int] = None
    in_stock_flag: Optional[str] = None

    for script in raw_soup.find_all("script"):
        if script.get("src"):
            continue
        text = script.string or script.get_text() or ""
        if "prodQty" not in text and "prodInStock" not in text and "prodMaxOrdQtry" not in text:
            continue
        if available_qty is None:
            m_qty = PROD_QTY_RE.search(text)
            if m_qty:
                available_qty = int(m_qty.group(1))
        if max_order_qty is None:
            m_max = PROD_MAX_ORD_QTY_RE.search(text)
            if m_max:
                max_order_qty = int(m_max.group(1))
        if in_stock_flag is None:
            m_flag = PROD_IN_STOCK_RE.search(text)
            if m_flag:
                val = m_flag.group(1).lower()
                in_stock_flag = "yes" if val in ("yes", "true") else "no"
        if available_qty is not None and max_order_qty is not None and in_stock_flag is not None:
            break

    return available_qty, max_order_qty, in_stock_flag


def _detect_status(clean_soup: BeautifulSoup, js_in_stock: Optional[str] = None) -> tuple[str, str]:
    """Determine availability from sanitized product detail area only."""
    # 1. Inspect explicit interactive buttons & links first (highest confidence)
    active_buy_controls: list[str] = []
    oos_controls: list[str] = []
    coming_soon_controls: list[str] = []

    for el in clean_soup.find_all(["button", "a", "input"]):
        label = _clean_text(el.get_text(" ") or str(el.get("value") or "")).lower()
        onclick = str(el.get("onclick") or "").lower()
        classes = " ".join(el.get("class") or []).lower()
        disabled = (
            el.has_attr("disabled")
            or str(el.get("aria-disabled") or "").lower() == "true"
            or "disabled" in classes
        )

        # Positive purchase control check
        is_cart_action = any(
            fn in onclick for fn in ("add_cart", "update_product_details_cart", "buy_now", "addtocart")
        )
        is_buy_label = bool(re.search(r"\b(add\s*to\s*cart|buy\s*now)\b", label))
        if (is_cart_action or is_buy_label) and not disabled:
            active_buy_controls.append(label or onclick[:40])
            continue

        if re.search(r"\b(notify\s*me|out\s*of\s*stock|sold\s*out)\b", label):
            oos_controls.append(label)
        elif re.search(r"\bcoming\s*soon\b", label):
            coming_soon_controls.append(label)

    # 2. Check visible text badges/labels in the sanitized main content
    main_text = _clean_text(clean_soup.get_text(" "))
    # Remove customer review section text if present so reviewers writing "out of stock"
    # or "coming soon" don't confuse stock detection
    main_text_no_reviews = re.split(r"\bReal\s+Reviews\s+From\s+Real\s+Customers\b", main_text, flags=re.IGNORECASE)[0]
    has_oos_text = bool(re.search(r"\b(out\s+of\s+stock|sold\s+out|currently\s+unavailable)\b", main_text_no_reviews, re.IGNORECASE))
    has_coming_soon_text = bool(re.search(r"\bcoming\s+soon\b", main_text_no_reviews, re.IGNORECASE))

    # Guard against stale/hidden buy button when HMT's inline JS explicitly marks prodInStock = "no"
    if active_buy_controls and js_in_stock == "no":
        return "unknown", "Conflicting stock signals (buy button shown but prodInStock=no)"

    # Resolve signals conservatively
    if active_buy_controls and not has_oos_text and not oos_controls and not has_coming_soon_text:
        return "in_stock", f"Active purchase button detected ({active_buy_controls[0]})"

    if has_oos_text and not active_buy_controls:
        return "out_of_stock", "Explicit Out Of Stock indicator found"

    if oos_controls and not active_buy_controls:
        return "out_of_stock", f"Notify/Out-of-stock control found ({oos_controls[0]})"

    if (has_coming_soon_text or coming_soon_controls) and not active_buy_controls:
        return "coming_soon", "Coming Soon indicator found"

    # Contradictory signals -> unknown (avoid false positives)
    if active_buy_controls and (has_oos_text or oos_controls):
        return "unknown", "Conflicting stock signals on product page"

    # Fallback check for in-stock text badge
    if re.search(r"\bin\s+stock\b", main_text_no_reviews, re.IGNORECASE):
        return "in_stock", "In Stock text badge found"

    return "unknown", "No clear availability indicator found"


def parse_product_html(html: str, url: str) -> ParsedWatch:
    """Parse an HMT Watches product detail HTML page into structured watch data."""
    raw_soup = BeautifulSoup(html, "html.parser")
    result = ParsedWatch(url=url, product_id=extract_product_id_from_url(url))

    # Extract HMT inline JS stock variables before <script> tags are stripped
    available_qty, max_order_qty, js_in_stock = _extract_stock_js_vars(raw_soup)
    result.available_qty = available_qty
    result.max_order_qty = max_order_qty

    # Check og:image / og:title from head before stripping
    og_image = raw_soup.find("meta", attrs={"property": "og:image"})
    if og_image and og_image.get("content"):
        result.image_url = urljoin(HMT_BASE_URL, str(og_image["content"]).strip())

    og_title = raw_soup.find("meta", attrs={"property": "og:title"})

    # Sanitize page to remove header, footer, quick-view modal, related products
    clean_soup = _select_main_product_container(raw_soup)

    # Extract product ID from in-page controls if missing from URL
    if not result.product_id:
        for tag in clean_soup.find_all(["button", "a", "input"]):
            for attr in ("onclick", "data-product-id", "data-id", "value"):
                val = str(tag.get(attr) or "")
                m = PRODUCT_ID_JS_RE.search(val)
                if m:
                    result.product_id = m.group(1)
                    break
            if result.product_id:
                break

    # Extract title
    for selector in ("h1", "h2.product-title", ".product-title", ".product-name"):
        heading = clean_soup.select_one(selector)
        if heading:
            txt = _clean_text(heading.get_text(" "))
            if txt and txt.lower() not in ("product detail", "home - product detail", "description"):
                result.name = txt
                break
    if not result.name and og_title and og_title.get("content"):
        result.name = _clean_text(str(og_title["content"]).split("|")[0].split(":")[0])
    if not result.name and raw_soup.title and raw_soup.title.string:
        result.name = _clean_text(raw_soup.title.string.split("|")[0].split("-")[0])

    # Extract image from main container if og:image wasn't present
    if not result.image_url:
        for img in clean_soup.find_all("img"):
            src = str(img.get("src") or img.get("data-src") or "").strip()
            if src and ("storage/app/public/image" in src or "product" in src.lower()):
                result.image_url = urljoin(HMT_BASE_URL, src)
                break

    # Extract price (prioritize MRP/RS near top of product details, excluding reviews/modal)
    main_text = _clean_text(clean_soup.get_text(" "))
    main_no_reviews = re.split(r"\bReal\s+Reviews\s+From\s+Real\s+Customers\b", main_text, flags=re.IGNORECASE)[0]
    result.price = _parse_price(main_no_reviews)

    # Extract specs
    specs = _extract_specs(clean_soup)
    result.model_no = specs.get("model_no")
    result.collection = specs.get("collection")
    result.movement = specs.get("movement")
    result.dial_color = specs.get("dial_color")
    result.case_width = specs.get("case_width")

    # Detect stock status
    status, reason = _detect_status(clean_soup, js_in_stock=js_in_stock)
    result.status = status
    result.reason = reason
    return result


def parse_catalog_html(html: str, source_url: str, limit: int = 40) -> list[CatalogItem]:
    """Extract watch cards from an HMT listing page or `/filter_products` HTML fragment."""
    soup = BeautifulSoup(html, "html.parser")
    # Strip header/footer/modals
    for tag in list(soup.find_all(["header", "footer", "nav", "script", "style"])):
        tag.decompose()
    for tag in list(soup.find_all(True)):
        if tag.decomposed:
            continue
        cls = " ".join(tag.get("class") or []).lower()
        el_id = str(tag.get("id") or "").lower()
        if any(k in f"{cls} {el_id}" for k in ("quickview", "quick-view", "quick_view", "comparemodal", "productcompare")):
            tag.decompose()

    items: list[CatalogItem] = []
    seen: set[str] = set()

    for link in soup.find_all("a", href=True):
        href = str(link["href"]).strip()
        if not any(seg in href for seg in ("/product-", "/product_details", "/product_overview")):
            continue
        full_url = urljoin(source_url, href)
        pid = extract_product_id_from_url(full_url)
        key = pid or full_url
        if key in seen:
            continue

        card = link
        for _ in range(4):
            if card.parent and isinstance(card.parent, Tag) and card.parent.name not in ("body", "html", "main"):
                txt = _clean_text(card.get_text(" "))
                if ("rs" in txt.lower() or "mrp" in txt.lower() or "₹" in txt) and len(txt) > 15:
                    break
                card = card.parent
            else:
                break

        card_text = _clean_text(card.get_text(" "))
        title = _clean_text(link.get("title") or link.get_text(" ") or "")
        if not title or len(title) < 4:
            heading = card.find(["h2", "h3", "h4", "h5", "p"])
            if heading:
                title = _clean_text(heading.get_text(" "))
        if not title or "hmt" not in title.lower() and len(title) < 6:
            img = card.find("img")
            if img and img.get("alt"):
                title = _clean_text(str(img["alt"]))
        if not title or len(title) < 3:
            continue

        # Clean trailing price/status words if accidentally merged
        title = re.split(r"\b(?:RS\.?|MRP|₹|Out Of Stock|Coming Soon|Add To Cart)\b", title, flags=re.IGNORECASE)[0].strip()
        if not title:
            continue

        status = "unknown"
        low = card_text.lower()
        if "out of stock" in low or "sold out" in low or "notify me" in low:
            status = "out_of_stock"
        elif "coming soon" in low:
            status = "coming_soon"
        elif "add to cart" in low or "buy now" in low:
            status = "in_stock"

        image_url = None
        img = card.find("img")
        if img:
            src = str(img.get("src") or img.get("data-src") or "").strip()
            if src:
                image_url = urljoin(HMT_BASE_URL, src)

        seen.add(key)
        items.append(
            CatalogItem(
                product_id=pid,
                name=title[:120],
                url=full_url,
                price=_parse_price(card_text),
                status=status,
                image_url=image_url,
            )
        )
        if len(items) >= limit:
            break

    return items


class HMTScraper:
    """Async HTTP client using persistent keep-alive sessions and sticky UA per route."""

    def __init__(self) -> None:
        self._clients: dict[tuple[str, str], httpx.AsyncClient] = {}

    def _build_headers(self, route_key: str, rotate_ua: bool = True) -> dict[str, str]:
        ua = sticky_user_agent(route_key, rotate_per_route=rotate_ua)
        return {
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Referer": HMT_BASE_URL + "/",
        }

    def _get_client(self, proxy_url: Optional[str], rotate_ua: bool = True) -> httpx.AsyncClient:
        route_key = proxy_url or "__direct__"
        ua = sticky_user_agent(route_key, rotate_per_route=rotate_ua)
        cache_key = (route_key, ua)
        client = self._clients.get(cache_key)
        if client is None or client.is_closed:
            client = httpx.AsyncClient(
                proxy=proxy_url,
                follow_redirects=True,
                headers=self._build_headers(route_key, rotate_ua=rotate_ua),
                limits=httpx.Limits(max_keepalive_connections=6, max_connections=12, keepalive_expiry=60.0),
            )
            self._clients[cache_key] = client
        return client

    async def close(self) -> None:
        clients = list(self._clients.values())
        self._clients.clear()
        for client in clients:
            try:
                await client.aclose()
            except Exception:
                pass

    async def fetch_watch(
        self,
        url: str,
        proxy_url: Optional[str] = None,
        timeout_sec: float = 20.0,
        rotate_ua: bool = True,
    ) -> ParsedWatch:
        started = time.perf_counter()
        client = self._get_client(proxy_url=proxy_url, rotate_ua=rotate_ua)
        try:
            resp = await client.get(url, timeout=timeout_sec)
            latency_ms = int((time.perf_counter() - started) * 1000)
            if resp.status_code in (403, 429) or is_challenge_response(resp.status_code, resp.text):
                retry_after = parse_retry_after(resp.headers.get("Retry-After"))
                is_challenge = is_challenge_response(resp.status_code, resp.text)
                msg = (
                    f"Challenge page detected (HTTP {resp.status_code}). Pausing polling for cooldown."
                    if is_challenge
                    else f"Rate-limited or blocked (HTTP {resp.status_code}). Pausing polling for cooldown."
                )
                return ParsedWatch(
                    url=url,
                    product_id=extract_product_id_from_url(url),
                    status="unknown",
                    http_status=resp.status_code,
                    latency_ms=latency_ms,
                    error=msg,
                    rate_limited=True,
                    retry_after_sec=retry_after,
                )
            if resp.status_code >= 400:
                return ParsedWatch(
                    url=url,
                    product_id=extract_product_id_from_url(url),
                    status="unknown",
                    http_status=resp.status_code,
                    latency_ms=latency_ms,
                    error=f"HTTP error {resp.status_code}",
                )
            parsed = parse_product_html(resp.text, str(resp.url))
            parsed.http_status = resp.status_code
            parsed.latency_ms = latency_ms
            return parsed
        except httpx.TimeoutException:
            latency_ms = int((time.perf_counter() - started) * 1000)
            return ParsedWatch(
                url=url,
                product_id=extract_product_id_from_url(url),
                status="unknown",
                latency_ms=latency_ms,
                error=f"Request timed out after {timeout_sec:.0f}s",
            )
        except Exception as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            return ParsedWatch(
                url=url,
                product_id=extract_product_id_from_url(url),
                status="unknown",
                latency_ms=latency_ms,
                error=str(exc),
            )

    async def scan_catalog(
        self,
        url: str,
        limit: int = 40,
        proxy_url: Optional[str] = None,
        timeout_sec: float = 25.0,
        rotate_ua: bool = True,
    ) -> CatalogScanResult:
        started = time.perf_counter()
        client = self._get_client(proxy_url=proxy_url, rotate_ua=rotate_ua)
        try:
            resp = await client.get(url, timeout=timeout_sec)
            latency_ms = int((time.perf_counter() - started) * 1000)
            if resp.status_code in (403, 429) or is_challenge_response(resp.status_code, resp.text):
                retry_after = parse_retry_after(resp.headers.get("Retry-After"))
                return CatalogScanResult(
                    source_url=url,
                    http_status=resp.status_code,
                    latency_ms=latency_ms,
                    error=f"Rate-limited or blocked (HTTP {resp.status_code}). Pausing polling for cooldown.",
                    rate_limited=True,
                    retry_after_sec=retry_after,
                )
            if resp.status_code >= 400:
                return CatalogScanResult(
                    source_url=url,
                    http_status=resp.status_code,
                    latency_ms=latency_ms,
                    error=f"HTTP error {resp.status_code}",
                )
            items = parse_catalog_html(resp.text, str(resp.url), limit=limit)
            return CatalogScanResult(
                source_url=str(resp.url),
                items=items,
                http_status=resp.status_code,
                latency_ms=latency_ms,
            )
        except Exception as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            return CatalogScanResult(
                source_url=url,
                latency_ms=latency_ms,
                error=str(exc),
            )
