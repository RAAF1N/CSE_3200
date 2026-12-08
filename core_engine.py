"""
Core Storage, Disk Reader, Bit-Overwrite Simulator & File Carver (core_engine.py)

Consolidates configuration, raw block device/image reading, Windows drive detection,
signature/anchor/heuristic file carving, bit-level overwrite mutation, and isolated
container dataset simulation into a single clean engine module.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import random
import re
import shutil
import stat
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Tuple

# ---------------------------------------------------------------------------
# Paths & Configuration
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
DATASET_DIR = BASE_DIR / "dataset"
GROUND_TRUTH_DIR = DATASET_DIR / "ground_truth"
MANIFEST_PATH = DATASET_DIR / "ground_truth_manifest.json"

OUTPUT_DIR = BASE_DIR / "output"
CARVED_DIR = OUTPUT_DIR / "carved"
DAMAGE_MAPS_DIR = OUTPUT_DIR / "damage_maps"
RECONSTRUCTED_DIR = OUTPUT_DIR / "reconstructed"
EVALUATION_DIR = OUTPUT_DIR / "evaluation"

def _load_default_api_key() -> str:
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == "GEMINI_API_KEY":
                    return v.strip().strip('"').strip("'")
        except Exception:
            pass
    return ""


DEFAULT_API_KEY = _load_default_api_key()
PRIMARY_MODEL = os.environ.get("GEMINI_PRIMARY_MODEL", "gemini-3.6-flash")
FALLBACK_MODEL = os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-flash-lite-latest")
GEMINI_ENDPOINT_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

DEFAULT_BLOCK_SIZE = 4096
SECTOR_SIZE = 512


class FileSignature(NamedTuple):
    name: str
    extension: str
    header: bytes
    footer: Optional[bytes] = None
    max_size: int = 50 * 1024 * 1024


SUPPORTED_SIGNATURES: Dict[str, FileSignature] = {
    "jpeg": FileSignature(
        name="JPEG Image",
        extension="jpg",
        header=b"\xFF\xD8\xFF",
        footer=b"\xFF\xD9",
        max_size=25 * 1024 * 1024,
    ),
    "png": FileSignature(
        name="PNG Image",
        extension="png",
        header=b"\x89PNG\r\n\x1a\n",
        footer=b"IEND\xAE\x42\x60\x82",
        max_size=25 * 1024 * 1024,
    ),
    "pdf": FileSignature(
        name="PDF Document",
        extension="pdf",
        header=b"%PDF-",
        footer=b"%%EOF",
        max_size=50 * 1024 * 1024,
    ),
    "txt_marked": FileSignature(
        name="Marked Text Document",
        extension="txt",
        header=b"===START_GROUND_TRUTH_FILE===\n",
        footer=b"\n===END_GROUND_TRUTH_FILE===\n",
        max_size=10 * 1024 * 1024,
    ),
}


def ensure_output_dirs() -> None:
    for folder in (OUTPUT_DIR, CARVED_DIR, DAMAGE_MAPS_DIR, RECONSTRUCTED_DIR, EVALUATION_DIR):
        folder.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Raw Disk Reader & Safety Checks
# ---------------------------------------------------------------------------

def normalize_device_path(path: str) -> str:
    """Normalizes drive letters like 'F:' or 'F:\\' into Windows raw volume '\\\\.\\F:'."""
    norm = path.strip()
    if sys.platform == "win32":
        if len(norm) in (2, 3) and norm[1] == ":" and norm[0].isalpha():
            return rf"\\.\{norm[0].upper()}:"
    return norm


def is_block_device(path: str) -> bool:
    """Checks whether path targets a raw block device / volume rather than a regular file."""
    norm = normalize_device_path(path)
    if norm.startswith(("/dev/sd", "/dev/nvme", "/dev/loop", "/dev/mmcblk", "/dev/vd")):
        return True
    if norm.startswith("\\\\.\\"):
        return True
    try:
        st = os.stat(path)
        if stat.S_ISBLK(st.st_mode) or stat.S_ISCHR(st.st_mode):
            return True
    except (FileNotFoundError, OSError, PermissionError):
        if norm.startswith("/dev/"):
            return True
    return False


def get_device_info(path: str) -> Dict[str, Any]:
    """Queries device or disk image size and type safely."""
    info: Dict[str, Any] = {
        "path": path,
        "is_block_device": is_block_device(path),
        "size_bytes": 0,
        "size_human": "Unknown",
    }

    if sys.platform.startswith("linux") and info["is_block_device"]:
        try:
            res = subprocess.run(
                ["lsblk", "-b", "-d", "-o", "NAME,SIZE,MODEL,VENDOR,TYPE", path],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if res.returncode == 0:
                lines = res.stdout.strip().splitlines()
                if len(lines) > 1 and len(lines[1].split()) >= 2:
                    info["size_bytes"] = int(lines[1].split()[1])
        except Exception:
            pass

    if info["size_bytes"] == 0 and sys.platform == "win32":
        norm_win = normalize_device_path(path)
        if len(norm_win) == 6 and norm_win.startswith("\\\\.\\") and norm_win[4].isalpha() and norm_win[5] == ":":
            try:
                info["size_bytes"] = shutil.disk_usage(f"{norm_win[4]}:\\").total
            except Exception:
                pass

    if info["size_bytes"] == 0:
        try:
            flags = os.O_RDONLY | (getattr(os, "O_BINARY", 0))
            fd = os.open(path, flags)
            try:
                info["size_bytes"] = os.lseek(fd, 0, os.SEEK_END)
            finally:
                os.close(fd)
        except Exception:
            try:
                info["size_bytes"] = os.path.getsize(path)
            except Exception:
                pass

    size_b = info["size_bytes"]
    if size_b > 0:
        if size_b >= 1024 ** 3:
            info["size_human"] = f"{size_b / (1024 ** 3):.2f} GiB"
        elif size_b >= 1024 ** 2:
            info["size_human"] = f"{size_b / (1024 ** 2):.2f} MiB"
        elif size_b >= 1024:
            info["size_human"] = f"{size_b / 1024:.2f} KiB"
        else:
            info["size_human"] = f"{size_b} Bytes"

    return info


def flush_windows_volume_cache(device_path: str) -> bool:
    """
    Flushes Windows OS RAM write-back cache for a removable volume (e.g. \\\\.\\F:)
    so newly written or deleted files are physically visible during raw sector scans.
    Never modifies any disk sectors.
    """
    if sys.platform != "win32":
        return False
    norm = normalize_device_path(device_path)
    if not (len(norm) == 6 and norm.startswith("\\\\.\\") and norm[5] == ":"):
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        h_vol = kernel32.CreateFileW(
            norm,
            0x80000000 | 0x40000000,  # GENERIC_READ | GENERIC_WRITE
            1 | 2,                    # FILE_SHARE_READ | FILE_SHARE_WRITE
            None,
            3,                        # OPEN_EXISTING
            0,
            None,
        )
        if h_vol in (-1, 0):
            return False
        try:
            ok = bool(kernel32.FlushFileBuffers(h_vol))
            return ok
        finally:
            kernel32.CloseHandle(h_vol)
    except Exception:
        return False


def verify_device_safety(device_path: str, i_own_this_device: bool) -> Dict[str, Any]:
    """Enforces explicit ownership confirmation before accessing any raw block device."""
    norm_path = normalize_device_path(device_path)
    info = get_device_info(norm_path)
    if info["is_block_device"] and not i_own_this_device:
        raise PermissionError(
            f"Refusing to access raw block device '{device_path}' ({norm_path}) without ownership confirmation."
        )
    return info


def read_blocks(
    device_path: str,
    block_size: int = DEFAULT_BLOCK_SIZE,
    max_bytes: Optional[int] = None,
    i_own_this_device: bool = False,
) -> Iterator[Tuple[int, bytes]]:
    """Streams (byte_offset, chunk_bytes) in fixed-size chunks in read-only mode."""
    device_path = normalize_device_path(device_path)
    verify_device_safety(device_path, i_own_this_device=i_own_this_device)

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(device_path, flags)
    except PermissionError as e:
        hint = (
            "On Windows, reading raw volumes (e.g. \\\\.\\F:) requires running as Administrator."
            if sys.platform == "win32"
            else "Root/sudo privileges are required on Linux."
        )
        raise PermissionError(f"Unable to open '{device_path}' for reading. {hint}: {e}") from e

    offset = 0
    total_read = 0
    try:
        while True:
            if max_bytes is not None and total_read >= max_bytes:
                break
            to_read = block_size
            if max_bytes is not None and (total_read + to_read) > max_bytes:
                to_read = max_bytes - total_read
            chunk = os.read(fd, to_read)
            if not chunk:
                break
            yield (offset, chunk)
            chunk_len = len(chunk)
            offset += chunk_len
            total_read += chunk_len
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# Bit-Level Overwrite & Formatting Helpers
# ---------------------------------------------------------------------------

def bytes_to_bit_preview(data: bytes, max_bytes: int = 12) -> str:
    chunk = data[:max_bytes]
    bits = " ".join(f"{b:08b}" for b in chunk)
    if len(data) > max_bytes:
        bits += f" ... (+{len(data) - max_bytes} bytes)"
    return bits


def bytes_to_hex_preview(data: bytes, max_bytes: int = 16) -> str:
    chunk = data[:max_bytes]
    hx = " ".join(f"{b:02X}" for b in chunk)
    if len(data) > max_bytes:
        hx += f" ... (+{len(data) - max_bytes} bytes)"
    return hx


def apply_bit_level_overwrite(
    raw_bytes: bytes,
    overwrite_pct: float,
    mode: str,
    seed: int = 42,
) -> Tuple[bytes, List[Dict[str, Any]]]:
    """
    Applies a controlled bit/byte-level overwrite to middle region(s) of a payload,
    preserving head/anchor and tail context so carving + AI recovery can operate.
    """
    n = len(raw_bytes)
    if n < 20 or overwrite_pct <= 0:
        return raw_bytes, []

    rng = random.Random(seed)
    target_corrupt = max(1, int(round(n * (overwrite_pct / 100.0))))
    safe_head = max(24, int(n * 0.20))
    safe_tail = max(16, int(n * 0.15))
    if safe_head + safe_tail >= n - 4:
        safe_head = min(16, n // 4)
        safe_tail = min(16, n // 4)

    usable_len = max(1, n - safe_head - safe_tail)
    target_corrupt = min(target_corrupt, usable_len)

    spans_coords: List[Tuple[int, int]] = []
    if overwrite_pct <= 20.0 or usable_len < 60:
        start = safe_head + max(0, (usable_len - target_corrupt) // 2)
        spans_coords.append((start, start + target_corrupt))
    else:
        part1 = target_corrupt // 2
        part2 = target_corrupt - part1
        s1 = safe_head + max(0, (usable_len // 2 - part1) // 2)
        s2 = safe_head + (usable_len // 2) + max(0, (usable_len // 2 - part2) // 2)
        spans_coords.append((s1, s1 + part1))
        if s2 > s1 + part1 + 8 and s2 + part2 <= n - safe_tail:
            spans_coords.append((s2, s2 + part2))
        else:
            spans_coords = [(safe_head, safe_head + target_corrupt)]

    buf = bytearray(raw_bytes)
    mutations: List[Dict[str, Any]] = []

    for start, end in spans_coords:
        orig_slice = bytes(buf[start:end])
        new_slice = bytearray(len(orig_slice))
        for i, b in enumerate(orig_slice):
            if "0xFF" in mode:
                new_slice[i] = b ^ 0xFF
            elif "0xAA" in mode:
                new_slice[i] = b ^ 0xAA
            elif "Zero" in mode:
                new_slice[i] = 0x00
            else:
                new_slice[i] = rng.randint(0, 255)
        buf[start:end] = new_slice
        mutations.append({
            "start": start,
            "end": end,
            "orig_bytes": orig_slice,
            "new_bytes": bytes(new_slice),
        })

    return bytes(buf), mutations


def apply_new_file_head_overwrite(
    old_bytes: bytes,
    new_file_text: str,
) -> Tuple[bytes, List[Dict[str, Any]]]:
    """
    Simulates deleting a file and creating a new same-name file with different short text
    (e.g. 5-6 words) that reuses the same disk cluster, overwriting the head bytes while
    leaving the remainder of the previous file intact in cluster slack.
    """
    new_bytes = new_file_text.encode("utf-8")
    if not old_bytes or not new_bytes:
        return old_bytes, []

    cut = min(len(new_bytes), max(1, len(old_bytes) - 16))
    buf = bytearray(old_bytes)
    orig_slice = bytes(buf[0:cut])
    new_slice = new_bytes[:cut]
    buf[0:cut] = new_slice

    mutations = [{
        "start": 0,
        "end": cut,
        "orig_bytes": orig_slice,
        "new_bytes": new_slice,
    }]
    return bytes(buf), mutations


# ---------------------------------------------------------------------------
# Signature, Anchor & Heuristic File Carver
# ---------------------------------------------------------------------------

class FileCarver:
    """Scans a raw block stream for magic byte headers and footers."""

    def __init__(
        self,
        output_dir: Path = CARVED_DIR,
        signatures: Optional[Dict[str, FileSignature]] = None,
        block_size: int = DEFAULT_BLOCK_SIZE,
    ):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.signatures = signatures or SUPPORTED_SIGNATURES
        self.block_size = block_size

    def carve_stream(
        self,
        block_stream: Iterator[Tuple[int, bytes]],
        manifest_filename: str = "carved_manifest.json",
    ) -> List[Dict[str, Any]]:
        carved_records: List[Dict[str, Any]] = []
        carve_counter = 0
        stream_buffer = bytearray()
        buffer_start_offset = 0
        active_carve: Optional[Dict[str, Any]] = None

        for chunk_offset, chunk in block_stream:
            if not stream_buffer:
                buffer_start_offset = chunk_offset
            stream_buffer.extend(chunk)

            while True:
                if active_carve is None:
                    earliest_pos = -1
                    earliest_sig_key: Optional[str] = None
                    for sig_key, sig in self.signatures.items():
                        pos = stream_buffer.find(sig.header)
                        if pos != -1 and (earliest_pos == -1 or pos < earliest_pos):
                            earliest_pos = pos
                            earliest_sig_key = sig_key

                    if earliest_pos != -1 and earliest_sig_key is not None:
                        sig = self.signatures[earliest_sig_key]
                        abs_start_offset = buffer_start_offset + earliest_pos
                        active_carve = {
                            "sig_key": earliest_sig_key,
                            "sig": sig,
                            "start_abs_offset": abs_start_offset,
                        }
                        del stream_buffer[:earliest_pos]
                        buffer_start_offset = abs_start_offset
                    else:
                        max_hdr_len = max(len(s.header) for s in self.signatures.values())
                        if len(stream_buffer) > max_hdr_len:
                            discard_bytes = len(stream_buffer) - (max_hdr_len - 1)
                            del stream_buffer[:discard_bytes]
                            buffer_start_offset += discard_bytes
                        break

                if active_carve is not None:
                    sig = active_carve["sig"]
                    footer_idx = -1
                    if sig.footer:
                        footer_idx = stream_buffer.find(sig.footer, len(sig.header))

                    if footer_idx != -1 and sig.footer:
                        file_end_rel = footer_idx + len(sig.footer)
                        file_bytes = bytes(stream_buffer[:file_end_rel])
                        abs_end_offset = active_carve["start_abs_offset"] + file_end_rel
                        carve_counter += 1
                        carve_id = f"carved_{carve_counter:03d}_{sig.extension}"
                        out_path = self.output_dir / f"{carve_id}.{sig.extension}"
                        out_path.write_bytes(file_bytes)
                        carved_records.append({
                            "id": carve_id,
                            "file_type": active_carve["sig_key"],
                            "extension": sig.extension,
                            "start_offset": active_carve["start_abs_offset"],
                            "end_offset": abs_end_offset,
                            "size_bytes": len(file_bytes),
                            "sha256": hashlib.sha256(file_bytes).hexdigest(),
                            "path": str(out_path),
                            "status": "complete_footer_match",
                        })
                        del stream_buffer[:file_end_rel]
                        buffer_start_offset = abs_end_offset
                        active_carve = None
                        continue
                    elif len(stream_buffer) >= sig.max_size:
                        file_bytes = bytes(stream_buffer[: sig.max_size])
                        abs_end_offset = active_carve["start_abs_offset"] + sig.max_size
                        carve_counter += 1
                        carve_id = f"carved_{carve_counter:03d}_{sig.extension}"
                        out_path = self.output_dir / f"{carve_id}.{sig.extension}"
                        out_path.write_bytes(file_bytes)
                        carved_records.append({
                            "id": carve_id,
                            "file_type": active_carve["sig_key"],
                            "extension": sig.extension,
                            "start_offset": active_carve["start_abs_offset"],
                            "end_offset": abs_end_offset,
                            "size_bytes": len(file_bytes),
                            "sha256": hashlib.sha256(file_bytes).hexdigest(),
                            "path": str(out_path),
                            "status": "cutoff_max_size_reached",
                        })
                        del stream_buffer[: sig.max_size]
                        buffer_start_offset = abs_end_offset
                        active_carve = None
                        continue
                    else:
                        break

        if active_carve is not None and len(stream_buffer) > len(active_carve["sig"].header):
            sig = active_carve["sig"]
            file_bytes = bytes(stream_buffer)
            carve_counter += 1
            carve_id = f"carved_{carve_counter:03d}_{sig.extension}"
            out_path = self.output_dir / f"{carve_id}.{sig.extension}"
            out_path.write_bytes(file_bytes)
            carved_records.append({
                "id": carve_id,
                "file_type": active_carve["sig_key"],
                "extension": sig.extension,
                "start_offset": active_carve["start_abs_offset"],
                "end_offset": active_carve["start_abs_offset"] + len(file_bytes),
                "size_bytes": len(file_bytes),
                "sha256": hashlib.sha256(file_bytes).hexdigest(),
                "path": str(out_path),
                "status": "eof_truncated",
            })

        manifest_path = self.output_dir / manifest_filename
        manifest_path.write_text(
            json.dumps({"total_carved": len(carved_records), "files": carved_records}, indent=2),
            encoding="utf-8",
        )
        return carved_records


def is_text_block(chunk: bytes, min_printable_ratio: float = 0.60) -> bool:
    """Checks whether a sector/block contains mostly readable UTF-8/ASCII prose (rejecting flash-fill padding)."""
    if not chunk or len(chunk) < 16:
        return False
    stripped = chunk.rstrip(b"\x00").lstrip(b"\x00")
    if len(stripped) < 16:
        return False
    # Reject repetitive flash padding such as 0x55 ('UUUU...') even with a few trailing binary bytes
    if len(set(stripped)) < 8:
        return False
    max_freq = max(stripped.count(b) for b in set(stripped[:256]))
    if (max_freq / len(stripped)) > 0.35:
        return False
    if len(stripped) >= 64 and (stripped.count(b" ") / len(stripped)) < 0.035:
        return False

    printable_count = sum(1 for b in stripped if (32 <= b <= 126) or b in (9, 10, 13))
    if (printable_count / len(stripped)) >= min_printable_ratio:
        return True

    try:
        decoded = stripped.decode("utf-8")
        printable_utf8 = sum(1 for c in decoded if c.isprintable() or c in ("\n", "\r", "\t"))
        return (printable_utf8 / max(1, len(decoded))) >= min_printable_ratio
    except UnicodeDecodeError:
        return False


def _iter_fat32_priority_chunks(
    device_path: str,
    i_own_this_device: bool = False,
    max_bytes: Optional[int] = None,
    include_active_text: bool = True,
    cancel_event: Optional[Any] = None,
) -> Iterator[Tuple[int, bytes]]:
    """
    Fast FAT32 forensic stream that yields high-probability byte spans first:
      1) Clusters from deleted (0xE5) directory entries & active .txt/.img files (slack)
      2) Unallocated (FAT[c] == 0) contiguous cluster runs up to the used-space frontier
    Avoids wasting 20+ minutes scanning multi-GB allocated binary files (.iso, .cab, etc.).
    Yields nothing if the target is not a valid FAT32 volume.
    """
    norm_dev = normalize_device_path(device_path)
    if not is_block_device(norm_dev):
        return
    verify_device_safety(norm_dev, i_own_this_device=i_own_this_device)

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(norm_dev, flags)
    except OSError:
        return

    try:
        boot = os.read(fd, 512)
        if len(boot) < 512 or boot[510:512] != b"\x55\xaa" or boot[82:87] != b"FAT32":
            return

        bytes_per_sec, sec_per_clu, res_sec, num_fats = struct.unpack("<HBHB", boot[11:17])
        sec_per_fat = struct.unpack("<I", boot[36:40])[0]
        root_clu = struct.unpack("<I", boot[44:48])[0]
        if bytes_per_sec not in (512, 1024, 2048, 4096) or sec_per_clu == 0 or sec_per_fat == 0:
            return

        fat_start = res_sec * bytes_per_sec
        data_start = (res_sec + num_fats * sec_per_fat) * bytes_per_sec
        cluster_size = sec_per_clu * bytes_per_sec
        fat_bytes_len = sec_per_fat * bytes_per_sec

        os.lseek(fd, fat_start, os.SEEK_SET)
        fat_data = bytearray()
        while len(fat_data) < fat_bytes_len:
            if cancel_event is not None and cancel_event.is_set():
                return
            chunk = os.read(fd, min(4 * 1024 * 1024, fat_bytes_len - len(fat_data)))
            if not chunk:
                break
            fat_data.extend(chunk)

        fat_entries = len(fat_data) // 4
        if fat_entries < 4:
            return

        def next_clu(c: int) -> int:
            if c < 2 or c >= fat_entries:
                return 0x0FFFFFFF
            return struct.unpack_from("<I", fat_data, c * 4)[0] & 0x0FFFFFFF

        def clu_offset(c: int) -> int:
            return data_start + (c - 2) * cluster_size

        def _within_limit(off: int) -> bool:
            return max_bytes is None or off < max_bytes

        # Precompute highest allocated cluster & hi-16 prefix (for Windows FAT32 deleted hi_clu=0 recovery)
        max_alloc = 2
        for c_idx in range(2, fat_entries):
            if (struct.unpack_from("<I", fat_data, c_idx * 4)[0] & 0x0FFFFFFF) != 0:
                max_alloc = c_idx
        max_alloc_hi = max_alloc >> 16

        # 1. Walk FAT32 directories (bounded) for deleted (0xE5) entries & active text/img slack
        queue = [root_clu] if 2 <= root_clu < fat_entries else []
        seen_dirs = set(queue)
        priority_runs: List[Tuple[int, int]] = []  # (start_clu, clu_count)
        seen_clusters = set()

        while queue and len(seen_dirs) < 400:
            if cancel_event is not None and cancel_event.is_set():
                return
            dclu = queue.pop(0)
            dir_hi = dclu >> 16
            chain: List[int] = []
            cur = dclu
            while 2 <= cur < fat_entries and len(chain) < 64:
                chain.append(cur)
                nxt = next_clu(cur)
                if nxt >= 0x0FFFFFF8 or nxt == 0 or nxt in chain:
                    break
                cur = nxt

            for dc in chain:
                off = clu_offset(dc)
                if not _within_limit(off):
                    continue
                os.lseek(fd, off, os.SEEK_SET)
                buf = os.read(fd, cluster_size)
                for i in range(0, len(buf), 32):
                    ent = buf[i : i + 32]
                    if len(ent) < 32 or ent[0] == 0x00:
                        break
                    attr = ent[11]
                    if attr == 0x0F:
                        continue
                    hi_c, lo_c = struct.unpack("<HH", ent[20:22] + ent[26:28])
                    first_c = (hi_c << 16) | lo_c
                    fsize = struct.unpack("<I", ent[28:32])[0]
                    ext = ent[8:11].upper()
                    is_dir = bool(attr & 0x10)
                    is_del = ent[0] == 0xE5
                    if ent[:8].strip() in (b".", b".."):
                        continue

                    if not is_del and is_dir and 2 <= first_c < fat_entries and first_c not in seen_dirs:
                        seen_dirs.add(first_c)
                        queue.append(first_c)
                    elif is_del and (lo_c >= 2 or first_c >= 2):
                        n_clu = max(2, min(64, (fsize + cluster_size - 1) // cluster_size)) if fsize < 16 * 1024 * 1024 else 4
                        candidate_fcs = []
                        if 2 <= first_c < fat_entries:
                            candidate_fcs.append(first_c)
                        # Windows zeroes hi_c on FAT32 delete: reconstruct using parent dir / max_alloc hi16
                        if hi_c == 0 and lo_c >= 2:
                            for hi_guess in (dir_hi, max_alloc_hi):
                                if hi_guess > 0:
                                    reconstructed_fc = (hi_guess << 16) | lo_c
                                    if 2 <= reconstructed_fc < fat_entries and reconstructed_fc not in candidate_fcs:
                                        candidate_fcs.append(reconstructed_fc)
                        for cand_fc in candidate_fcs:
                            if cand_fc not in seen_clusters:
                                priority_runs.append((cand_fc, n_clu))
                                for k in range(n_clu):
                                    seen_clusters.add(cand_fc + k)
                    elif include_active_text and not is_del and not is_dir and 2 <= first_c < fat_entries:
                        if ext in (b"TXT", b"LOG", b"MD ", b"CSV", b"IMG") and fsize <= 32 * 1024 * 1024:
                            fc = first_c
                            fchain: List[int] = []
                            while 2 <= fc < fat_entries and len(fchain) < 4096:
                                fchain.append(fc)
                                nxt = next_clu(fc)
                                if nxt >= 0x0FFFFFF8 or nxt == 0 or nxt in fchain:
                                    break
                                fc = nxt
                            # Group contiguous clusters into minimal read runs
                            idx_fc = 0
                            while idx_fc < len(fchain):
                                run_start = fchain[idx_fc]
                                run_len = 1
                                while (
                                    idx_fc + run_len < len(fchain)
                                    and fchain[idx_fc + run_len] == run_start + run_len
                                    and run_len * cluster_size < 4 * 1024 * 1024
                                ):
                                    run_len += 1
                                if run_start not in seen_clusters:
                                    priority_runs.append((run_start, run_len))
                                    for k in range(run_len):
                                        seen_clusters.add(run_start + k)
                                idx_fc += run_len

        for sc, cnt in priority_runs:
            if cancel_event is not None and cancel_event.is_set():
                return
            off = clu_offset(sc)
            if not _within_limit(off):
                continue
            read_len = cnt * cluster_size
            if max_bytes is not None and off + read_len > max_bytes:
                read_len = max(cluster_size, ((max_bytes - off) // cluster_size) * cluster_size)
            os.lseek(fd, off, os.SEEK_SET)
            data = os.read(fd, read_len)
            if data:
                yield (off, data)

        # 2. Scan unallocated (FAT[c] == 0) clusters up to highest_allocated + 2048 (~16 MB)
        scan_end_clu = min(fat_entries, max_alloc + 2048)
        max_run_clusters = max(1, (4 * 1024 * 1024) // cluster_size)
        c_idx = 2
        while c_idx < scan_end_clu:
            if cancel_event is not None and cancel_event.is_set():
                return
            val = struct.unpack_from("<I", fat_data, c_idx * 4)[0] & 0x0FFFFFFF
            if val == 0 and c_idx not in seen_clusters:
                run_start = c_idx
                run_len = 1
                while (
                    run_start + run_len < scan_end_clu
                    and run_len < max_run_clusters
                    and (struct.unpack_from("<I", fat_data, (run_start + run_len) * 4)[0] & 0x0FFFFFFF) == 0
                    and (run_start + run_len) not in seen_clusters
                ):
                    run_len += 1
                off = clu_offset(run_start)
                if _within_limit(off):
                    read_len = run_len * cluster_size
                    if max_bytes is not None and off + read_len > max_bytes:
                        read_len = max(cluster_size, ((max_bytes - off) // cluster_size) * cluster_size)
                    os.lseek(fd, off, os.SEEK_SET)
                    data = os.read(fd, read_len)
                    if data:
                        yield (off, data)
                c_idx += run_len
            else:
                c_idx += 1
    finally:
        os.close(fd)


def _scan_stream_for_anchor(
    stream: Iterator[Tuple[int, bytes]],
    anchor: str,
    norm_dev: str,
    total_bytes: int,
    output_dir: Path,
    block_size: int = DEFAULT_BLOCK_SIZE,
    max_blocks_before: int = 10,
    max_blocks_after: int = 50,
    progress_callback: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[Any] = None,
) -> Optional[Dict[str, Any]]:
    """Shared anchor scanner over any (offset, chunk) byte stream."""
    anchor_bytes = anchor.encode("utf-8").lower()

    recent_blocks: List[Tuple[int, bytes]] = []
    found_anchor = False
    carved_blocks: List[Tuple[int, bytes]] = []
    blocks_after_count = 0
    prev_tail = b""
    tail_keep_bytes = max(block_size * (max_blocks_before + 1), len(anchor_bytes) + block_size)
    expected_next_offset: Optional[int] = None

    for super_offset, super_chunk in stream:
        if cancel_event is not None and cancel_event.is_set():
            return None
        if progress_callback is not None:
            progress_callback(super_offset + len(super_chunk), total_bytes)

        is_contiguous = expected_next_offset is not None and super_offset == expected_next_offset
        expected_next_offset = super_offset + len(super_chunk)

        if not is_contiguous:
            if found_anchor:
                break
            prev_tail = b""
            recent_blocks.clear()

        if not found_anchor:
            combined = prev_tail + super_chunk
            if anchor_bytes not in combined.lower():
                keep_len = (tail_keep_bytes // block_size) * block_size
                prev_tail = combined[-keep_len:] if (len(combined) > keep_len and keep_len > 0) else combined
                continue

            scan_base_offset = super_offset - len(prev_tail)
            recent_blocks.clear()
            stop_scan = False
            prev_sub = b""

            for i in range(0, len(combined), block_size):
                blk_offset = scan_base_offset + i
                chunk = combined[i : i + block_size]
                is_txt = is_text_block(chunk)

                if not found_anchor:
                    if is_txt:
                        recent_blocks.append((blk_offset, chunk))
                        if len(recent_blocks) > max_blocks_before:
                            recent_blocks.pop(0)
                    else:
                        recent_blocks.clear()

                    if anchor_bytes in (prev_sub + chunk).lower():
                        found_anchor = True
                        carved_blocks.extend(recent_blocks)
                        if not recent_blocks or recent_blocks[-1][0] != blk_offset:
                            carved_blocks.append((blk_offset, chunk))
                        continue
                    prev_sub = chunk[-len(anchor_bytes) :] if len(chunk) >= len(anchor_bytes) else chunk
                else:
                    if is_txt and blocks_after_count < max_blocks_after:
                        carved_blocks.append((blk_offset, chunk))
                        blocks_after_count += 1
                    else:
                        stop_scan = True
                        break

            if stop_scan or (found_anchor and blocks_after_count >= max_blocks_after):
                break
        else:
            stop_scan = False
            for i in range(0, len(super_chunk), block_size):
                blk_offset = super_offset + i
                chunk = super_chunk[i : i + block_size]
                if is_text_block(chunk) and blocks_after_count < max_blocks_after:
                    carved_blocks.append((blk_offset, chunk))
                    blocks_after_count += 1
                else:
                    stop_scan = True
                    break
            if stop_scan or blocks_after_count >= max_blocks_after:
                break

    if not carved_blocks:
        return None

    merged_bytes = bytearray()
    start_offset = carved_blocks[0][0]
    for _, blk in carved_blocks:
        merged_bytes.extend(blk)

    trimmed_bytes = bytes(merged_bytes).rstrip(b"\x00").lstrip(b"\x00")
    # Trim trailing cluster slack after the last valid multi-word prose sentence
    prose_matches = list(re.finditer(rb"[A-Za-z]{3,}(?:[ \t]+[A-Za-z0-9,.;:'\"()\-/]{2,}){2,}[.!?]?", trimmed_bytes))
    if prose_matches:
        last_end = prose_matches[-1].end()
        tail_slack = trimmed_bytes[last_end:]
        if len(tail_slack) >= 16 and re.search(rb"(?:[\x00-\x08\x0b-\x1f\x7f-\xff]{8,}|([A-Za-z0-9])\1{15,})", tail_slack):
            trimmed_bytes = trimmed_bytes[:last_end].rstrip(b"\x00 \r\n")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dev_label = Path(norm_dev).name.replace(":", "_") or "device"
    out_file = out_dir / f"carved_anchor_{dev_label}.txt"
    out_file.write_bytes(trimmed_bytes)

    return {
        "id": out_file.stem,
        "file_type": "plaintext_anchor",
        "extension": "txt",
        "start_offset": start_offset,
        "end_offset": start_offset + len(trimmed_bytes),
        "size_bytes": len(trimmed_bytes),
        "sha256": hashlib.sha256(trimmed_bytes).hexdigest(),
        "path": str(out_file),
        "status": "carved_via_anchor",
        "anchor_used": anchor,
    }


def carve_plaintext_by_anchor(
    device_path: str,
    anchor: str,
    output_dir: Path = CARVED_DIR,
    block_size: int = DEFAULT_BLOCK_SIZE,
    i_own_this_device: bool = False,
    max_blocks_before: int = 10,
    max_blocks_after: int = 50,
    max_bytes: Optional[int] = None,
    progress_callback: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[Any] = None,
    smart_only: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    Fast raw scanner locating a deleted/overwritten text file by anchor phrase.
    Flushes Windows USB write cache, runs a FAT32 smart priority pass (deleted + unallocated
    clusters first, typically < 2s), and falls back to 4 MiB linear full-drive scan if smart_only=False.
    """
    norm_dev = normalize_device_path(device_path)
    total_bytes = get_device_info(norm_dev).get("size_bytes", 0)
    if max_bytes is not None and (total_bytes == 0 or max_bytes < total_bytes):
        total_bytes = max_bytes

    flush_windows_volume_cache(norm_dev)

    # Smart Pass (FAT32 deleted entries with hi_clu recovery, text slack, and unallocated clusters)
    is_fat32_smart_ran = False
    if is_block_device(norm_dev):
        def _tracked_smart_stream() -> Iterator[Tuple[int, bytes]]:
            nonlocal is_fat32_smart_ran
            for item in _iter_fat32_priority_chunks(
                device_path=norm_dev,
                i_own_this_device=i_own_this_device,
                max_bytes=max_bytes,
                include_active_text=True,
                cancel_event=cancel_event,
            ):
                is_fat32_smart_ran = True
                yield item

        smart_hit = _scan_stream_for_anchor(
            stream=_tracked_smart_stream(),
            anchor=anchor,
            norm_dev=norm_dev,
            total_bytes=total_bytes,
            output_dir=output_dir,
            block_size=block_size,
            max_blocks_before=max_blocks_before,
            max_blocks_after=max_blocks_after,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
        )
        if smart_hit is not None or (cancel_event is not None and cancel_event.is_set()):
            return smart_hit
        if smart_only and is_fat32_smart_ran:
            return None

    # Linear Fallback Scan (4 MiB chunks for maximum USB throughput)
    read_chunk_size = max(block_size, (4 * 1024 * 1024 // block_size) * block_size)
    stream = read_blocks(
        device_path=device_path,
        block_size=read_chunk_size,
        i_own_this_device=i_own_this_device,
        max_bytes=max_bytes,
    )
    return _scan_stream_for_anchor(
        stream=stream,
        anchor=anchor,
        norm_dev=norm_dev,
        total_bytes=total_bytes,
        output_dir=output_dir,
        block_size=block_size,
        max_blocks_before=max_blocks_before,
        max_blocks_after=max_blocks_after,
        progress_callback=progress_callback,
        cancel_event=cancel_event,
    )


def carve_plaintext_heuristic(
    device_path: str,
    output_dir: Path = CARVED_DIR,
    block_size: int = DEFAULT_BLOCK_SIZE,
    min_length: int = 60,
    i_own_this_device: bool = False,
    max_candidates: int = 10,
    max_bytes: Optional[int] = None,
    progress_callback: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[Any] = None,
    smart_only: bool = False,
) -> List[Dict[str, Any]]:
    """Blindly scans a raw drive for contiguous readable text blocks without an anchor."""
    norm_dev = normalize_device_path(device_path)
    total_bytes = get_device_info(norm_dev).get("size_bytes", 0)
    if max_bytes is not None and (total_bytes == 0 or max_bytes < total_bytes):
        total_bytes = max_bytes

    flush_windows_volume_cache(norm_dev)

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    candidates: List[Dict[str, Any]] = []
    current_span: List[Tuple[int, bytes]] = []

    def flush_span() -> None:
        if not current_span:
            return
        span_bytes = bytearray()
        for _, b in current_span:
            span_bytes.extend(b)
        cleaned = bytes(span_bytes).rstrip(b"\x00").lstrip(b"\x00")
        if len(cleaned) >= min_length:
            cid = f"carved_txt_{len(candidates) + 1:03d}"
            cpath = out_dir / f"{cid}.txt"
            cpath.write_bytes(cleaned)
            candidates.append({
                "id": cid,
                "file_type": "plaintext_heuristic",
                "extension": "txt",
                "start_offset": current_span[0][0],
                "end_offset": current_span[0][0] + len(cleaned),
                "size_bytes": len(cleaned),
                "sha256": hashlib.sha256(cleaned).hexdigest(),
                "path": str(cpath),
                "status": "carved_heuristic",
            })
        current_span.clear()

    def scan_stream(stream_iter: Iterator[Tuple[int, bytes]]) -> None:
        done = False
        expected_next: Optional[int] = None
        for super_offset, super_chunk in stream_iter:
            if cancel_event is not None and cancel_event.is_set():
                break
            if progress_callback is not None:
                progress_callback(super_offset + len(super_chunk), total_bytes)

            if expected_next is not None and super_offset != expected_next and current_span:
                flush_span()
                if len(candidates) >= max_candidates:
                    break
            expected_next = super_offset + len(super_chunk)

            for i in range(0, len(super_chunk), block_size):
                chunk = super_chunk[i : i + block_size]
                if is_text_block(chunk):
                    current_span.append((super_offset + i, chunk))
                else:
                    if current_span:
                        flush_span()
                        if len(candidates) >= max_candidates:
                            done = True
                            break
            if done:
                break
        flush_span()

    if is_block_device(norm_dev):
        is_fat32_smart_ran = False
        def _tracked_blind_stream() -> Iterator[Tuple[int, bytes]]:
            nonlocal is_fat32_smart_ran
            for item in _iter_fat32_priority_chunks(
                device_path=norm_dev,
                i_own_this_device=i_own_this_device,
                max_bytes=max_bytes,
                include_active_text=False,
                cancel_event=cancel_event,
            ):
                is_fat32_smart_ran = True
                yield item

        scan_stream(_tracked_blind_stream())
        if candidates or (cancel_event is not None and cancel_event.is_set()) or (smart_only and is_fat32_smart_ran):
            return candidates

    read_chunk_size = max(block_size, (4 * 1024 * 1024 // block_size) * block_size)
    stream = read_blocks(
        device_path=device_path,
        block_size=read_chunk_size,
        i_own_this_device=i_own_this_device,
        max_bytes=max_bytes,
    )
    scan_stream(stream)
    return candidates


def carve_device_or_image(
    device_path: str,
    output_dir: Path = CARVED_DIR,
    block_size: int = DEFAULT_BLOCK_SIZE,
    i_own_this_device: bool = False,
    max_bytes: Optional[int] = None,
) -> List[Dict[str, Any]]:
    stream = read_blocks(
        device_path=device_path,
        block_size=block_size,
        i_own_this_device=i_own_this_device,
        max_bytes=max_bytes,
    )
    return FileCarver(output_dir=output_dir, block_size=block_size).carve_stream(stream)


# ---------------------------------------------------------------------------
# Simulated Container Dataset & Controlled Overwrite
# ---------------------------------------------------------------------------

SAMPLE_TEXTS: List[Dict[str, str]] = [
    {
        "id": "doc_01_systems",
        "title": "Operating Systems Virtual Memory and Page Allocation",
        "content": (
            "Operating Systems: Virtual Memory Architecture and Translation\n"
            "==============================================================\n"
            "Virtual memory is a core memory management technique that provides an "
            "idealized abstraction of the storage resources that are actually available "
            "on a machine. The primary benefits of virtual memory include isolating execution "
            "contexts between processes, preventing unauthorized memory access across boundaries, "
            "and allowing programs to address more memory than is physically installed.\n\n"
            "The Memory Management Unit (MMU) is the dedicated hardware component responsible "
            "for handling memory references and translating virtual addresses into physical addresses. "
            "Paging organizes virtual memory into fixed-length contiguous blocks called pages, "
            "typically 4096 bytes (4 KiB) in modern x86-64 microarchitectures.\n\n"
            "When a requested page is not resident in physical RAM, the CPU hardware generates a "
            "page fault exception (interrupt vector 14). The kernel page fault handler intercepts "
            "this interrupt, allocates a free frame, retrieves the required page content from swap space, "
            "updates the page table entry (PTE), and resumes the user process."
        ),
    },
    {
        "id": "doc_02_forensics",
        "title": "Digital Forensics and File Carving Principles",
        "content": (
            "Digital Forensics: Principles of Signature-Based Data Carving\n"
            "============================================================\n"
            "Data carving is the forensic extraction of files from raw unallocated disk space "
            "without relying on underlying filesystem metadata such as directory tables or inode logs. "
            "When a storage volume undergoes a quick format or file deletion, the filesystem marks the "
            "allocated cluster entries as free, but the underlying flash cells retain "
            "the original payload until overwritten by new input/output operations.\n\n"
            "Partial overwrites occur when new write requests occupy sectors previously belonging to "
            "deleted files. Combining deterministic gap detection with generative AI models enables "
            "inferring missing sequences by utilizing intact semantic context."
        ),
    },
    {
        "id": "doc_03_recovery_incident",
        "title": "RUET CSE 3200 Forensic Data Recovery Experiment",
        "content": (
            "RUET CSE course 3200 is a software development and systems project course at Rajshahi "
            "University of Engineering & Technology. In this course, we built a Forensic Partial Data "
            "Recovery and AI Reconstruction System.\n\n"
            "When a file is deleted from a USB flash drive, the filesystem only marks the cluster as "
            "free while the actual text bytes remain on the NAND flash memory until overwritten. "
            "Using raw sector carving and Gemini AI fill-in-the-middle reconstruction, we can recover "
            "and restore lost data safely."
        ),
    },
]


def generate_ground_truth_dataset(
    output_dir: Path = GROUND_TRUTH_DIR,
    manifest_path: Path = MANIFEST_PATH,
) -> List[Dict[str, Any]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_records: List[Dict[str, Any]] = []
    start_marker = SUPPORTED_SIGNATURES["txt_marked"].header.decode("utf-8")
    sig_footer = SUPPORTED_SIGNATURES["txt_marked"].footer
    end_marker = sig_footer.decode("utf-8") if sig_footer else "\n===END_GROUND_TRUTH_FILE===\n"

    for item in SAMPLE_TEXTS:
        file_path = output_dir / f"{item['id']}.txt"
        wrapped = f"{start_marker}ID: {item['id']}\nTITLE: {item['title']}\n\n{item['content']}{end_marker}"
        raw_bytes = wrapped.encode("utf-8")
        file_path.write_bytes(raw_bytes)
        manifest_records.append({
            "id": item["id"],
            "filename": file_path.name,
            "type": "txt_marked",
            "title": item["title"],
            "size_bytes": len(raw_bytes),
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "path": str(file_path),
            "raw_text_content": item["content"],
        })

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps({"version": "1.0", "item_count": len(manifest_records), "files": manifest_records}, indent=2),
        encoding="utf-8",
    )
    return manifest_records


def create_simulated_disk_image(image_path: str, size_mb: int = 8, fill_byte: bytes = b"\x00") -> str:
    p = Path(image_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    size_bytes = size_mb * 1024 * 1024
    chunk = fill_byte * 65536
    with open(p, "wb") as f:
        written = 0
        while written < size_bytes:
            to_write = min(len(chunk), size_bytes - written)
            f.write(chunk[:to_write])
            written += to_write
    return str(p.resolve())


def write_dataset_to_disk(
    target_path: str,
    manifest_path: Path = MANIFEST_PATH,
    confirm: bool = False,
    block_size: int = DEFAULT_BLOCK_SIZE,
    offset_start: int = DEFAULT_BLOCK_SIZE * 4,
) -> List[Dict[str, Any]]:
    info = get_device_info(target_path)
    if info["is_block_device"] and not confirm:
        raise PermissionError(f"Writing to raw block device '{target_path}' requires confirm=True.")

    if not Path(manifest_path).exists():
        generate_ground_truth_dataset(manifest_path=Path(manifest_path))

    manifest_data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0)
    fd = os.open(target_path, flags)
    written_layout: List[Dict[str, Any]] = []

    try:
        curr_offset = offset_start
        os.lseek(fd, curr_offset, os.SEEK_SET)
        for file_info in manifest_data["files"]:
            source_file = Path(file_info["path"])
            if not source_file.exists():
                continue
            data = source_file.read_bytes()
            if curr_offset % block_size != 0:
                curr_offset += block_size - (curr_offset % block_size)
                os.lseek(fd, curr_offset, os.SEEK_SET)
            start_offset = curr_offset
            os.write(fd, data)
            end_offset = curr_offset + len(data)
            written_layout.append({
                "id": file_info["id"],
                "filename": file_info["filename"],
                "type": file_info["type"],
                "start_offset": start_offset,
                "end_offset": end_offset,
                "size_bytes": len(data),
                "sha256": file_info["sha256"],
            })
            curr_offset = end_offset

        layout_path = Path(target_path).parent / f"{Path(target_path).stem}_layout.json"
        layout_path.write_text(json.dumps(written_layout, indent=2), encoding="utf-8")
    finally:
        os.close(fd)

    return written_layout


def apply_controlled_overwrite(
    target_path: str,
    overwrite_percent: float,
    confirm: bool = False,
    mode: str = "random",
    seed: int = 42,
) -> List[Tuple[int, int]]:
    if overwrite_percent <= 0 or overwrite_percent > 100:
        raise ValueError("overwrite_percent must be between 0 and 100")

    info = get_device_info(target_path)
    if info["is_block_device"] and not confirm:
        raise PermissionError(f"Overwriting raw block device '{target_path}' requires confirm=True.")

    layout_path = Path(target_path).parent / f"{Path(target_path).stem}_layout.json"
    if layout_path.exists():
        layout = json.loads(layout_path.read_text(encoding="utf-8"))
        min_offset = min(item["start_offset"] for item in layout)
        max_offset = max(item["end_offset"] for item in layout)
        region_size = max_offset - min_offset
    else:
        min_offset = 0
        region_size = info["size_bytes"] or os.path.getsize(target_path)

    bytes_to_corrupt = int(region_size * (overwrite_percent / 100.0))
    rng = random.Random(seed)
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0)
    fd = os.open(target_path, flags)
    corrupted_spans: List[Tuple[int, int]] = []

    try:
        chunk_size = 512
        num_chunks = max(1, bytes_to_corrupt // chunk_size)
        possible_slots = list(range(min_offset, max(min_offset + 1, min_offset + region_size - chunk_size), chunk_size))
        if not possible_slots:
            possible_slots = [min_offset]
        chosen_offsets = sorted(rng.sample(possible_slots, min(num_chunks, len(possible_slots))))

        for offset in chosen_offsets:
            os.lseek(fd, offset, os.SEEK_SET)
            if mode == "random":
                payload = rng.randbytes(chunk_size)
            elif mode == "zeros":
                payload = b"\x00" * chunk_size
            else:
                payload = b"\xDE\xAD\xBE\xEF" * (chunk_size // 4)
            os.write(fd, payload)
            corrupted_spans.append((offset, offset + chunk_size))
    finally:
        os.close(fd)

    return corrupted_spans
