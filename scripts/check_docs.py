"""Check the rendered reader journey, including links written by the theme."""

import argparse
import json
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urldefrag, urljoin, urlsplit


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.canonical = None
        self.stylesheets = []
        self.ids = set()
        self.links = []
        self.anchor = None
        self.text = []
        self.feed(path.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if "id" in attr:
            self.ids.add(attr["id"])
        if tag == "link" and attr.get("rel") == "canonical":
            self.canonical = attr["href"]
        if tag == "link" and attr.get("rel") == "stylesheet":
            self.stylesheets.append(attr["href"])
        if tag == "a" and attr.get("href"):
            self.anchor = attr
            self.label = []

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            classes = self.anchor.get("class", "").split()
            label = "".join(self.label).strip().removesuffix("→").strip()
            self.links.append((self.anchor["href"], classes, label))
            self.anchor = None

    def handle_data(self, data):
        self.text.append(data)
        if self.anchor is not None:
            self.label.append(data)


def check_navigation(route, page, follow, errors):
    # A hidden bookmark fallback can have the correct URL even when the
    # reader-facing button points home or the two buttons have been swapped.
    expected = {"Docs": "docs/", "Quickstart": "docs/quickstart/"}
    found = set()
    for href, classes, label in page.links:
        target = follow(route, href, "brand" in classes)
        if "legacy" in classes:
            continue
        if label in expected and target != expected[label]:
            errors.append(f"{route or '/'} sends {label} to {href}, expected {expected[label]}")
        if route or label in expected:
            found.add(target)
    for needed in set(expected.values()) - found - {route}:
        errors.append(f"{route or '/'} has no direct link to {needed}")


def check(site, base):
    pages = {
        path.relative_to(site).as_posix().removesuffix("index.html"): Page(path)
        for path in site.rglob("index.html")
    }
    pages["404.html"] = Page(site / "404.html")
    errors = []
    missing = "unknown/nested/page/"
    required = {"docs/", "docs/quickstart/", "MCP/", "AGENT_INTERFACE/", "ARCHITECTURE/", "API/"}
    for route in sorted(required - pages.keys()):
        errors.append(f"missing {route}")

    def follow(source, href, brand=False):
        # A static host serves 404.html at the URL the reader actually requested.
        context = missing if source == "404.html" else source
        dest, frag = urldefrag(urljoin(urljoin(base, context), href))
        if not dest.startswith(base):
            if urlsplit(dest).netloc in {urlsplit(base).netloc, "switchyard.hwendev.com", "hwennnn.github.io"}:
                errors.append(f"{source} leaves the site mount via {href}")
            return None
        target = dest[len(base):].split("?")[0]
        if source == "404.html" and target == missing and href.startswith("#"):
            target = source
        if target not in pages:
            errors.append(f"{source} links to missing page {href}")
        elif frag and unquote(frag) not in pages[target].ids:
            errors.append(f"{source} links to missing heading {href}")
        if source and target == "" and not brand:
            errors.append(f"{source} returns a reader to the landing page via {href}")
        return target

    stylesheet = "assets/stylesheets/extra.css"
    version = sha256((site / stylesheet).read_bytes()).hexdigest()[:12]
    for route, page in pages.items():
        source = base + (missing if route == "404.html" else route)
        styles = [
            urljoin(source, href) for href in page.stylesheets
            if urlsplit(href).path.endswith(stylesheet)
        ]
        if styles != [f"{base}{stylesheet}?v={version}"]:
            errors.append(f"{route or '/'} needs exactly one current theme stylesheet, got {styles}")
        if route != "404.html" and page.canonical != base + route:
            errors.append(f"{route} has wrong canonical {page.canonical}")
        if not route and "pipx install" in "".join(page.text):
            errors.append("move setup instructions to Quickstart")
        check_navigation(route, page, follow, errors)
    if "docs/quickstart/" in pages:
        start = "".join(pages["docs/quickstart/"].text)
        if "pipx install switchyard-dev" not in start or "git+https://" in start:
            errors.append("Quickstart needs the PyPI install command")
    entries = json.loads((site / "search/search_index.json").read_text(encoding="utf-8"))["docs"]
    targets = {follow("", entry["location"]) for entry in entries}
    if "" in targets:
        errors.append("search sends readers back to the landing page")
    # The manual index only lists links to the chapters.
    for route in sorted(required - {"docs/"} - targets):
        errors.append(f"search omits {route}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"{base} passed for {len(pages)} pages, {sum(len(p.links) for p in pages.values())} links and {len(entries)} search entries")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("base", help="Published URL including trailing slash")
    args = parser.parse_args()
    check(args.site, args.base)
