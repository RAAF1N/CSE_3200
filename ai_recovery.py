"""
Gap Detection, Gemini AI Reconstruction & Quantitative Evaluation (ai_recovery.py)

Consolidates:
1. Deterministic & blind byte-level gap detection and masked prompt synthesis.
2. Fill-in-the-middle AI reconstruction via Google Gemini API with automatic fallback.
3. Quantitative forensic evaluation (Levenshtein, WER, ROUGE-L, BLEU-4, preservation).
"""

from __future__ import annotations

import collections
import csv
import difflib
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core_engine import (
    CARVED_DIR,
    DAMAGE_MAPS_DIR,
    DEFAULT_API_KEY,
    EVALUATION_DIR,
    FALLBACK_MODEL,
    GEMINI_ENDPOINT_BASE,
    MANIFEST_PATH,
    PRIMARY_MODEL,
    RECONSTRUCTED_DIR,
    SUPPORTED_SIGNATURES,
)


# ---------------------------------------------------------------------------
# Gap Detector (Deterministic & Blind Heuristic)
# ---------------------------------------------------------------------------

class GapDetector:
    def __init__(self, output_dir: Path = DAMAGE_MAPS_DIR):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def extract_clean_text_payload(self, raw_bytes: bytes) -> str:
        text = raw_bytes.decode("utf-8", errors="replace")
        sig = SUPPORTED_SIGNATURES.get("txt_marked")
        start_marker = sig.header.decode("utf-8", errors="ignore") if sig else "===START_GROUND_TRUTH_FILE===\n"
        end_marker = sig.footer.decode("utf-8", errors="ignore").strip() if (sig and sig.footer) else "===END_GROUND_TRUTH_FILE==="

        if start_marker in text:
            text = text.split(start_marker, 1)[1]
        if end_marker in text:
            text = text.split(end_marker, 1)[0]

        lines = text.splitlines(keepends=True)
        body_lines: List[str] = []
        in_header = True
        for line in lines:
            if in_header:
                if line.startswith("ID: ") or line.startswith("TITLE: ") or line.strip() == "":
                    continue
                in_header = False
            body_lines.append(line)
        return "".join(body_lines).strip()

    def detect_byte_gaps(
        self,
        ground_truth_bytes: bytes,
        carved_bytes: bytes,
        min_intact_block_size: int = 1,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        gt_len = len(ground_truth_bytes)
        carved_len = len(carved_bytes)
        if gt_len == 0:
            return [], {
                "ground_truth_size": 0,
                "carved_size": carved_len,
                "evaluated_span": 0,
                "intact_bytes": 0,
                "missing_bytes": 0,
                "damage_percentage": 0.0,
            }

        sm = difflib.SequenceMatcher(None, ground_truth_bytes, carved_bytes, autojunk=False)
        matching_blocks = sm.get_matching_blocks()
        spans: List[Dict[str, Any]] = []
        gt_cursor = 0
        intact_bytes = 0

        for match in matching_blocks:
            gt_start, block_len = match.a, match.size
            if gt_start > gt_cursor:
                spans.append({
                    "start": gt_cursor,
                    "end": gt_start,
                    "length": gt_start - gt_cursor,
                    "status": "missing",
                })
            if block_len >= min_intact_block_size:
                spans.append({
                    "start": gt_start,
                    "end": gt_start + block_len,
                    "length": block_len,
                    "status": "intact",
                })
                intact_bytes += block_len
                gt_cursor = gt_start + block_len
            else:
                gt_cursor = gt_start

        if gt_cursor < gt_len:
            spans.append({
                "start": gt_cursor,
                "end": gt_len,
                "length": gt_len - gt_cursor,
                "status": "missing",
            })

        missing_bytes = gt_len - intact_bytes
        damage_pct = (missing_bytes / gt_len * 100.0) if gt_len > 0 else 0.0
        stats = {
            "ground_truth_size": gt_len,
            "carved_size": carved_len,
            "evaluated_span": gt_len,
            "intact_bytes": intact_bytes,
            "missing_bytes": missing_bytes,
            "damage_percentage": round(damage_pct, 2),
        }
        return spans, stats

    def create_masked_text_representation(
        self,
        ground_truth_text: str,
        carved_raw_bytes: bytes,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        gt_bytes = ground_truth_text.encode("utf-8")
        spans, _ = self.detect_byte_gaps(gt_bytes, carved_raw_bytes)
        masked_parts: List[str] = []
        gap_records: List[Dict[str, Any]] = []
        gap_id = 0

        for span in spans:
            start = span["start"]
            end = min(span["end"], len(gt_bytes))
            if start >= len(gt_bytes):
                break
            span_slice = gt_bytes[start:end]
            if span["status"] == "intact":
                masked_parts.append(span_slice.decode("utf-8", errors="replace"))
            else:
                gap_id += 1
                approx_bytes = span["length"]
                approx_words = max(1, approx_bytes // 6)
                token = f"[MISSING_SPAN_{gap_id}: ~{approx_bytes} bytes, ~{approx_words} words]"
                masked_parts.append(f" {token} ")
                gap_records.append({
                    "gap_id": gap_id,
                    "token": token,
                    "start_byte": start,
                    "end_byte": end,
                    "byte_length": span["length"],
                    "ground_truth_span": span_slice.decode("utf-8", errors="replace"),
                })

        masked_text = re.sub(r" +", " ", "".join(masked_parts)).strip()
        return masked_text, gap_records

    def process_file_pair(
        self,
        item_id: str,
        ground_truth_path: Path,
        carved_path: Path,
        ground_truth_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        gt_bytes = ground_truth_path.read_bytes()
        carved_bytes = carved_path.read_bytes()
        spans, stats = self.detect_byte_gaps(gt_bytes, carved_bytes)

        is_text = ground_truth_path.suffix.lower() in (".txt", ".md", ".log") or ground_truth_text is not None
        masked_text = ""
        gap_records: List[Dict[str, Any]] = []

        if is_text:
            text_to_mask = ground_truth_text if ground_truth_text else self.extract_clean_text_payload(gt_bytes)
            carved_body = self.extract_clean_text_payload(carved_bytes).encode("utf-8")
            masked_text, gap_records = self.create_masked_text_representation(text_to_mask, carved_body)

        damage_map = {
            "id": item_id,
            "ground_truth_path": str(ground_truth_path),
            "carved_path": str(carved_path),
            "is_text": is_text,
            "stats": stats,
            "spans": spans,
            "gaps": gap_records,
            "masked_text": masked_text,
        }

        (self.output_dir / f"{item_id}_damage_map.json").write_text(
            json.dumps(damage_map, indent=2), encoding="utf-8"
        )
        if is_text and masked_text:
            (self.output_dir / f"{item_id}_masked.txt").write_text(masked_text, encoding="utf-8")

        return damage_map


def run_gap_detection_batch(
    ground_truth_manifest_path: Path = MANIFEST_PATH,
    carved_dir: Path = CARVED_DIR,
    output_dir: Path = DAMAGE_MAPS_DIR,
) -> List[Dict[str, Any]]:
    gt_manifest = json.loads(ground_truth_manifest_path.read_text(encoding="utf-8"))
    gt_files = {f["id"]: f for f in gt_manifest["files"]}
    detector = GapDetector(output_dir=output_dir)
    results: List[Dict[str, Any]] = []

    carved_manifest_p = carved_dir / "carved_manifest.json"
    carved_files: List[Path] = []
    if carved_manifest_p.exists():
        c_manifest = json.loads(carved_manifest_p.read_text(encoding="utf-8"))
        carved_files = [Path(c["path"]) for c in c_manifest.get("files", []) if Path(c["path"]).exists()]
    else:
        carved_files = list(carved_dir.glob("carved_*.*"))

    available = list(carved_files)
    for gt_id, gt_entry in gt_files.items():
        gt_path = Path(gt_entry["path"])
        if not gt_path.exists():
            continue

        matched: Optional[Path] = None
        for cf in available:
            try:
                if f"ID: {gt_id}" in cf.read_bytes()[:512].decode("utf-8", errors="ignore"):
                    matched = cf
                    break
            except Exception:
                pass

        if matched is None:
            ext = gt_path.suffix.lower()
            matching_ext = [cf for cf in available if cf.suffix.lower() == ext]
            if matching_ext:
                matched = min(matching_ext, key=lambda p: abs(p.stat().st_size - gt_entry["size_bytes"]))

        if matched is not None:
            available.remove(matched)
            results.append(
                detector.process_file_pair(
                    item_id=gt_id,
                    ground_truth_path=gt_path,
                    carved_path=matched,
                    ground_truth_text=gt_entry.get("raw_text_content"),
                )
            )
    return results


def detect_corrupted_spans_for_real_file(
    carved_text: str,
    original_text: Optional[str] = None,
    overwrite_prefix: Optional[str] = None,
) -> Dict[str, Any]:
    """Detects corrupted/overwritten regions using either ground-truth alignment or blind heuristics."""
    if original_text:
        sm = difflib.SequenceMatcher(None, original_text, carved_text, autojunk=False)
        masked_parts: List[str] = []
        spans: List[Dict[str, Any]] = []
        gt_cursor = 0
        last_carved_end = 0
        span_idx = 0

        for match in sm.get_matching_blocks():
            gt_start, carved_start, size = match.a, match.b, match.size
            if gt_start > gt_cursor:
                span_idx += 1
                missing_text = original_text[gt_cursor:gt_start]
                approx_words = max(1, len(missing_text.split()))
                overwritten_chunk = carved_text[last_carved_end:carved_start].strip()
                placeholder = f"[CORRUPTED_SPAN_{span_idx}: ~{approx_words} words overwritten]"
                if overwritten_chunk and len(overwritten_chunk) <= 80 and "\ufffd" not in overwritten_chunk:
                    placeholder = f"[CORRUPTED_SPAN_{span_idx}: ~{approx_words} words, overwritten with: '{overwritten_chunk}']"
                masked_parts.append(f" {placeholder} ")
                spans.append({
                    "type": "corrupted",
                    "gt_start": gt_cursor,
                    "gt_end": gt_start,
                    "length": len(missing_text),
                    "approx_words": approx_words,
                })

            if size > 0:
                masked_parts.append(original_text[gt_start : gt_start + size])
                spans.append({
                    "type": "intact",
                    "gt_start": gt_start,
                    "gt_end": gt_start + size,
                    "length": size,
                })
                gt_cursor = gt_start + size
                last_carved_end = carved_start + size

        if gt_cursor < len(original_text):
            span_idx += 1
            missing_text = original_text[gt_cursor:]
            approx_words = max(1, len(missing_text.split()))
            masked_parts.append(f" [CORRUPTED_SPAN_{span_idx}: ~{approx_words} words truncated] ")
            spans.append({
                "type": "corrupted",
                "gt_start": gt_cursor,
                "gt_end": len(original_text),
                "length": len(missing_text),
                "approx_words": approx_words,
            })

        masked_text = re.sub(r" +", " ", "".join(masked_parts)).strip()
        intact_len = sum(s["length"] for s in spans if s["type"] == "intact")
        missing_len = len(original_text) - intact_len
        damage_pct = (missing_len / len(original_text) * 100.0) if original_text else 0.0
        return {
            "mode": "ground_truth_aligned",
            "original_text": original_text,
            "carved_text": carved_text,
            "masked_text": masked_text,
            "intact_bytes": intact_len,
            "corrupted_bytes": missing_len,
            "damage_percentage": round(damage_pct, 2),
            "spans": spans,
        }

    # Heuristic blind mode: handle known overwriting prefix first, then collapse corrupted chars
    working_text = carved_text
    head_marker = ""
    if overwrite_prefix:
        prefix = overwrite_prefix.strip("\r\n")
        if prefix and working_text.startswith(prefix):
            approx_w = max(1, len(prefix.split()))
            working_text = working_text[len(prefix):]
            sep = "" if (working_text and working_text[0].isalnum()) else " "
            head_marker = f"[CORRUPTED_SPAN_HEAD: ~{approx_w} words overwritten at document start]{sep}"

    parts: List[str] = []
    junk_count = 0
    for ch in working_text:
        if ch in ("\x00", "\ufffd") or not (ch.isprintable() or ch in ("\n", "\r", "\t")):
            junk_count += 1
        else:
            if junk_count > 0:
                parts.append(f" [CORRUPTED_SPAN: ~{junk_count} corrupted chars] ")
                junk_count = 0
            parts.append(ch)
    if junk_count > 0:
        parts.append(f" [CORRUPTED_SPAN: ~{junk_count} corrupted chars] ")

    cleaned = head_marker + "".join(parts)
    # Collapse isolated random UTF-8 byte-pair artifacts (e.g. from XORed ASCII) touching [CORRUPTED_SPAN]
    cleaned = re.sub(r"[\u0080-\uffff]{1,4}\s*(\[CORRUPTED_SPAN[^\]]*\])", r" \1", cleaned)
    cleaned = re.sub(r"(\[CORRUPTED_SPAN[^\]]*\])\s*[\u0080-\uffff]{1,4}", r"\1 ", cleaned)
    for _ in range(5):
        cleaned = re.sub(
            r"\[CORRUPTED_SPAN[^\]]*\]\s*(?:[\u0080-\uffff]{1,4}|[^\w\s]{1,3})?\s*\[CORRUPTED_SPAN[^\]]*\]",
            "[CORRUPTED_SPAN]",
            cleaned,
        )
    cleaned = re.sub(r" {2,}", " ", cleaned).strip()

    return {
        "mode": "heuristic_blind_head" if head_marker else "heuristic_blind",
        "original_text": None,
        "carved_text": carved_text,
        "masked_text": cleaned,
        "damage_percentage": 0.0,
        "spans": [],
    }


# ---------------------------------------------------------------------------
# Gemini AI Reconstructor
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "You are an expert digital forensics AI specialist performing precise text restoration "
    "on files recovered from damaged or overwritten storage devices.\n\n"
    "Your task is fill-in-the-middle restoration: replace every placeholder marker like "
    "[CORRUPTED_SPAN_HEAD: ...], [CORRUPTED_SPAN], or [MISSING_SPAN_N: ...] with the missing words or word-parts.\n\n"
    "RULES:\n"
    "1. Keep all surrounding intact text unchanged.\n"
    "2. Replace every [...] marker completely with fluent, contextually accurate text. "
    "If a marker is inside a split word (e.g. 'tabl[CORRUPTED_SPAN]ata'), smoothly complete the split words and the missing clause between them.\n"
    "3. NEVER keep any [...] placeholder token in your response. Output ONLY the clean, restored document text."
)


class GeminiReconstructor:
    def __init__(
        self,
        api_key: str = DEFAULT_API_KEY,
        primary_model: str = PRIMARY_MODEL,
        fallback_model: str = FALLBACK_MODEL,
        endpoint_base: str = GEMINI_ENDPOINT_BASE,
        output_dir: Path = RECONSTRUCTED_DIR,
    ):
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        self.primary_model = primary_model
        self.fallback_model = fallback_model
        self.endpoint_base = endpoint_base.rstrip("/")
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def _call_gemini_api(self, model: str, prompt: str, timeout: int = 45) -> Dict[str, Any]:
        if not self.api_key:
            raise ValueError("Gemini API key is missing. Set GEMINI_API_KEY or configure it in Settings.")

        url = f"{self.endpoint_base}/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(self.api_key)}"
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "topP": 0.9, "maxOutputTokens": 4096},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

        last_error: Optional[Exception] = None
        for attempt in range(2):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as he:
                last_error = he
                if he.code in (429, 503) and attempt == 0:
                    time.sleep(1.5)
                    continue
                raise
            except Exception as ex:
                last_error = ex
                if attempt == 0:
                    time.sleep(1.0)
                    continue
                raise
        raise last_error or RuntimeError("Unknown Gemini API failure")

    def reconstruct_text(
        self,
        masked_text: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        doc_title = (context or {}).get("title", "Forensic Document")
        user_prompt = (
            f"Document Title / Topic: {doc_title}\n\n"
            f"Below is the damaged document. Every [CORRUPTED_SPAN...] or [MISSING_SPAN...] marker must be "
            f"completely replaced with restored text so NO placeholder tags remain:\n"
            f"--- START DAMAGED DOCUMENT ---\n{masked_text}\n--- END DAMAGED DOCUMENT ---\n\n"
            f"Output ONLY the complete restored document text (with all placeholders replaced):"
        )
        metadata: Dict[str, Any] = {
            "primary_model": self.primary_model,
            "fallback_model": self.fallback_model,
            "model_used": None,
            "fallback_triggered": False,
            "fallback_reason": None,
            "latency_ms": 0,
        }

        t_start = time.perf_counter()
        try:
            resp = self._call_gemini_api(self.primary_model, user_prompt)
            metadata["model_used"] = self.primary_model
        except Exception as e_primary:
            metadata["fallback_triggered"] = True
            metadata["fallback_reason"] = str(e_primary)
            resp = self._call_gemini_api(self.fallback_model, user_prompt)
            metadata["model_used"] = self.fallback_model

        metadata["latency_ms"] = round((time.perf_counter() - t_start) * 1000, 2)
        candidates = resp.get("candidates", [])
        if not candidates:
            raise ValueError("Gemini returned empty candidates list.")
        parts = candidates[0].get("content", {}).get("parts", [])
        reconstructed = "".join(p.get("text", "") for p in parts).strip()
        if reconstructed.startswith("```") and reconstructed.endswith("```"):
            lines = reconstructed.splitlines()
            if len(lines) >= 2:
                reconstructed = "\n".join(lines[1:-1]).strip()
        for marker in ("--- START DAMAGED DOCUMENT ---", "--- END DAMAGED DOCUMENT ---"):
            reconstructed = reconstructed.replace(marker, "")
        reconstructed = reconstructed.strip()

        # Self-healing pass if a lite model left placeholder tags in the output
        if "[CORRUPTED_SPAN" in reconstructed or "[MISSING_SPAN" in reconstructed:
            cleanup_prompt = (
                "The text below still contains bracketed placeholder tags like [CORRUPTED_SPAN...] or [MISSING_SPAN...]. "
                "Replace every bracketed tag with the inferred missing words/letters so it reads naturally as one seamless "
                "document with ZERO '[' or ']' placeholder tags left:\n\n" + reconstructed
            )
            used_model = metadata["model_used"] or self.fallback_model
            try:
                resp2 = self._call_gemini_api(used_model, cleanup_prompt)
                parts2 = resp2.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                cleaned2 = "".join(p.get("text", "") for p in parts2).strip()
                if cleaned2:
                    for marker in ("--- START DAMAGED DOCUMENT ---", "--- END DAMAGED DOCUMENT ---"):
                        cleaned2 = cleaned2.replace(marker, "")
                    reconstructed = cleaned2.strip()
            except Exception:
                pass

        return reconstructed, metadata

    def process_damage_map_file(self, damage_map_path: Path) -> Dict[str, Any]:
        dmap = json.loads(damage_map_path.read_text(encoding="utf-8"))
        item_id = dmap.get("id") or damage_map_path.stem.replace("_damage_map", "")
        if not dmap.get("is_text", "masked_text" in dmap):
            return {"status": "unsupported", "id": item_id}

        masked_text = dmap.get("masked_text", "")
        if not masked_text:
            return {"status": "skipped", "id": item_id}

        reconstructed_text, meta = self.reconstruct_text(
            masked_text, context={"id": item_id, "title": item_id.replace("_", " ").title()}
        )
        out_txt = self.output_dir / f"{item_id}_reconstructed.txt"
        out_txt.write_text(reconstructed_text, encoding="utf-8")
        payload = {
            "id": item_id,
            "damage_map_path": str(damage_map_path),
            "reconstructed_path": str(out_txt),
            "metadata": meta,
        }
        (self.output_dir / f"{item_id}_meta.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return payload


def run_reconstruction_batch(
    damage_maps_dir: Path = DAMAGE_MAPS_DIR,
    output_dir: Path = RECONSTRUCTED_DIR,
    api_key: str = DEFAULT_API_KEY,
    primary_model: str = PRIMARY_MODEL,
    fallback_model: str = FALLBACK_MODEL,
) -> List[Dict[str, Any]]:
    reconstructor = GeminiReconstructor(
        api_key=api_key,
        primary_model=primary_model,
        fallback_model=fallback_model,
        output_dir=output_dir,
    )
    results: List[Dict[str, Any]] = []
    for map_file in damage_maps_dir.glob("*_damage_map.json"):
        try:
            results.append(reconstructor.process_damage_map_file(map_file))
        except Exception as exc:
            print(f"[RECONSTRUCT ERROR] {map_file.name}: {exc}")
    return results


# ---------------------------------------------------------------------------
# Quantitative Forensic Evaluation Metrics
# ---------------------------------------------------------------------------

def compute_levenshtein(s1: str, s2: str) -> int:
    if len(s1) < len(s2):
        s1, s2 = s2, s1
    if not s2:
        return len(s1)
    prev = list(range(len(s2) + 1))
    for i, c1 in enumerate(s1):
        curr = [i + 1] + [0] * len(s2)
        for j, c2 in enumerate(s2):
            curr[j + 1] = min(prev[j + 1] + 1, curr[j] + 1, prev[j] + (c1 != c2))
        prev = curr
    return prev[-1]


def compute_word_metrics(gt_text: str, rec_text: str) -> Tuple[float, float]:
    gt_w, rec_w = gt_text.split(), rec_text.split()
    if not gt_w:
        return (0.0, 1.0) if not rec_w else (1.0, 0.0)
    d = [[0] * (len(rec_w) + 1) for _ in range(len(gt_w) + 1)]
    for i in range(len(gt_w) + 1):
        d[i][0] = i
    for j in range(len(rec_w) + 1):
        d[0][j] = j
    for i in range(1, len(gt_w) + 1):
        for j in range(1, len(rec_w) + 1):
            cost = 0 if gt_w[i - 1] == rec_w[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
    dist = d[len(gt_w)][len(rec_w)]
    return round(dist / len(gt_w), 4), round(max(0.0, 1.0 - dist / max(len(gt_w), len(rec_w))), 4)


def compute_rouge_l(reference: str, candidate: str) -> float:
    ref_t, cand_t = reference.split(), candidate.split()
    m, n = len(ref_t), len(cand_t)
    if m == 0 or n == 0:
        return 0.0
    dp = [0] * (n + 1)
    for i in range(1, m + 1):
        prev = 0
        for j in range(1, n + 1):
            temp = dp[j]
            dp[j] = (prev + 1) if ref_t[i - 1] == cand_t[j - 1] else max(dp[j], dp[j - 1])
            prev = temp
    lcs = dp[n]
    prec, rec = lcs / n, lcs / m
    return round((2 * prec * rec) / (prec + rec), 4) if (prec + rec) > 0 else 0.0


def compute_bleu_score(reference: str, candidate: str, max_n: int = 4) -> float:
    ref_t, cand_t = reference.split(), candidate.split()
    c_len, r_len = len(cand_t), len(ref_t)
    if c_len == 0 or r_len == 0:
        return 0.0
    bp = 1.0 if c_len > r_len else math.exp(1 - (r_len / c_len))
    log_p = []
    for n in range(1, max_n + 1):
        c_ng = collections.Counter(tuple(cand_t[i : i + n]) for i in range(c_len - n + 1))
        r_ng = collections.Counter(tuple(ref_t[i : i + n]) for i in range(r_len - n + 1))
        total = sum(c_ng.values())
        if total == 0:
            log_p.append(math.log(1e-9))
        else:
            overlap = sum(min(cnt, r_ng.get(ng, 0)) for ng, cnt in c_ng.items())
            log_p.append(math.log((overlap + 0.1) / (total + 0.1)))
    return round(bp * math.exp(sum(log_p) / len(log_p)), 4)


def compute_intact_preservation(
    ground_truth_text: str,
    reconstructed_text: str,
    damage_map: Optional[Dict[str, Any]] = None,
) -> float:
    if not damage_map or "spans" not in damage_map:
        return 1.0
    gt_bytes = ground_truth_text.encode("utf-8")
    intact = [s for s in damage_map.get("spans", []) if s.get("status") == "intact" and s.get("length", 0) > 8]
    if not intact:
        return 1.0
    preserved = sum(
        1 for s in intact if gt_bytes[s["start"] : s["end"]].decode("utf-8", errors="ignore").strip() in reconstructed_text
    )
    return round(preserved / len(intact), 4)


def run_evaluation_pipeline(
    manifest_path: Path = MANIFEST_PATH,
    reconstructed_dir: Path = RECONSTRUCTED_DIR,
    damage_maps_dir: Path = DAMAGE_MAPS_DIR,
    output_dir: Path = EVALUATION_DIR,
    overwrite_pct: float = 0.0,
) -> List[Dict[str, Any]]:
    gt_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    output_dir.mkdir(parents=True, exist_ok=True)
    records: List[Dict[str, Any]] = []

    for entry in gt_manifest.get("files", []):
        gt_id = entry["id"]
        raw_gt = entry.get("raw_text_content")
        rec_path = reconstructed_dir / f"{gt_id}_reconstructed.txt"
        if not raw_gt or not rec_path.exists():
            continue

        rec_text = rec_path.read_text(encoding="utf-8")
        dmap_path = damage_maps_dir / f"{gt_id}_damage_map.json"
        dmap = json.loads(dmap_path.read_text(encoding="utf-8")) if dmap_path.exists() else None

        char_dist = compute_levenshtein(raw_gt, rec_text)
        char_acc = max(0.0, 1.0 - char_dist / max(len(raw_gt), len(rec_text), 1))
        wer, word_acc = compute_word_metrics(raw_gt, rec_text)
        rouge_l = compute_rouge_l(raw_gt, rec_text)
        bleu = compute_bleu_score(raw_gt, rec_text)
        preservation = compute_intact_preservation(raw_gt, rec_text, dmap)
        initial_dmg = dmap.get("stats", {}).get("damage_percentage", overwrite_pct) if dmap else overwrite_pct

        records.append({
            "id": gt_id,
            "overwrite_pct": round(overwrite_pct, 2),
            "initial_damage_pct": round(initial_dmg, 2),
            "char_length_gt": len(raw_gt),
            "char_length_rec": len(rec_text),
            "char_edit_distance": char_dist,
            "char_accuracy": round(char_acc * 100.0, 2),
            "word_error_rate": round(wer * 100.0, 2),
            "word_accuracy": round(word_acc * 100.0, 2),
            "rouge_l_f1": round(rouge_l * 100.0, 2),
            "bleu_score": round(bleu * 100.0, 2),
            "intact_preservation": round(preservation * 100.0, 2),
        })

    if records:
        csv_path = output_dir / "eval_results.csv"
        fieldnames = list(records[0].keys())
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(records)

    return records
