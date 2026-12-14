"""PS2Tool_2027: Front dashboard with MP4 Splitter and PS2/PS1 disc image converters."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import converters
import mp4_splitter
import tool_env

# Palette
BG_APP = "#F3F4F6"
BG_HEADER = "#111827"
BG_CARD = "#FFFFFF"
BORDER_CARD = "#D1D5DB"
ACCENT = "#2563EB"
ACCENT_HOVER = "#1D4ED8"
TEXT_PRIMARY = "#111827"
TEXT_MUTED = "#4B5563"
STATUS_OK = "#059669"
STATUS_WARN = "#D97706"


class ToolPage(ttk.Frame):
    """Base page for an individual converter/utility with progress, cancel, and log output."""

    def __init__(self, master, app: PS2ToolsApp, title: str, subtitle: str):
        super().__init__(master, padding=16)
        self.app = app
        self._cancel = threading.Event()
        self._events: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None

        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 12))
        ttk.Button(top, text="← Dashboard", command=self._go_home).pack(side="left")
        ttk.Label(top, text=title, font=("TkDefaultFont", 14, "bold")).pack(
            side="left", padx=(14, 0)
        )
        ttk.Label(self, text=subtitle, foreground=TEXT_MUTED).pack(anchor="w", pady=(0, 12))

        self.body = ttk.Frame(self)
        self.body.pack(fill="x")

        # Action bar
        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=(14, 8))
        self.run_btn = ttk.Button(actions, text="Run", command=self.on_run)
        self.run_btn.pack(side="left")
        self.cancel_btn = ttk.Button(
            actions, text="Cancel", command=self.on_cancel, state="disabled"
        )
        self.cancel_btn.pack(side="left", padx=(8, 0))

        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(actions, textvariable=self.status_var, foreground=TEXT_MUTED).pack(
            side="left", padx=(14, 0)
        )

        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress = ttk.Progressbar(
            self, variable=self.progress_var, maximum=100.0, mode="determinate"
        )
        self.progress.pack(fill="x", pady=(0, 10))

        # Activity log
        log_frame = ttk.LabelFrame(self, text="Activity Log", padding=6)
        log_frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_frame, height=8, wrap="word", state="disabled")
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    def _go_home(self) -> None:
        if (
            self._worker is not None
            and self._worker.is_alive()
            and not messagebox.askyesno(
                "Job Running",
                "A task is currently running. Return to Dashboard anyway? (The task will keep running.)",
            )
        ):
            return
        self.app.show_dashboard()

    def log(self, message: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def on_run(self) -> None:
        raise NotImplementedError

    def on_cancel(self) -> None:
        self._cancel.set()
        self.status_var.set("Cancelling...")
        self.cancel_btn.configure(state="disabled")

    def start_job(self, label: str, fn: Callable[[tool_env.ProgressCallback, threading.Event], str]) -> None:
        if self._worker is not None and self._worker.is_alive():
            messagebox.showinfo("Busy", "A task is already running on this tool.")
            return

        self._cancel.clear()
        self.progress_var.set(0.0)
        self.status_var.set(f"Starting {label}...")
        self.run_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.log(f"--- {label} ---")

        def progress_cb(pct: float, msg: str) -> None:
            self._events.put(("progress", pct, msg))

        def target() -> None:
            try:
                summary = fn(progress_cb, self._cancel)
                self._events.put(("done", summary))
            except tool_env.CancelledError as exc:
                self._events.put(("cancelled", str(exc)))
            except Exception as exc:  # noqa: BLE001
                self._events.put(("error", str(exc)))

        self._worker = threading.Thread(target=target, daemon=True)
        self._worker.start()
        self.after(100, self._poll_events)

    def _poll_events(self) -> None:
        finished = False
        try:
            while True:
                ev = self._events.get_nowait()
                kind = ev[0]
                if kind == "progress":
                    _, pct, msg = ev
                    self.progress_var.set(max(0.0, min(100.0, pct * 100.0)))
                    self.status_var.set(msg)
                elif kind == "done":
                    _, summary = ev
                    self.progress_var.set(100.0)
                    self.status_var.set("Complete.")
                    self.log(f"SUCCESS: {summary}")
                    finished = True
                elif kind == "cancelled":
                    _, msg = ev
                    self.status_var.set("Cancelled.")
                    self.log(f"CANCELLED: {msg}")
                    finished = True
                elif kind == "error":
                    _, msg = ev
                    self.status_var.set("Failed.")
                    self.log(f"ERROR: {msg}")
                    messagebox.showerror("Error", msg)
                    finished = True
        except queue.Empty:
            pass

        if finished:
            self.run_btn.configure(state="normal")
            self.cancel_btn.configure(state="disabled")
        else:
            self.after(100, self._poll_events)


# =============================================================================
# Tools 1-3: Video Splitters (MP4, MKV, AVI)
# =============================================================================


class VideoSplitterPage(ToolPage):
    def __init__(self, master, app: PS2ToolsApp, fmt_label: str, ext: str):
        self.fmt_label = fmt_label
        self.ext = ext.lower()
        super().__init__(
            master,
            app,
            f"{fmt_label} Splitter",
            f"Split a {fmt_label} video into equal parts named '<name> - Part 1.{self.ext}', 'Part 2.{self.ext}', ..., 'Part N.{self.ext}'.",
        )
        self.run_btn.configure(text=f"Split {fmt_label}")

        self.in_var = tk.StringVar()
        self.out_dir_var = tk.StringVar(value=app.settings.get("default_output_dir", ""))
        self.parts_var = tk.IntVar(value=2)
        self.reencode_var = tk.BooleanVar(value=False)

        grid = self.body
        grid.columnconfigure(1, weight=1)

        ttk.Label(grid, text=f"Input {fmt_label}:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.in_var).grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_in).grid(row=0, column=2, pady=4)

        ttk.Label(grid, text="Output Folder:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.out_dir_var).grid(
            row=1, column=1, sticky="ew", padx=6, pady=4
        )
        ttk.Button(grid, text="Browse...", command=self._browse_out).grid(row=1, column=2, pady=4)

        opts = ttk.Frame(grid)
        opts.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 4))
        ttk.Label(opts, text="Number of Parts (N):").pack(side="left")
        ttk.Spinbox(opts, from_=2, to=99, textvariable=self.parts_var, width=6).pack(
            side="left", padx=(6, 18)
        )
        ttk.Checkbutton(
            opts,
            text="Re-encode for exact cut points (slower; default is instant lossless stream copy)",
            variable=self.reencode_var,
        ).pack(side="left")

    def _browse_in(self) -> None:
        pat = f"*.{self.ext} *.{self.ext.upper()}"
        path = filedialog.askopenfilename(
            title=f"Select {self.fmt_label} Video",
            filetypes=[
                (f"{self.fmt_label} Videos", pat),
                ("All Video Files", "*.mp4 *.mkv *.avi *.mov"),
                ("All Files", "*.*"),
            ],
        )
        if path:
            self.in_var.set(path)
            if not self.out_dir_var.get().strip():
                self.out_dir_var.set(str(Path(path).parent))

    def _browse_out(self) -> None:
        folder = filedialog.askdirectory(title="Select Output Folder")
        if folder:
            self.out_dir_var.set(folder)

    def on_run(self) -> None:
        in_path = self.in_var.get().strip()
        if not in_path:
            messagebox.showwarning(
                "Missing Input", f"Please select a {self.fmt_label} file to split."
            )
            return
        try:
            num_parts = int(self.parts_var.get())
            if num_parts < 2:
                raise ValueError
        except (ValueError, tk.TclError):
            messagebox.showwarning("Invalid Parts", "Number of parts must be an integer >= 2.")
            return

        out_dir_str = self.out_dir_var.get().strip()
        out_dir = Path(out_dir_str) if out_dir_str else Path(in_path).parent
        reencode = bool(self.reencode_var.get())
        ffmpeg_cfg = self.app.settings.get("ffmpeg_path", "")
        ffprobe_cfg = self.app.settings.get("ffprobe_path", "")

        def work(progress, cancel) -> str:
            files = mp4_splitter.split_video(
                Path(in_path),
                num_parts,
                out_dir,
                reencode=reencode,
                ffmpeg_path=tool_env.find_ffmpeg(ffmpeg_cfg),
                ffprobe_path=tool_env.find_ffprobe(ffprobe_cfg),
                progress=progress,
                cancel=cancel,
            )
            return f"Created {len(files)} files in {out_dir}:\n" + "\n".join(
                f"  - {f.name}" for f in files
            )

        self.start_job(f"Splitting {self.fmt_label} into {num_parts} parts", work)


# =============================================================================
# Tool 4: BIN Combine (Multi-track BIN/CUE -> Single BIN/CUE)
# =============================================================================


class BinCombinePage(ToolPage):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(
            master,
            app,
            "BIN Combine",
            "Merge multi-track .bin files (using a .cue sheet or manual selection) into a single .bin + .cue.",
        )
        self.run_btn.configure(text="Combine BINs")

        self.mode_var = tk.StringVar(value="cue")
        self.in_var = tk.StringVar()
        self.out_var = tk.StringVar()
        self.gen_cue_var = tk.BooleanVar(value=True)

        grid = self.body
        grid.columnconfigure(1, weight=1)

        mode_bar = ttk.Frame(grid)
        mode_bar.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        ttk.Radiobutton(
            mode_bar,
            text="From Multi-Track CUE (Recommended)",
            value="cue",
            variable=self.mode_var,
            command=self._sync_mode,
        ).pack(side="left")
        ttk.Radiobutton(
            mode_bar,
            text="Select Multiple BIN Files Manually",
            value="bins",
            variable=self.mode_var,
            command=self._sync_mode,
        ).pack(side="left", padx=(14, 0))

        self.in_label = ttk.Label(grid, text="Input CUE:")
        self.in_label.grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.in_var).grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_in).grid(row=1, column=2, pady=4)

        self.out_label = ttk.Label(grid, text="Output Folder:")
        self.out_label.grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.out_var).grid(row=2, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_out).grid(row=2, column=2, pady=4)

        self.cue_chk = ttk.Checkbutton(
            grid,
            text="Also generate matching .cue sheet (manual BIN mode)",
            variable=self.gen_cue_var,
        )
        self.cue_chk.grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self._sync_mode()

    def _sync_mode(self) -> None:
        if self.mode_var.get() == "cue":
            self.in_label.configure(text="Input CUE:")
            self.out_label.configure(text="Output Folder:")
            self.cue_chk.configure(state="disabled")
        else:
            self.in_label.configure(text="Input BIN Files:")
            self.out_label.configure(text="Output BIN File:")
            self.cue_chk.configure(state="normal")

    def _browse_in(self) -> None:
        if self.mode_var.get() == "cue":
            path = filedialog.askopenfilename(
                title="Select Multi-Track CUE File",
                filetypes=[("CUE Sheets", "*.cue *.CUE"), ("All Files", "*.*")],
            )
            if path:
                self.in_var.set(path)
                self.out_var.set(str(Path(path).parent))
        else:
            paths = filedialog.askopenfilenames(
                title="Select 2+ BIN Files in Track Order",
                filetypes=[("BIN Disc Images", "*.bin *.BIN"), ("All Files", "*.*")],
            )
            if paths:
                self.in_var.set(";".join(paths))
                first = Path(paths[0])
                self.out_var.set(str(first.parent / f"{first.stem} (Combined).bin"))

    def _browse_out(self) -> None:
        if self.mode_var.get() == "cue":
            folder = filedialog.askdirectory(title="Select Output Folder")
            if folder:
                self.out_var.set(folder)
        else:
            path = filedialog.asksaveasfilename(
                title="Save Combined BIN As",
                defaultextension=".bin",
                filetypes=[("BIN Disc Image", "*.bin")],
            )
            if path:
                self.out_var.set(path)

    def on_run(self) -> None:
        raw_in = self.in_var.get().strip()
        if not raw_in:
            messagebox.showwarning("Missing Input", "Please select a CUE file or BIN files.")
            return

        if self.mode_var.get() == "cue":
            cue_p = Path(raw_in)
            out_dir = Path(self.out_var.get().strip()) if self.out_var.get().strip() else cue_p.parent

            def work(progress, cancel) -> str:
                bin_p, cue_out = converters.combine_bin_cue(
                    cue_p, out_dir, progress=progress, cancel=cancel
                )
                return f"Created:\n  - {bin_p}\n  - {cue_out}"

            self.start_job("Combining BIN/CUE", work)
        else:
            bins = [Path(p) for p in raw_in.split(";") if p.strip()]
            if len(bins) < 2:
                messagebox.showwarning("Need More Files", "Select at least 2 BIN files to combine.")
                return
            out_bin = (
                Path(self.out_var.get().strip())
                if self.out_var.get().strip()
                else bins[0].parent / f"{bins[0].stem} (Combined).bin"
            )
            gen_cue = bool(self.gen_cue_var.get())

            def work(progress, cancel) -> str:
                bin_p, cue_out = converters.combine_bin_files(
                    bins, out_bin, generate_cue=gen_cue, progress=progress, cancel=cancel
                )
                msg = f"Created:\n  - {bin_p}"
                if cue_out:
                    msg += f"\n  - {cue_out}"
                return msg

            self.start_job("Combining BIN files", work)


# =============================================================================
# Tool 5: BIN/CUE -> VCD (POPStarter PS1 VCD)
# =============================================================================


class BinCueToVcdPage(ToolPage):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(
            master,
            app,
            "BIN/CUE → VCD",
            "Convert a PS1 .cue (single or multi-BIN) or .bin image into a POPStarter .VCD image.",
        )
        self.run_btn.configure(text="Convert to VCD")

        self.in_var = tk.StringVar()
        self.out_var = tk.StringVar()

        grid = self.body
        grid.columnconfigure(1, weight=1)

        ttk.Label(grid, text="Input CUE / BIN:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.in_var).grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_in).grid(row=0, column=2, pady=4)

        ttk.Label(grid, text="Output VCD:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.out_var).grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Save As...", command=self._browse_out).grid(row=1, column=2, pady=4)

    def _browse_in(self) -> None:
        path = filedialog.askopenfilename(
            title="Select CUE or BIN File",
            filetypes=[("CUE / BIN Images", "*.cue *.CUE *.bin *.BIN"), ("All Files", "*.*")],
        )
        if path:
            self.in_var.set(path)
            self.out_var.set(str(Path(path).with_suffix(".VCD")))

    def _browse_out(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save VCD As",
            defaultextension=".VCD",
            filetypes=[("POPStarter VCD", "*.VCD *.vcd")],
        )
        if path:
            self.out_var.set(path)

    def on_run(self) -> None:
        in_path = self.in_var.get().strip()
        if not in_path:
            messagebox.showwarning("Missing Input", "Please select a .cue or .bin file.")
            return
        out_str = self.out_var.get().strip()
        out_path = Path(out_str) if out_str else Path(in_path).with_suffix(".VCD")

        def work(progress, cancel) -> str:
            res = converters.bin_cue_to_vcd(
                Path(in_path), out_path, progress=progress, cancel=cancel
            )
            return f"Created {res}"

        self.start_job("BIN/CUE → VCD", work)


# =============================================================================
# Tool 2: VCD -> BIN/CUE
# =============================================================================


class VcdToBinCuePage(ToolPage):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(
            master,
            app,
            "VCD → BIN/CUE",
            "Convert a PS1 POPStarter .VCD image back into .bin and .cue files (strips 1 MiB POPS header).",
        )
        self.run_btn.configure(text="Convert to BIN/CUE")

        self.in_var = tk.StringVar()
        self.out_dir_var = tk.StringVar(value=app.settings.get("default_output_dir", ""))

        grid = self.body
        grid.columnconfigure(1, weight=1)

        ttk.Label(grid, text="Input VCD:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.in_var).grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_in).grid(row=0, column=2, pady=4)

        ttk.Label(grid, text="Output Folder:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.out_dir_var).grid(
            row=1, column=1, sticky="ew", padx=6, pady=4
        )
        ttk.Button(grid, text="Browse...", command=self._browse_out).grid(row=1, column=2, pady=4)

    def _browse_in(self) -> None:
        path = filedialog.askopenfilename(
            title="Select VCD File",
            filetypes=[("POPStarter VCD", "*.vcd *.VCD"), ("All Files", "*.*")],
        )
        if path:
            self.in_var.set(path)
            if not self.out_dir_var.get().strip():
                self.out_dir_var.set(str(Path(path).parent))

    def _browse_out(self) -> None:
        folder = filedialog.askdirectory(title="Select Output Folder")
        if folder:
            self.out_dir_var.set(folder)

    def on_run(self) -> None:
        in_path = self.in_var.get().strip()
        if not in_path:
            messagebox.showwarning("Missing Input", "Please select a .vcd file.")
            return
        out_dir_str = self.out_dir_var.get().strip()
        out_dir = Path(out_dir_str) if out_dir_str else Path(in_path).parent

        def work(progress, cancel) -> str:
            bin_p, cue_p = converters.vcd_to_bin_cue(
                Path(in_path), out_dir, progress=progress, cancel=cancel
            )
            return f"Created:\n  - {bin_p}\n  - {cue_p}"

        self.start_job("VCD → BIN/CUE", work)


# =============================================================================
# Tool 3: BIN/CUE -> ISO
# =============================================================================


class BinCueToIsoPage(ToolPage):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(
            master,
            app,
            "BIN/CUE → ISO",
            "Convert a .cue or raw .bin disc image (MODE1/2352, MODE2/2352, MODE2/2336) to a 2048-byte .iso.",
        )
        self.run_btn.configure(text="Convert to ISO")

        self.in_var = tk.StringVar()
        self.out_var = tk.StringVar()

        grid = self.body
        grid.columnconfigure(1, weight=1)

        ttk.Label(grid, text="Input CUE / BIN:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.in_var).grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_in).grid(row=0, column=2, pady=4)

        ttk.Label(grid, text="Output ISO:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.out_var).grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Save As...", command=self._browse_out).grid(row=1, column=2, pady=4)

    def _browse_in(self) -> None:
        path = filedialog.askopenfilename(
            title="Select CUE or BIN File",
            filetypes=[("CUE / BIN Images", "*.cue *.CUE *.bin *.BIN"), ("All Files", "*.*")],
        )
        if path:
            self.in_var.set(path)
            self.out_var.set(str(Path(path).with_suffix(".iso")))

    def _browse_out(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save ISO As",
            defaultextension=".iso",
            filetypes=[("ISO Disc Image", "*.iso")],
        )
        if path:
            self.out_var.set(path)

    def on_run(self) -> None:
        in_path = self.in_var.get().strip()
        if not in_path:
            messagebox.showwarning("Missing Input", "Please select a .cue or .bin file.")
            return
        out_str = self.out_var.get().strip()
        out_path = Path(out_str) if out_str else Path(in_path).with_suffix(".iso")

        def work(progress, cancel) -> str:
            res = converters.bin_cue_to_iso(
                Path(in_path), out_path, progress=progress, cancel=cancel
            )
            return f"Created {res}"

        self.start_job("BIN/CUE → ISO", work)


# =============================================================================
# Tool 4: ISO -> ZSO
# =============================================================================


class IsoToZsoPage(ToolPage):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(
            master,
            app,
            "ISO → ZSO",
            "Compress a PS2 .iso disc image to OPL-compatible .zso (LZ4 compressed ISO).",
        )
        self.run_btn.configure(text="Compress to ZSO")

        self.in_var = tk.StringVar()
        self.out_var = tk.StringVar()
        self.high_comp_var = tk.BooleanVar(value=True)

        grid = self.body
        grid.columnconfigure(1, weight=1)

        ttk.Label(grid, text="Input ISO:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.in_var).grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_in).grid(row=0, column=2, pady=4)

        ttk.Label(grid, text="Output ZSO:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.out_var).grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Save As...", command=self._browse_out).grid(row=1, column=2, pady=4)

        ttk.Checkbutton(
            grid,
            text="High compression (LZ4-HC level 9 — smaller file, slightly slower)",
            variable=self.high_comp_var,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 4))

    def _browse_in(self) -> None:
        path = filedialog.askopenfilename(
            title="Select ISO File",
            filetypes=[("ISO Disc Image", "*.iso *.ISO"), ("All Files", "*.*")],
        )
        if path:
            self.in_var.set(path)
            self.out_var.set(str(Path(path).with_suffix(".zso")))

    def _browse_out(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save ZSO As",
            defaultextension=".zso",
            filetypes=[("ZSO Compressed Image", "*.zso")],
        )
        if path:
            self.out_var.set(path)

    def on_run(self) -> None:
        in_path = self.in_var.get().strip()
        if not in_path:
            messagebox.showwarning("Missing Input", "Please select an .iso file.")
            return
        out_str = self.out_var.get().strip()
        out_path = Path(out_str) if out_str else Path(in_path).with_suffix(".zso")
        high_comp = bool(self.high_comp_var.get())

        def work(progress, cancel) -> str:
            res = converters.iso_to_zso(
                Path(in_path),
                out_path,
                high_compression=high_comp,
                progress=progress,
                cancel=cancel,
            )
            return f"Created {res}"

        self.start_job("ISO → ZSO", work)


# =============================================================================
# Tool 5: ZSO -> ISO
# =============================================================================


class ZsoToIsoPage(ToolPage):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(
            master,
            app,
            "ZSO → ISO",
            "Decompress an OPL .zso image back into a standard PS2 .iso file.",
        )
        self.run_btn.configure(text="Decompress to ISO")

        self.in_var = tk.StringVar()
        self.out_var = tk.StringVar()

        grid = self.body
        grid.columnconfigure(1, weight=1)

        ttk.Label(grid, text="Input ZSO:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.in_var).grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_in).grid(row=0, column=2, pady=4)

        ttk.Label(grid, text="Output ISO:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.out_var).grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Save As...", command=self._browse_out).grid(row=1, column=2, pady=4)

    def _browse_in(self) -> None:
        path = filedialog.askopenfilename(
            title="Select ZSO File",
            filetypes=[("ZSO Compressed Image", "*.zso *.ZSO"), ("All Files", "*.*")],
        )
        if path:
            self.in_var.set(path)
            self.out_var.set(str(Path(path).with_suffix(".iso")))

    def _browse_out(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save ISO As",
            defaultextension=".iso",
            filetypes=[("ISO Disc Image", "*.iso")],
        )
        if path:
            self.out_var.set(path)

    def on_run(self) -> None:
        in_path = self.in_var.get().strip()
        if not in_path:
            messagebox.showwarning("Missing Input", "Please select a .zso file.")
            return
        out_str = self.out_var.get().strip()
        out_path = Path(out_str) if out_str else Path(in_path).with_suffix(".iso")

        def work(progress, cancel) -> str:
            res = converters.zso_to_iso(
                Path(in_path), out_path, progress=progress, cancel=cancel
            )
            return f"Created {res}"

        self.start_job("ZSO → ISO", work)


# =============================================================================
# Tool 6: ISO -> CHD
# =============================================================================


class IsoToChdPage(ToolPage):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(
            master,
            app,
            "ISO → CHD",
            "Compress a PS2/PS1 .iso or .cue disc image to .chd using chdman (MAME tools).",
        )
        self.run_btn.configure(text="Convert to CHD")

        self.in_var = tk.StringVar()
        self.out_var = tk.StringVar()
        self.mode_var = tk.StringVar(value="auto")

        grid = self.body
        grid.columnconfigure(1, weight=1)

        ttk.Label(grid, text="Input ISO / CUE:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.in_var).grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_in).grid(row=0, column=2, pady=4)

        ttk.Label(grid, text="Output CHD:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.out_var).grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Save As...", command=self._browse_out).grid(row=1, column=2, pady=4)

        mode_row = ttk.Frame(grid)
        mode_row.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 4))
        ttk.Label(mode_row, text="Disc Type:").pack(side="left")
        ttk.Combobox(
            mode_row,
            textvariable=self.mode_var,
            values=["auto", "dvd", "cd"],
            state="readonly",
            width=10,
        ).pack(side="left", padx=(6, 12))
        ttk.Label(
            mode_row,
            text="auto = createdvd for ISO > 700 MiB, createcd for CUE or smaller ISO",
            foreground=TEXT_MUTED,
        ).pack(side="left")

        if not tool_env.find_chdman(app.settings.get("chdman_path", "")):
            ttk.Label(
                grid,
                text="Note: chdman not detected. Install via 'sudo apt install mame-tools' (Linux) or set path in Settings.",
                foreground=STATUS_WARN,
            ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))

    def _browse_in(self) -> None:
        path = filedialog.askopenfilename(
            title="Select ISO or CUE File",
            filetypes=[("Disc Images", "*.iso *.ISO *.cue *.CUE"), ("All Files", "*.*")],
        )
        if path:
            self.in_var.set(path)
            self.out_var.set(str(Path(path).with_suffix(".chd")))

    def _browse_out(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save CHD As",
            defaultextension=".chd",
            filetypes=[("CHD Disc Image", "*.chd")],
        )
        if path:
            self.out_var.set(path)

    def on_run(self) -> None:
        in_path = self.in_var.get().strip()
        if not in_path:
            messagebox.showwarning("Missing Input", "Please select an .iso or .cue file.")
            return
        out_str = self.out_var.get().strip()
        out_path = Path(out_str) if out_str else Path(in_path).with_suffix(".chd")
        mode = self.mode_var.get()
        chdman_cfg = self.app.settings.get("chdman_path", "")

        def work(progress, cancel) -> str:
            res = converters.iso_to_chd(
                Path(in_path),
                out_path,
                mode=mode,
                chdman_path=tool_env.find_chdman(chdman_cfg),
                progress=progress,
                cancel=cancel,
            )
            return f"Created {res}"

        self.start_job("ISO → CHD", work)


# =============================================================================
# Tool 11: CHD -> ISO
# =============================================================================


class ChdToIsoPage(ToolPage):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(
            master,
            app,
            "CHD → ISO",
            "Decompress a .chd disc image back into a standard .iso using chdman (DVD or CD).",
        )
        self.run_btn.configure(text="Convert to ISO")

        self.in_var = tk.StringVar()
        self.out_var = tk.StringVar()
        self.mode_var = tk.StringVar(value="auto")

        grid = self.body
        grid.columnconfigure(1, weight=1)

        ttk.Label(grid, text="Input CHD:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.in_var).grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_in).grid(row=0, column=2, pady=4)

        ttk.Label(grid, text="Output ISO:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.out_var).grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Save As...", command=self._browse_out).grid(row=1, column=2, pady=4)

        mode_row = ttk.Frame(grid)
        mode_row.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 4))
        ttk.Label(mode_row, text="Disc Type:").pack(side="left")
        ttk.Combobox(
            mode_row,
            textvariable=self.mode_var,
            values=["auto", "dvd", "cd"],
            state="readonly",
            width=10,
        ).pack(side="left", padx=(6, 12))
        ttk.Label(
            mode_row,
            text="auto = detects DVD (extractdvd) vs CD (extractcd → ISO) via chdman info",
            foreground=TEXT_MUTED,
        ).pack(side="left")

        if not tool_env.find_chdman(app.settings.get("chdman_path", "")):
            ttk.Label(
                grid,
                text="Note: chdman not detected. Install via 'sudo apt install mame-tools' (Linux) or set path in Settings.",
                foreground=STATUS_WARN,
            ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))

    def _browse_in(self) -> None:
        path = filedialog.askopenfilename(
            title="Select CHD File",
            filetypes=[("CHD Disc Images", "*.chd *.CHD"), ("All Files", "*.*")],
        )
        if path:
            self.in_var.set(path)
            self.out_var.set(str(Path(path).with_suffix(".iso")))

    def _browse_out(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save ISO As",
            defaultextension=".iso",
            filetypes=[("ISO Disc Image", "*.iso")],
        )
        if path:
            self.out_var.set(path)

    def on_run(self) -> None:
        in_path = self.in_var.get().strip()
        if not in_path:
            messagebox.showwarning("Missing Input", "Please select a .chd file.")
            return
        out_str = self.out_var.get().strip()
        out_path = Path(out_str) if out_str else Path(in_path).with_suffix(".iso")
        mode = self.mode_var.get()
        chdman_cfg = self.app.settings.get("chdman_path", "")

        def work(progress, cancel) -> str:
            res = converters.chd_to_iso(
                Path(in_path),
                out_path,
                mode=mode,
                chdman_path=tool_env.find_chdman(chdman_cfg),
                progress=progress,
                cancel=cancel,
            )
            return f"Created {res}"

        self.start_job("CHD → ISO", work)


# =============================================================================
# Tool 7: Archive to ZIP (and Extract ZIP)
# =============================================================================


class ZipToolPage(ToolPage):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(
            master,
            app,
            "Archive to ZIP",
            "Compress any ISO, ZSO, CHD, BIN/CUE, VCD, MP4, or folder into a .zip archive — or extract an existing .zip.",
        )
        self.run_btn.configure(text="Create ZIP")

        self.action_var = tk.StringVar(value="compress")
        self.in_var = tk.StringVar()
        self.out_var = tk.StringVar()
        self.level_var = tk.IntVar(value=6)

        grid = self.body
        grid.columnconfigure(1, weight=1)

        mode_bar = ttk.Frame(grid)
        mode_bar.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        ttk.Radiobutton(
            mode_bar,
            text="Compress to ZIP",
            value="compress",
            variable=self.action_var,
            command=self._sync_labels,
        ).pack(side="left")
        ttk.Radiobutton(
            mode_bar,
            text="Extract ZIP",
            value="extract",
            variable=self.action_var,
            command=self._sync_labels,
        ).pack(side="left", padx=(14, 0))

        self.in_label = ttk.Label(grid, text="Input File / Folder:")
        self.in_label.grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.in_var).grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        btn_box = ttk.Frame(grid)
        btn_box.grid(row=1, column=2, pady=4)
        ttk.Button(btn_box, text="File...", command=self._browse_file).pack(side="left")
        self.folder_btn = ttk.Button(btn_box, text="Folder...", command=self._browse_folder)
        self.folder_btn.pack(side="left", padx=(4, 0))

        self.out_label = ttk.Label(grid, text="Output ZIP:")
        self.out_label.grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(grid, textvariable=self.out_var).grid(row=2, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(grid, text="Browse...", command=self._browse_out).grid(row=2, column=2, pady=4)

        self.level_row = ttk.Frame(grid)
        self.level_row.grid(row=3, column=0, columnspan=3, sticky="w", pady=(8, 4))
        ttk.Label(self.level_row, text="Compression Level (0 = Store, 6 = Normal, 9 = Max):").pack(
            side="left"
        )
        ttk.Spinbox(self.level_row, from_=0, to=9, textvariable=self.level_var, width=5).pack(
            side="left", padx=(8, 0)
        )

    def _sync_labels(self) -> None:
        if self.action_var.get() == "compress":
            self.in_label.configure(text="Input File / Folder:")
            self.out_label.configure(text="Output ZIP:")
            self.run_btn.configure(text="Create ZIP")
            self.folder_btn.configure(state="normal")
        else:
            self.in_label.configure(text="Input ZIP:")
            self.out_label.configure(text="Extract To Folder:")
            self.run_btn.configure(text="Extract ZIP")
            self.folder_btn.configure(state="disabled")

    def _browse_file(self) -> None:
        if self.action_var.get() == "extract":
            path = filedialog.askopenfilename(
                title="Select ZIP Archive",
                filetypes=[("ZIP Archives", "*.zip *.ZIP"), ("All Files", "*.*")],
            )
            if path:
                self.in_var.set(path)
                self.out_var.set(str(Path(path).with_suffix("")))
        else:
            paths = filedialog.askopenfilenames(title="Select File(s) to Zip")
            if paths:
                self.in_var.set(";".join(paths))
                first = Path(paths[0])
                self.out_var.set(str(first.with_suffix(".zip")))

    def _browse_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select Folder to Zip")
        if folder:
            self.in_var.set(folder)
            self.out_var.set(str(Path(folder).with_suffix(".zip")))

    def _browse_out(self) -> None:
        if self.action_var.get() == "extract":
            folder = filedialog.askdirectory(title="Select Extraction Folder")
            if folder:
                self.out_var.set(folder)
        else:
            path = filedialog.asksaveasfilename(
                title="Save ZIP As",
                defaultextension=".zip",
                filetypes=[("ZIP Archive", "*.zip")],
            )
            if path:
                self.out_var.set(path)

    def on_run(self) -> None:
        raw_in = self.in_var.get().strip()
        out_str = self.out_var.get().strip()
        if not raw_in:
            messagebox.showwarning("Missing Input", "Please select an input path.")
            return

        if self.action_var.get() == "extract":
            zip_p = Path(raw_in)
            out_dir = Path(out_str) if out_str else zip_p.with_suffix("")

            def work(progress, cancel) -> str:
                res = converters.extract_zip(zip_p, out_dir, progress=progress, cancel=cancel)
                return f"Extracted to {res}"

            self.start_job("Extract ZIP", work)
        else:
            inputs = [Path(p) for p in raw_in.split(";") if p.strip()]
            out_zip = Path(out_str) if out_str else inputs[0].with_suffix(".zip")
            try:
                level = max(0, min(9, int(self.level_var.get())))
            except (ValueError, tk.TclError):
                level = 6

            def work(progress, cancel) -> str:
                res = converters.archive_to_zip(
                    inputs, out_zip, compression_level=level, progress=progress, cancel=cancel
                )
                return f"Created {res}"

            self.start_job("Create ZIP", work)


# =============================================================================
# Settings & Environment Page
# =============================================================================


class SettingsPage(ttk.Frame):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(master, padding=16)
        self.app = app

        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 12))
        ttk.Button(top, text="← Dashboard", command=app.show_dashboard).pack(side="left")
        ttk.Label(top, text="Settings & Tool Status", font=("TkDefaultFont", 14, "bold")).pack(
            side="left", padx=(14, 0)
        )

        # Tool status table
        status_frame = ttk.LabelFrame(self, text="Detected Environment Tools", padding=10)
        status_frame.pack(fill="x", pady=(0, 14))
        self.status_box = ttk.Frame(status_frame)
        self.status_box.pack(fill="x")

        # Configurable paths
        cfg_frame = ttk.LabelFrame(self, text="Custom Paths (optional — auto-detected if blank)", padding=10)
        cfg_frame.pack(fill="x")
        cfg_frame.columnconfigure(1, weight=1)

        self.vars = {
            "ffmpeg_path": tk.StringVar(value=app.settings.get("ffmpeg_path", "")),
            "ffprobe_path": tk.StringVar(value=app.settings.get("ffprobe_path", "")),
            "chdman_path": tk.StringVar(value=app.settings.get("chdman_path", "")),
            "default_output_dir": tk.StringVar(value=app.settings.get("default_output_dir", "")),
        }

        rows = [
            ("ffmpeg binary:", "ffmpeg_path", False),
            ("ffprobe binary:", "ffprobe_path", False),
            ("chdman binary:", "chdman_path", False),
            ("Default Output Folder:", "default_output_dir", True),
        ]
        for idx, (label, key, is_dir) in enumerate(rows):
            ttk.Label(cfg_frame, text=label).grid(row=idx, column=0, sticky="w", pady=4)
            ttk.Entry(cfg_frame, textvariable=self.vars[key]).grid(
                row=idx, column=1, sticky="ew", padx=6, pady=4
            )
            ttk.Button(
                cfg_frame,
                text="Browse...",
                command=lambda k=key, d=is_dir: self._browse(k, d),
            ).grid(row=idx, column=2, pady=4)

        btn_row = ttk.Frame(self)
        btn_row.pack(fill="x", pady=(12, 0))
        ttk.Button(btn_row, text="Save & Refresh", command=self._save).pack(side="left")

        self.refresh_status()

    def _browse(self, key: str, is_dir: bool) -> None:
        if is_dir:
            val = filedialog.askdirectory(title="Select Default Output Folder")
        else:
            val = filedialog.askopenfilename(title=f"Locate {key}")
        if val:
            self.vars[key].set(val)

    def _save(self) -> None:
        for k, v in self.vars.items():
            self.app.settings[k] = v.get().strip()
        tool_env.save_settings(self.app.settings)
        self.refresh_status()
        messagebox.showinfo("Saved", "Settings saved and tool detection refreshed.")

    def refresh_status(self) -> None:
        for child in self.status_box.winfo_children():
            child.destroy()
        statuses = tool_env.get_tool_status(self.app.settings)
        for row_idx, (name, info) in enumerate(statuses.items()):
            ok = bool(info["available"])
            badge_text = "READY" if ok else "MISSING"
            badge_color = STATUS_OK if ok else STATUS_WARN
            detail = str(info["path"]) if ok else str(info["hint"])
            ttk.Label(self.status_box, text=name, font=("TkDefaultFont", 10, "bold"), width=10).grid(
                row=row_idx, column=0, sticky="w", pady=2
            )
            ttk.Label(self.status_box, text=badge_text, foreground=badge_color, width=10).grid(
                row=row_idx, column=1, sticky="w", pady=2
            )
            ttk.Label(self.status_box, text=detail, foreground=TEXT_MUTED).grid(
                row=row_idx, column=2, sticky="w", pady=2
            )


# =============================================================================
# Front Dashboard & Main Window
# =============================================================================


class DashboardPage(ttk.Frame):
    def __init__(self, master, app: PS2ToolsApp):
        super().__init__(master, padding=18)
        self.app = app

        header = ttk.Frame(self)
        header.pack(fill="x", pady=(0, 14))
        ttk.Label(
            header,
            text="PS2 Tools Dashboard",
            font=("TkDefaultFont", 16, "bold"),
        ).pack(side="left")
        ttk.Label(
            header,
            text="Select a tool to get started",
            foreground=TEXT_MUTED,
        ).pack(side="left", padx=(12, 0), pady=(4, 0))

        scroll_wrap = ttk.Frame(self)
        scroll_wrap.pack(fill="both", expand=True)
        canvas = tk.Canvas(scroll_wrap, bg=BG_APP, highlightthickness=0)
        scrollbar = ttk.Scrollbar(scroll_wrap, orient="vertical", command=canvas.yview)
        self.cards_frame = ttk.Frame(canvas)
        self._canvas_win = canvas.create_window((0, 0), window=self.cards_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def _on_frame_cfg(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_canvas_cfg(event):
            canvas.itemconfigure(self._canvas_win, width=event.width)

        self.cards_frame.bind("<Configure>", _on_frame_cfg)
        canvas.bind("<Configure>", _on_canvas_cfg)

        for col in range(3):
            self.cards_frame.columnconfigure(col, weight=1, uniform="card")

        self.render_cards()

    def render_cards(self) -> None:
        for child in self.cards_frame.winfo_children():
            child.destroy()

        status = tool_env.get_tool_status(self.app.settings)
        ffmpeg_ok = bool(status["ffmpeg"]["available"])
        ffmpeg_lbl = "Ready" if ffmpeg_ok else "Needs ffmpeg"
        lz4_ok = bool(status["lz4"]["available"])
        lz4_lbl = "Ready" if lz4_ok else "Needs lz4"
        chd_ok = bool(status["chdman"]["available"])
        chd_lbl = "Ready" if chd_ok else "Needs chdman"

        tools_meta = [
            (
                "mp4_splitter",
                "MP4 Splitter",
                "VIDEO",
                "Split an MP4 video into Part 1, Part 2, ..., Part N equal files.",
                ffmpeg_ok,
                ffmpeg_lbl,
            ),
            (
                "mkv_splitter",
                "MKV Splitter",
                "VIDEO",
                "Split an MKV video into Part 1, Part 2, ..., Part N equal files.",
                ffmpeg_ok,
                ffmpeg_lbl,
            ),
            (
                "avi_splitter",
                "AVI Splitter",
                "VIDEO",
                "Split an AVI video into Part 1, Part 2, ..., Part N equal files.",
                ffmpeg_ok,
                ffmpeg_lbl,
            ),
            (
                "bin_combine",
                "BIN Combine",
                "PS1 / CD",
                "Merge multi-track .bin/.cue files into a single unified .bin + .cue.",
                True,
                "Ready (Built-in)",
            ),
            (
                "bin_to_vcd",
                "BIN/CUE → VCD",
                "PS1 / POPS",
                "Convert .bin/.cue images (single or multi-BIN) into POPStarter .VCD.",
                True,
                "Ready (Built-in)",
            ),
            (
                "vcd_to_bin",
                "VCD → BIN/CUE",
                "PS1 / POPS",
                "Convert POPStarter .VCD images back into .bin and .cue files.",
                True,
                "Ready (Built-in)",
            ),
            (
                "bin_to_iso",
                "BIN/CUE → ISO",
                "CD / DVD",
                "Convert .bin/.cue images (MODE1/MODE2) into standard 2048-byte .iso.",
                True,
                "Ready (Built-in)",
            ),
            (
                "iso_to_zso",
                "ISO → ZSO",
                "PS2 / OPL",
                "Compress PS2 .iso files to OPL-compatible .zso (LZ4).",
                lz4_ok,
                lz4_lbl,
            ),
            (
                "zso_to_iso",
                "ZSO → ISO",
                "PS2 / OPL",
                "Decompress .zso images back into standard .iso files.",
                lz4_ok,
                lz4_lbl,
            ),
            (
                "iso_to_chd",
                "ISO → CHD",
                "MAME / PCSX2",
                "Compress .iso or .cue disc images into .chd archives via chdman.",
                chd_ok,
                chd_lbl,
            ),
            (
                "chd_to_iso",
                "CHD → ISO",
                "MAME / PCSX2",
                "Decompress .chd disc images back into standard .iso files via chdman.",
                chd_ok,
                chd_lbl,
            ),
            (
                "zip_tool",
                "Archive to ZIP",
                "ARCHIVE",
                "Compress ISOs, videos, or folders into .zip — or extract .zip files.",
                True,
                "Ready (Built-in)",
            ),
        ]

        for idx, (key, title, badge, desc, ready, state_label) in enumerate(tools_meta):
            row, col = divmod(idx, 3)
            card = tk.Frame(
                self.cards_frame,
                bg=BG_CARD,
                highlightbackground=BORDER_CARD,
                highlightthickness=1,
                padx=14,
                pady=12,
            )
            card.grid(row=row, column=col, sticky="nsew", padx=8, pady=8)

            top_row = tk.Frame(card, bg=BG_CARD)
            top_row.pack(fill="x")
            tk.Label(
                top_row,
                text=title,
                bg=BG_CARD,
                fg=TEXT_PRIMARY,
                font=("TkDefaultFont", 12, "bold"),
            ).pack(side="left")
            tk.Label(
                top_row,
                text=badge,
                bg="#EFF6FF",
                fg=ACCENT,
                font=("TkDefaultFont", 8, "bold"),
                padx=6,
                pady=2,
            ).pack(side="right")

            tk.Label(
                card,
                text=desc,
                bg=BG_CARD,
                fg=TEXT_MUTED,
                wraplength=240,
                justify="left",
                anchor="w",
            ).pack(fill="x", pady=(8, 12))

            footer = tk.Frame(card, bg=BG_CARD)
            footer.pack(fill="x", side="bottom")
            tk.Label(
                footer,
                text=f"● {state_label}",
                bg=BG_CARD,
                fg=STATUS_OK if ready else STATUS_WARN,
                font=("TkDefaultFont", 9),
            ).pack(side="left")
            ttk.Button(
                footer,
                text="Open",
                command=lambda k=key: self.app.show_page(k),
            ).pack(side="right")


class PS2ToolsApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PS2Tool_2027 — PS2 Media & Disc Image Suite")
        self.geometry("1040x720")
        self.minsize(860, 580)
        self.configure(bg=BG_APP)

        self.settings = tool_env.load_settings()

        # Top navigation bar
        nav = tk.Frame(self, bg=BG_HEADER, padx=16, pady=10)
        nav.pack(fill="x")
        tk.Label(
            nav,
            text="PS2Tool_2027",
            bg=BG_HEADER,
            fg="#FFFFFF",
            font=("TkDefaultFont", 13, "bold"),
        ).pack(side="left")
        tk.Label(
            nav,
            text="Video Splitters & Disc Image Converters",
            bg=BG_HEADER,
            fg="#9CA3AF",
            font=("TkDefaultFont", 10),
        ).pack(side="left", padx=(12, 0))

        ttk.Button(nav, text="Settings & Tools", command=lambda: self.show_page("settings")).pack(
            side="right"
        )
        ttk.Button(nav, text="Dashboard", command=self.show_dashboard).pack(
            side="right", padx=(0, 8)
        )

        # Page container
        self.container = ttk.Frame(self)
        self.container.pack(fill="both", expand=True)

        self.pages: dict[str, ttk.Frame] = {
            "dashboard": DashboardPage(self.container, self),
            "mp4_splitter": VideoSplitterPage(self.container, self, "MP4", "mp4"),
            "mkv_splitter": VideoSplitterPage(self.container, self, "MKV", "mkv"),
            "avi_splitter": VideoSplitterPage(self.container, self, "AVI", "avi"),
            "bin_combine": BinCombinePage(self.container, self),
            "bin_to_vcd": BinCueToVcdPage(self.container, self),
            "vcd_to_bin": VcdToBinCuePage(self.container, self),
            "bin_to_iso": BinCueToIsoPage(self.container, self),
            "iso_to_zso": IsoToZsoPage(self.container, self),
            "zso_to_iso": ZsoToIsoPage(self.container, self),
            "iso_to_chd": IsoToChdPage(self.container, self),
            "chd_to_iso": ChdToIsoPage(self.container, self),
            "zip_tool": ZipToolPage(self.container, self),
            "settings": SettingsPage(self.container, self),
        }
        self._current_page: ttk.Frame | None = None
        self.show_dashboard()

    def show_dashboard(self) -> None:
        dash = self.pages["dashboard"]
        if isinstance(dash, DashboardPage):
            dash.render_cards()
        self.show_page("dashboard")

    def show_page(self, key: str) -> None:
        if self._current_page is not None:
            self._current_page.pack_forget()
        page = self.pages[key]
        if isinstance(page, SettingsPage):
            page.refresh_status()
        page.pack(fill="both", expand=True)
        self._current_page = page


def main() -> None:
    app = PS2ToolsApp()
    app.mainloop()


if __name__ == "__main__":
    main()
