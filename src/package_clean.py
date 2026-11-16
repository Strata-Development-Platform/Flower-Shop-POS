"""Package the reviewed deployable source without shop records or Git history."""
import argparse
from pathlib import Path, PurePosixPath
import re
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile

MANIFEST = Path("src/clean_release_files.txt")
REQUIRED = {"app/main.py", "src/schema.sql", "src/schema_writes.sql", "src/init_clean.py", "requirements.txt"}
PRIVATE_CONTENT = re.compile(
    rb"SQLite format 3\x00|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|"
    rb"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    rb"AIza[A-Za-z0-9_-]{35}|(?:AKIA|ASIA)[A-Z0-9]{16}|sk_live_[A-Za-z0-9]{16,}"
)


def release_paths(root):
    paths = (root / MANIFEST).read_text().splitlines()
    if len(set(paths)) != len(paths) or not REQUIRED.issubset(paths):
        raise ValueError("Clean release file list is incomplete or contains duplicates.")
    for name in paths:
        path = PurePosixPath(name)
        if path.is_absolute() or str(path) != name or any(part.startswith(".") for part in path.parts):
            raise ValueError(f"Invalid package path: {name}")
        source = root / name
        if not source.is_file() or source.resolve() != source:
            raise ValueError(f"Package file is missing or linked: {name}")
        if path.suffix.lower() not in {".py", ".js", ".css", ".txt", ".sql", ".html", ".cs",
                                       ".csproj", ".cmd", ".webmanifest", ".md", ".png", ".webp"}:
            raise ValueError(f"File format is outside the source package: {name}")
    return sorted(paths)


def build(root, output):
    root, output = Path(root).resolve(), Path(output).absolute()
    paths = release_paths(root)
    with NamedTemporaryFile(dir=output.parent, prefix=".pos-release-", suffix=".zip") as staging:
        with ZipFile(staging, "w", compression=ZIP_DEFLATED) as archive:
            for name in paths:
                data = (root / name).read_bytes()
                if PRIVATE_CONTENT.search(data):
                    raise ValueError(f"Potential private content in {name}.")
                archive.writestr(name, data)
        staging.flush()
        output.hardlink_to(staging.name)
    return len(paths)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="Reviewed source checkout")
    parser.add_argument("output", help="New ZIP path")
    args = parser.parse_args()
    print(f"Packaged {build(args.source, args.output)} reviewed files.")
