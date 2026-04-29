import re
import html
from urllib.parse import urlparse

import scrapy


class CanyonCategoryProductsSpider(scrapy.Spider):
    name = "canyon_category_products"

    # Start from parent categories only.
    # Spider will discover child categories automatically.
    default_category_urls = [
        "https://canyon.eu/product-category/wearables/",
        "https://canyon.eu/product-category/car-accessories/",
        "https://canyon.eu/product-category/mobile-accessories/",
        "https://canyon.eu/product-category/pc-accessories/"
    ]

    # Keep crawler inside these parent category paths.
    allowed_category_roots = [
        "/product-category/wearables/",
        "/product-category/car-accessories/",
        "/product-category/mobile-accessories/",
        "/product-category/pc-accessories/",
    ]

    custom_settings = {
        "ROBOTSTXT_OBEY": False,
        "LOG_LEVEL": "INFO",
        "USER_AGENT": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 Chrome/120 Safari/537.36"
        ),
        "FEEDS": {
            "canyon_products.json": {
                "format": "json",
                "encoding": "utf8",
                "indent": 4,
                "overwrite": True,
            }
        },
    }

    def __init__(self, urls=None, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if urls:
            self.start_urls = [
                url.strip()
                for url in urls.split(",")
                if url.strip()
            ]
        else:
            self.start_urls = self.default_category_urls

    # ---------------------------------------------------------
    # Category page
    # ---------------------------------------------------------

    def parse(self, response):
        self.logger.info("CATEGORY STATUS: %s", response.status)
        self.logger.info("CATEGORY URL: %s", response.url)

        # 1. Follow child category links automatically
        for category_url in self.extract_subcategory_links(response):
            yield scrapy.Request(
                category_url,
                callback=self.parse,
            )

        # 2. Extract product links from this category page
        category_info = self.extract_category_info(response)
        product_links = self.extract_product_card_links(response)

        self.logger.info("CATEGORY INFO: %s", category_info)
        self.logger.info("PRODUCT CARDS FOUND: %s", len(product_links))

        for product in product_links:
            yield scrapy.Request(
                product["url"],
                callback=self.parse_product,
                meta={
                    "category_info": category_info,
                    "card_title": product.get("title"),
                    "card_url": product.get("url"),
                },
            )

    def extract_subcategory_links(self, response):
        links = set()
        current_path = urlparse(response.url).path.rstrip("/") + "/"

        for href in response.css("a::attr(href)").getall():
            href = self.clean_url(href)

            if not href:
                continue

            url = response.urljoin(href)
            url = self.normalize_url(url)

            if not url:
                continue

            parsed = urlparse(url)

            if parsed.netloc and parsed.netloc != "canyon.eu":
                continue

            path = parsed.path.rstrip("/") + "/"

            # Only product-category URLs
            if not path.startswith("/product-category/"):
                continue

            # Avoid current page
            if path == current_path:
                continue

            # Stay inside allowed category roots
            if not self.is_allowed_category_path(path):
                continue

            # Only follow child categories under current path
            if path.startswith(current_path):
                links.add(url)

        return sorted(links)

    def is_allowed_category_path(self, path):
        path = path.rstrip("/") + "/"

        for root in self.allowed_category_roots:
            root = root.rstrip("/") + "/"
            if path.startswith(root):
                return True

        return False

    def extract_category_info(self, response):
        breadcrumbs = self.extract_breadcrumbs(response)
        h1 = self.clean(response.css("h1::text").get())

        product_parent = None
        product = None

        # For category pages:
        # breadcrumb usually gives parent
        # h1 gives current category name
        if breadcrumbs:
            product_parent = breadcrumbs[-1].get("name")

        if h1:
            product = h1

        return {
            "product_parent": product_parent,
            "product": product,
        }

    def extract_product_card_links(self, response):
        products = []
        seen = set()

        # Prefer product links after h1, avoids header/menu product links
        links = response.xpath("//h1/following::a[contains(@href, '/product/')]")

        for link in links:
            href = link.xpath("./@href").get()
            title = self.clean(" ".join(link.xpath(".//text()").getall()))

            if not href:
                continue

            url = response.urljoin(href)
            url = self.normalize_url(url)

            if not url:
                continue

            parsed_path = urlparse(url).path.strip("/")

            # Only real product pages
            if not parsed_path.startswith("product/"):
                continue

            if url in seen:
                continue

            seen.add(url)

            products.append({
                "url": url,
                "title": title,
            })

        return products

    # ---------------------------------------------------------
    # Product page
    # ---------------------------------------------------------

    def parse_product(self, response):
        self.logger.info("PRODUCT STATUS: %s", response.status)
        self.logger.info("PRODUCT URL: %s", response.url)

        category_info = response.meta.get("category_info") or {}

        title = self.extract_title(response)
        breadcrumbs = self.extract_breadcrumbs(response)
        file_urls = self.extract_pdf_urls(response)
        thumb_url = self.extract_thumb_url(response)

        product = self.extract_product(breadcrumbs)
        product_parent = self.extract_product_parent(breadcrumbs)

        # This fallback is not hardcoded.
        # It comes from the category page that actually contained the product card.
        if not product:
            product = category_info.get("product")

        if not product_parent:
            product_parent = category_info.get("product_parent")

        item = {
            "url": response.url,
            "brand": self.extract_brand(response),
            "model": self.extract_model(title),
            "product_lang": self.extract_lang(response),
            "file_urls": file_urls,
            "thumb_url": thumb_url,
            "product": product,
            "product_parent": product_parent,
            "type": self.detect_doc_type(file_urls),
            "source": self.extract_source(response.url),
        }

        self.logger.info("ITEM FOUND: %s", item)

        yield item

    # ---------------------------------------------------------
    # Breadcrumbs
    # ---------------------------------------------------------

    def extract_breadcrumbs(self, response):
        breadcrumbs = []

        items = response.xpath(
            "//ul[contains(@class, 'cn-breadcrumbs')]"
            "//li[@itemprop='itemListElement']"
        )

        for li in items:
            name = li.xpath(".//span[@itemprop='name']/text()").get()
            position = li.xpath(".//meta[@itemprop='position']/@content").get()

            name = self.clean(name)
            position = self.clean(position)

            if name:
                breadcrumbs.append({
                    "name": name,
                    "position": int(position) if position and position.isdigit() else None,
                })

        # Fallback schema extraction
        if not breadcrumbs:
            items = response.xpath("//li[@itemprop='itemListElement']")

            for li in items:
                name = li.xpath(".//*[@itemprop='name']/text()").get()
                position = li.xpath(".//meta[@itemprop='position']/@content").get()

                name = self.clean(name)
                position = self.clean(position)

                if name:
                    breadcrumbs.append({
                        "name": name,
                        "position": int(position) if position and position.isdigit() else None,
                    })

        breadcrumbs = sorted(
            breadcrumbs,
            key=lambda x: x["position"] if x["position"] is not None else 999
        )

        return breadcrumbs

    def extract_product_parent(self, breadcrumbs):
        for item in breadcrumbs:
            if item.get("position") == 1:
                return item.get("name")

        return None

    def extract_product(self, breadcrumbs):
        for item in breadcrumbs:
            if item.get("position") == 2:
                return item.get("name")

        return None

    # ---------------------------------------------------------
    # Main product fields
    # ---------------------------------------------------------

    def extract_title(self, response):
        return self.clean(
            response.css("h1::text").get()
            or response.css("meta[property='og:title']::attr(content)").get()
            or response.xpath("//title/text()").get()
        )

    def extract_brand(self, response):
        brand = (
            self.extract_field(response, "Vendor")
            or self.extract_field(response, "Brand")
            or response.xpath("//*[@itemprop='brand']//text()").get()
        )

        brand = self.clean(brand)

        # Reject Nuxt aliases like hV, aR, aT, a_, etc.
        if brand and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,3}", brand):
            brand = None

        # Reject accidental huge JS/script chunks
        if brand and len(brand) > 50:
            brand = None

        # Safe fallback for Canyon product pages
        if not brand and self.extract_source(response.url) == "canyon.eu":
            brand = "CANYON"

        return brand

    def extract_model(self, title):
        title = self.clean(title)

        if not title:
            return None

        model = title
        model = re.sub(r"\s*-\s*Canyon\s*$", "", model, flags=re.I)
        model = re.sub(r"^Smartwatch\s+", "", model, flags=re.I)
        model = re.sub(r"^Smart Watch\s+", "", model, flags=re.I)

        return self.clean(model)

    def extract_lang(self, response):
        lang = response.xpath("//html/@lang").get()

        if lang:
            return self.clean(lang.split("-")[0].lower())

        return None

    def extract_source(self, url):
        parsed = urlparse(url)

        if parsed.netloc:
            return parsed.netloc.lower().replace("www.", "")

        return None

    # ---------------------------------------------------------
    # Generic text field extraction
    # ---------------------------------------------------------

    def extract_field(self, response, field_name):
        texts = self.all_text_list(response)

        # Example:
        # Vendor
        # CANYON
        for index, text in enumerate(texts):
            if text.lower() == field_name.lower():
                if index + 1 < len(texts):
                    return self.clean(texts[index + 1])

        # Example:
        # Vendor: CANYON
        for text in texts:
            if text.lower().startswith(field_name.lower() + ":"):
                return self.clean(text.split(":", 1)[1])

        return None

    def all_text_list(self, response):
        return [
            self.clean(t)
            for t in response.css("body ::text").getall()
            if self.clean(t)
        ]

    # ---------------------------------------------------------
    # PDFs/files
    # ---------------------------------------------------------

    def extract_pdf_urls(self, response):
        pdf_urls = set()

        html_text = response.text or ""
        html_text = html.unescape(html_text)
        html_text = html_text.replace("\\/", "/")
        html_text = html_text.replace("\\u002F", "/")

        # Full PDF URLs
        for url in re.findall(
            r"https?://[^\"'<>\s]+?\.pdf(?:\?[^\"'<>\s]+)?",
            html_text,
            flags=re.I,
        ):
            url = self.clean_url(url)
            if url:
                pdf_urls.add(url)

        # Relative Canyon document PDFs:
        # /cms/document/...pdf
        for path in re.findall(
            r"/cms/document/[^\"'<>\s\\]+?\.pdf",
            html_text,
            flags=re.I,
        ):
            path = self.clean_url(path)
            if path:
                pdf_urls.add("https://cdn0.it4profit.com/s3" + path)

        return sorted(pdf_urls)

    def detect_doc_type(self, file_urls):
        if not file_urls:
            return None

        joined = " ".join(file_urls).lower()

        # Check Quick Guide first
        if (
            "qsg" in joined
            or "quick_guide" in joined
            or "quick-guide" in joined
            or "/qg_" in joined
            or "_qg_" in joined
        ):
            return "Quick Guide"

        if "manual" in joined:
            return "Manual"

        if "certificate" in joined or "cert" in joined or "ce_rohs" in joined:
            return "Certificate"

        if "sheet" in joined or "presentation" in joined:
            return "Product Sheet"

        return "Document"

    # ---------------------------------------------------------
    # Product image
    # ---------------------------------------------------------

    def extract_thumb_url(self, response):
        candidates = []

        candidates += response.css("meta[property='og:image']::attr(content)").getall()
        candidates += response.css("img::attr(src)").getall()
        candidates += response.css("img::attr(data-src)").getall()
        candidates += response.css("source::attr(srcset)").getall()

        html_text = response.text or ""

        raw_images = re.findall(
            r"https?://[^\"'<>\s]+?\.(?:webp|jpg|jpeg|png)",
            html_text,
            flags=re.I,
        )

        candidates += raw_images

        cleaned = []

        for item in candidates:
            if not item:
                continue

            first_url = item.split(",")[0].strip().split(" ")[0]
            url = self.clean_url(response.urljoin(first_url))

            if url:
                cleaned.append(url)

        for url in cleaned:
            low = url.lower()
            if "cms/product" in low and "1024" in low:
                return url

        for url in cleaned:
            low = url.lower()
            if "cms/product" in low:
                return url

        return cleaned[0] if cleaned else None

    # ---------------------------------------------------------
    # Helpers
    # ---------------------------------------------------------

    def clean(self, value):
        if value is None:
            return None

        value = str(value)
        value = html.unescape(value)
        value = value.replace("\\/", "/")
        value = value.replace("\\u002F", "/")
        value = re.sub(r"<[^>]+>", " ", value)
        value = re.sub(r"\s+", " ", value)

        value = value.strip()
        return value if value else None

    def clean_url(self, url):
        if not url:
            return None

        url = html.unescape(str(url)).strip()
        url = url.replace("\\/", "/")
        url = url.replace("\\u002F", "/")
        url = url.rstrip(" ,;)'\"")

        return url if url else None

    def normalize_url(self, url):
        url = self.clean_url(url)

        if not url:
            return None

        parsed = urlparse(url)

        if not parsed.scheme or not parsed.netloc:
            return url

        path = parsed.path.rstrip("/") + "/"

        return f"{parsed.scheme}://{parsed.netloc}{path}"