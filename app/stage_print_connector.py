"""Stage the Windows connector archive in a POS release before deployment."""
import argparse
import os
from pathlib import Path
import shutil
import tempfile
import zipfile

FILENAME = "Flower-Shop-POS-Print-Connector.zip"
REQUIRED = {"Install.cmd", "app/FlowerShopPrintConnector.exe", "app/FlowerShopPrintConnector.dll",
            "app/CloverUsb/FlowerShopCloverUsb.exe"}


def validate(source):
    with zipfile.ZipFile(source) as archive:
        if not REQUIRED.issubset(set(archive.namelist())):
            raise ValueError("The installer archive is missing required connector files.")
        bad = archive.testzip()
        if bad:
            raise ValueError(f"Installer archive failed its integrity check: {bad}")


def stage(source, app_dir):
    source, app_dir = Path(source), Path(app_dir)
    validate(source)
    directory = app_dir / "downloads"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / FILENAME
    fd, tmp = tempfile.mkstemp(prefix=".connector-", suffix=".zip", dir=directory)
    try:
        with os.fdopen(fd, "wb") as output, source.open("rb") as incoming:
            shutil.copyfileobj(incoming, output)
        os.chmod(tmp, 0o644)
        os.replace(tmp, destination)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", help="Path to the verified connector ZIP")
    parser.add_argument("--app-dir", type=Path, default=Path(__file__).resolve().parent,
                        help="Application directory in the staged release")
    args = parser.parse_args()
    print(stage(args.installer, args.app_dir))
