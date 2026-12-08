# Forensic Partial Data Recovery & AI Reconstruction System (RUET CSE 3200)

An automated Windows desktop application for **raw sector carving, bit-level overwrite simulation, deterministic/blind gap detection, and Gemini AI contextual reconstruction**—designed to work safely with USB flash drives without formatting or risking existing important files.

---

## 1. Project Structure (4 Files + Documentation)

The entire system is cleanly consolidated into **4 executable files** plus this guide:

| File | Purpose |
| :--- | :--- |
| **`core_engine.py`** | Storage configuration, read-only raw block reader (`\\.\F:`), fast 1 MiB super-chunk carver (signature, anchor, and heuristic carving), bit-level overwrite engine (`XOR 0xFF`, `XOR 0xAA`, random, zero-fill), and isolated `.img` container generator. |
| **`ai_recovery.py`** | Byte/text gap detector (ground-truth aligned & blind heuristic modes), Google Gemini API fill-in-the-middle reconstructor with automatic model fallback, and forensic evaluation metrics (Levenshtein character accuracy, WER, word accuracy, ROUGE-L, BLEU-4). |
| **`gui_app.py`** | Full Windows Tkinter desktop GUI with 2 core recovery workflows + Settings, live bit-string (`0`/`1`) & hex mutation diff viewer, progress bar, and one-click Windows UAC Administrator elevation. |
| **`Launch_Recovery_App.bat`** | Double-click Windows launcher that starts `gui_app.py` via `pythonw.exe` with no terminal window. |
| **`README.md`** | Complete project architecture, theory, safety rules, and technical overview. |
| **[`USER_MANUAL.md`](USER_MANUAL.md)** | Beginner-friendly step-by-step user guide (PDF-convertible) for recovering deleted USB files. |

> **Zero external pip dependencies required** for core recovery and GUI operation—built entirely on Python's standard library (`tkinter`, `ctypes`, `urllib`, `difflib`, `hashlib`, `os`).

---

## 2. System Architecture & Data Flow

```text
  [ Original Document / USB Drive ]
                 │
                 ▼
  ┌─────────────────────────────────────────┐
  │ 1. Safe Storage & Bit-Overwrite Engine  │  (core_engine.py)
  │  • Isolated .img container OR Read-Only │
  │  • Mutates target bit strings (XOR/Rand)│
  └──────────────┬──────────────────────────┘
                 │
                 ▼
  ┌─────────────────────────────────────────┐
  │ 2. Raw Block Carver                     │  (core_engine.py)
  │  • Scans 1 MiB super-chunks             │
  │  • Locates surviving anchor / headers   │
  └──────────────┬──────────────────────────┘
                 │
                 ▼
  ┌─────────────────────────────────────────┐
  │ 3. Deterministic / Blind Gap Detector   │  (ai_recovery.py)
  │  • Detects disturbed / non-UTF-8 bytes  │
  │  • Replaces gaps with [CORRUPTED_SPAN]  │
  └──────────────┬──────────────────────────┘
                 │
                 ▼
  ┌─────────────────────────────────────────┐
  │ 4. Gemini AI Fill-in-the-Middle         │  (ai_recovery.py)
  │  • Preserves intact text verbatim       │
  │  • Infers missing/overwritten prose     │
  └──────────────┬──────────────────────────┘
                 │
                 ▼
  [ Recovered Document + Accuracy Report ]
```

---

## 3. Core Concepts: Deletion, Overwrite & AI Recovery

### A. Why Deleted Files Survive Until Overwritten
When you delete a file (`Shift + Delete`) or quick-format a USB flash drive, the filesystem (FAT32, exFAT, NTFS) only removes the directory pointer and marks those clusters as "free" in the allocation table. The underlying raw bytes remain physically stored in the NAND flash cells until new data overwrites them.

### B. What Happens During Partial Overwrite (Bit-String Mutation)
When new writes or bit errors overwrite part of a deleted file's clusters:
- The raw **bit string** in those bytes changes (for example, `01100101` becomes `10011010` under bit inversion `XOR 0xFF`, or random bytes / `0x00` zeros).
- Once NAND flash cells are physically overwritten, no low-level tool can read the previous electrical charges directly from silicon.
- **How AI Recovers the Disturbed Part:** The app carves the surviving intact sectors before and after the damaged span, isolates the corrupted byte region as a `[CORRUPTED_SPAN]` placeholder, and uses **Gemini AI fill-in-the-middle contextual inference**—analyzing the intact domain vocabulary, grammar, and narrative flow—to faithfully reconstruct the lost section.

### C. Safety Guarantee (Why You Never Need to Format Your Pendrive)
- **Container Mode (Tab 1):** Writes and bit-level overwrites occur strictly inside a self-contained `.img` file (such as `F:\recovery_test\usb_bit_experiment.img`). To Windows and your pendrive's filesystem, it is just an ordinary file—your important personal data and partition table are **never touched**.
- **Real USB Scan Mode (Tab 2):** Opens `\\.\F:` with `os.O_RDONLY` (**read-only**). It is physically incapable of writing to or modifying your pendrive.

---

## 4. How to Run & Use the App (No Terminal Required)

1. Open `D:\cse_3200` in Windows File Explorer.
2. **Double-click `Launch_Recovery_App.bat`** to open the desktop application.

### Tab 1: `1. Overwrite & AI Recovery (Auto)` *(Recommended Automated Test)*
1. Click **`Browse .txt...`** to load your file, click **`Load RUET 3200 Sample`**, or paste text into **`1. Original Input Text`**.
2. Select an **Overwrite Mode** (e.g., `New Same-Name File Overwrite`, `Bit-Flip (Invert Bits: XOR 0xFF)`, `Random Byte Overwrite`) and **Bit Mode %** (default `20%`).
3. *(Optional)* Check **"Also delete selected source .txt and replace with same-name new file on disk"** to simulate real deletion/overwrite on disk.
4. Click **`Delete, Overwrite & Recover with AI`**.
5. Inspect the results across the sub-tabs:
   - **`2. Recovery Output vs AI Enhanced Output`**: Side-by-side comparison of raw carved text vs. Gemini AI restored text with accuracy badges.
   - **`3. Bit-String Mutation & Masked Prompt`**: Exact `0`/`1` binary bit strings before vs. after overwrite, hex diff, raw carved text, and `[CORRUPTED_SPAN]` masked prompt.
   - **`4. Pipeline Log & Accuracy`**: Character Accuracy %, Word Accuracy %, ROUGE-L F1, BLEU-4, and API latency.

### Tab 2: `2. USB Raw Sector Scanner` *(Recover Manually Deleted Files from Real USB)*
1. On your pendrive (`F:`), save a text file (at least ~500+ bytes), safely eject/replug so Windows flushes it to flash, then permanently delete it (`Shift + Delete`).
2. In the app header, click **`Restart as Admin`** (Windows requires Administrator privileges for read-only raw volume access to `\\.\F:`).
3. Select your USB drive (`F: [USB / Removable]`), enter a phrase from the deleted file (or leave blank for a blind scan), keep **Scan Depth** on **`Smart Fast Scan (Deleted & Unallocated, ~2s)`**, and click **`Scan USB & Recover File`**.

---

## 5. Configuration (Settings Tab & Environment Variables)

You can adjust your API key and Gemini models directly inside the **Settings** tab in the GUI, or via environment variables:
- `GEMINI_API_KEY`: Your Google Gemini API key.
- `GEMINI_PRIMARY_MODEL`: Primary model (default `gemini-3.6-flash`).
- `GEMINI_FALLBACK_MODEL`: Automatic fallback model (default `gemini-flash-lite-latest`).
