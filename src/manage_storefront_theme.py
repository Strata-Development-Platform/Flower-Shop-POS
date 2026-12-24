"""Install and roll back reviewed storefront theme directories on the hosting server.

Run as the hosting operator, not the public website service account.
"""
import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import shutil
import tempfile

from app import storefront_themes
from src.validate_storefront_theme import validate


def theme_id(key):
    if not isinstance(key, str) or len(key) > 80 or not storefront_themes.ID.fullmatch(key):
        raise ValueError("Invalid theme ID.")
    return key


def root_path(root):
    root = Path(root).absolute()
    root.mkdir(parents=True, exist_ok=True)
    if root.resolve() != root or not root.is_dir():
        raise ValueError("Theme root must be a real directory.")
    return root


def checked_dir(path):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError("Theme path must be a real directory.")
    return path


@contextmanager
def locked(root):
    fd = os.open(root / ".install.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def copy_package(source, destination):
    # Copy only manifest-declared files, not arbitrary files in the checkout.
    theme = storefront_themes.Theme(source, source.name)
    names = {"theme.json", *theme.templates.values(), *theme.styles, *theme.assets}
    destination.mkdir()
    for name in sorted(names):
        limit = storefront_themes.MAX_ASSET if name in theme.assets else storefront_themes.MAX_TEXT
        data = storefront_themes.read_file(source, name, limit)
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def install(source, root, *, new_only=False):
    source = Path(source).absolute()
    key = theme_id(source.name)
    if source.resolve() != source or not source.is_dir():
        raise ValueError("Source must be a real theme directory.")
    root = root_path(root)
    if source == root / key or root.is_relative_to(source):
        raise ValueError("Choose a separate source package.")
    with locked(root), tempfile.TemporaryDirectory(prefix=".theme-stage-", dir=root) as temp:
        staging = Path(temp) / key
        if new_only and (root / key).exists():
            raise ValueError("This design is already installed.")
        copy_package(source, staging)
        label, routes = validate(staging)
        current = checked_dir(root / key)
        if new_only:
            # Never replace a running design or its rollback copy from the web.
            if current.exists():
                raise ValueError("This design is already installed.")
            staging.rename(current)
            return label, routes
        history = checked_dir(root / ".previous")
        history.mkdir(exist_ok=True)
        previous = checked_dir(history / key)
        older = Path(temp) / "older"
        if previous.exists():
            previous.rename(older)
        try:
            if current.exists():
                current.rename(previous)
            try:
                staging.rename(current)
            except OSError:
                if previous.exists():
                    previous.rename(current)
                raise
        except OSError:
            if older.exists():
                older.rename(previous)
            raise
        return label, routes


def rollback(root, key):
    key = theme_id(key)
    root = root_path(root)
    with locked(root), tempfile.TemporaryDirectory(prefix=".theme-stage-", dir=root) as temp:
        current = checked_dir(root / key)
        history = checked_dir(root / ".previous")
        previous = checked_dir(history / key)
        if not current.is_dir() or not previous.is_dir():
            raise ValueError("No installed and previous theme versions to exchange.")
        label, routes = validate(previous)
        swap = Path(temp) / key
        current.rename(swap)
        try:
            previous.rename(current)
            try:
                swap.rename(previous)
            except OSError:
                current.rename(previous)
                raise
        except OSError:
            swap.rename(current)
            raise
        return label, routes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="Configured external theme directory")
    commands = parser.add_subparsers(dest="command", required=True)
    installer = commands.add_parser("install")
    installer.add_argument("source", type=Path)
    installer.add_argument("--new-only", action="store_true", help="Do not replace existing designs")
    commands.add_parser("rollback").add_argument("theme")
    args = parser.parse_args()
    try:
        result = (install(args.source, args.root, new_only=args.new_only)
                  if args.command == "install" else rollback(args.root, args.theme))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Theme operation failed: {exc}\n")
    print(f"{result[0]}: {result[1]} routes validated. Host design assignment unchanged.")


if __name__ == "__main__":
    main()
