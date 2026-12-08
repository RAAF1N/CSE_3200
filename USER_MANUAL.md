# User Manual: Forensic Partial Data Recovery & AI Reconstruction App

**Project:** RUET CSE 3200 — Forensic Partial Data Recovery & AI Reconstruction System  
**Platform:** Windows Desktop Application (`Launch_Recovery_App.bat` / `gui_app.py`)  
**Target Users:** General users, students, and lab evaluators (no terminal commands required)

---

## Table of Contents

1. [Introduction: What This App Does](#1-introduction-what-this-app-does)
2. [Important Safety Rules Before You Begin](#2-important-safety-rules-before-you-begin)
3. [Quick Setup & Opening the Application](#3-quick-setup--opening-the-application)
4. [How to Recover a Deleted File from Your USB Pendrive (Step-by-Step)](#4-how-to-recover-a-deleted-file-from-your-usb-pendrive-step-by-step)
5. [How to Run a Safe Practice Demo (`Tab 1: Overwrite & AI Recovery`)](#5-how-to-run-a-safe-practice-demo-tab-1-overwrite--ai-recovery)
6. [How to Repair an Already-Damaged Text File (`Tab 3`)](#6-how-to-repair-an-already-damaged-text-file-tab-3)
7. [Batch Benchmark & Settings (`Tab 4` & `Settings`)](#7-batch-benchmark--settings-tab-4--settings)
8. [Understanding the Results](#8-understanding-the-results)
9. [Troubleshooting & Frequently Asked Questions](#9-troubleshooting--frequently-asked-questions)
10. [How to Convert This Manual to PDF](#10-how-to-convert-this-manual-to-pdf)

---

## 1. Introduction: What This App Does

When you accidentally delete a text file (`.txt`) from a USB pendrive—or overwrite part of it with a new file—Windows usually removes only the filename entry from the folder index. The actual text bytes often stay intact inside the pendrive's storage sectors until new data replaces them.

This application recovers deleted or partially overwritten documents in **two stages**:

1. **Read-Only Raw Sector Carving (`core_engine.py`):** Safely reads your USB drive without modifying or formatting it, locates surviving text fragments (using Smart FAT32 deleted-entry and unallocated-cluster scanning), and extracts what remains on disk.
2. **AI Contextual Reconstruction (`ai_recovery.py`):** Identifies corrupted, overwritten, or unreadable sections and uses **Google Gemini AI** to intelligently restore the missing text from the surrounding sentences.

---

## 2. Important Safety Rules Before You Begin

Follow these rules to maximize your chance of recovery and protect your existing files:

* **Do NOT format your pendrive.** Formatting is never required and can erase data you want to keep.
* **Stop saving new files to the USB drive** as soon as you realize a file was deleted. Writing new files can overwrite the deleted file's sectors permanently.
* **Save recovered files on another drive** (such as `D:` or `Desktop`), not back onto the same pendrive, until recovery is complete.
* **Safe Read-Only Guarantee:** When scanning a real USB drive in **Tab 2**, the app opens the device in strict read-only mode (`O_RDONLY`) and never writes to your personal files.

---

## 3. Quick Setup & Opening the Application

### Requirements
* Windows 10 or Windows 11 with **Python 3** installed (uses built-in Python libraries; no extra `pip install` packages required).
* Internet connection (only needed when AI reconstruction is enabled).
* A **Google Gemini API Key** (saved either in a local `.env` file as `GEMINI_API_KEY=...` or entered directly inside the **Settings** tab).

### Opening the App
1. Open **File Explorer** and go to the project folder (for example, `D:\cse_3200`).
2. **Double-click `Launch_Recovery_App.bat`**.
   * *Note: Opening `.bat` files inside a code editor shows the script text instead of launching the app. Always double-click it in Windows File Explorer.*
3. The desktop window titled **"Forensic Data Recovery + AI Reconstruction (CSE 3200)"** will open.

### Switching to Administrator Mode (Required for Real USB Scanning)
To scan a physical USB drive (`\\.\F:`, `\\.\E:`, etc.), Windows requires Administrator permission:
* Look at the **top-right corner** of the app window.
* If it shows an orange button (**`Standard Mode — Click to Restart as Admin (Required for USB)`**), click it and choose **Yes** on the Windows prompt.
* Once it turns green (**`Administrator Mode: Active`**), you are ready to scan real USB drives.

---

## 4. How to Recover a Deleted File from Your USB Pendrive (Step-by-Step)

Use **Tab 2 (`2. USB Raw Sector Scanner`)** whenever you want to recover a file that was deleted or partially overwritten on a real pendrive or `.img` disk image.

### Step 1: Plug in your USB drive and open Tab 2
1. Make sure the top-right badge says **`Administrator Mode: Active`**.
2. Click the **`2. USB Raw Sector Scanner`** tab.

### Step 2: Select your USB Drive
1. In **Target USB Drive / Image**, pick your pendrive from the dropdown (for example, `F: [USB / Removable - 14.63 GiB]`).
2. If you plugged in your pendrive after opening the app, click **`Refresh Drives`**.
3. *(Optional)* If you are scanning a saved disk image file instead of a physical USB drive, click **`Browse .img...`**.

### Step 3: Enter a Search Keyword / Phrase
* In **Search Keyword / Phrase**, type a distinctive word or short phrase (3–6 words) that you remember was inside your deleted file (for example, `flash translation layer` or `quarterly project summary`).
* **Tip:** If a new file overwrote the *beginning* of your old file, enter a phrase from the **middle or end** of the old file.
* **What if you forgot the exact words?** Leave **Search Keyword / Phrase** completely **blank** to run a **Blind Heuristic Scan**, which automatically searches unallocated/deleted clusters for readable text blocks.

### Step 4: Choose Scan Depth
* Keep **Scan Depth** set to **`Smart Fast Scan (Deleted & Unallocated, ~2s)`** (recommended default).
  * This flushes Windows USB caches, checks FAT32 deleted directory entries, active `.txt` cluster slack, and unallocated clusters—usually completing in **1 to 5 seconds**.
* Only choose **`First 512 MB`**, **`First 2048 MB`**, or **`Full Drive Deep Scan (All GB, Slow)`** if Smart Fast Scan cannot find the file (for example, on exFAT/NTFS drives or deeply fragmented data).

### Step 5: Optional Fields (Leave Blank for Real Recovery)
* **Run Gemini AI Reconstruction after carving:** Keep this **checked** so the app automatically cleans and restores broken/overwritten parts.
* **Original File (Optional):** Leave this **blank** for real-world recovery. *(Only select an original copy if you are running a lab test and want to measure exact accuracy %.)*
* **New Overwriting Text (Optional):** If you accidentally created a new short file with the same name over the old file, type that short overwriting text here so Gemini AI knows to strip it out and restore the lost opening section.

### Step 6: Start Recovery and Save Your File
1. Click **`Scan USB & Recover File`**.
2. Wait for the progress bar to finish (typically a few seconds in Smart Fast Scan mode).
3. View the results side by side under **`Recovery Output vs AI Enhanced Output`**:
   * **Left Box (`Raw Recovery Output`):** Exact raw fragments carved directly from the USB drive (may contain missing or garbled characters).
   * **Right Box (`AI Enhanced Output`):** Clean document restored by Gemini AI.
4. Click **`Save Recovered Text As...`** at the bottom and save the restored `.txt` file to your computer (such as Desktop or `D:\`).

---

## 5. How to Run a Safe Practice Demo (`Tab 1: Overwrite & AI Recovery`)

Use **Tab 1 (`1. Overwrite & AI Recovery (Auto)`)** for classroom demonstrations, testing, or practicing recovery **without risking real data**. It creates an isolated 2 MB virtual container image (`usb_bit_experiment.img`)—optionally stored on your pendrive (`F:\recovery_test\usb_bit_experiment.img`)—to simulate deletion, bit-level corruption, carving, and AI recovery in ~3 seconds.

### Step-by-Step Instructions
1. Open **`1. Overwrite & AI Recovery (Auto)`**.
2. Load a sample document:
   * Click **`Load RUET 3200 Sample`**, OR click **`Browse .txt...`** to select any `.txt` file (> 20 characters), OR type/paste text directly into the **`1. Original Input Text`** box at the bottom.
3. Verify **USB Container (.img)** points to an `.img` container path (never a raw drive letter).
4. Pick an **Overwrite Mode**:
   * **`New Same-Name File Overwrite (5-6 words at start)`:** Simulates deleting a file and creating a new short file in its place, overwriting only the start bytes while keeping the tail intact in cluster slack. Edit the **New File Text** field as desired.
   * **`Bit-Flip (Invert Bits: XOR 0xFF)`:** Inverts every bit (`0` becomes `1`, `1` becomes `0`) in the damaged region.
   * **`Bit-Flip (Alternating: XOR 0xAA)`:** Flips alternating bits inside the damaged region.
   * **`Random Byte Overwrite`:** Replaces bytes in the middle region with random binary bytes.
   * **`Zero-Fill (00000000 bits)`:** Wipes damaged bytes to `0x00`.
5. If using one of the 4 bit/byte modes, adjust **Bit Mode %** (`5%` to `45%`; default `20%`).
6. Keep **`Blind AI Gap Detection`** **checked** so Gemini AI reconstructs the damaged text fairly without looking at your original input.
7. Click **`Delete, Overwrite & Recover with AI`**.
8. Inspect all 4 bottom sub-tabs:
   * **`1. Original Input Text`:** Your starting document.
   * **`2. Recovery Output vs AI Enhanced Output`:** Side-by-side comparison showing `Raw Carved` vs `AI Enhanced` accuracy badges.
   * **`3. Bit-String Mutation & Masked Prompt`:** Binary (`0`/`1`) bit diff, hex diff, raw carved text, and the `[CORRUPTED_SPAN]` prompt sent to Gemini AI.
   * **`4. Pipeline Log & Accuracy`:** Step-by-step execution log and metrics (Character Accuracy, Word Accuracy, ROUGE-L, BLEU-4).
9. Click **`Save AI Enhanced Text As...`** to export the repaired file.

---

## 6. How to Repair an Already-Damaged Text File (`Tab 3`)

If you already have a corrupted or partially overwritten `.txt` file saved on your computer (for example, from another recovery tool):

1. Click **`3. Single File AI Repair`**.
2. Click **`Browse Damaged .txt...`** and select the broken text file.
3. Leave **Original File (Optional)** empty unless you want accuracy scoring.
4. Click **`Detect Gaps & Repair with AI`**.
5. Review the masked gaps and the repaired output, then click **`Save Repaired Text As...`**.

---

## 7. Batch Benchmark & Settings (`Tab 4` & `Settings`)

### `4. Batch Dataset Simulation`
* Automatically generates multiple sample documents inside an isolated `.img` container, simulates overwrites across the chosen **Overwrite Corruption %** (`5%` to `50%`), carves, repairs with Gemini AI, and writes an evaluation summary to `output/evaluation/`.

### `Settings`
* **Gemini API Key:** Paste or inspect your Google Gemini API key (click **Show** to reveal).
* **Primary Model / Fallback Model:** Configure which Gemini models are used (if the primary model hits quota or fails, the fallback model is called automatically).

---

## 8. Understanding the Results

| Panel / Metric | What It Means |
| :--- | :--- |
| **Raw Recovery Output** | Exact text fragments extracted straight from disk sectors before AI cleanup. |
| **AI Enhanced Output** | Final readable document after Gemini AI fills in damaged or overwritten spans. |
| **Character Accuracy %** | Percentage of characters matching the original text (measured via Levenshtein edit distance). |
| **Word Accuracy %** | Percentage of words matching the original text (`1 - Word Error Rate`). |
| **ROUGE-L / BLEU-4** | Standard NLP similarity scores showing how closely sentence structure and wording match. |

---

## 9. Troubleshooting & Frequently Asked Questions

### 1. "Administrator Permission Required" appears when scanning USB
* **Fix:** Click **`Restart as Admin`** in the top-right header (or right-click `Launch_Recovery_App.bat` -> **Run as administrator**).

### 2. "Anchor phrase was not found" on a newly deleted file
* **Cause:** Windows often keeps newly written USB files inside RAM write-back cache for several seconds. If you create a file and immediately press `Shift + Delete`, Windows may erase it from RAM before it ever reaches the USB flash chip.
* **Fix for testing:** After saving a test file to your USB drive, click Windows **Safely Remove Hardware and Eject Media**, unplug and replug the pendrive, and *then* delete it.
* **Also check:** Make sure the phrase you typed actually appears in the surviving portion of the file, or leave the keyword blank for a Blind Scan.

### 3. Scanning a large USB drive takes too long
* **Fix:** Ensure **Scan Depth** is set to **`Smart Fast Scan (Deleted & Unallocated, ~2s)`** instead of `Full Drive Deep Scan`. Smart Fast Scan skips gigabytes of unrelated binary files (such as `.iso` or installer archives) and targets deleted entries and unallocated clusters first.

### 4. "Gemini API key is missing" or AI step fails
* **Fix:** Check your internet connection and verify a valid key is entered in the **Settings** tab or inside `.env` (`GEMINI_API_KEY=...`).

### 5. Important tip when testing in Tab 1
* Paste your text into **`1. Original Input Text`** (not into the `Raw Recovery Output` display box), and make sure it has at least **20 characters**.

---

## 10. How to Convert This Manual to PDF

This file (`USER_MANUAL.md`) uses clean, standard Markdown so you can export it to PDF with any common tool:

* **Option A (VS Code):** Install the *Markdown PDF* extension, open `USER_MANUAL.md`, press `Ctrl+Shift+P`, and run **`Markdown PDF: Export (pdf)`**.
* **Option B (Pandoc CLI):**
  ```bash
  pandoc USER_MANUAL.md -o USER_MANUAL.pdf --pdf-engine=xelatex
  ```
* **Option C (GitHub / Browser):** Open `USER_MANUAL.md` on GitHub, press `Ctrl+P` (Print), and choose **Save as PDF**.
