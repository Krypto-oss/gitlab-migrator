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
from .pipeline import push_existing_pipeline, run_pipeline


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
            text="Inspect and plan locally; apply supported imports only after review",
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

        self.url = self._field(form, 2, "Forgejo URL (localhost bypasses reverse-proxy challenges)", os.environ.get("FORGEJO_URL", "http://127.0.0.1:3000"))
        self.token = self._field(form, 3, "Forgejo API token", "", show="•")
        self.dry_run_var = tk.BooleanVar(value=True)
        self.dry_run_check = ctk.CTkCheckBox(
            form, text="Dry run only — do not write to Forgejo (recommended)",
            variable=self.dry_run_var,
        )
        self.dry_run_check.grid(row=4, column=1, padx=8, pady=(2, 10), sticky="w")
        ctk.CTkLabel(form, text="Operation").grid(row=5, column=0, padx=12, pady=9, sticky="w")
        self.mode_var = tk.StringVar(value="Full pipeline")
        self.mode_menu = ctk.CTkOptionMenu(
            form, variable=self.mode_var,
            values=["Full pipeline", "Push existing artifacts only"],
        )
        self.mode_menu.grid(row=5, column=1, padx=8, pady=9, sticky="w")
        ctk.CTkLabel(form, text="Operation").grid(row=5, column=0, padx=12, pady=9, sticky="w")
        self.mode_var = tk.StringVar(value="Full pipeline")
        self.mode_menu = ctk.CTkOptionMenu(
            form, variable=self.mode_var,
            values=["Full pipeline", "Push existing artifacts only"],
        )
        self.mode_menu.grid(row=5, column=1, padx=8, pady=9, sticky="w")

        self.disclaimer = ctk.CTkTextbox(self, height=105, wrap="word")
        self.disclaimer.grid(row=3, column=0, padx=22, pady=(12, 6), sticky="ew")
        self.disclaimer.insert(
            "1.0",
            "CURRENT PIPELINE SCOPE\n"
            "This app reads the local GitLab backup, maps users and namespaces, reconstructs "
            "Gitaly repositories, and extracts LFS/uploads. Apply mode creates/reuses mapped "
            "Forgejo users and organizations, creates repositories under their mapped owners, "
            "pushes branches/tags and available LFS, publishes snippets, imports available wikis, "
            "and converts merge requests to pull requests. Group membership/team permissions, "
            "MR discussions/reviews, and upload attachment associations are not fully migrated. "
            "New users receive random initial passwords in a local user-credentials.json file "
            "with restrictive permissions; distribute them securely. Users must change passwords "
            "at first login. Use localhost only when this app runs on the Forgejo host."
        )
        self.disclaimer.configure(state="disabled")

        controls = ctk.CTkFrame(self, fg_color="transparent")
        controls.grid(row=4, column=0, padx=22, pady=8, sticky="ew")
        controls.grid_columnconfigure(0, weight=1)
        self.run_button = ctk.CTkButton(
            controls, text="Run local plan / apply migration",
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
        push_only = self.mode_var.get() == "Push existing artifacts only"
        dry_run = self.dry_run_var.get() and not push_only
        if not workdir:
            messagebox.showerror("Working directory required", "Choose a working directory.")
            return
        if not push_only and (not archive or not Path(archive).is_file()):
            messagebox.showerror("Backup required", "Choose a readable GitLab backup TAR first.")
            return
        if push_only:
            missing = [name for name in ("database-mapping.json", "user-mapping.json", "bare", "auxiliary")
                       if not (Path(workdir) / name).exists()]
            if missing:
                messagebox.showerror(
                    "Existing migration data required",
                    "Push-only mode needs these items in the selected working directory: " + ", ".join(missing),
                )
                return
        if not dry_run and not url.startswith(("http://", "https://")):
            messagebox.showerror("Invalid Forgejo URL", "Enter an absolute http(s) Forgejo URL.")
            return
        if not dry_run and not token:
            messagebox.showerror("Forgejo token required", "Enter an API token for the apply run.")
            return
        if not dry_run and not messagebox.askyesno(
            "Confirm production Forgejo changes",
            ("PUSH-ONLY: skips backup inspection, extraction and bundle reconstruction. It uses the existing "
             "database mapping, user mapping, bare repositories and auxiliary files. It can create/reuse "
             "accounts, organizations and repositories, push Git/LFS data and create pull requests. "
             if push_only else
             "This will create/reuse user accounts, organizations and repositories, push Git/LFS data, and create pull requests. ")
            + "There is no automatic rollback. Confirm that you reviewed the migration plan and have a verified Forgejo backup.",
        ):
            return

        client = ForgejoClient(ForgejoConfig(url=url.rstrip("/"), token_value=token)) if not dry_run else None
        self.run_button.configure(state="disabled")
        self.progress.start()
        self._log("Starting push-only run; source TAR extraction and reconstruction will be skipped."
                  if push_only else "Starting. Original backup remains untouched.")
        self.worker = threading.Thread(
            target=self._work, args=(archive, workdir, client, dry_run, push_only), daemon=True
        )
        self.worker.start()

    def _work(self, archive: str, workdir: str, client: ForgejoClient | None,
              dry_run: bool, push_only: bool):
        try:
            progress = lambda stage, message: self.events.put(("log", f"[{stage}] {message}"))
            if push_only:
                report = push_existing_pipeline(workdir, client, progress=progress)
            else:
                report = run_pipeline(
                    archive, workdir, client, progress=progress, dry_run=dry_run,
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
                    if payload.get("mode") == "push-only":
                        self._log("Push-only mode: skipped source TAR inspection, extraction and bundle reconstruction.")
                    elif payload.get("mode") == "dry-run":
                        self._log("Local-only dry run completed. No Forgejo API calls or destination writes were performed.")
                    else:
                        self._log("Apply stages finished. Review every skipped item and remaining limitation before cutover.")
                    self.progress.stop()
                    self.run_button.configure(state="normal")
                    if payload.get("mode") == "push-only":
                        destination = payload.get("stages", {}).get("destination", {})
                        pushed = len(destination.get("repositories_pushed", []))
                        messagebox.showinfo(
                            "Push-only run finished",
                            f"Push-only run finished. Pushed {pushed} project repositories. Review push-only-report.json and skipped items.\\n\\n"
                            f"Report: {payload['report_path']}",
                        )
                    elif payload.get("mode") == "dry-run":
                        messagebox.showinfo(
                            "Dry run complete",
                            "No Forgejo API calls or destination writes were performed. Review the plan and reports before an apply run.\n\n"
                            f"Report: {payload['report_path']}",
                        )
                    else:
                        destination = payload.get("stages", {}).get("destination", {})
                        pushed = len(destination.get("repositories_pushed", []))
                        messagebox.showinfo(
                            "Apply run finished",
                            f"Apply run finished. Pushed {pushed} project repositories. Review all stage reports; "
                            "the migration is not automatically certified complete.\n\n"
                            f"Report: {payload['report_path']}",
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
