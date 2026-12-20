"""Package the reviewed deployable source without shop records or Git history."""
import argparse
import ast
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from app import build_revision
from app.stage_print_connector import FILENAME, validate

MANIFEST = Path("src/clean_release_files.txt")
REQUIRED = {"app/main.py", "install.py", "install.sh", "requirements.txt",
            "src/schema.sql", "src/schema_writes.sql", "src/init_clean.py"}
PRIVATE_CONTENT = re.compile(
    rb"SQLite format 3\x00|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|"
    rb"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    rb"AIza[A-Za-z0-9_-]{35}|(?:AKIA|ASIA)[A-Z0-9]{16}|sk_live_[A-Za-z0-9]{16,}"
)


class StaticScriptReferences(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            src = dict(attrs).get("src")
            if src and src.startswith("/static/"):
                self.paths.add("app" + urlsplit(src).path)


def missing_local_imports(root, included):
    """Check the flat app and src packages without importing or auto-shipping files."""
    missing = set()
    for name in sorted(included):
        if not name.endswith(".py"):
            continue
        package = PurePosixPath(name).parent.as_posix()
        tree = ast.parse((root / name).read_bytes(), filename=name)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if node.level == 1:
                    module = package + ("." + module if module else "")
                imports = ([module + "." + item.name for item in node.names]
                           if module in {"app", "src"} else [module])
            elif isinstance(node, ast.Import):
                imports = [item.name for item in node.names]
            else:
                continue
            for module in imports:
                parts = module.split(".")
                if len(parts) < 2 or parts[0] not in {"app", "src"}:
                    continue
                dependency = f"{parts[0]}/{parts[1]}.py"
                if dependency not in included:
                    missing.add(f"{name} imports {dependency}")
    return sorted(missing)


def release_paths(root):
    paths = (root / MANIFEST).read_text().splitlines()
    included = set(paths)
    if len(included) != len(paths) or not REQUIRED.issubset(included):
        raise ValueError("Clean release file list is incomplete or contains duplicates.")
    for name in paths:
        path = PurePosixPath(name)
        if path.is_absolute() or str(path) != name or any(part.startswith(".") for part in path.parts):
            raise ValueError(f"Invalid package path: {name}")
        source = root / name
        if not source.is_file() or source.resolve() != source:
            raise ValueError(f"Package file is missing or linked: {name}")
        migration_template = (path.parts[:2] == ("migration-tools", "floranext")
                              and len(path.parts) == 4
                              and path.parts[2] in {"specifications", "templates"}
                              and path.suffix.lower() in {".csv", ".json"})
        theme_metadata = (len(path.parts) == 3 and path.parts[0] == "themes"
                          and path.name == "theme.json")
        bundled_media = name in {"app/static/new-order-received.wav", "app/static/demo-attention.wav",
                                 "app/static/demo-youve-got-order.wav", "app/static/fonts/great-vibes.woff2"}
        if not bundled_media and not migration_template and not theme_metadata and path.suffix.lower() not in {
                ".py", ".js", ".css", ".txt", ".sql", ".html", ".cs", ".csproj", ".cmd", ".sh",
                ".webmanifest", ".md", ".png", ".webp"}:
            raise ValueError(f"File format is outside the source package: {name}")
    problems = missing_local_imports(root, included)
    for name in paths:
        if name.endswith(".html"):
            parser = StaticScriptReferences()
            parser.feed((root / name).read_text(encoding="utf-8"))
            missing = parser.paths - included
            if missing:
                problems.append(f"Package HTML {name} references missing scripts: {', '.join(sorted(missing))}")
    if problems:
        raise ValueError(f"Missing dependencies in {MANIFEST}: " + " | ".join(problems))
    return sorted(paths)


def build(root, output, print_connector=None, *, revision=None):
    root, output = Path(root).resolve(), Path(output).absolute()
    paths = release_paths(root)
    bundled_connector = root / "app" / "downloads" / FILENAME
    if print_connector is None and bundled_connector.is_file():
        if bundled_connector.resolve() != bundled_connector:
            raise ValueError("Bundled connector must be a regular file in the checkout.")
        print_connector = bundled_connector
    if print_connector is not None:
        validate(print_connector)
    if revision is not None:
        revision = build_revision.normalize(revision)
        if revision is None:
            raise ValueError("Use a full Git commit SHA for the build revision.")
    with NamedTemporaryFile(dir=output.parent, prefix=".pos-release-", suffix=".zip") as staging:
        with ZipFile(staging, "w") as archive:
            for name in paths:
                data = (root / name).read_bytes()
                if PRIVATE_CONTENT.search(data):
                    raise ValueError(f"Potential private content in {name}.")
                entry = ZipInfo(name)
                entry.create_system = 3  # Unix permissions for ZIP extractors.
                entry.external_attr = (0o100755 if name == "install.sh" else 0o100644) << 16
                archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
            if revision is not None:
                archive.writestr(f"app/{build_revision.FILENAME}", revision + "\n")
            if print_connector is not None:
                archive.write(print_connector, f"app/downloads/{FILENAME}", compress_type=ZIP_STORED)
        staging.flush()
        output.hardlink_to(staging.name)
    return len(paths) + int(revision is not None) + int(print_connector is not None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="Reviewed source checkout")
    parser.add_argument("output", help="New ZIP path")
    parser.add_argument("--print-connector", type=Path, help="Bundle the verified Windows connector ZIP")
    parser.add_argument("--build-revision", help="Full Git commit SHA of the reviewed source")
    args = parser.parse_args()
    print(f"Packaged {build(args.source, args.output, args.print_connector, revision=args.build_revision)} files.")
