"""Read-only audit of one public shop. No login, cookies, forms or redirect following."""
import argparse
import json
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import httpx

PUBLIC = re.compile(r"/(?:(?:catalog|contact|delivery|about|request-a-consultation|sitemap)/|"
                    r"(?:products|collections|locations|pages|policies|delivery)/[a-z0-9_-]+/)?")
NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
IMAGE = "{http://www.google.com/schemas/sitemap-image/1.1}"
PHOTO = re.compile(r"/assets/[a-f0-9]{32}\.(?:jpg|png|webp)")


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}
        self.links = set()
        self.images = []
        self.types = set()
        self.tag = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("title", "h1") or tag == "script" and a.get("type") == "application/ld+json":
            self.tag, self.parts = tag, []
        if tag == "meta":
            self.fields[a.get("name") or a.get("property", "")] = a.get("content", "")
        if tag == "link" and a.get("rel") == "canonical":
            self.fields["canonical"] = a.get("href")
        if tag == "a" and a.get("href"):
            self.links.add(a["href"])
        if tag == "img":
            self.images.append(a)

    def handle_data(self, text):
        if self.tag:
            self.parts.append(text)

    def handle_endtag(self, tag):
        if tag != self.tag:
            return
        self.tag = None
        value = "".join(self.parts).strip()
        if tag != "script":
            self.fields[tag] = value
            return
        def visit(obj):
            if isinstance(obj, dict):
                if isinstance(obj.get("@type"), str):
                    self.types.add(obj["@type"])
                for child in obj.values():
                    visit(child)
            elif isinstance(obj, list):
                for child in obj:
                    visit(child)
        try:
            visit(json.loads(value))
        except ValueError:
            self.fields["bad_schema"] = True


def audit(origin, fetch, expected=(), aliases=()):
    errors, rows, links = [], {}, set()
    if "Sitemap: " + origin + "/sitemap.xml" not in fetch(origin + "/robots.txt").text.splitlines():
        errors.append("robots sitemap mismatch")
    root = ElementTree.fromstring(fetch(origin + "/sitemap.xml").content)
    pending, queued, images = [], set(), set()
    for entry in root.findall(NS + "url"):
        url = entry.findtext(NS + "loc", "")
        path = urlsplit(url).path
        if not PUBLIC.fullmatch(path) or url != origin + path:
            errors.append("foreign, private or noncanonical sitemap entry")
            continue
        if path in queued:
            errors.append("duplicate " + path)
            continue
        queued.add(path)
        pending.append(path)
        for image in entry.findall(IMAGE + "image"):
            location = image.findtext(IMAGE + "loc", "")
            photo = urlsplit(location).path
            if not PHOTO.fullmatch(photo) or location != origin + photo:
                errors.append("check sitemap photo for " + path)
            else:
                images.add(photo)
    # Follow numbered links only on approved listing paths. Never follow arbitrary queries.
    for path in pending:
        url = origin + path
        result = fetch(url)
        page = Page()
        if result.status_code == 200 and "noindex" not in result.headers.get("x-robots-tag", ""):
            page.feed(result.text)
        fields = page.fields
        if (fields.get("canonical") != url or fields.get("og:url") != url or
                "noindex" in fields.get("robots", "") or fields.get("bad_schema") or
                not all(fields.get(k) for k in ("title", "description", "h1"))):
            errors.append("check page " + path)
        for field in ("title", "description"):
            if fields.get(field) and any(fields.get(f"{network}:{field}") != fields[field]
                                         for network in ("og", "twitter")):
                errors.append(f"search and sharing {field} mismatch {path}")
        for href in page.links:
            dest = urlsplit(urljoin(url, href))
            if dest.netloc == urlsplit(origin).netloc and PUBLIC.fullmatch(dest.path):
                links.add(dest.path)
                if (dest.path in queued and dest.path.startswith(("/catalog/", "/collections/"))
                        and re.fullmatch(r"page=(?:[2-9]|[1-5][0-9]|6[0-3])", dest.query)):
                    numbered = dest.path + "?" + dest.query
                    if numbered not in queued:
                        queued.add(numbered)
                        pending.append(numbered)
        rows[path] = {k: fields.get(k) for k in ("title", "description", "canonical", "h1", "robots")}
        rows[path].update(status=result.status_code, size=len(result.content),
                          cache=result.headers.get("cache-control"), types=sorted(page.types),
                          images=len(page.images), missing_dimensions=sum(
                              not (a.get("width") and a.get("height")) for a in page.images))
    for path in sorted(images):
        response = fetch(origin + path, method="HEAD")
        if response.status_code != 200 or not response.headers.get("content-type", "").startswith("image/"):
            errors.append("unavailable sitemap photo " + path)
    if "/" not in rows:
        errors.append("missing homepage")
    for path in sorted((set(expected) | links) - rows.keys()):
        errors.append("missing from sitemap " + path)
    for path in sorted(rows.keys() - links):
        if path.startswith("/products/"):
            errors.append("unlinked " + path)
    for path in ("/", "/catalog/"):
        if fetch(origin + path, method="HEAD").status_code != 200:
            errors.append("HEAD failed " + path)
        for alias in aliases:
            result = fetch(alias + path, method="HEAD")
            if result.status_code != 308 or result.headers.get("location") != origin + path:
                errors.append("check alias " + alias + path)
    return {"origin": origin, "errors": errors, "pages": rows, "images": len(images),
            "sitemap_pages": len(root.findall(NS + "url"))}


def public_origin(value):
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+", value.rstrip("/")):
        raise argparse.ArgumentTypeError("Supply an HTTPS shop origin")
    return value.rstrip("/")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", type=public_origin)
    parser.add_argument("--alias", action="append", default=[], type=public_origin)
    parser.add_argument("--expected", type=Path, help="Public paths, one per line")
    parser.add_argument("--before", type=Path, help="Earlier JSON audit of the same shop")
    parser.add_argument("--delay", type=float, default=1)
    args = parser.parse_args()
    def fetch(url, method="GET"):
        time.sleep(max(.25, args.delay))
        return httpx.request(method, url, follow_redirects=False, timeout=20)
    report = audit(args.origin, fetch, args.expected.read_text().splitlines() if args.expected else [], args.alias)
    if args.before:
        old = json.loads(args.before.read_text())
        if old["origin"] != args.origin:
            parser.error("Use an earlier audit of the same shop")
        now = report["pages"]
        report["changed"] = sorted(p for p in old["pages"].keys() | now.keys()
                                   if old["pages"].get(p) != now.get(p))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
