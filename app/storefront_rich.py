"""Small shared allowlist for POS page editing, publication and rendering."""
from html import escape
from html.parser import HTMLParser
import re
from posixpath import normpath
from urllib.parse import unquote, urlsplit

BLOCKS = {"p", "div", "h2", "h3", "blockquote", "ul", "ol", "li"}
TAGS = BLOCKS | {"strong", "em", "u", "s", "a", "b", "i", "strike", "span"}
ALIGN = {"left", "center", "right"}


def pos_link(path):
    normalized = normpath(unquote(path).replace("\\", "/"))
    return normalized.lstrip("/").split("/", 1)[0].casefold() == "pos"


def safe_link(value):
    if not value or re.search(r"[\s\\\x00-\x1f]", value):
        return ""
    try:
        url = urlsplit(value)
        if pos_link(url.path):
            return ""
        if url.scheme == "https" and url.hostname and not url.username and not url.password:
            return value
        if url.scheme in ("mailto", "tel") and url.path and not re.search("%0[ad]", value, re.I):
            return value
        if value.startswith(("/", "#")) and not value.startswith("//"):
            return value
    except ValueError:
        pass
    return ""


class Cleaner(HTMLParser):
    def __init__(self):
        super().__init__()
        self.html, self.text, self.stack = [], [], []

    def handle_data(self, value):
        self.html.append(escape(value))
        self.text.append(value)

    def newline(self):
        if self.text and not self.text[-1].endswith("\n"):
            self.text.append("\n")

    def handle_starttag(self, tag, pairs):
        if tag == "br":
            self.html.append("<br>")
            self.text.append("\n")
            return
        if tag not in TAGS:
            return
        if len(self.stack) >= 48:
            raise ValueError("Too many nested formatting levels. Clear formatting and try again.")
        attrs = dict(pairs)
        extra = ""
        if tag == "a":
            href = safe_link(attrs.get("href"))
            if href:
                extra = ' href="' + escape(href) + '"'
        if tag in BLOCKS:
            self.newline()
            align = attrs.get("align") or (attrs.get("class") or "").removeprefix("align-")
            match = re.search(r"(?:^|;)\s*text-align:\s*(left|right|center)\s*(?:;|$)", attrs.get("style") or "")
            if match:
                align = match.group(1)
            if align in ALIGN:
                extra = f' class="align-{align}"'
        self.html.append(f"<{tag}{extra}>")
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag not in self.stack:
            return
        while self.stack:
            opened = self.stack.pop()
            self.html.append(f"</{opened}>")
            if opened in BLOCKS:
                self.newline()
            if opened == tag:
                break


def clean(value):
    parser = Cleaner()
    parser.feed(value)
    parser.close()
    while parser.stack:
        parser.handle_endtag(parser.stack[-1])
    return "".join(parser.html), "".join(parser.text).strip()
