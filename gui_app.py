"""
Windows Desktop GUI for the Forensic Partial Data Recovery + AI Reconstruction System.
Allows full USB pendrive recovery, single-file AI repair, and safe container simulation
without requiring any terminal commands.
"""

from __future__ import annotations

import ctypes
import difflib
import json
import os
import queue
import shutil
import string
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any, Dict, List, Optional, Tuple

from core_engine import (
    BASE_DIR,
    CARVED_DIR,
    DAMAGE_MAPS_DIR,
    DEFAULT_API_KEY,
    EVALUATION_DIR,
    FALLBACK_MODEL,
    GROUND_TRUTH_DIR,
    MANIFEST_PATH,
    OUTPUT_DIR,
    PRIMARY_MODEL,
    RECONSTRUCTED_DIR,
    apply_bit_level_overwrite,
    apply_controlled_overwrite,
    apply_new_file_head_overwrite,
    bytes_to_bit_preview,
    bytes_to_hex_preview,
    carve_device_or_image,
    carve_plaintext_by_anchor,
    carve_plaintext_heuristic,
    create_simulated_disk_image,
    ensure_output_dirs,
    generate_ground_truth_dataset,
    write_dataset_to_disk,
)
from ai_recovery import (
    GeminiReconstructor,
    compute_bleu_score,
    compute_levenshtein,
    compute_rouge_l,
    compute_word_metrics,
    detect_corrupted_spans_for_real_file,
    run_evaluation_pipeline,
    run_gap_detection_batch,
    run_reconstruction_batch,
)


# ---------------------------------------------------------------------------
# Windows Platform Helpers (DPI, Admin check, Elevation, Drive Detection)
# ---------------------------------------------------------------------------

def enable_high_dpi() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def is_admin() -> bool:
    if sys.platform != "win32":
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin() -> bool:
    if sys.platform != "win32":
        return False
    script = str(Path(__file__).resolve())
    ret = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", sys.executable, f'"{script}"', str(BASE_DIR), 1
    )
    return ret > 32


def format_bytes(size_b: int) -> str:
    if size_b <= 0:
        return "Unknown"
    if size_b >= 1024 ** 3:
        return f"{size_b / (1024 ** 3):.2f} GiB"
    if size_b >= 1024 ** 2:
        return f"{size_b / (1024 ** 2):.2f} MiB"
    if size_b >= 1024:
        return f"{size_b / 1024:.2f} KiB"
    return f"{size_b} B"


def list_windows_drives() -> List[Tuple[str, str, int]]:
    """
    Returns list of (display_label, device_path, drive_type).
    drive_type: 2 = Removable USB, 3 = Fixed Disk.
    """
    drives: List[Tuple[str, str, int]] = []
    if sys.platform != "win32":
        return drives

    try:
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        for idx, letter in enumerate(string.ascii_uppercase):
            if not (bitmask & (1 << idx)):
                continue
            root = f"{letter}:\\"
            dtype = ctypes.windll.kernel32.GetDriveTypeW(root)
            if dtype not in (2, 3, 4):
                continue
            type_label = {2: "USB / Removable", 3: "Local Disk", 4: "Network"}.get(dtype, "Drive")
            try:
                total = shutil.disk_usage(root).total
                size_str = format_bytes(total)
            except Exception:
                size_str = "Unknown size"

            dev_path = rf"\\.\{letter}:"
            display = f"{letter}:  [{type_label} - {size_str}]"
            drives.append((display, dev_path, dtype))
    except Exception:
        pass

    # Put Removable USB drives at the top
    drives.sort(key=lambda item: (0 if item[2] == 2 else 1, item[0]))
    return drives


# ---------------------------------------------------------------------------
# Main Application GUI
# ---------------------------------------------------------------------------

class RecoveryApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Forensic Data Recovery + AI Reconstruction (CSE 3200)")
        self.geometry("1080x760")
        self.minsize(920, 640)

        self.ui_queue: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.active_worker: Optional[threading.Thread] = None

        self.drive_map: Dict[str, str] = {}
        self.last_reconstructed_text: str = ""
        self.last_carved_text: str = ""

        # Shared settings variables
        self.api_key_var = tk.StringVar(value=DEFAULT_API_KEY)
        self.primary_model_var = tk.StringVar(value=PRIMARY_MODEL)
        self.fallback_model_var = tk.StringVar(value=FALLBACK_MODEL)

        self._setup_styles()
        self._build_header()
        self._build_tabs()
        self._build_footer()

        self._refresh_drives()
        self.after(100, self._poll_queue)
        self.lift()
        self.attributes("-topmost", True)
        self.after(250, lambda: self.attributes("-topmost", False))

    def _setup_styles(self) -> None:
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        bg_main = "#F4F6F9"
        bg_card = "#FFFFFF"
        accent = "#1E62D0"
        text_dark = "#1F2937"

        self.configure(bg=bg_main)
        style.configure("TFrame", background=bg_main)
        style.configure("Card.TFrame", background=bg_card, relief="flat")
        style.configure("TLabel", background=bg_main, foreground=text_dark, font=("Segoe UI", 10))
        style.configure("Card.TLabel", background=bg_card, foreground=text_dark, font=("Segoe UI", 10))
        style.configure("Header.TLabel", background="#111827", foreground="#FFFFFF", font=("Segoe UI", 14, "bold"))
        style.configure("SubHeader.TLabel", background="#111827", foreground="#9CA3AF", font=("Segoe UI", 9))
        style.configure("Section.TLabel", background=bg_card, foreground="#111827", font=("Segoe UI", 10, "bold"))
        style.configure("Hint.TLabel", background=bg_card, foreground="#6B7280", font=("Segoe UI", 9))
        style.configure("Safe.TLabel", background="#ECFDF5", foreground="#065F46", font=("Segoe UI", 9, "bold"))
        style.configure("TButton", font=("Segoe UI", 10), padding=(10, 5))
        style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"), padding=(14, 7))
        style.configure("TNotebook", background=bg_main)
        style.configure("TNotebook.Tab", font=("Segoe UI", 10, "bold"), padding=(14, 7))

    def _build_header(self) -> None:
        hdr = tk.Frame(self, bg="#111827", padx=18, pady=12)
        hdr.pack(fill="x")

        left = tk.Frame(hdr, bg="#111827")
        left.pack(side="left", fill="x", expand=True)
        ttk.Label(
            left,
            text="Forensic Partial Data Recovery + AI Reconstruction",
            style="Header.TLabel",
        ).pack(anchor="w")
        ttk.Label(
            left,
            text="Read-Only Raw Sector Carving & Gemini Fill-in-the-Middle Restoration",
            style="SubHeader.TLabel",
        ).pack(anchor="w")

        right = tk.Frame(hdr, bg="#111827")
        right.pack(side="right")

        admin = is_admin()
        if admin:
            badge = tk.Label(
                right,
                text="  Administrator Mode: Active  ",
                bg="#065F46",
                fg="#ECFDF5",
                font=("Segoe UI", 9, "bold"),
                pady=5,
                padx=8,
            )
            badge.pack(side="right")
        else:
            btn = tk.Button(
                right,
                text="Standard Mode — Click to Restart as Admin (Required for USB)",
                bg="#B45309",
                fg="#FFFFFF",
                activebackground="#92400E",
                activeforeground="#FFFFFF",
                font=("Segoe UI", 9, "bold"),
                relief="flat",
                cursor="hand2",
                padx=10,
                pady=5,
                command=self._on_elevate_admin,
            )
            btn.pack(side="right")

    def _build_tabs(self) -> None:
        container = ttk.Frame(self, padding=(12, 10, 12, 6))
        container.pack(fill="both", expand=True)

        self.notebook = ttk.Notebook(container)
        self.notebook.pack(fill="both", expand=True)

        self.tab_auto = ttk.Frame(self.notebook, padding=10)
        self.tab_usb = ttk.Frame(self.notebook, padding=10)
        self.tab_file = ttk.Frame(self.notebook, padding=10)
        self.tab_sim = ttk.Frame(self.notebook, padding=10)
        self.tab_settings = ttk.Frame(self.notebook, padding=10)

        self.notebook.add(self.tab_auto, text="  1. Overwrite & AI Recovery (Auto)  ")
        self.notebook.add(self.tab_usb, text="  2. USB Raw Sector Scanner  ")
        self.notebook.add(self.tab_file, text="  3. Single File AI Repair  ")
        self.notebook.add(self.tab_sim, text="  4. Batch Dataset Simulation  ")
        self.notebook.add(self.tab_settings, text="  Settings  ")

        self._build_auto_tab()
        self._build_usb_tab()
        self._build_file_tab()
        self._build_sim_tab()
        self._build_settings_tab()

    # -----------------------------------------------------------------------
    # TAB 1: Automated Delete + Bit-Overwrite + AI Recovery
    # -----------------------------------------------------------------------
    def _build_auto_tab(self) -> None:
        card = ttk.Frame(self.tab_auto, style="Card.TFrame", padding=12)
        card.pack(fill="x", pady=(0, 8))

        info_lbl = tk.Label(
            card,
            text=(
                "AUTOMATED WORKFLOW: Load your file (e.g. ruet_3200.txt), simulate deletion + raw bit-string overwrite "
                "inside an isolated USB container (100% safe for other files), then carve and recover the disturbed part with Gemini AI."
            ),
            bg="#EFF6FF",
            fg="#1E3A8A",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            padx=10,
            pady=5,
        )
        info_lbl.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 8))

        # Row 1: Source File Picker
        ttk.Label(card, text="Source Text File:", style="Section.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.auto_src_var = tk.StringVar()
        ttk.Entry(card, textvariable=self.auto_src_var, width=52).grid(
            row=1, column=1, sticky="ew", pady=4
        )
        src_btns = ttk.Frame(card, style="Card.TFrame")
        src_btns.grid(row=1, column=2, columnspan=2, sticky="w", padx=(8, 0))
        ttk.Button(src_btns, text="Browse .txt...", command=self._browse_auto_source).pack(side="left", padx=(0, 5))
        ttk.Button(src_btns, text="Load RUET 3200 Sample", command=self._load_ruet_sample).pack(side="left")

        # Row 2: Container Location (auto-prefers F:\recovery_test if F:\ is accessible)
        default_container = OUTPUT_DIR / "usb_bit_experiment.img"
        try:
            if os.path.isdir("F:\\") and os.access("F:\\", os.W_OK):
                default_container = Path("F:/recovery_test/usb_bit_experiment.img")
        except Exception:
            pass
        ttk.Label(card, text="USB Container (.img):", style="Section.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.auto_container_var = tk.StringVar(value=str(default_container))
        ttk.Entry(card, textvariable=self.auto_container_var, width=52).grid(
            row=2, column=1, sticky="ew", pady=4
        )
        ttk.Button(card, text="Browse...", command=self._browse_auto_container).grid(
            row=2, column=2, sticky="w", padx=(8, 0)
        )

        # Row 3: Overwrite Mode + Percentage
        ttk.Label(card, text="Overwrite Mode:", style="Section.TLabel").grid(
            row=3, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.auto_mode_var = tk.StringVar(value="New Same-Name File Overwrite (5-6 words at start)")
        ttk.Combobox(
            card,
            textvariable=self.auto_mode_var,
            state="readonly",
            values=[
                "New Same-Name File Overwrite (5-6 words at start)",
                "Bit-Flip (Invert Bits: XOR 0xFF)",
                "Bit-Flip (Alternating: XOR 0xAA)",
                "Random Byte Overwrite",
                "Zero-Fill (00000000 bits)",
            ],
            width=44,
        ).grid(row=3, column=1, sticky="w", pady=4)

        pct_wrap = ttk.Frame(card, style="Card.TFrame")
        pct_wrap.grid(row=3, column=2, columnspan=2, sticky="ew", padx=(8, 0))
        ttk.Label(pct_wrap, text="Bit Mode %:", style="Section.TLabel").pack(side="left", padx=(0, 6))
        self.auto_pct_var = tk.DoubleVar(value=20.0)
        ttk.Scale(pct_wrap, from_=5, to=45, variable=self.auto_pct_var, orient="horizontal", length=120).pack(side="left")
        self.auto_pct_lbl = ttk.Label(pct_wrap, text="20%", style="Card.TLabel", width=5)
        self.auto_pct_lbl.pack(side="left", padx=(6, 0))
        self.auto_pct_var.trace_add(
            "write", lambda *_: self.auto_pct_lbl.config(text=f"{self.auto_pct_var.get():.0f}%")
        )

        # Row 4: New Same-Name File Text (5-6 words)
        ttk.Label(card, text="New File Text (5-6 words):", style="Section.TLabel").grid(
            row=4, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.auto_new_text_var = tk.StringVar(value="hello ruetians we are here to explore")
        ttk.Entry(card, textvariable=self.auto_new_text_var, width=52).grid(
            row=4, column=1, sticky="ew", pady=4
        )
        ttk.Label(
            card,
            text="(Overwrites start of old deleted file when reusing filename)",
            style="Hint.TLabel",
        ).grid(row=4, column=2, columnspan=2, sticky="w", padx=(8, 0))

        # Row 5-6: Options
        self.auto_delete_src_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            card,
            text="Also delete selected source .txt and replace with same-name new file on disk",
            variable=self.auto_delete_src_var,
        ).grid(row=5, column=1, columnspan=3, sticky="w", pady=2)

        self.auto_blind_ai_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            card,
            text="Blind AI Gap Detection (AI reconstructs without peeking at original file)",
            variable=self.auto_blind_ai_var,
        ).grid(row=6, column=1, columnspan=3, sticky="w", pady=2)

        card.columnconfigure(1, weight=1)

        # Action Bar
        act = ttk.Frame(self.tab_auto)
        act.pack(fill="x", pady=(0, 8))

        self.btn_auto_run = ttk.Button(
            act,
            text="Delete, Overwrite & Recover with AI",
            style="Primary.TButton",
            command=self._start_auto_overwrite_recovery,
        )
        self.btn_auto_run.pack(side="left", padx=(0, 10))
        ttk.Button(act, text="Save AI Enhanced Text As...", command=self._save_auto_result).pack(side="left", padx=(0, 10))

        self.auto_status_var = tk.StringVar(value="Load a file (or use sample), type 5-6 new words, and click Run.")
        ttk.Label(act, textvariable=self.auto_status_var).pack(side="left")

        # Sub-tabs for clear visual comparison
        nb = ttk.Notebook(self.tab_auto)
        nb.pack(fill="both", expand=True)

        t_input = ttk.Frame(nb, padding=6)
        t_compare = ttk.Frame(nb, padding=6)
        t_bits = ttk.Frame(nb, padding=6)
        t_metrics = ttk.Frame(nb, padding=6)

        nb.add(t_input, text="  1. Original Input Text  ")
        nb.add(t_compare, text="  2. Recovery Output vs AI Enhanced Output  ")
        nb.add(t_bits, text="  3. Bit-String Mutation & Masked Prompt  ")
        nb.add(t_metrics, text="  4. Pipeline Log & Accuracy  ")

        self.auto_input_box = scrolledtext.ScrolledText(t_input, wrap="word", font=("Consolas", 10))
        self.auto_input_box.pack(fill="both", expand=True)
        self._load_ruet_sample()

        # Side-by-side comparison pane
        cmp_panes = ttk.PanedWindow(t_compare, orient="horizontal")
        cmp_panes.pack(fill="both", expand=True)

        left_cmp = ttk.LabelFrame(cmp_panes, text="Raw Recovery Output (Carved from Disk)", padding=6)
        right_cmp = ttk.LabelFrame(cmp_panes, text="AI Enhanced Output (Gemini Restored)", padding=6)
        cmp_panes.add(left_cmp, weight=1)
        cmp_panes.add(right_cmp, weight=1)

        self.auto_raw_badge_var = tk.StringVar(value="Raw Carved Accuracy: --")
        tk.Label(
            left_cmp,
            textvariable=self.auto_raw_badge_var,
            bg="#FEF3C7",
            fg="#92400E",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            padx=8,
            pady=4,
        ).pack(fill="x", pady=(0, 4))
        self.auto_raw_cmp_box = scrolledtext.ScrolledText(left_cmp, wrap="word", font=("Consolas", 10))
        self.auto_raw_cmp_box.pack(fill="both", expand=True)

        self.auto_ai_badge_var = tk.StringVar(value="AI Enhanced Accuracy: --")
        tk.Label(
            right_cmp,
            textvariable=self.auto_ai_badge_var,
            bg="#DCFCE7",
            fg="#166534",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            padx=8,
            pady=4,
        ).pack(fill="x", pady=(0, 4))
        self.auto_rec_box = scrolledtext.ScrolledText(right_cmp, wrap="word", font=("Consolas", 10))
        self.auto_rec_box.pack(fill="both", expand=True)

        self.auto_bits_box = scrolledtext.ScrolledText(t_bits, wrap="word", font=("Consolas", 9), bg="#0F172A", fg="#E2E8F0")
        self.auto_bits_box.pack(fill="both", expand=True)

        self.auto_log_box = scrolledtext.ScrolledText(t_metrics, wrap="word", font=("Consolas", 9), bg="#111827", fg="#E5E7EB")
        self.auto_log_box.pack(fill="both", expand=True)
        self.auto_nb = nb

    # -----------------------------------------------------------------------
    # TAB 1: USB Deleted File Recovery
    # -----------------------------------------------------------------------
    def _build_usb_tab(self) -> None:
        # Top Configuration Card
        card = ttk.Frame(self.tab_usb, style="Card.TFrame", padding=14)
        card.pack(fill="x", pady=(0, 8))

        safe_banner = tk.Label(
            card,
            text="SAFE READ-ONLY MODE: Scanning a USB drive only reads sectors. Your existing important files are never modified or formatted.",
            bg="#ECFDF5",
            fg="#065F46",
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            padx=10,
            pady=5,
        )
        safe_banner.grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 10))

        # Row 1: Drive / Image
        ttk.Label(card, text="Target USB Drive / Image:", style="Section.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.usb_source_var = tk.StringVar()
        self.usb_drive_combo = ttk.Combobox(
            card, textvariable=self.usb_source_var, width=48
        )
        self.usb_drive_combo.grid(row=1, column=1, sticky="ew", pady=4)

        btn_frame_src = ttk.Frame(card, style="Card.TFrame")
        btn_frame_src.grid(row=1, column=2, columnspan=2, sticky="w", padx=(8, 0))
        ttk.Button(btn_frame_src, text="Refresh Drives", command=self._refresh_drives).pack(side="left", padx=(0, 5))
        ttk.Button(btn_frame_src, text="Browse .img...", command=self._browse_usb_image).pack(side="left")

        # Row 2: Anchor Keyword / Phrase
        ttk.Label(card, text="Search Keyword / Phrase:", style="Section.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.usb_anchor_var = tk.StringVar(value="RUET CSE course 3200")
        ttk.Entry(card, textvariable=self.usb_anchor_var, width=50).grid(
            row=2, column=1, sticky="ew", pady=4
        )
        ttk.Label(
            card,
            text="(Phrase inside your deleted file; leave blank for blind scan)",
            style="Hint.TLabel",
        ).grid(row=2, column=2, columnspan=2, sticky="w", padx=(8, 0))

        # Row 3: Scan Limit & AI Toggle
        ttk.Label(card, text="Scan Depth:", style="Section.TLabel").grid(
            row=3, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.usb_scan_limit_var = tk.StringVar(value="Smart Fast Scan (Deleted & Unallocated, ~2s)")
        limit_combo = ttk.Combobox(
            card,
            textvariable=self.usb_scan_limit_var,
            state="readonly",
            values=[
                "Smart Fast Scan (Deleted & Unallocated, ~2s)",
                "First 512 MB",
                "First 2048 MB",
                "Full Drive Deep Scan (All GB, Slow)",
            ],
            width=42,
        )
        limit_combo.grid(row=3, column=1, sticky="w", pady=4)

        self.usb_use_ai_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            card,
            text="Run Gemini AI Reconstruction after carving",
            variable=self.usb_use_ai_var,
        ).grid(row=3, column=2, columnspan=2, sticky="w", padx=(8, 0))

        # Row 4: Optional Original File
        ttk.Label(card, text="Original File (Optional):", style="Section.TLabel").grid(
            row=4, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.usb_orig_var = tk.StringVar()
        ttk.Entry(card, textvariable=self.usb_orig_var, width=50).grid(
            row=4, column=1, sticky="ew", pady=4
        )
        orig_btns = ttk.Frame(card, style="Card.TFrame")
        orig_btns.grid(row=4, column=2, columnspan=2, sticky="w", padx=(8, 0))
        ttk.Button(orig_btns, text="Browse .txt...", command=self._browse_usb_original).pack(side="left", padx=(0, 5))
        ttk.Button(orig_btns, text="Clear", command=lambda: self.usb_orig_var.set("")).pack(side="left")

        # Row 5: Optional Overwriting New File Text
        ttk.Label(card, text="New Overwriting Text (Optional):", style="Section.TLabel").grid(
            row=5, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.usb_overwrite_prefix_var = tk.StringVar()
        ttk.Entry(card, textvariable=self.usb_overwrite_prefix_var, width=50).grid(
            row=5, column=1, sticky="ew", pady=4
        )
        ttk.Label(
            card,
            text="(If same-name file created, enter its short text so AI masks it)",
            style="Hint.TLabel",
        ).grid(row=5, column=2, columnspan=2, sticky="w", padx=(8, 0))

        card.columnconfigure(1, weight=1)

        # Action & Progress Bar Row
        act = ttk.Frame(self.tab_usb)
        act.pack(fill="x", pady=(0, 8))

        self.btn_usb_start = ttk.Button(
            act,
            text="Scan USB & Recover File",
            style="Primary.TButton",
            command=self._start_usb_recovery,
        )
        self.btn_usb_start.pack(side="left", padx=(0, 8))

        self.btn_usb_cancel = ttk.Button(
            act, text="Cancel", state="disabled", command=self._cancel_operation
        )
        self.btn_usb_cancel.pack(side="left", padx=(0, 12))

        self.usb_progress = ttk.Progressbar(act, mode="determinate", maximum=100)
        self.usb_progress.pack(side="left", fill="x", expand=True, padx=(0, 10))

        self.usb_status_var = tk.StringVar(value="Ready.")
        ttk.Label(act, textvariable=self.usb_status_var, width=32).pack(side="right")

        # Output Results Notebook (Side-by-side comparison + Logs)
        res_nb = ttk.Notebook(self.tab_usb)
        res_nb.pack(fill="both", expand=True)

        tab_cmp = ttk.Frame(res_nb, padding=6)
        tab_log = ttk.Frame(res_nb, padding=6)

        res_nb.add(tab_cmp, text="  Recovery Output vs AI Enhanced Output  ")
        res_nb.add(tab_log, text="  Recovery Log & Metrics  ")

        usb_panes = ttk.PanedWindow(tab_cmp, orient="horizontal")
        usb_panes.pack(fill="both", expand=True)

        left_u = ttk.LabelFrame(usb_panes, text="Raw Recovery Output (Carved from USB)", padding=6)
        right_u = ttk.LabelFrame(usb_panes, text="AI Enhanced Output (Gemini Restored)", padding=6)
        usb_panes.add(left_u, weight=1)
        usb_panes.add(right_u, weight=1)

        self.usb_carved_text = scrolledtext.ScrolledText(left_u, wrap="word", font=("Consolas", 10))
        self.usb_carved_text.pack(fill="both", expand=True)

        self.usb_rec_text = scrolledtext.ScrolledText(right_u, wrap="word", font=("Consolas", 10))
        self.usb_rec_text.pack(fill="both", expand=True)

        self.usb_log_text = scrolledtext.ScrolledText(
            tab_log, wrap="word", font=("Consolas", 9), bg="#111827", fg="#E5E7EB"
        )
        self.usb_log_text.pack(fill="both", expand=True)

        # Save / Open Output row
        btm = ttk.Frame(self.tab_usb)
        btm.pack(fill="x", pady=(6, 0))
        ttk.Button(btm, text="Save Recovered Text As...", command=self._save_recovered_file).pack(side="left", padx=(0, 8))
        ttk.Button(btm, text="Open Output Folder", command=self._open_output_folder).pack(side="left")

    # -----------------------------------------------------------------------
    # TAB 2: Single File AI Repair
    # -----------------------------------------------------------------------
    def _build_file_tab(self) -> None:
        card = ttk.Frame(self.tab_file, style="Card.TFrame", padding=14)
        card.pack(fill="x", pady=(0, 8))

        ttk.Label(card, text="Damaged / Corrupted Text File:", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.file_damaged_var = tk.StringVar()
        ttk.Entry(card, textvariable=self.file_damaged_var, width=54).grid(
            row=0, column=1, sticky="ew", pady=4
        )
        ttk.Button(
            card, text="Browse Damaged .txt...", command=self._browse_damaged_file
        ).grid(row=0, column=2, sticky="w", padx=(8, 0))

        ttk.Label(card, text="Original File (Optional):", style="Section.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.file_orig_var = tk.StringVar()
        ttk.Entry(card, textvariable=self.file_orig_var, width=54).grid(
            row=1, column=1, sticky="ew", pady=4
        )
        f_btns = ttk.Frame(card, style="Card.TFrame")
        f_btns.grid(row=1, column=2, sticky="w", padx=(8, 0))
        ttk.Button(f_btns, text="Browse Original...", command=self._browse_file_original).pack(side="left", padx=(0, 5))
        ttk.Button(f_btns, text="Clear", command=lambda: self.file_orig_var.set("")).pack(side="left")

        card.columnconfigure(1, weight=1)

        act = ttk.Frame(self.tab_file)
        act.pack(fill="x", pady=(0, 8))
        self.btn_file_repair = ttk.Button(
            act,
            text="Detect Gaps & Repair with AI",
            style="Primary.TButton",
            command=self._start_file_repair,
        )
        self.btn_file_repair.pack(side="left", padx=(0, 10))
        ttk.Button(
            act,
            text="Save Repaired Text As...",
            command=self._save_file_tab_result,
        ).pack(side="left", padx=(0, 10))
        self.file_status_var = tk.StringVar(value="Select a damaged text file to reconstruct.")
        ttk.Label(act, textvariable=self.file_status_var).pack(side="left")

        panes = ttk.PanedWindow(self.tab_file, orient="horizontal")
        panes.pack(fill="both", expand=True)

        left_f = ttk.LabelFrame(panes, text="Masked Input (Gaps Detected)", padding=6)
        right_f = ttk.LabelFrame(panes, text="AI Reconstructed Output", padding=6)
        panes.add(left_f, weight=1)
        panes.add(right_f, weight=1)

        self.file_masked_box = scrolledtext.ScrolledText(left_f, wrap="word", font=("Consolas", 10))
        self.file_masked_box.pack(fill="both", expand=True)

        self.file_reconstructed_box = scrolledtext.ScrolledText(right_f, wrap="word", font=("Consolas", 10))
        self.file_reconstructed_box.pack(fill="both", expand=True)

    # -----------------------------------------------------------------------
    # TAB 3: Safe Container Simulation
    # -----------------------------------------------------------------------
    def _build_sim_tab(self) -> None:
        card = ttk.Frame(self.tab_sim, style="Card.TFrame", padding=14)
        card.pack(fill="x", pady=(0, 8))

        ttk.Label(card, text="Container Image Path (.img):", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.sim_path_var = tk.StringVar(value=str(OUTPUT_DIR / "simulated_usb.img"))
        ttk.Entry(card, textvariable=self.sim_path_var, width=54).grid(
            row=0, column=1, sticky="ew", pady=4
        )
        ttk.Button(card, text="Save As...", command=self._browse_sim_path).grid(
            row=0, column=2, sticky="w", padx=(8, 0)
        )

        ttk.Label(card, text="Container Size (MiB):", style="Section.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.sim_size_var = tk.IntVar(value=16)
        ttk.Spinbox(card, from_=4, to=256, textvariable=self.sim_size_var, width=10).grid(
            row=1, column=1, sticky="w", pady=4
        )

        ttk.Label(card, text="Overwrite Corruption %:", style="Section.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=4
        )
        self.sim_pct_var = tk.DoubleVar(value=20.0)
        pct_frame = ttk.Frame(card, style="Card.TFrame")
        pct_frame.grid(row=2, column=1, sticky="ew", pady=4)
        ttk.Scale(pct_frame, from_=5, to=50, variable=self.sim_pct_var, orient="horizontal").pack(
            side="left", fill="x", expand=True, padx=(0, 10)
        )
        self.sim_pct_label = ttk.Label(pct_frame, text="20%", style="Card.TLabel", width=6)
        self.sim_pct_label.pack(side="left")
        self.sim_pct_var.trace_add(
            "write", lambda *_: self.sim_pct_label.config(text=f"{self.sim_pct_var.get():.0f}%")
        )

        card.columnconfigure(1, weight=1)

        act = ttk.Frame(self.tab_sim)
        act.pack(fill="x", pady=(0, 8))
        self.btn_sim_run = ttk.Button(
            act,
            text="Run Full Simulation & Evaluation",
            style="Primary.TButton",
            command=self._start_simulation,
        )
        self.btn_sim_run.pack(side="left", padx=(0, 10))
        ttk.Button(act, text="Open Evaluation Folder", command=lambda: self._open_folder(EVALUATION_DIR)).pack(side="left")

        self.sim_log = scrolledtext.ScrolledText(
            self.tab_sim, wrap="word", font=("Consolas", 9), bg="#111827", fg="#E5E7EB"
        )
        self.sim_log.pack(fill="both", expand=True)

    # -----------------------------------------------------------------------
    # TAB 4: Settings
    # -----------------------------------------------------------------------
    def _build_settings_tab(self) -> None:
        card = ttk.Frame(self.tab_settings, style="Card.TFrame", padding=16)
        card.pack(fill="x")

        ttk.Label(card, text="Gemini API Key:", style="Section.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=6
        )
        self.api_entry = ttk.Entry(card, textvariable=self.api_key_var, show="*", width=55)
        self.api_entry.grid(row=0, column=1, sticky="ew", pady=6)
        self.show_key_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            card,
            text="Show",
            variable=self.show_key_var,
            command=lambda: self.api_entry.config(show="" if self.show_key_var.get() else "*"),
        ).grid(row=0, column=2, padx=(8, 0))

        ttk.Label(card, text="Primary Model:", style="Section.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=6
        )
        ttk.Entry(card, textvariable=self.primary_model_var, width=40).grid(
            row=1, column=1, sticky="w", pady=6
        )

        ttk.Label(card, text="Fallback Model:", style="Section.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=6
        )
        ttk.Entry(card, textvariable=self.fallback_model_var, width=40).grid(
            row=2, column=1, sticky="w", pady=6
        )
        card.columnconfigure(1, weight=1)

    def _build_footer(self) -> None:
        footer = tk.Frame(self, bg="#E5E7EB", padx=12, pady=4)
        footer.pack(fill="x", side="bottom")
        tk.Label(
            footer,
            text=f"Output Directory: {OUTPUT_DIR}",
            bg="#E5E7EB",
            fg="#374151",
            font=("Segoe UI", 8),
        ).pack(side="left")

    # -----------------------------------------------------------------------
    # UI Event Helpers
    # -----------------------------------------------------------------------
    def _on_elevate_admin(self) -> None:
        if relaunch_as_admin():
            self.destroy()
        else:
            messagebox.showerror(
                "Elevation Cancelled",
                "Administrator permission was declined or failed. Raw USB scanning on Windows requires Administrator access.",
            )

    def _refresh_drives(self) -> None:
        drives = list_windows_drives()
        self.drive_map.clear()
        labels: List[str] = []
        for display, dev_path, _dtype in drives:
            self.drive_map[display] = dev_path
            labels.append(display)

        self.usb_drive_combo["values"] = labels
        if labels:
            # Auto-select first drive (Removable USBs are sorted first)
            self.usb_source_var.set(labels[0])

    def _browse_auto_source(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Source Text File (e.g. ruet_3200.txt)",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
        )
        if path:
            self.auto_src_var.set(path)
            content = Path(path).read_text(encoding="utf-8", errors="replace")
            self.auto_input_box.delete("1.0", "end")
            self.auto_input_box.insert("1.0", content)

    def _load_ruet_sample(self) -> None:
        sample = (
            "RUET CSE Course 3200: Software Development Project Report\n"
            "Department of Computer Science and Engineering\n"
            "Rajshahi University of Engineering & Technology (RUET)\n\n"
            "Project Overview:\n"
            "In CSE 3200, we designed and implemented a Forensic Partial Data Recovery and AI Reconstruction System. "
            "The goal of this system is to recover deleted or partially overwritten text documents from USB flash drives "
            "and raw disk images without formatting the storage device.\n\n"
            "How Storage Recovery Works:\n"
            "When a file is deleted from a pendrive, the filesystem only marks its cluster entries as free in the allocation "
            "table while the actual bytes remain inside the NAND flash memory until overwritten by new data. If a new file "
            "overwrites the beginning of that cluster, raw sector carving can still extract the surviving tail bytes. "
            "By combining deterministic gap detection with Gemini AI fill-in-the-middle reconstruction, the missing or "
            "disturbed text can be restored from the surrounding technical context."
        )
        self.auto_input_box.delete("1.0", "end")
        self.auto_input_box.insert("1.0", sample)

    def _browse_auto_container(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Choose Isolated Container Image Location",
            defaultextension=".img",
            filetypes=[("Disk Image", "*.img"), ("All Files", "*.*")],
        )
        if path:
            self.auto_container_var.set(path)

    def _save_auto_result(self) -> None:
        text = self.auto_rec_box.get("1.0", "end-1c")
        if not text.strip():
            messagebox.showinfo("Nothing to Save", "Run the automated overwrite & recovery first.")
            return
        path = filedialog.asksaveasfilename(
            title="Save AI Recovered Document",
            defaultextension=".txt",
            initialfile="ruet_3200_recovered.txt",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
        )
        if path:
            Path(path).write_text(text, encoding="utf-8")
            messagebox.showinfo("Saved", f"Recovered document saved to:\n{path}")

    def _browse_usb_image(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Disk Image File",
            filetypes=[("Disk Images", "*.img *.bin *.dd *.raw"), ("All Files", "*.*")],
        )
        if path:
            self.usb_source_var.set(path)

    def _browse_usb_original(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Original Ground-Truth File",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
        )
        if path:
            self.usb_orig_var.set(path)

    def _browse_damaged_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Damaged Text File",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
        )
        if path:
            self.file_damaged_var.set(path)

    def _browse_file_original(self) -> None:
        path = filedialog.askopenfilename(
            title="Select Original File (Optional)",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
        )
        if path:
            self.file_orig_var.set(path)

    def _browse_sim_path(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Choose Container Image Location",
            defaultextension=".img",
            filetypes=[("Disk Image", "*.img"), ("All Files", "*.*")],
        )
        if path:
            self.sim_path_var.set(path)

    def _open_folder(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(folder))

    def _open_output_folder(self) -> None:
        self._open_folder(OUTPUT_DIR)

    def _save_recovered_file(self) -> None:
        text = self.usb_rec_text.get("1.0", "end-1c")
        if not text.strip():
            text = self.usb_carved_text.get("1.0", "end-1c")
        if not text.strip():
            messagebox.showinfo("Nothing to Save", "Run a recovery scan first.")
            return
        path = filedialog.asksaveasfilename(
            title="Save Recovered Text File",
            defaultextension=".txt",
            initialfile="recovered_document.txt",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
        )
        if path:
            Path(path).write_text(text, encoding="utf-8")
            messagebox.showinfo("Saved", f"Recovered file saved to:\n{path}")

    def _save_file_tab_result(self) -> None:
        text = self.file_reconstructed_box.get("1.0", "end-1c")
        if not text.strip():
            messagebox.showinfo("Nothing to Save", "Repair a file first.")
            return
        path = filedialog.asksaveasfilename(
            title="Save Repaired Text File",
            defaultextension=".txt",
            initialfile="repaired_document.txt",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
        )
        if path:
            Path(path).write_text(text, encoding="utf-8")
            messagebox.showinfo("Saved", f"Repaired file saved to:\n{path}")

    def _cancel_operation(self) -> None:
        self.cancel_event.set()
        self.usb_status_var.set("Cancelling...")

    def _is_busy(self) -> bool:
        return self.active_worker is not None and self.active_worker.is_alive()

    # -----------------------------------------------------------------------
    # Queue / Thread-Safe UI Updates
    # -----------------------------------------------------------------------
    def _log_auto(self, msg: str) -> None:
        self.ui_queue.put(("auto_log", msg))

    def _log_usb(self, msg: str) -> None:
        self.ui_queue.put(("usb_log", msg))

    def _log_sim(self, msg: str) -> None:
        self.ui_queue.put(("sim_log", msg))

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "auto_log":
                    self.auto_log_box.insert("end", payload + "\n")
                    self.auto_log_box.see("end")
                elif kind == "auto_status":
                    self.auto_status_var.set(payload)
                elif kind == "auto_done":
                    raw_txt, rec_txt, raw_badge, ai_badge, bits_report, status_msg = payload
                    self.auto_raw_cmp_box.delete("1.0", "end")
                    self.auto_raw_cmp_box.insert("1.0", raw_txt)
                    self.auto_raw_badge_var.set(raw_badge)
                    self.auto_rec_box.delete("1.0", "end")
                    self.auto_rec_box.insert("1.0", rec_txt)
                    self.auto_ai_badge_var.set(ai_badge)
                    self.auto_bits_box.delete("1.0", "end")
                    self.auto_bits_box.insert("1.0", bits_report)
                    self.auto_status_var.set(status_msg)
                    self.btn_auto_run.config(state="normal")
                    self.auto_nb.select(1)
                elif kind == "auto_error":
                    self.auto_status_var.set("Error")
                    self.btn_auto_run.config(state="normal")
                    messagebox.showerror("Automated Recovery Error", payload)
                elif kind == "usb_log":
                    self.usb_log_text.insert("end", payload + "\n")
                    self.usb_log_text.see("end")
                elif kind == "usb_status":
                    self.usb_status_var.set(payload)
                elif kind == "usb_progress":
                    scanned, total = payload
                    if total > 0:
                        pct = min(100.0, (scanned / total) * 100.0)
                        self.usb_progress.config(mode="determinate", value=pct)
                        self.usb_status_var.set(
                            f"Scanning: {format_bytes(scanned)} / {format_bytes(total)} ({pct:.1f}%)"
                        )
                    else:
                        self.usb_progress.config(mode="indeterminate")
                        self.usb_status_var.set(f"Scanning: {format_bytes(scanned)}...")
                elif kind == "usb_done":
                    carved_txt, rec_txt, info_msg = payload
                    self.usb_carved_text.delete("1.0", "end")
                    self.usb_carved_text.insert("1.0", carved_txt)
                    self.usb_rec_text.delete("1.0", "end")
                    self.usb_rec_text.insert("1.0", rec_txt)
                    self.usb_progress.config(mode="determinate", value=100)
                    self.usb_status_var.set(info_msg)
                    self.btn_usb_start.config(state="normal")
                    self.btn_usb_cancel.config(state="disabled")
                elif kind == "usb_error":
                    self.usb_progress.config(mode="determinate", value=0)
                    self.usb_status_var.set("Failed / Stopped")
                    self.btn_usb_start.config(state="normal")
                    self.btn_usb_cancel.config(state="disabled")
                    messagebox.showerror("USB Recovery Error", payload)
                elif kind == "file_done":
                    masked_txt, rec_txt, status = payload
                    self.file_masked_box.delete("1.0", "end")
                    self.file_masked_box.insert("1.0", masked_txt)
                    self.file_reconstructed_box.delete("1.0", "end")
                    self.file_reconstructed_box.insert("1.0", rec_txt)
                    self.file_status_var.set(status)
                    self.btn_file_repair.config(state="normal")
                elif kind == "file_error":
                    self.file_status_var.set("Error")
                    self.btn_file_repair.config(state="normal")
                    messagebox.showerror("Repair Error", payload)
                elif kind == "sim_log":
                    self.sim_log.insert("end", payload + "\n")
                    self.sim_log.see("end")
                elif kind == "sim_done":
                    self.btn_sim_run.config(state="normal")
                    messagebox.showinfo("Simulation Complete", payload)
                elif kind == "sim_error":
                    self.btn_sim_run.config(state="normal")
                    messagebox.showerror("Simulation Error", payload)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    # -----------------------------------------------------------------------
    # Worker 0: Automated Delete + Bit-Overwrite + AI Recovery
    # -----------------------------------------------------------------------
    def _start_auto_overwrite_recovery(self) -> None:
        if self._is_busy():
            messagebox.showwarning("Busy", "Another operation is currently running.")
            return

        original_text = self.auto_input_box.get("1.0", "end-1c").strip()
        if len(original_text) < 20:
            messagebox.showwarning("Input Too Short", "Please load or enter at least 20 characters of text.")
            return

        container_str = self.auto_container_var.get().strip()
        if not container_str:
            messagebox.showwarning("Missing Container", "Please specify a container .img path.")
            return
        if container_str.startswith("\\\\.\\") or (len(container_str) in (2, 3) and container_str[1] == ":"):
            messagebox.showerror(
                "Safety Block",
                "Use an isolated .img container path (e.g. F:\\recovery_test\\usb_bit_experiment.img), never a raw drive letter.",
            )
            return

        src_path_str = self.auto_src_var.get().strip()
        delete_src = self.auto_delete_src_var.get()
        blind_mode = self.auto_blind_ai_var.get()
        mode = self.auto_mode_var.get()
        new_file_text = self.auto_new_text_var.get().strip()
        overwrite_pct = float(round(self.auto_pct_var.get(), 1))

        is_same_name_mode = "New Same-Name File" in mode
        if is_same_name_mode and not new_file_text:
            messagebox.showwarning("Missing New File Text", "Enter 5-6 words for the new same-name file.")
            return

        self.auto_raw_cmp_box.delete("1.0", "end")
        self.auto_bits_box.delete("1.0", "end")
        self.auto_rec_box.delete("1.0", "end")
        self.auto_log_box.delete("1.0", "end")
        self.auto_raw_badge_var.set("Raw Carved Accuracy: running...")
        self.auto_ai_badge_var.set("AI Enhanced Accuracy: running...")
        self.btn_auto_run.config(state="disabled")
        self.auto_status_var.set("Running overwrite & AI recovery...")

        def worker() -> None:
            try:
                import re

                ensure_output_dirs()
                self._log_auto("=== AUTOMATED DELETE + OVERWRITE + AI RECOVERY ===")
                raw_bytes = original_text.encode("utf-8")
                self._log_auto(f"[1/5] Loaded original previous file: {len(raw_bytes)} bytes ({len(raw_bytes) * 8} bits)")

                # Optionally delete old .txt and create new same-name .txt with 5-6 words on disk
                if delete_src and src_path_str:
                    sp = Path(src_path_str)
                    if sp.exists() and sp.is_file() and sp.suffix.lower() == ".txt":
                        sp.unlink()
                        self._log_auto(f"[DELETE] Deleted previous file from disk: {sp}")
                        if is_same_name_mode:
                            sp.write_text(new_file_text, encoding="utf-8")
                            self._log_auto(f"[CREATE] Created same-name new file ({len(new_file_text)} chars): {sp}")

                # Create isolated container image (2 MiB) & write deleted file blocks
                container_path = Path(container_str)
                create_simulated_disk_image(str(container_path), size_mb=2)
                write_offset = 16384

                if is_same_name_mode:
                    self.ui_queue.put(("auto_status", "Overwriting start of deleted cluster with new 5-6 word file..."))
                    mutated_bytes, mutations = apply_new_file_head_overwrite(raw_bytes, new_file_text)
                    actual_pct = (len(mutations[0]["new_bytes"]) / len(raw_bytes) * 100.0) if mutations else 0.0
                else:
                    self.ui_queue.put(("auto_status", f"Applying {overwrite_pct:.0f}% bit-level overwrite ({mode})..."))
                    mutated_bytes, mutations = apply_bit_level_overwrite(
                        raw_bytes, overwrite_pct=overwrite_pct, mode=mode, seed=42
                    )
                    actual_pct = overwrite_pct

                with open(container_path, "r+b") as f:
                    f.seek(write_offset)
                    f.write(mutated_bytes)

                self._log_auto(
                    f"[2/5] Wrote deleted clusters & applied {actual_pct:.1f}% overwrite ({mode}) to {container_path}"
                )

                # Build visual Bit-String & Hex Mutation Report
                bit_lines = [
                    "==========================================================================",
                    "              BIT-STRING & BYTE MUTATION DURING OVERWRITE                 ",
                    "==========================================================================",
                    f"Container Image : {container_path}",
                    f"Cluster Offset  : {write_offset} bytes",
                    f"Overwrite Mode  : {mode}",
                    f"Affected Bytes  : {actual_pct:.1f}%",
                    "",
                ]
                for idx, m in enumerate(mutations, 1):
                    orig_b = m["orig_bytes"]
                    new_b = m["new_bytes"]
                    orig_preview = orig_b.decode("utf-8", errors="replace").replace("\n", "\\n")
                    new_preview = new_b.decode("utf-8", errors="replace").replace("\n", "\\n")
                    bit_lines.extend([
                        f"--- Overwritten Span #{idx}: Bytes {m['start']}..{m['end']} ({len(orig_b)} bytes / {len(orig_b)*8} bits) ---",
                        f"  Previous Text : {orig_preview}",
                        f"  New Text/Bytes: {new_preview}",
                        f"  Previous Bits : {bytes_to_bit_preview(orig_b)}",
                        f"  Changed Bits  : {bytes_to_bit_preview(new_b)}",
                        f"  Previous Hex  : {bytes_to_hex_preview(orig_b)}",
                        f"  Changed Hex   : {bytes_to_hex_preview(new_b)}",
                        "",
                    ])

                # Step 3: Carve surviving sectors from container using an anchor guaranteed in uncorrupted bytes
                self.ui_queue.put(("auto_status", "Carving disturbed sectors from container..."))
                if mutations:
                    surviving_slice = (
                        mutated_bytes[mutations[-1]["end"] :]
                        if is_same_name_mode
                        else mutated_bytes[: mutations[0]["start"]]
                    )
                else:
                    surviving_slice = mutated_bytes
                anchor_region = surviving_slice.decode("utf-8", errors="ignore").strip()
                words = [w for w in re.findall(r"[A-Za-z0-9_]+", anchor_region)]
                anchor = " ".join(words[:3]) if len(words) >= 3 else (words[0] if words else anchor_region[:12])

                carved_rec = None
                if anchor:
                    carved_rec = carve_plaintext_by_anchor(
                        device_path=str(container_path),
                        anchor=anchor,
                        output_dir=CARVED_DIR,
                        i_own_this_device=True,
                    )
                if not carved_rec:
                    candidates = carve_plaintext_heuristic(
                        device_path=str(container_path),
                        output_dir=CARVED_DIR,
                        min_length=16,
                        i_own_this_device=True,
                    )
                    if candidates:
                        carved_rec = candidates[0]
                if not carved_rec:
                    raise RuntimeError(f"Carver could not locate surviving text in {container_path}.")

                carved_path = Path(carved_rec["path"])
                carved_text = carved_path.read_text(encoding="utf-8", errors="replace")
                self._log_auto(f"[3/5] Carved raw recovery text ({len(carved_text)} chars) using anchor '{anchor}'")

                # Step 4: Gap Detection
                self.ui_queue.put(("auto_status", "Detecting overwritten / disturbed spans..."))
                gap_info = detect_corrupted_spans_for_real_file(
                    carved_text=carved_text,
                    original_text=None if blind_mode else original_text,
                    overwrite_prefix=new_file_text if is_same_name_mode else None,
                )
                masked_text = gap_info["masked_text"]
                self._log_auto(f"[4/5] Gap Detection ({gap_info['mode']}) generated masked prompt.")

                bit_lines.extend([
                    "==========================================================================",
                    "           RAW RECOVERY OUTPUT (CARVED FROM SECTORS)                      ",
                    "==========================================================================",
                    carved_text,
                    "",
                    "==========================================================================",
                    "           MASKED PROMPT SENT TO GEMINI AI                                ",
                    "==========================================================================",
                    masked_text,
                ])
                bits_report = "\n".join(bit_lines)

                # Step 5: AI Reconstruction
                self.ui_queue.put(("auto_status", "Enhancing & recovering with Gemini AI..."))
                self._log_auto(
                    f"[5/5] Querying Gemini AI ({self.primary_model_var.get()} / fallback {self.fallback_model_var.get()})..."
                )
                reconstructor = GeminiReconstructor(
                    api_key=self.api_key_var.get().strip(),
                    primary_model=self.primary_model_var.get().strip(),
                    fallback_model=self.fallback_model_var.get().strip(),
                    output_dir=RECONSTRUCTED_DIR,
                )
                doc_title = Path(src_path_str).stem if src_path_str else "RUET CSE 3200 Document"
                reconstructed_text, meta = reconstructor.reconstruct_text(
                    masked_text=masked_text,
                    context={"title": doc_title},
                )
                out_rec = RECONSTRUCTED_DIR / f"{doc_title}_ai_recovered.txt"
                out_rec.write_text(reconstructed_text, encoding="utf-8")

                # Accuracy Comparison: Raw Carved vs AI Enhanced
                raw_lev = compute_levenshtein(original_text, carved_text)
                raw_char_acc = max(0.0, (1.0 - raw_lev / max(1, len(original_text)))) * 100.0
                _, raw_word_acc = compute_word_metrics(original_text, carved_text)
                raw_rouge = compute_rouge_l(original_text, carved_text)

                ai_lev = compute_levenshtein(original_text, reconstructed_text)
                ai_char_acc = max(0.0, (1.0 - ai_lev / max(1, len(original_text)))) * 100.0
                _, ai_word_acc = compute_word_metrics(original_text, reconstructed_text)
                ai_rouge = compute_rouge_l(original_text, reconstructed_text)
                ai_bleu = compute_bleu_score(original_text, reconstructed_text)

                self._log_auto(
                    f"[AI SUCCESS] Model: {meta.get('model_used')} | Latency: {meta.get('latency_ms')} ms\n"
                    f"Saved AI Enhanced file to: {out_rec}\n\n"
                    f"--- RAW RECOVERY vs AI ENHANCED COMPARISON ---\n"
                    f"Raw Carved Output    -> Char Acc: {raw_char_acc:.2f}% | Word Acc: {raw_word_acc*100:.2f}% | ROUGE-L: {raw_rouge*100:.2f}%\n"
                    f"AI Enhanced Output   -> Char Acc: {ai_char_acc:.2f}% | Word Acc: {ai_word_acc*100:.2f}% | ROUGE-L: {ai_rouge*100:.2f}% | BLEU-4: {ai_bleu*100:.2f}%\n"
                )

                raw_badge = f"Raw Carved  | Char Acc: {raw_char_acc:.1f}%  | Word Acc: {raw_word_acc*100:.1f}%"
                ai_badge = f"AI Enhanced | Char Acc: {ai_char_acc:.1f}%  | Word Acc: {ai_word_acc*100:.1f}%  ({meta.get('model_used')})"
                status_msg = f"Done! Raw: {raw_char_acc:.1f}% -> AI Enhanced: {ai_char_acc:.1f}%"
                self.ui_queue.put(
                    ("auto_done", (carved_text, reconstructed_text, raw_badge, ai_badge, bits_report, status_msg))
                )
            except Exception as exc:
                self._log_auto(f"[ERROR] {exc}")
                self.ui_queue.put(("auto_error", str(exc)))

        self.active_worker = threading.Thread(target=worker, daemon=True)
        self.active_worker.start()

    # -----------------------------------------------------------------------
    # Worker 1: USB Deleted File Recovery
    # -----------------------------------------------------------------------
    def _start_usb_recovery(self) -> None:
        if self._is_busy():
            messagebox.showwarning("Busy", "A task is already running. Please wait or cancel it.")
            return

        selected = self.usb_source_var.get().strip()
        if not selected:
            messagebox.showwarning("No Target", "Please select a USB drive or disk image.")
            return

        device_path = self.drive_map.get(selected, selected)
        is_raw_device = device_path.startswith("\\\\.\\") or (len(device_path) in (2, 3) and device_path[1] == ":")

        if is_raw_device and sys.platform == "win32" and not is_admin():
            ans = messagebox.askyesno(
                "Administrator Permission Required",
                "Reading raw deleted sectors from a USB drive requires Administrator privileges.\n\n"
                "Restart this app as Administrator now?",
            )
            if ans:
                self._on_elevate_admin()
            return

        anchor = self.usb_anchor_var.get().strip() or None
        limit_str = self.usb_scan_limit_var.get()
        smart_only = "Smart Fast Scan" in limit_str
        if "512" in limit_str:
            max_bytes = 512 * 1024 * 1024
        elif "2048" in limit_str:
            max_bytes = 2048 * 1024 * 1024
        elif "4096" in limit_str:
            max_bytes = 4096 * 1024 * 1024
        else:
            max_bytes = None

        orig_path_str = self.usb_orig_var.get().strip()
        orig_path = Path(orig_path_str) if orig_path_str else None
        overwrite_prefix = self.usb_overwrite_prefix_var.get().strip() or None
        use_ai = self.usb_use_ai_var.get()

        self.cancel_event.clear()
        self.usb_log_text.delete("1.0", "end")
        self.usb_carved_text.delete("1.0", "end")
        self.usb_rec_text.delete("1.0", "end")
        self.usb_progress.config(value=0)
        self.usb_status_var.set("Flushing cache & scanning USB...")
        self.btn_usb_start.config(state="disabled")
        self.btn_usb_cancel.config(state="normal")

        def worker() -> None:
            try:
                ensure_output_dirs()
                self._log_usb(f"=== USB RECOVERY STARTED ===")
                self._log_usb(f"Target: {device_path} (Read-Only)")
                self._log_usb(f"Anchor: {anchor or '[Heuristic Blind Scan]'}")
                self._log_usb(f"Scan Limit: {limit_str}")
                self._log_usb("Step 1: Flushing Windows USB cache & running Smart FAT32 Priority Scan...")

                original_text: Optional[str] = None
                if orig_path and orig_path.exists():
                    original_text = orig_path.read_text(encoding="utf-8", errors="replace")
                    self._log_usb(f"Loaded original reference ({len(original_text)} chars)")

                last_ui_tick = [0.0]

                def on_progress(scanned: int, total: int) -> None:
                    now = time.monotonic()
                    if now - last_ui_tick[0] >= 0.15:
                        last_ui_tick[0] = now
                        self.ui_queue.put(("usb_progress", (scanned, total)))

                carved_record = None
                if anchor:
                    carved_record = carve_plaintext_by_anchor(
                        device_path=device_path,
                        anchor=anchor,
                        output_dir=CARVED_DIR,
                        i_own_this_device=True,
                        max_bytes=max_bytes,
                        progress_callback=on_progress,
                        cancel_event=self.cancel_event,
                        smart_only=smart_only,
                    )
                    if not carved_record and not self.cancel_event.is_set():
                        msg = (
                            f"Anchor phrase '{anchor}' was not found on {device_path}.\n\n"
                            "Why this happens:\n"
                            "1. If the new same-name file overwrote the beginning of your old file, that phrase may have been overwritten — try a phrase from the MIDDLE/END of your old file.\n"
                            "2. On Windows USB drives, if you deleted a newly created file within a few seconds without Safely Ejecting first, Windows may have deleted it from RAM cache before writing it to NAND flash.\n"
                            "3. If you used 'Smart Fast Scan', try 'Full Drive Deep Scan' only if the file lived in deep unused sectors outside FAT32 deleted/unallocated clusters."
                        )
                        self._log_usb("[NOT FOUND] " + msg)
                        self.ui_queue.put(("usb_error", msg))
                        return
                else:
                    candidates = carve_plaintext_heuristic(
                        device_path=device_path,
                        output_dir=CARVED_DIR,
                        i_own_this_device=True,
                        max_bytes=max_bytes,
                        progress_callback=on_progress,
                        cancel_event=self.cancel_event,
                        smart_only=smart_only,
                    )
                    if candidates:
                        carved_record = candidates[0]

                if self.cancel_event.is_set():
                    self._log_usb("Scan cancelled by user.")
                    self.ui_queue.put(("usb_done", ("", "", "Cancelled")))
                    return

                if not carved_record:
                    msg = (
                        f"No matching deleted text blocks found on {device_path}.\n\n"
                        "Tips:\n"
                        "1. Ensure the phrase in 'Search Keyword' matches text inside your file.\n"
                        "2. Set Scan Depth to 'Full Drive (All MB)'.\n"
                        "3. Before deleting a newly created file on USB, safely eject/replug or wait a few seconds so Windows flushes it to flash."
                    )
                    self._log_usb("[NOT FOUND] " + msg)
                    self.ui_queue.put(("usb_error", msg))
                    return

                carved_path = Path(carved_record["path"])
                carved_text = carved_path.read_text(encoding="utf-8", errors="replace")
                self._log_usb(
                    f"[CARVED] Found at byte offset {carved_record['start_offset']}..{carved_record['end_offset']} "
                    f"({len(carved_text)} chars) -> {carved_path}"
                )

                self.ui_queue.put(("usb_status", "Detecting corrupted spans..."))
                effective_orig = original_text
                if effective_orig:
                    sim_ratio = difflib.SequenceMatcher(None, effective_orig[:1000], carved_text[:1000], autojunk=False).quick_ratio()
                    if sim_ratio < 0.15 and effective_orig[:60] not in carved_text:
                        self._log_usb(
                            "[INFO] Selected 'Original File' does not match the carved text — switching to Blind Gap Detection."
                        )
                        effective_orig = None
                gap_info = detect_corrupted_spans_for_real_file(
                    carved_text=carved_text,
                    original_text=effective_orig,
                    overwrite_prefix=overwrite_prefix,
                )
                masked_text = gap_info["masked_text"]
                dmap_path = DAMAGE_MAPS_DIR / f"{carved_path.stem}_damage_map.json"
                dmap_payload = dict(gap_info)
                dmap_payload["id"] = carved_path.stem
                dmap_payload["is_text"] = True
                dmap_path.write_text(json.dumps(dmap_payload, indent=2), encoding="utf-8")
                self._log_usb(f"Gap Detection Mode: {gap_info['mode']} | Damage: {gap_info.get('damage_percentage', 0)}%")

                reconstructed_text = carved_text
                if use_ai:
                    self.ui_queue.put(("usb_status", "Reconstructing with Gemini AI..."))
                    self._log_usb(
                        f"Querying Gemini AI ({self.primary_model_var.get()} / fallback {self.fallback_model_var.get()})..."
                    )
                    reconstructor = GeminiReconstructor(
                        api_key=self.api_key_var.get().strip(),
                        primary_model=self.primary_model_var.get().strip(),
                        fallback_model=self.fallback_model_var.get().strip(),
                        output_dir=RECONSTRUCTED_DIR,
                    )
                    title = orig_path.stem if orig_path else "USB Recovered Document"
                    reconstructed_text, meta = reconstructor.reconstruct_text(
                        masked_text=masked_text,
                        context={"title": title},
                    )
                    out_rec = RECONSTRUCTED_DIR / f"{carved_path.stem}_reconstructed.txt"
                    out_rec.write_text(reconstructed_text, encoding="utf-8")
                    self._log_usb(
                        f"[AI SUCCESS] Model: {meta.get('model_used')} | Latency: {meta.get('latency_ms')} ms -> {out_rec}"
                    )

                if effective_orig:
                    lev = compute_levenshtein(effective_orig, reconstructed_text)
                    char_acc = max(0.0, (1.0 - lev / max(1, len(effective_orig)))) * 100.0
                    wer, word_acc = compute_word_metrics(effective_orig, reconstructed_text)
                    rouge = compute_rouge_l(effective_orig, reconstructed_text)
                    bleu = compute_bleu_score(effective_orig, reconstructed_text)
                    self._log_usb(
                        f"\n--- ACCURACY METRICS ---\n"
                        f"Character Accuracy : {char_acc:.2f}%\n"
                        f"Word Accuracy      : {word_acc * 100:.2f}%\n"
                        f"ROUGE-L Score      : {rouge * 100:.2f}%\n"
                        f"BLEU-4 Score       : {bleu * 100:.2f}%\n"
                    )

                self.ui_queue.put(("usb_done", (carved_text, reconstructed_text, "Recovery Complete!")))
            except Exception as exc:
                self._log_usb(f"[ERROR] {exc}")
                self.ui_queue.put(("usb_error", str(exc)))

        self.active_worker = threading.Thread(target=worker, daemon=True)
        self.active_worker.start()

    # -----------------------------------------------------------------------
    # Worker 2: Single File AI Repair
    # -----------------------------------------------------------------------
    def _start_file_repair(self) -> None:
        if self._is_busy():
            messagebox.showwarning("Busy", "Another operation is currently running.")
            return

        dmg_path_str = self.file_damaged_var.get().strip()
        if not dmg_path_str or not Path(dmg_path_str).exists():
            messagebox.showwarning("Missing File", "Please choose an existing damaged .txt file.")
            return

        orig_str = self.file_orig_var.get().strip()
        orig_path = Path(orig_str) if orig_str and Path(orig_str).exists() else None
        self.btn_file_repair.config(state="disabled")
        self.file_status_var.set("Detecting gaps and querying Gemini AI...")

        def worker() -> None:
            try:
                ensure_output_dirs()
                dmg_path = Path(dmg_path_str)
                carved_text = dmg_path.read_text(encoding="utf-8", errors="replace")
                orig_text = orig_path.read_text(encoding="utf-8", errors="replace") if orig_path else None

                gap_info = detect_corrupted_spans_for_real_file(carved_text, orig_text)
                masked_text = gap_info["masked_text"]

                reconstructor = GeminiReconstructor(
                    api_key=self.api_key_var.get().strip(),
                    primary_model=self.primary_model_var.get().strip(),
                    fallback_model=self.fallback_model_var.get().strip(),
                    output_dir=RECONSTRUCTED_DIR,
                )
                reconstructed_text, meta = reconstructor.reconstruct_text(
                    masked_text=masked_text,
                    context={"title": dmg_path.stem},
                )
                out_path = RECONSTRUCTED_DIR / f"{dmg_path.stem}_repaired.txt"
                out_path.write_text(reconstructed_text, encoding="utf-8")

                status = f"Done using {meta.get('model_used')} ({meta.get('latency_ms')} ms)"
                if orig_text:
                    lev = compute_levenshtein(orig_text, reconstructed_text)
                    char_acc = max(0.0, (1.0 - lev / max(1, len(orig_text)))) * 100.0
                    status += f" | Char Accuracy: {char_acc:.2f}%"

                self.ui_queue.put(("file_done", (masked_text, reconstructed_text, status)))
            except Exception as exc:
                self.ui_queue.put(("file_error", str(exc)))

        self.active_worker = threading.Thread(target=worker, daemon=True)
        self.active_worker.start()

    # -----------------------------------------------------------------------
    # Worker 3: Safe Container Simulation
    # -----------------------------------------------------------------------
    def _start_simulation(self) -> None:
        if self._is_busy():
            messagebox.showwarning("Busy", "Another operation is currently running.")
            return

        target = self.sim_path_var.get().strip()
        if not target:
            messagebox.showwarning("Missing Path", "Choose a container .img path.")
            return
        if target.startswith("\\\\.\\") or (len(target) in (2, 3) and target[1] == ":"):
            messagebox.showerror(
                "Blocked for Safety",
                "Simulation Lab only runs on container .img files (e.g., F:\\recovery_test\\test_disk.img), never raw drive letters!",
            )
            return

        size_mb = int(self.sim_size_var.get())
        overwrite_pct = float(round(self.sim_pct_var.get(), 1))

        self.sim_log.delete("1.0", "end")
        self.btn_sim_run.config(state="disabled")

        def worker() -> None:
            try:
                ensure_output_dirs()
                self._log_sim(f"[1/6] Generating ground-truth dataset...")
                generate_ground_truth_dataset(output_dir=GROUND_TRUTH_DIR, manifest_path=MANIFEST_PATH)

                self._log_sim(f"[2/6] Creating isolated container ({size_mb} MiB): {target}")
                create_simulated_disk_image(target, size_mb=size_mb)
                write_dataset_to_disk(target_path=target, manifest_path=MANIFEST_PATH, confirm=True)
                apply_controlled_overwrite(target_path=target, overwrite_percent=overwrite_pct, confirm=True)

                self._log_sim(f"[3/6] Carving files from container...")
                carved = carve_device_or_image(device_path=target, output_dir=CARVED_DIR, i_own_this_device=True)
                self._log_sim(f"  -> Carved {len(carved)} candidate files.")

                self._log_sim(f"[4/6] Running deterministic gap detection...")
                run_gap_detection_batch(
                    ground_truth_manifest_path=MANIFEST_PATH,
                    carved_dir=CARVED_DIR,
                    output_dir=DAMAGE_MAPS_DIR,
                )

                self._log_sim(f"[5/6] Reconstructing missing spans with Gemini AI...")
                run_reconstruction_batch(
                    damage_maps_dir=DAMAGE_MAPS_DIR,
                    output_dir=RECONSTRUCTED_DIR,
                    api_key=self.api_key_var.get().strip(),
                    primary_model=self.primary_model_var.get().strip(),
                    fallback_model=self.fallback_model_var.get().strip(),
                )

                self._log_sim(f"[6/6] Evaluating accuracy...")
                records = run_evaluation_pipeline(
                    manifest_path=MANIFEST_PATH,
                    reconstructed_dir=RECONSTRUCTED_DIR,
                    damage_maps_dir=DAMAGE_MAPS_DIR,
                    output_dir=EVALUATION_DIR,
                    overwrite_pct=overwrite_pct,
                )
                for r in records:
                    self._log_sim(
                        f"  {r['id']:<24} | Damage={r['initial_damage_pct']}% | "
                        f"CharAcc={r['char_accuracy']}% | WordAcc={r['word_accuracy']}% | ROUGE-L={r['rouge_l_f1']}%"
                    )
                self._log_sim(f"\nSaved evaluation report to: {EVALUATION_DIR}")
                self.ui_queue.put(("sim_done", f"Evaluated {len(records)} files successfully!"))
            except Exception as exc:
                self._log_sim(f"[ERROR] {exc}")
                self.ui_queue.put(("sim_error", str(exc)))

        self.active_worker = threading.Thread(target=worker, daemon=True)
        self.active_worker.start()


def main() -> None:
    enable_high_dpi()
    app = RecoveryApp()
    app.mainloop()


if __name__ == "__main__":
    main()
