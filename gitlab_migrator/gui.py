"""CustomTkinter desktop interface for the GitLab → Forgejo migrator."""
from __future__ import annotations

import os
import queue
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox

try:
    import customtkinter as ctk
except ImportError as exc:  # pragma: no cover - exercised on GUI installation
    raise SystemExit(
        "The desktop UI needs CustomTkinter. Install it with: "
        "pip install 'gitlab-forgejo-migrator[gui]'"
    ) from exc

from .config import ForgejoConfig
from .forgejo import ForgejoClient
from .pipeline import run_pipeline


class MigratorApp(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()
        self.title("GitLab → Forgejo Migrator")
        self.geometry("920x720")
        self.minsize(760, 600)
        ctk.set_appearance_mode("System")
        ctk.set_default_color_theme("blue")
        self.events: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(5, weight=1)

        ctk.CTkLabel(self, text="GitLab → Forgejo Migrator",
                     font=ctk.CTkFont(size=26, weight="bold")).grid(
            row=0, column=0, padx=24, pady=(22, 4), sticky="w")
        ctk.CTkLabel(
            self,
            text="One workflow: extract, map, create Forgejo repositories, and push Git refs",
            text_color=("gray35", "gray70"),
        ).grid(row=1, column=0, padx=26, pady=(0, 16), sticky="w")

        form = ctk.CTkFrame(self)
        form.grid(row=2, column=0, padx=22, pady=4, sticky="ew")
        form.grid_columnconfigure(1, weight=1)

        self.archive = self._field(form, 0, "GitLab backup TAR", "Select *_gitlab_backup.tar")
        ctk.CTkButton(form, text="Browse…", width=100,
                      command=self._browse_archive).grid(row=0, column=2, padx=12, pady=9)

        self.workdir = self._field(form, 1, "Working directory", str(Path.cwd() / "migration-work"))
        ctk.CTkButton(form, text="Browse…", width=100,
                      command=self._browse_workdir).grid(row=1, column=2, padx=12, pady=9)

        self.url = self._field(form, 2, "Forgejo URL", os.environ.get("FORGEJO_URL", "https://forgejo.example.com"))
        self.token = self._field(form, 3, "Forgejo API token", "", show="•")

        self.disclaimer = ctk.CTkTextbox(self, height=105, wrap="word")
        self.disclaimer.grid(row=3, column=0, padx=22, pady=(12, 6), sticky="ew")
        self.disclaimer.insert(
            "1.0",
            "CURRENT PIPELINE SCOPE\n"
            "This app reads the local GitLab backup and database dump, validates manifests, "
            "reconstructs supported full Git bundle snapshots, extracts LFS/uploads archives, "
            "creates or reuses Forgejo organizations and repositories, then pushes branches "
            "and tags. It does NOT yet migrate user accounts, standalone snippets, LFS objects, "
            "wikis, or merge requests. Incremental Gitaly bundle chains are not yet supported. "
            "The app asks for confirmation before making destination changes.",
        )
        self.disclaimer.configure(state="disabled")

        controls = ctk.CTkFrame(self, fg_color="transparent")
        controls.grid(row=4, column=0, padx=22, pady=8, sticky="ew")
        controls.grid_columnconfigure(0, weight=1)
        self.run_button = ctk.CTkButton(
            controls, text="Run migration: extract, create & push",
            height=42, font=ctk.CTkFont(size=15, weight="bold"),
            command=self._start,
        )
        self.run_button.grid(row=0, column=0, sticky="ew")
        self.progress = ctk.CTkProgressBar(controls, mode="indeterminate")
        self.progress.grid(row=1, column=0, sticky="ew", pady=(10, 2))
        self.progress.set(0)

        log_frame = ctk.CTkFrame(self)
        log_frame.grid(row=5, column=0, padx=22, pady=(4, 18), sticky="nsew")
        log_frame.grid_columnconfigure(0, weight=1)
        log_frame.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(log_frame, text="Run log",
                     font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, padx=12, pady=(10, 4), sticky="w")
        self.log = ctk.CTkTextbox(log_frame, wrap="word")
        self.log.grid(row=1, column=0, padx=10, pady=(0, 10), sticky="nsew")
        self.after(150, self._poll)

    def _field(self, parent, row: int, label: str, value: str, show: str | None = None):
        ctk.CTkLabel(parent, text=label).grid(row=row, column=0, padx=12, pady=9, sticky="w")
        entry = ctk.CTkEntry(parent, show=show)
        entry.grid(row=row, column=1, padx=8, pady=9, sticky="ew")
        if value:
            entry.insert(0, value)
        return entry

    def _browse_archive(self):
        path = filedialog.askopenfilename(
            title="Select GitLab backup TAR",
            filetypes=[("TAR archives", "*.tar"), ("All files", "*.*")],
        )
        if path:
            self.archive.delete(0, "end")
            self.archive.insert(0, path)

    def _browse_workdir(self):
        path = filedialog.askdirectory(title="Choose migration working directory")
        if path:
            self.workdir.delete(0, "end")
            self.workdir.insert(0, path)

    def _log(self, message: str):
        self.log.insert("end", message + "\n")
        self.log.see("end")

    def _start(self):
        if self.worker and self.worker.is_alive():
            return
        archive = self.archive.get().strip()
        workdir = self.workdir.get().strip()
        url = self.url.get().strip()
        token = self.token.get()
        if not archive or not Path(archive).is_file():
            messagebox.showerror("Backup required", "Choose a readable GitLab backup TAR first.")
            return
        if not workdir:
            messagebox.showerror("Working directory required", "Choose a working directory.")
            return
        if not url.startswith(("http://", "https://")):
            messagebox.showerror("Invalid Forgejo URL", "Enter an absolute http(s) Forgejo URL.")
            return

        if not messagebox.askyesno(\n            "Confirm Forgejo changes",\n            "This will create or reuse organizations and repositories on the Forgejo server, then push Git branches and tags.\\n\\nExisting repositories may receive new refs, but remote-only refs will not be deleted. Continue?",\n        ):\n            return\n\n        os.environ["FORGEJO_URL"] = url.rstrip("/")
        if token:
            os.environ["FORGEJO_TOKEN"] = token
        else:
            os.environ.pop("FORGEJO_TOKEN", None)
        client = ForgejoClient(ForgejoConfig(url=url.rstrip("/")))
        self.run_button.configure(state="disabled")
        self.progress.start()
        self._log("Starting. Original backup remains untouched.")
        self.worker = threading.Thread(
            target=self._work, args=(archive, workdir, client), daemon=True
        )
        self.worker.start()

    def _work(self, archive: str, workdir: str, client: ForgejoClient):
        try:
            report = run_pipeline(
                archive, workdir, client,
                progress=lambda stage, message: self.events.put(("log", f"[{stage}] {message}")),
            )
            self.events.put(("done", report))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def _poll(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "done":
                    self._log(f"Pipeline finished. Report: {payload['report_path']}")
                    self._log("Repository creation and Git ref push stages completed. Check the report for skipped items and remaining migration categories.")
                    self.progress.stop()
                    self.run_button.configure(state="normal")
                    destination = payload.get("stages", {}).get("destination", {})
                    created = len(destination.get("organizations_created", [])) + len(destination.get("repositories_created", []))
                    pushed = len(destination.get("repositories_pushed", []))
                    skipped = len(destination.get("repositories_skipped", []))
                    messagebox.showinfo(
                        "Pipeline finished",
                        f"Pipeline finished. Created {created} Forgejo objects, pushed {pushed} repositories, and skipped {skipped}.\\n\\n"
                        f"Migration is not complete; see the report for remaining work.\\n\\nReport: {payload['report_path']}",
                    )
                elif kind == "error":
                    self._log(f"ERROR: {payload}")
                    self.progress.stop()
                    self.run_button.configure(state="normal")
                    messagebox.showerror("Pipeline failed", payload)
        except queue.Empty:
            pass
        self.after(150, self._poll)


def main() -> None:
    app = MigratorApp()
    app.mainloop()


if __name__ == "__main__":
    main()
