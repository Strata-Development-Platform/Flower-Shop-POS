"""Host-installed, presentation-only storefront themes (contract version 1)."""
from functools import cache
import json
import os
from pathlib import Path
import re
from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment
from markupsafe import Markup

if __package__:
    from . import storefront_banners
else:
    import storefront_banners

ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
FILE = re.compile(r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*\.[a-zA-Z0-9]+")
SECTIONS = {"home", "catalog", "products", "collections", "checkout", "contact",
            "delivery", "areas", "locations", "about", "policy", "pages"}
ASSETS = {".css": "text/css", ".png": "image/png", ".jpg": "image/jpeg",
          ".jpeg": "image/jpeg", ".webp": "image/webp", ".woff2": "font/woff2"}
BUNDLED = frozenset({
    "sunlit-florist", "blue-botanical", "country-garden", "modern-botanical",
    "romantic-boutique", "timeless-elegance", "virginia-heritage",
})
# Ordered separately from the operator's designs. No installed or customer theme
# is eligible for demo navigation, even if it is the assigned design in the DB.
DEMO_THEMES = (
    ("magnolia-market", "Magnolia Market"),
    ("petal-pop", "Petal Pop"),
    ("still-life", "Still Life"),
    ("silk-and-pearl", "Silk & Pearl"),
    ("storybook-garden", "Storybook Garden"),
    ("form-and-field", "Form & Field"),
    ("citrus-coast", "Citrus Coast"),
    ("flower-press", "The Flower Press"),
)
MAX_TEXT = 256 * 1024
MAX_ASSET = 8 * 1024 * 1024
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HTTPS_ORIGIN = re.compile(rf"https://({_LABEL}(?:\.{_LABEL})+)(?::443)?/?", re.ASCII | re.I)


class ThemeUnavailable(ValueError):
    """A private package is not assigned to this installation."""


def _origin_host(value):
    match = _HTTPS_ORIGIN.fullmatch(value) if isinstance(value, str) else None
    if not match or len(match[1]) > 253:
        return None
    return match[1].lower()


def _check_access(manifest):
    # Only the operator controls this value. Never use request headers, aliases,
    # a restored database or the shop-editable website URL to grant access.
    check_installation(manifest, os.environ.get("POS_STOREFRONT_ORIGIN"))


def local_root():
    """Private uploads live beside the installed POS database, outside updates and content backups."""
    db = os.environ.get("POS_DB")
    if (not db or "POS_THEME_OPERATOR_FILE" in os.environ or os.getenv("POS_DEMO") in ("1", "live")
            or "STRATA_THEME_CONSOLE_FILE" in os.environ):
        return None
    database = Path(db).resolve()
    if not database.is_file() or database.is_relative_to(Path(__file__).resolve().parents[1]):
        return None
    root = database.with_name(database.name + ".storefront-themes")
    if root.is_symlink() or root.exists() and (not root.is_dir() or root.stat().st_mode & 0o077):
        raise ThemeUnavailable("Check the private theme folder and its permissions.")
    return root


def local_origin(root):
    """Only an authenticated operator may pin this address. An environment override must agree."""
    pin = root / "installation.txt"
    if not pin.exists() and not pin.is_symlink():
        return None
    host = _origin_host(read_file(root, pin.name, 512).decode("ascii"))
    if not host or ("POS_STOREFRONT_ORIGIN" in os.environ
                    and _origin_host(os.environ["POS_STOREFRONT_ORIGIN"]) != host):
        raise ThemeUnavailable("The private themes belong to a different storefront.")
    return "https://" + host


def check_installation(manifest, configured_origin):
    # A separate contract makes older releases reject restricted packages too.
    if manifest["engine_version"] == "1":
        if "allowed_origins" in manifest:
            raise ValueError("Use the restricted theme contract for allowed_origins.")
        return
    origins = manifest.get("allowed_origins")
    if not isinstance(origins, list) or not origins:
        raise ValueError("Restricted themes require a list of approved HTTPS origins.")
    approved = {_origin_host(origin) for origin in origins}
    if None in approved:
        raise ValueError("Invalid approved storefront origin.")
    if _origin_host(configured_origin) not in approved:
        raise ThemeUnavailable("This design is unavailable for this installation.")


def read_file(root, name, limit):
    if not isinstance(name, str) or not FILE.fullmatch(name):
        raise ValueError("Invalid storefront theme file path.")
    path = root / name
    try:
        if path.resolve() != path or not path.is_file() or path.stat().st_size > limit:
            raise ValueError("Missing, linked or oversized storefront theme file.")
        return path.read_bytes()
    except OSError as exc:
        raise ValueError("Storefront theme file is unavailable.") from exc


def text_file(root, name):
    try:
        return read_file(root, name, MAX_TEXT).decode("utf-8")
    except UnicodeError as exc:
        raise ValueError("Storefront theme text must be UTF-8.") from exc


class Theme:
    def __init__(self, root, key, *, manifest=None, local_installation=None):
        self.root = root
        if manifest is None:
            try:
                manifest = json.loads(text_file(root, "theme.json"))
            except (TypeError, ValueError) as exc:
                raise ValueError("Invalid storefront theme manifest.") from exc
        if (not isinstance(manifest, dict) or manifest.get("id") != key
                or manifest.get("engine_version") not in ("1", "1-restricted")
                or not isinstance(manifest.get("name"), str) or not manifest["name"].strip()
                or not isinstance(manifest.get("version"), str) or not manifest["version"].strip()):
            raise ValueError("Incompatible storefront theme manifest.")
        if local_installation is None:
            _check_access(manifest)
        else:
            if manifest["engine_version"] != "1-restricted":
                raise ThemeUnavailable("Private uploads require a restricted manifest.")
            check_installation(manifest, local_installation)
        self.label = manifest["name"][:100]
        self.version = manifest["version"][:40]
        self.templates = manifest.get("templates", {})
        self.styles = manifest.get("styles", [])
        self.assets = manifest.get("assets", [])
        if (not isinstance(self.templates, dict) or not set(self.templates) <= (SECTIONS | {"layout"})
                or not isinstance(self.styles, list) or not isinstance(self.assets, list)
                or len(self.styles) > 20 or len(self.assets) > 100):
            raise ValueError("Invalid storefront theme template or asset list.")
        self.env = SandboxedEnvironment(autoescape=True, undefined=StrictUndefined)
        self.env.globals.clear()
        # No loader, includes, filesystem access, injected application objects or callables.
        for name in self.templates.values():
            if not isinstance(name, str) or not name.startswith("templates/") or not name.endswith(".html"):
                raise ValueError("Invalid storefront theme template.")
            self.compile(name)
        for name in self.styles:
            if not isinstance(name, str) or not name.startswith("assets/") or not name.endswith(".css"):
                raise ValueError("Invalid storefront theme stylesheet.")
            text_file(root, name)
        for name in self.assets:
            if not isinstance(name, str) or not name.startswith("assets/") or Path(name).suffix not in ASSETS:
                raise ValueError("Invalid storefront theme asset.")
            read_file(root, name, MAX_ASSET)
        self.banners = storefront_banners.check_calendar(manifest.get("seasonal_banners", {}), self.assets)

    def compile(self, name):
        try:
            return self.env.from_string(text_file(self.root, name))
        except TemplateError as exc:
            raise ValueError("Invalid storefront theme template.") from exc

    def render(self, section, context):
        name = self.templates.get(section)
        if not name:
            return None
        try:
            return self.compile(name).render(**context)
        except TemplateError as exc:
            raise ValueError("Storefront theme could not render this page.") from exc

    def css(self):
        return "\n".join(text_file(self.root, name) for name in self.styles)

    def asset(self, name):
        if name not in self.assets:
            return None
        return read_file(self.root, name, MAX_ASSET), ASSETS[Path(name).suffix]


class _DemoTheme(Theme):
    # Packaged designs are immutable for the lifetime of a demo worker.
    @cache
    def compile(self, name):
        return super().compile(name)


@cache
def load_demo(key):
    """Reuse the theme sandbox, with a private directory and one hero per design."""
    label = dict(DEMO_THEMES).get(key)
    if not label:
        raise ValueError("Unknown demo design.")
    return _DemoTheme(Path(__file__).resolve().parent / "demo-themes", key, manifest={
        "id": key, "name": label, "version": "1.0", "engine_version": "1",
        "templates": {"layout": "templates/layout.html", "home": f"templates/{key}.html",
                      "products": "templates/products.html"},
        "styles": ["assets/shop.css", f"assets/{key}.css"],
        "assets": [f"assets/{key}.webp"],
    })


def load(key):
    if not isinstance(key, str) or len(key) > 80 or not ID.fullmatch(key):
        raise ValueError("The hosting service has not assigned a valid storefront design.")
    directory = os.environ.get("POS_STOREFRONT_THEME_DIR")
    if not directory and key in BUNDLED:
        directory = str(Path(__file__).resolve().parent.parent / "themes")
    if directory:
        root = Path(directory).resolve() / key
        if root.is_symlink():
            raise ValueError("The assigned storefront theme is unavailable.")
        if root.is_dir():
            return Theme(root, key)
    if key not in BUNDLED and key not in {"garden", "atelier"} and key not in dict(DEMO_THEMES):
        try:
            local = local_root()
            if local and (local / key).is_dir() and not (local / key).is_symlink():
                origin = local_origin(local)
                if origin:
                    return Theme(local / key, key, local_installation=origin)
        except OSError as exc:
            raise ThemeUnavailable("The private design is unavailable.") from exc
    raise ValueError("The assigned storefront theme is unavailable.")


def safe_fragment(value):
    """Only core-generated, already escaped HTML may be marked safe."""
    return Markup(value)

