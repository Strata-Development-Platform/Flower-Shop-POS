"""Install an explicitly approved new design using the POS package validator."""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZIP_STORED, ZIP_DEFLATED, ZipFile
import zlib

if __package__:
    from . import storefront_themes as themes
else:
    import storefront_themes as themes


MAX_ZIP = 16 * 1024 * 1024
MAX_EXPANDED = 32 * 1024 * 1024
RELEASE = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class LocalApproval:
    directory: Path
    origin: str
    approved: frozenset


def local_target():
    root = themes.local_root()
    if not root:
        raise ValueError("Local uploads require a persistent POS database outside the release.")
    pinned = themes.local_origin(root)
    if "POS_STOREFRONT_ORIGIN" in os.environ:
        host = themes._origin_host(os.environ["POS_STOREFRONT_ORIGIN"])
        if not host:
            raise ValueError("Check the configured storefront address.")
        pinned = "https://" + host
    return root, pinned


def install_local(payload, *, address, fingerprint, browser_origin, current):
    # The hosting operator supplies the approved address and fingerprint independently
    # of the ZIP. Neither request headers nor editable shop data grant approval.
    root, pinned = local_target()
    host = themes._origin_host(address)
    if not host or host != themes._origin_host(browser_origin) or (pinned and pinned != "https://" + host):
        raise ValueError("Open this page on the approved storefront address and check the address entered.")
    origin = "https://" + host
    approved = frozenset([fingerprint])
    key, _ = inspect_package(payload, origin, approved)
    with local_destination(root, origin, key) as destination:
        return install_zip(LocalApproval(destination, origin, approved), payload, current=current)


@contextmanager
def local_destination(root, origin, key):
    """Publish the first package and its site pin together for uploads and recovery."""
    actual, pinned = local_target()
    if actual != root:
        raise ValueError("The installation folder changed. Reopen management.")
    if pinned and pinned != origin:
        raise ValueError("The private themes belong to a different storefront.")
    external = os.environ.get("POS_STOREFRONT_THEME_DIR")
    if external and ((Path(external) / key).exists() or (Path(external) / key).is_symlink()):
        raise ValueError("This design ID is already managed by the host.")
    if root.exists():
        if themes.local_origin(root) != origin:
            raise ValueError("Check the existing private theme directory and its storefront address.")
        yield root
        return

    # Stage the first design and the operator's immutable site binding together.
    # The rename cannot replace another successful initial install (a nonempty directory).
    with tempfile.TemporaryDirectory(prefix=".theme-install-", dir=root.parent) as temp:
        staging = Path(temp)
        yield staging
        (staging / "installation.txt").write_text(origin, encoding="ascii")
        if themes.local_root() != root or root.exists():
            raise ValueError("The installation folder changed. Reopen management.")
        staging.rename(root)


def check_archive(archive, origin):
    members = archive.infolist()
    if len(members) > 180 or sum(m.file_size for m in members) > MAX_EXPANDED:
        raise ValueError("The theme archive exceeds its file or size limit.")
    names = set()
    manifests = []
    for entry in members:
        name = entry.filename
        mode = stat.S_IFMT(entry.external_attr >> 16)
        if (len(name) > 240 or name != entry.orig_filename or "\\" in name
                or set(name.removesuffix("/").split("/")) & {"", ".", ".."}
                or name.casefold() in names or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                or entry.flag_bits & 1 or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                or entry.file_size > themes.MAX_ASSET):
            raise ValueError("The archive contains an unsupported entry.")
        names.add(name.casefold())
        if name.endswith("/theme.json") or name == "theme.json":
            manifests.append(entry)
    if len(manifests) != 1 or manifests[0].file_size > themes.MAX_TEXT:
        raise ValueError("Include one design folder containing theme.json.")
    manifest = json.loads(archive.read(manifests[0]).decode("utf-8"))
    key = manifest.get("id") if isinstance(manifest, dict) else None
    if (not isinstance(key, str) or len(key) > 80 or not themes.ID.fullmatch(key)
            or manifests[0].filename != key + "/theme.json"
            or key in {"garden", "atelier"} or key in themes.BUNDLED or key in dict(themes.DEMO_THEMES)):
        raise ValueError("Choose a unique external design folder matching its design ID.")
    if manifest.get("engine_version") != "1-restricted":
        raise ValueError("Browser installation requires a private design with approved origins.")
    themes.check_installation(manifest, origin)
    return key


def inspect_package(payload, origin, approved, *, folder=None):
    """Check at the console before transmission and independently at the POS before extraction."""
    if not payload or len(payload) > MAX_ZIP:
        raise ValueError("Choose a theme ZIP up to 16 MiB.")
    digest = sha256(payload).hexdigest()
    if digest not in approved:
        raise ValueError("This ZIP has not been approved by the host for this installation.")
    try:
        with ZipFile(BytesIO(payload)) as archive:
            key = check_archive(archive, origin)
            if folder is not None:
                unpack(archive, folder / key)
            return key, digest
    except (BadZipFile, NotImplementedError, UnicodeError, RecursionError, json.JSONDecodeError,
            zlib.error, EOFError) as exc:
        raise ValueError("Check the theme ZIP and its manifest.") from exc


def unpack(archive, source):
    # Top-level notes, previews and licences are never copied into the service.
    key = source.name
    for entry in archive.infolist():
        if entry.is_dir() or not entry.filename.startswith(key + "/"):
            continue
        name = entry.filename[len(key)+1:]
        if not themes.FILE.fullmatch(name) or not (
            name == "theme.json"
            or name.startswith("assets/") and Path(name).suffix in themes.ASSETS
            or name.startswith("templates/") and name.endswith(".html")
        ):
            raise ValueError("Unexpected file in the theme directory.")
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(archive.read(entry))


def install_zip(account, payload, *, current=None):
    # The CLI validator changes its process environment while checking public pages.
    # Run it in isolation so simultaneous staff/guest requests never see staging files.
    with tempfile.TemporaryDirectory(prefix=".operator-upload-", dir=account.directory) as temp:
        key, digest = inspect_package(payload, account.origin, account.approved, folder=Path(temp))
        source = Path(temp) / key
        if source.name == current:
            raise ValueError("This design ID is already assigned. Choose a new design ID.")
        install_directory(account.directory, account.origin, source)
        return source.name, digest


def install_directory(directory, origin, source):
    if (directory / source.name).exists() or (directory / source.name).is_symlink():
        raise ValueError("This design is already installed. You can select it below.")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "src.manage_storefront_theme", "--root", str(directory),
             "install", "--new-only", str(source)],
            cwd=RELEASE, env={"POS_STOREFRONT_ORIGIN": origin,
                              "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=60, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Validation timed out. Check the design list before retrying.") from exc
    if result.returncode:
        raise ValueError("Installation failed. Check the package with the POS theme validator.")
