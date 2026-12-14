import tkinter as tk
from tkinter import ttk

from poe2bot.gui import geometry, theme
from poe2bot.hotkeys import display_name


class HotkeyMapWindow(tk.Toplevel):
    """Read-only table of every rotation's hotkey/cancel/reset/pause keys
    across all folders, not just the Active Folder. Any key used more than
    once, in any role, is marked, so cross-folder collisions that binding-time
    warnings miss are visible."""

    def __init__(self, master):
        super().__init__(master)
        self._master = master
        self.title(f"{theme.APP_TITLE} — Hotkey Map")
        bg = ttk.Style().lookup("TFrame", "background")
        if bg:
            self.configure(bg=bg)

        container = ttk.Frame(self, padding=8)
        container.pack(fill="both", expand=True)
        ttk.Label(container, wraplength=560, justify="left",
                  text="⚠ marks a key used more than once anywhere below -- not necessarily a "
                       "mistake (trigger-key sharing is intentional and supported), just worth a "
                       "second look.").pack(anchor="w", pady=(0, 6))

        tree_frame = ttk.Frame(container)
        tree_frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(
            tree_frame, columns=("folder", "hotkey", "cancel", "reset", "pause"),
            show="tree headings", height=16)
        self.tree.heading("#0", text="Rotation")
        self.tree.column("#0", width=160)
        for col, label, width in (
            ("folder", "Folder", 140), ("hotkey", "Hotkey", 110),
            ("cancel", "Cancel", 110), ("reset", "Reset", 110), ("pause", "Pause", 110),
        ):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, anchor="w")
        scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.tag_configure("key_conflict", foreground=theme.DANGER_COLOR)
        self.tree.tag_configure("rotation_disabled", foreground=theme.MUTED_COLOR)

        ttk.Button(container, text="Refresh", command=self.refresh).pack(pady=(8, 0))
        self.refresh()
        geometry.size_window_to_contents(self, min_width=640, min_height=360)

    def refresh(self):
        """Rebuilds the table from master.rotations (a snapshot, not live)."""
        self.tree.delete(*self.tree.get_children())
        rotations = self._master.rotations
        key_counts = {}
        def trigger(rotation):
            return None if rotation.trigger_mode == "zone" else rotation.hotkey  # zone mode binds no hotkey

        for rotation in rotations.values():
            for key in (trigger(rotation), rotation.cancel_key, rotation.reset_key, rotation.pause_key):
                if key:
                    key_counts[key] = key_counts.get(key, 0) + 1

        def cell(key):
            if not key:
                return ""
            marker = " ⚠" if key_counts.get(key, 0) > 1 else ""
            return display_name(key) + marker

        for name in sorted(rotations, key=lambda n: (rotations[n].folder.lower(), n.lower())):
            rotation = rotations[name]
            keys = (trigger(rotation), rotation.cancel_key, rotation.reset_key, rotation.pause_key)
            has_conflict = any(key_counts.get(k, 0) > 1 for k in keys if k)
            tags = tuple(t for t in ("key_conflict" if has_conflict else None,
                                      "rotation_disabled" if not rotation.enabled else None) if t)
            self.tree.insert(
                "", tk.END, iid=name, text=name,
                values=(rotation.folder or "(ungrouped)",
                        "On zone entry" if rotation.trigger_mode == "zone" else cell(rotation.hotkey), cell(rotation.cancel_key),
                        cell(rotation.reset_key), cell(rotation.pause_key)),
                tags=tags)
