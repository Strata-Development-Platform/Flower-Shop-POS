"""Local desktop design manager for trusted hosting operators.

No HTTP listener or POS account permission is added. Run on the host desktop
(or via an authorized remote desktop session) with operator filesystem access.
"""
import argparse
import os
from pathlib import Path
from unittest.mock import patch

from app import storefront_themes
from src.manage_storefront_theme import install, rollback, theme_id
from src.validate_storefront_theme import validate


def inventory(root):
    root = Path(root).absolute()
    rows = []
    if not root.is_dir():
        return rows
    for path in sorted(root.iterdir()):
        if not storefront_themes.ID.fullmatch(path.name) or path.is_symlink() or not path.is_dir():
            continue
        try:
            theme = storefront_themes.Theme(path, path.name)
            rows.append((path.name, theme.label, theme.version, "Valid manifest"))
        except storefront_themes.ThemeUnavailable:
            continue
        except ValueError:
            rows.append((path.name, path.name, "", "Invalid package"))
    return rows


def assignment(root, key):
    key = theme_id(key)
    with patch.dict(os.environ, {"POS_STOREFRONT_THEME_DIR": str(Path(root).absolute())}):
        if key not in {"garden", "atelier"} or (Path(root) / key).exists():
            storefront_themes.load(key)
    return f"POS_STOREFRONT_DESIGN={key}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = args.root.absolute()
    window = tk.Tk()
    window.title("Flower Shop POS — Hosting Design Manager")
    window.geometry("900x520")
    frame = ttk.Frame(window, padding=18)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Storefront designs", font=("TkDefaultFont", 18, "bold")).pack(anchor="w")
    ttk.Label(frame, text=str(root)).pack(anchor="w", pady=(0, 8))
    ttk.Label(frame, text="Host operator only · Stop the web service before installing or rolling back.").pack(anchor="w")
    tree = ttk.Treeview(frame, columns=("id", "name", "version", "status"), show="headings", selectmode="browse")
    for column, label, width in (("id","Design ID",220),("name","Name",220),("version","Version",100),("status","Status",180)):
        tree.heading(column, text=label)
        tree.column(column, width=width)
    tree.pack(fill="both", expand=True, pady=12)
    status = tk.StringVar(value="Choose a design or install a reviewed package.")
    ttk.Label(frame, textvariable=status, wraplength=820).pack(anchor="w")

    def refresh():
        tree.delete(*tree.get_children())
        for row in inventory(root):
            tree.insert("", "end", iid=row[0], values=row)

    def selected():
        rows = tree.selection()
        if not rows:
            raise ValueError("Select a design first.")
        return rows[0]

    def perform(action):
        try:
            result = action()
            if result:
                status.set(result)
            refresh()
        except (OSError, ValueError) as exc:
            messagebox.showerror("Design manager", str(exc))

    def choose_install():
        path = filedialog.askdirectory(title="Choose reviewed theme directory")
        if path and messagebox.askyesno("Confirm installation", "Install this reviewed package? Confirm the web service is stopped and backups exist."):
            perform(lambda: "Installed %s; %s routes validated." % install(path, root))

    def restore():
        def action():
            key = selected()
            if messagebox.askyesno("Confirm rollback", "Restore the previous version? Confirm the web service is stopped."):
                return "Restored %s; %s routes validated." % rollback(root, key)
        perform(action)

    def copy_assignment():
        def action():
            line = assignment(root, selected())
            window.clipboard_clear()
            window.clipboard_append(line)
            return "Copied " + line + ". Apply in host service configuration and restart; no assignment changed yet."
        perform(action)

    controls = ttk.Frame(frame)
    controls.pack(fill="x", pady=12)
    for label, command in (("Refresh", refresh), ("Install / update", choose_install),
                           ("Validate", lambda: perform(lambda: "%s: %s routes validated." % validate(root / selected()))),
                           ("Rollback", restore), ("Copy assignment", copy_assignment)):
        ttk.Button(controls, text=label, command=command).pack(side="left", padx=(0, 8))
    refresh()
    window.mainloop()


if __name__ == "__main__":
    main()
