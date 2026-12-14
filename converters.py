"""Disc image & archive converters for PS2Tool_2027.

Supported conversions:
- VCD -> BIN + CUE (PS1 POPStarter .vcd)
- BIN/CUE -> VCD (PS1 POPStarter .vcd)
- BIN Combine (merge multi-track .bin/.cue into a single .bin + .cue)
- BIN/CUE -> ISO (MODE1/2352, MODE2/2352, MODE2/2336, 2048)
- ISO -> ZSO (OPL LZ4 compressed PS2 ISO)
- ZSO -> ISO (decompress ZSO to standard ISO)
- ISO/CUE -> CHD (via chdman)
- CHD -> ISO (via chdman)
- Files/Folders -> ZIP (and Extract ZIP)
"""

from __future__ import annotations

import os
import re
import struct
import subprocess
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path

from tool_env import CancelledError, ProgressCallback, check_cancel, find_chdman

# --- Constants ---
VCD_HEADER_SIZE = 0x100000  # 1 MiB POPStarter VCD header
RAW_SECTOR_2352 = 2352
RAW_SECTOR_2336 = 2336
ISO_SECTOR_SIZE = 2048
CD_SYNC_PATTERN = b"\x00\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\x00"

ZSO_MAGIC = b"ZISO"
ZSO_HEADER_FMT = "<4sIQIBB2s"
ZSO_HEADER_SIZE = 24
ZSO_UNCOMPRESSED_FLAG = 0x80000000

DVD_THRESHOLD_BYTES = 700 * 1024 * 1024  # 700 MiB


# =============================================================================
# 1. VCD -> BIN + CUE (POPStarter PS1 VCD)
# =============================================================================


def _bcd_to_int(byte: int) -> int | None:
    hi = (byte >> 4) & 0x0F
    lo = byte & 0x0F
    if hi > 9 or lo > 9:
        return None
    return hi * 10 + lo


def _msf_to_frames(m: int, s: int, f: int) -> int:
    return (m * 60 + s) * 75 + f


def _frames_to_msf_str(frames: int) -> str:
    frames = max(0, frames)
    f = frames % 75
    total_sec = frames // 75
    s = total_sec % 60
    m = total_sec // 60
    return f"{m:02d}:{s:02d}:{f:02d}"


def _parse_pops_toc(header: bytes) -> list[tuple[int, str, str]]:
    """Parse 10-byte CD TOC entries from the start of a POPStarter VCD header.

    Returns a list of (track_num, mode_str, index01_msf_str). Empty if not found.
    """
    tracks: dict[int, tuple[str, str]] = {}
    # TOC region is at the start of the 1 MiB header (typically first 0x400 bytes)
    for offset in range(0, min(len(header), 0x400) - 9, 10):
        entry = header[offset : offset + 10]
        adr_ctrl = entry[0]
        point = entry[2]
        if adr_ctrl not in (0x01, 0x21, 0x41, 0x61):
            continue
        track_num = _bcd_to_int(point)
        if track_num is None or not (1 <= track_num <= 99):
            continue
        pm = _bcd_to_int(entry[7])
        ps = _bcd_to_int(entry[8])
        pf = _bcd_to_int(entry[9])
        if pm is None or ps is None or pf is None or ps >= 60 or pf >= 75:
            continue
        # Subtract standard 2-second (150-frame) pregap so Track 1 starts at 00:00:00
        frames = max(0, _msf_to_frames(pm, ps, pf) - 150)
        is_data = bool(adr_ctrl & 0x40)
        mode = "MODE2/2352" if is_data else "AUDIO"
        tracks[track_num] = (mode, _frames_to_msf_str(frames))

    if 1 not in tracks:
        return []
    return [(num, tracks[num][0], tracks[num][1]) for num in sorted(tracks)]


def vcd_to_bin_cue(
    vcd_path: Path,
    output_dir: Path | None = None,
    *,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> tuple[Path, Path]:
    """Convert a POPStarter .VCD image to .bin and .cue files."""
    vcd_path = Path(vcd_path)
    if not vcd_path.is_file():
        raise FileNotFoundError(f"VCD file not found: {vcd_path}")

    total_size = vcd_path.stat().st_size
    if total_size <= VCD_HEADER_SIZE:
        raise ValueError(
            f"File is too small to be a POPStarter VCD (must be larger than {VCD_HEADER_SIZE:,} bytes)."
        )

    out_dir = Path(output_dir) if output_dir is not None else vcd_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = vcd_path.stem
    bin_path = out_dir / f"{stem}.bin"
    cue_path = out_dir / f"{stem}.cue"

    payload_size = total_size - VCD_HEADER_SIZE
    chunk_size = 4 * 1024 * 1024  # 4 MiB
    copied = 0

    with vcd_path.open("rb") as src:
        header = src.read(VCD_HEADER_SIZE)
        tracks = _parse_pops_toc(header)

        with bin_path.open("wb") as dst:
            while copied < payload_size:
                check_cancel(cancel)
                chunk = src.read(min(chunk_size, payload_size - copied))
                if not chunk:
                    break
                dst.write(chunk)
                copied += len(chunk)
                if progress:
                    progress(
                        copied / payload_size,
                        f"Extracting BIN: {copied / (1024 * 1024):.1f} / {payload_size / (1024 * 1024):.1f} MiB",
                    )

    if not tracks:
        tracks = [(1, "MODE2/2352", "00:00:00")]

    cue_lines = [f'FILE "{bin_path.name}" BINARY']
    for track_num, mode, msf in tracks:
        cue_lines.append(f"  TRACK {track_num:02d} {mode}")
        cue_lines.append(f"    INDEX 01 {msf}")
    cue_path.write_text("\n".join(cue_lines) + "\n", encoding="utf-8")

    if progress:
        progress(1.0, f"Created {bin_path.name} and {cue_path.name}")
    return bin_path, cue_path


def _int_to_bcd(value: int) -> int:
    value = max(0, min(99, value))
    return ((value // 10) << 4) | (value % 10)


def _frames_to_msf_bcd(frames: int) -> tuple[int, int, int]:
    frames = max(0, frames)
    f = frames % 75
    total_sec = frames // 75
    s = total_sec % 60
    m = total_sec // 60
    return (_int_to_bcd(m), _int_to_bcd(s), _int_to_bcd(f))


def _resolve_cue_file(cue_dir: Path, raw_name: str) -> Path:
    candidate = cue_dir / raw_name
    if candidate.exists():
        return candidate
    target_lower = Path(raw_name).name.lower()
    for p in cue_dir.iterdir():
        if p.name.lower() == target_lower:
            return p
    return candidate


def _parse_full_cue(cue_path: Path) -> list[tuple[Path, list[tuple[int, str, list[tuple[int, int]]]]]]:
    """Parse all FILE blocks, TRACKs, and INDEXes from a .cue sheet.

    Returns a list of (bin_path, [(track_num, mode, [(index_num, frames), ...]), ...]).
    """
    text = cue_path.read_text(encoding="utf-8", errors="replace")
    files: list[tuple[Path, list[tuple[int, str, list[tuple[int, int]]]]]] = []
    cur_tracks: list[tuple[int, str, list[tuple[int, int]]]] | None = None

    for line in text.splitlines():
        m_file = _CUE_FILE_RE.match(line)
        if m_file:
            fname = m_file.group(1) or m_file.group(2)
            bin_p = _resolve_cue_file(cue_path.parent, fname)
            cur_tracks = []
            files.append((bin_p, cur_tracks))
            continue

        m_track = _CUE_TRACK_RE.match(line)
        if m_track and cur_tracks is not None:
            cur_tracks.append((int(m_track.group(1)), m_track.group(2).upper(), []))
            continue

        m_idx = _CUE_INDEX_RE.match(line)
        if m_idx and cur_tracks:
            idx_num = int(m_idx.group(1))
            frames = _msf_to_frames(int(m_idx.group(2)), int(m_idx.group(3)), int(m_idx.group(4)))
            cur_tracks[-1][2].append((idx_num, frames))

    if not files:
        raise ValueError(f"No FILE entries found in CUE sheet: {cue_path.name}")
    for bin_p, _ in files:
        if not bin_p.is_file():
            raise FileNotFoundError(f"Referenced BIN file not found: {bin_p}")
    return files


def combine_bin_cue(
    cue_path: Path,
    output_dir: Path | None = None,
    output_stem: str | None = None,
    *,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> tuple[Path, Path]:
    """Merge a multi-track .cue + .bin set into a single unified .bin and .cue."""
    cue_path = Path(cue_path)
    if not cue_path.is_file():
        raise FileNotFoundError(f"CUE file not found: {cue_path}")

    entries = _parse_full_cue(cue_path)
    out_dir = Path(output_dir) if output_dir is not None else cue_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = output_stem or f"{cue_path.stem} (Combined)"
    out_bin = out_dir / f"{stem}.bin"
    out_cue = out_dir / f"{stem}.cue"

    # Prevent clobbering one of the source BIN files
    src_resolved = {p.resolve() for p, _ in entries}
    if out_bin.resolve() in src_resolved:
        out_bin = out_dir / f"{stem} - merged.bin"
        out_cue = out_dir / f"{stem} - merged.cue"

    total_bytes = sum(p.stat().st_size for p, _ in entries) or 1
    copied = 0
    cumulative_sectors = 0
    chunk_size = 4 * 1024 * 1024
    cue_lines = [f'FILE "{out_bin.name}" BINARY']

    with out_bin.open("wb") as dst:
        for bin_p, tracks in entries:
            for track_num, mode, indexes in tracks:
                cue_lines.append(f"  TRACK {track_num:02d} {mode}")
                for idx_num, rel_frames in indexes:
                    abs_frames = cumulative_sectors + rel_frames
                    cue_lines.append(f"    INDEX {idx_num:02d} {_frames_to_msf_str(abs_frames)}")

            file_size = bin_p.stat().st_size
            with bin_p.open("rb") as src:
                while True:
                    check_cancel(cancel)
                    chunk = src.read(chunk_size)
                    if not chunk:
                        break
                    dst.write(chunk)
                    copied += len(chunk)
                    if progress:
                        progress(
                            min(1.0, copied / total_bytes),
                            f"Combining {bin_p.name}: {copied / (1024 * 1024):.1f} / {total_bytes / (1024 * 1024):.1f} MiB",
                        )
            cumulative_sectors += file_size // RAW_SECTOR_2352

    out_cue.write_text("\n".join(cue_lines) + "\n", encoding="utf-8")
    if progress:
        progress(1.0, f"Created {out_bin.name} and {out_cue.name}")
    return out_bin, out_cue


def combine_bin_files(
    bin_paths: list[Path],
    output_bin: Path,
    *,
    generate_cue: bool = True,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> tuple[Path, Path | None]:
    """Concatenate multiple .bin files in order into a single .bin (and optional .cue)."""
    if len(bin_paths) < 2:
        raise ValueError("Select at least 2 BIN files to combine.")
    resolved_inputs = [Path(p) for p in bin_paths]
    for p in resolved_inputs:
        if not p.is_file():
            raise FileNotFoundError(f"BIN file not found: {p}")

    output_bin = Path(output_bin)
    output_bin.parent.mkdir(parents=True, exist_ok=True)
    if output_bin.resolve() in {p.resolve() for p in resolved_inputs}:
        raise ValueError("Output BIN path must be different from the input BIN files.")

    total_bytes = sum(p.stat().st_size for p in resolved_inputs) or 1
    copied = 0
    cumulative_sectors = 0
    chunk_size = 4 * 1024 * 1024
    cue_lines = [f'FILE "{output_bin.name}" BINARY']

    with output_bin.open("wb") as dst:
        for idx, bin_p in enumerate(resolved_inputs, start=1):
            mode = "MODE2/2352" if idx == 1 else "AUDIO"
            cue_lines.append(f"  TRACK {idx:02d} {mode}")
            cue_lines.append(f"    INDEX 01 {_frames_to_msf_str(cumulative_sectors)}")

            file_size = bin_p.stat().st_size
            with bin_p.open("rb") as src:
                while True:
                    check_cancel(cancel)
                    chunk = src.read(chunk_size)
                    if not chunk:
                        break
                    dst.write(chunk)
                    copied += len(chunk)
                    if progress:
                        progress(
                            min(1.0, copied / total_bytes),
                            f"Combining {bin_p.name}: {copied / (1024 * 1024):.1f} / {total_bytes / (1024 * 1024):.1f} MiB",
                        )
            cumulative_sectors += file_size // RAW_SECTOR_2352

    out_cue: Path | None = None
    if generate_cue:
        out_cue = output_bin.with_suffix(".cue")
        out_cue.write_text("\n".join(cue_lines) + "\n", encoding="utf-8")

    if progress:
        progress(1.0, f"Created {output_bin.name}")
    return output_bin, out_cue


def _build_pops_vcd_header(
    tracks: list[tuple[int, str, int]],
    total_sectors: int,
) -> bytes:
    """Build the 1 MiB (0x100000) POPStarter VCD header with BCD CD TOC and sector counts."""
    header = bytearray(VCD_HEADER_SIZE)
    toc_entries: list[bytes] = []

    first_track = tracks[0][0]
    last_track = tracks[-1][0]
    leadout_m, leadout_s, leadout_f = _frames_to_msf_bcd(total_sectors + 150)

    # Lead-in descriptors: A0 (first track & CD-XA disc type 0x20), A1 (last track), A2 (lead-out)
    toc_entries.append(bytes([0x41, 0x00, 0xA0, 0, 0, 0, 0, _int_to_bcd(first_track), 0x20, 0x00]))
    toc_entries.append(bytes([0x41, 0x00, 0xA1, 0, 0, 0, 0, _int_to_bcd(last_track), 0x00, 0x00]))
    toc_entries.append(bytes([0x41, 0x00, 0xA2, 0, 0, 0, 0, leadout_m, leadout_s, leadout_f]))

    for track_num, mode, start_frames in tracks:
        adr_ctrl = 0x01 if mode == "AUDIO" else 0x41
        pm, ps, pf = _frames_to_msf_bcd(start_frames + 150)
        toc_entries.append(
            bytes([adr_ctrl, 0x00, _int_to_bcd(track_num), 0, 0, 0, 0, pm, ps, pf])
        )

    pos = 0
    for entry in toc_entries:
        if pos + 10 > 0x400:
            break
        header[pos : pos + 10] = entry
        pos += 10

    # POPStarter sector count fields at 0x0408 and 0x040C
    struct.pack_into("<II", header, 0x0408, total_sectors, total_sectors)
    return bytes(header)


def bin_cue_to_vcd(
    input_path: Path,
    output_path: Path | None = None,
    *,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Convert a .cue (single or multi-BIN) or raw .bin image to a POPStarter .VCD."""
    input_path = Path(input_path)
    if not input_path.is_file():
        raise FileNotFoundError(f"Input file not found: {input_path}")

    out_path = Path(output_path) if output_path is not None else input_path.with_suffix(".VCD")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    tracks_meta: list[tuple[int, str, int]] = []
    bin_files: list[Path] = []

    if input_path.suffix.lower() == ".cue":
        parsed = _parse_full_cue(input_path)
        cumulative_sectors = 0
        for bin_p, tracks in parsed:
            bin_files.append(bin_p)
            for track_num, mode, indexes in tracks:
                idx01 = next((f for num, f in indexes if num == 1), indexes[0][1] if indexes else 0)
                tracks_meta.append((track_num, mode, cumulative_sectors + idx01))
            cumulative_sectors += bin_p.stat().st_size // RAW_SECTOR_2352
        total_sectors = cumulative_sectors
    else:
        bin_files = [input_path]
        total_sectors = input_path.stat().st_size // RAW_SECTOR_2352
        tracks_meta = [(1, "MODE2/2352", 0)]

    if not tracks_meta or total_sectors == 0:
        raise ValueError("Input BIN/CUE contains no valid 2352-byte sectors.")

    header = _build_pops_vcd_header(tracks_meta, total_sectors)
    total_bytes = sum(p.stat().st_size for p in bin_files) or 1
    copied = 0
    chunk_size = 4 * 1024 * 1024

    with out_path.open("wb") as dst:
        dst.write(header)
        for bin_p in bin_files:
            with bin_p.open("rb") as src:
                while True:
                    check_cancel(cancel)
                    chunk = src.read(chunk_size)
                    if not chunk:
                        break
                    dst.write(chunk)
                    copied += len(chunk)
                    if progress:
                        progress(
                            min(1.0, copied / total_bytes),
                            f"Writing VCD: {copied / (1024 * 1024):.1f} / {total_bytes / (1024 * 1024):.1f} MiB",
                        )

    if progress:
        progress(1.0, f"Created {out_path.name}")
    return out_path


# =============================================================================
# 2. BIN/CUE -> ISO
# =============================================================================


@dataclass
class CueTrackInfo:
    bin_path: Path
    sector_size: int
    data_offset: int
    mode_name: str
    start_sector: int = 0
    end_sector: int | None = None


_CUE_FILE_RE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))\s+', re.IGNORECASE)
_CUE_TRACK_RE = re.compile(r"^\s*TRACK\s+(\d+)\s+(\S+)", re.IGNORECASE)
_CUE_INDEX_RE = re.compile(r"^\s*INDEX\s+(\d+)\s+(\d+):(\d+):(\d+)", re.IGNORECASE)

_MODE_LAYOUTS: dict[str, tuple[int, int]] = {
    "MODE1/2352": (2352, 16),
    "MODE2/2352": (2352, 24),
    "MODE2/2336": (2336, 8),
    "MODE1/2048": (2048, 0),
    "MODE2/2048": (2048, 0),
}


def detect_bin_layout(bin_path: Path) -> tuple[int, int, str]:
    """Detect (sector_size, data_offset, mode_name) for a raw .bin disc image."""
    size = bin_path.stat().st_size
    with bin_path.open("rb") as f:
        first_sector = f.read(RAW_SECTOR_2352)
        if len(first_sector) >= 16 and first_sector[:12] == CD_SYNC_PATTERN:
            mode_byte = first_sector[15]
            if mode_byte == 1:
                return (2352, 16, "MODE1/2352")
            return (2352, 24, "MODE2/2352")

        # Check for ISO 9660 'CD001' signature at sector 16 for each known layout
        for mode_name, (sec_size, offset) in _MODE_LAYOUTS.items():
            pvd_pos = 16 * sec_size + offset + 1
            if pvd_pos + 5 <= size:
                f.seek(pvd_pos)
                if f.read(5) == b"CD001":
                    return (sec_size, offset, mode_name)

    if size % RAW_SECTOR_2352 == 0:
        return (2352, 24, "MODE2/2352")
    if size % RAW_SECTOR_2336 == 0:
        return (2336, 8, "MODE2/2336")
    if size % ISO_SECTOR_SIZE == 0:
        return (2048, 0, "MODE1/2048")
    raise ValueError(
        f"Could not determine sector layout for '{bin_path.name}' (size {size:,} bytes)."
    )


def parse_cue(cue_path: Path) -> CueTrackInfo:
    """Parse a .cue file to locate the primary data track and its sector layout."""
    cue_path = Path(cue_path)
    text = cue_path.read_text(encoding="utf-8", errors="replace")

    current_file: Path | None = None
    data_track: CueTrackInfo | None = None
    in_data_track = False
    in_next_track_same_file = False

    for line in text.splitlines():
        m_file = _CUE_FILE_RE.match(line)
        if m_file:
            fname = m_file.group(1) or m_file.group(2)
            candidate = cue_path.parent / fname
            if not candidate.exists():
                # Case-insensitive fallback (common on Linux with Windows-authored CUEs)
                matches = [
                    p for p in cue_path.parent.iterdir() if p.name.lower() == Path(fname).name.lower()
                ]
                if matches:
                    candidate = matches[0]
            current_file = candidate
            in_data_track = False
            in_next_track_same_file = False
            continue

        m_track = _CUE_TRACK_RE.match(line)
        if m_track:
            mode = m_track.group(2).upper()
            if data_track is None and mode in _MODE_LAYOUTS and current_file is not None:
                sec_size, offset = _MODE_LAYOUTS[mode]
                data_track = CueTrackInfo(
                    bin_path=current_file,
                    sector_size=sec_size,
                    data_offset=offset,
                    mode_name=mode,
                )
                in_data_track = True
            elif data_track is not None and current_file == data_track.bin_path:
                in_data_track = False
                in_next_track_same_file = True
            else:
                in_data_track = False
                in_next_track_same_file = False
            continue

        m_idx = _CUE_INDEX_RE.match(line)
        if m_idx and data_track is not None:
            idx_num = int(m_idx.group(1))
            frames = _msf_to_frames(int(m_idx.group(2)), int(m_idx.group(3)), int(m_idx.group(4)))
            if in_data_track and idx_num == 1:
                data_track.start_sector = frames
            elif in_next_track_same_file and data_track.end_sector is None and idx_num in (0, 1):
                data_track.end_sector = frames

    if data_track is None:
        raise ValueError(f"No supported data track found in CUE file: {cue_path.name}")
    if not data_track.bin_path.is_file():
        raise FileNotFoundError(
            f"BIN file referenced by CUE was not found: {data_track.bin_path}"
        )
    return data_track


def bin_cue_to_iso(
    input_path: Path,
    output_path: Path | None = None,
    *,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Convert a .cue or .bin disc image to a standard 2048-byte/sector .iso."""
    input_path = Path(input_path)
    if not input_path.is_file():
        raise FileNotFoundError(f"Input file not found: {input_path}")

    if input_path.suffix.lower() == ".cue":
        info = parse_cue(input_path)
    else:
        sec_size, offset, mode_name = detect_bin_layout(input_path)
        info = CueTrackInfo(
            bin_path=input_path,
            sector_size=sec_size,
            data_offset=offset,
            mode_name=mode_name,
        )

    out_path = Path(output_path) if output_path is not None else input_path.with_suffix(".iso")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    file_size = info.bin_path.stat().st_size
    total_file_sectors = file_size // info.sector_size
    end_sector = (
        min(info.end_sector, total_file_sectors)
        if info.end_sector is not None
        else total_file_sectors
    )
    total_sectors = max(0, end_sector - info.start_sector)
    if total_sectors == 0:
        raise ValueError(f"BIN image '{info.bin_path.name}' contains no complete sectors.")

    batch_sectors = 2048
    sec_size = info.sector_size
    offset = info.data_offset
    processed = 0

    with info.bin_path.open("rb") as src, out_path.open("wb") as dst:
        src.seek(info.start_sector * sec_size)
        while processed < total_sectors:
            check_cancel(cancel)
            count = min(batch_sectors, total_sectors - processed)
            raw = src.read(count * sec_size)
            actual = len(raw) // sec_size
            if actual == 0:
                break
            if sec_size == ISO_SECTOR_SIZE and offset == 0:
                dst.write(raw[: actual * ISO_SECTOR_SIZE])
            else:
                mv = memoryview(raw)
                out_buf = bytearray(actual * ISO_SECTOR_SIZE)
                for i in range(actual):
                    s_pos = i * sec_size + offset
                    d_pos = i * ISO_SECTOR_SIZE
                    out_buf[d_pos : d_pos + ISO_SECTOR_SIZE] = mv[s_pos : s_pos + ISO_SECTOR_SIZE]
                dst.write(out_buf)
            processed += actual
            if progress:
                progress(
                    processed / total_sectors,
                    f"Converting ({info.mode_name}): {processed:,} / {total_sectors:,} sectors",
                )

    if progress:
        progress(1.0, f"Created {out_path.name}")
    return out_path


# =============================================================================
# 3. ISO -> ZSO and ZSO -> ISO (OPL LZ4 compressed ISO)
# =============================================================================


def iso_to_zso(
    iso_path: Path,
    output_path: Path | None = None,
    *,
    block_size: int = ISO_SECTOR_SIZE,
    align: int = 2,
    high_compression: bool = True,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Compress a PS2 .iso image into OPL-compatible .zso (LZ4) format."""
    try:
        import lz4.block
    except ImportError as exc:
        raise RuntimeError("The 'lz4' Python package is required. Run: pip install lz4") from exc

    iso_path = Path(iso_path)
    if not iso_path.is_file():
        raise FileNotFoundError(f"ISO file not found: {iso_path}")

    total_bytes = iso_path.stat().st_size
    if total_bytes == 0:
        raise ValueError("ISO file is empty.")

    out_path = Path(output_path) if output_path is not None else iso_path.with_suffix(".zso")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    total_blocks = (total_bytes + block_size - 1) // block_size
    align_b = 1 << align
    align_mask = align_b - 1

    header = struct.pack(
        ZSO_HEADER_FMT,
        ZSO_MAGIC,
        ZSO_HEADER_SIZE,
        total_bytes,
        block_size,
        1,
        align,
        b"\x00\x00",
    )
    index_table_size = (total_blocks + 1) * 4
    index_entries: list[int] = [0] * (total_blocks + 1)

    with iso_path.open("rb") as src, out_path.open("wb") as dst:
        dst.write(header)
        dst.write(b"\x00" * index_table_size)

        write_pos = ZSO_HEADER_SIZE + index_table_size
        # Align start of first data block
        pad = (align_b - (write_pos & align_mask)) & align_mask
        if pad:
            dst.write(b"\x00" * pad)
            write_pos += pad

        report_every = max(1, total_blocks // 200)
        for blk_idx in range(total_blocks):
            if blk_idx % 256 == 0:
                check_cancel(cancel)

            raw = src.read(block_size)
            if len(raw) < block_size:
                raw = raw + b"\x00" * (block_size - len(raw))

            if high_compression:
                comp = lz4.block.compress(
                    raw, mode="high_compression", compression=9, store_size=False
                )
            else:
                comp = lz4.block.compress(raw, mode="default", store_size=False)

            if len(comp) < block_size:
                index_entries[blk_idx] = write_pos >> align
                payload = comp
            else:
                index_entries[blk_idx] = (write_pos >> align) | ZSO_UNCOMPRESSED_FLAG
                payload = raw

            dst.write(payload)
            write_pos += len(payload)

            pad = (align_b - (write_pos & align_mask)) & align_mask
            if pad:
                dst.write(b"\x00" * pad)
                write_pos += pad

            if progress and (blk_idx % report_every == 0 or blk_idx == total_blocks - 1):
                pct = (blk_idx + 1) / total_blocks
                progress(
                    pct,
                    f"Compressing ZSO: {pct * 100:.1f}% ({write_pos / (1024 * 1024):.1f} MiB)",
                )

        index_entries[total_blocks] = write_pos >> align
        dst.seek(ZSO_HEADER_SIZE)
        dst.write(struct.pack(f"<{total_blocks + 1}I", *index_entries))

    if progress:
        ratio = (out_path.stat().st_size / total_bytes) * 100
        progress(1.0, f"Created {out_path.name} ({ratio:.1f}% of original size)")
    return out_path


def _decompress_zso_block(lz4_block_mod, chunk: bytes, block_size: int, align: int) -> bytes:
    """Decompress a ZSO LZ4 block, stripping up to (1 << align) - 1 trailing zero padding bytes."""
    max_pad = (1 << align) - 1 if align > 0 else 0
    last_exc: Exception | None = None
    for trim in range(max_pad + 1):
        if trim > 0 and (len(chunk) <= trim or chunk[-trim] != 0):
            break
        candidate = chunk if trim == 0 else chunk[:-trim]
        try:
            out = lz4_block_mod.decompress(candidate, uncompressed_size=block_size)
            if len(out) == block_size:
                return out
        except lz4_block_mod.LZ4BlockError as exc:
            last_exc = exc
    if last_exc is not None:
        raise last_exc
    raise ValueError("Failed to decompress ZSO block to expected block_size.")


def zso_to_iso(
    zso_path: Path,
    output_path: Path | None = None,
    *,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Decompress a .zso image back to a standard .iso image."""
    try:
        import lz4.block
    except ImportError as exc:
        raise RuntimeError("The 'lz4' Python package is required. Run: pip install lz4") from exc

    zso_path = Path(zso_path)
    if not zso_path.is_file():
        raise FileNotFoundError(f"ZSO file not found: {zso_path}")

    out_path = Path(output_path) if output_path is not None else zso_path.with_suffix(".iso")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with zso_path.open("rb") as src:
        raw_hdr = src.read(ZSO_HEADER_SIZE)
        if len(raw_hdr) < ZSO_HEADER_SIZE:
            raise ValueError("File is too small to be a valid ZSO image.")

        magic, header_size, total_bytes, block_size, _version, align, _ = struct.unpack(
            ZSO_HEADER_FMT, raw_hdr
        )
        if magic != ZSO_MAGIC:
            raise ValueError(f"Not a valid ZSO file (expected magic ZISO, got {magic!r}).")
        if block_size == 0 or total_bytes == 0:
            raise ValueError("Invalid ZSO header (zero block_size or total_bytes).")

        total_blocks = (total_bytes + block_size - 1) // block_size
        src.seek(header_size)
        index_data = src.read((total_blocks + 1) * 4)
        if len(index_data) < (total_blocks + 1) * 4:
            raise ValueError("Truncated ZSO index table.")
        index_entries = struct.unpack(f"<{total_blocks + 1}I", index_data)

        report_every = max(1, total_blocks // 200)
        written = 0

        with out_path.open("wb") as dst:
            for blk_idx in range(total_blocks):
                if blk_idx % 256 == 0:
                    check_cancel(cancel)

                entry = index_entries[blk_idx]
                next_entry = index_entries[blk_idx + 1]
                is_raw = bool(entry & ZSO_UNCOMPRESSED_FLAG)
                pos = (entry & 0x7FFFFFFF) << align
                next_pos = (next_entry & 0x7FFFFFFF) << align
                read_len = max(0, next_pos - pos)

                src.seek(pos)
                chunk = src.read(read_len)
                if is_raw:
                    block = chunk[:block_size]
                else:
                    block = _decompress_zso_block(lz4.block, chunk, block_size, align)

                remaining = total_bytes - written
                if len(block) > remaining:
                    block = block[:remaining]
                dst.write(block)
                written += len(block)

                if progress and (blk_idx % report_every == 0 or blk_idx == total_blocks - 1):
                    pct = (blk_idx + 1) / total_blocks
                    progress(
                        pct,
                        f"Decompressing ZSO: {pct * 100:.1f}% ({written / (1024 * 1024):.1f} MiB)",
                    )

    if progress:
        progress(1.0, f"Created {out_path.name}")
    return out_path


# =============================================================================
# 4. ISO/CUE -> CHD (via chdman)
# =============================================================================

_CHD_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)%")


def build_chdman_command(
    input_path: Path,
    output_path: Path,
    *,
    mode: str = "auto",
    chdman_path: str | None = None,
) -> list[str]:
    """Build the chdman command line for ISO/CUE -> CHD conversion."""
    exe = chdman_path or find_chdman()
    if not exe:
        raise RuntimeError(
            "chdman was not found. Install 'mame-tools' (Linux: sudo apt install mame-tools) "
            "or set the chdman.exe path in Settings."
        )

    mode_norm = mode.lower()
    if mode_norm == "auto":
        if input_path.suffix.lower() == ".cue":
            subcmd = "createcd"
        elif input_path.is_file() and input_path.stat().st_size > DVD_THRESHOLD_BYTES:
            subcmd = "createdvd"
        else:
            subcmd = "createcd"
    elif mode_norm == "dvd":
        subcmd = "createdvd"
    elif mode_norm == "cd":
        subcmd = "createcd"
    else:
        raise ValueError(f"Unsupported CHD mode: {mode}")

    return [exe, subcmd, "-f", "-i", str(input_path), "-o", str(output_path)]


def iso_to_chd(
    input_path: Path,
    output_path: Path | None = None,
    *,
    mode: str = "auto",
    chdman_path: str | None = None,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Convert an ISO (or CUE) image to CHD using chdman."""
    input_path = Path(input_path)
    if not input_path.is_file():
        raise FileNotFoundError(f"Input disc image not found: {input_path}")

    out_path = Path(output_path) if output_path is not None else input_path.with_suffix(".chd")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = build_chdman_command(input_path, out_path, mode=mode, chdman_path=chdman_path)
    if progress:
        progress(0.0, f"Running {Path(cmd[0]).name} {cmd[1]}...")

    kwargs = {}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        **kwargs,
    )

    last_lines: list[str] = []
    assert proc.stdout is not None
    for raw_line in iter(proc.stdout.readline, ""):
        if cancel is not None and cancel.is_set():
            proc.terminate()
            proc.wait(timeout=5)
            raise CancelledError("CHD conversion cancelled by user.")
        # chdman updates progress with \r
        for segment in raw_line.replace("\r", "\n").splitlines():
            seg = segment.strip()
            if not seg:
                continue
            last_lines.append(seg)
            if len(last_lines) > 20:
                last_lines.pop(0)
            m = _CHD_PCT_RE.search(seg)
            if m and progress:
                pct = min(1.0, max(0.0, float(m.group(1)) / 100.0))
                progress(pct, seg)

    ret = proc.wait()
    if ret != 0:
        detail = last_lines[-1] if last_lines else f"exit code {ret}"
        raise RuntimeError(f"chdman failed: {detail}")

    if progress:
        progress(1.0, f"Created {out_path.name}")
    return out_path


def _detect_chd_disc_type(chd_path: Path, exe: str) -> str:
    """Return 'cd' or 'dvd' by inspecting `chdman info -i <chd>`."""
    kwargs = {}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    res = subprocess.run(
        [exe, "info", "-i", str(chd_path)],
        capture_output=True,
        text=True,
        check=False,
        **kwargs,
    )
    info_text = (res.stdout + "\n" + res.stderr).upper()
    if any(marker in info_text for marker in ("CHT2", "CHTR", "CDZL", "CDLZ", "CDFL", "2448")):
        return "cd"
    return "dvd"


def build_chd_extract_command(
    chd_path: Path,
    output_path: Path,
    *,
    mode: str = "auto",
    chdman_path: str | None = None,
    temp_bin_path: Path | None = None,
) -> tuple[str, list[str]]:
    """Build the chdman extraction command and return (resolved_mode, cmd)."""
    exe = chdman_path or find_chdman()
    if not exe:
        raise RuntimeError(
            "chdman was not found. Install 'mame-tools' (Linux: sudo apt install mame-tools) "
            "or set the chdman.exe path in Settings."
        )

    mode_norm = mode.lower()
    if mode_norm == "auto":
        mode_norm = _detect_chd_disc_type(chd_path, exe)
    if mode_norm == "dvd":
        return ("dvd", [exe, "extractdvd", "-f", "-i", str(chd_path), "-o", str(output_path)])
    if mode_norm == "cd":
        cmd = [exe, "extractcd", "-f", "-i", str(chd_path), "-o", str(output_path)]
        if temp_bin_path is not None:
            cmd += ["-ob", str(temp_bin_path)]
        return ("cd", cmd)
    raise ValueError(f"Unsupported CHD extraction mode: {mode}")


def _run_chdman_with_progress(
    cmd: list[str],
    *,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
    progress_scale: float = 1.0,
) -> None:
    kwargs = {}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        **kwargs,
    )
    last_lines: list[str] = []
    assert proc.stdout is not None
    for raw_line in iter(proc.stdout.readline, ""):
        if cancel is not None and cancel.is_set():
            proc.terminate()
            proc.wait(timeout=5)
            raise CancelledError("CHD operation cancelled by user.")
        for segment in raw_line.replace("\r", "\n").splitlines():
            seg = segment.strip()
            if not seg:
                continue
            last_lines.append(seg)
            if len(last_lines) > 20:
                last_lines.pop(0)
            m = _CHD_PCT_RE.search(seg)
            if m and progress:
                pct = min(1.0, max(0.0, float(m.group(1)) / 100.0)) * progress_scale
                progress(pct, seg)

    ret = proc.wait()
    if ret != 0:
        detail = last_lines[-1] if last_lines else f"exit code {ret}"
        raise RuntimeError(f"chdman failed: {detail}")


def chd_to_iso(
    chd_path: Path,
    output_path: Path | None = None,
    *,
    mode: str = "auto",
    chdman_path: str | None = None,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Convert a .chd disc image back to .iso (uses extractdvd, or extractcd + BIN/CUE -> ISO)."""
    chd_path = Path(chd_path)
    if not chd_path.is_file():
        raise FileNotFoundError(f"CHD file not found: {chd_path}")

    out_path = Path(output_path) if output_path is not None else chd_path.with_suffix(".iso")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    exe = chdman_path or find_chdman()
    if not exe:
        raise RuntimeError(
            "chdman was not found. Install 'mame-tools' (Linux: sudo apt install mame-tools) "
            "or set the chdman.exe path in Settings."
        )

    resolved_mode = mode.lower()
    if resolved_mode == "auto":
        if progress:
            progress(0.0, "Inspecting CHD disc type...")
        resolved_mode = _detect_chd_disc_type(chd_path, exe)

    if resolved_mode == "dvd":
        _, cmd = build_chd_extract_command(chd_path, out_path, mode="dvd", chdman_path=exe)
        if progress:
            progress(0.0, f"Running {Path(exe).name} extractdvd...")
        _run_chdman_with_progress(cmd, progress=progress, cancel=cancel)
    elif resolved_mode == "cd":
        with tempfile.TemporaryDirectory(prefix="ps2tool_chd_") as tmp:
            tmp_dir = Path(tmp)
            tmp_cue = tmp_dir / f"{chd_path.stem}.cue"
            tmp_bin = tmp_dir / f"{chd_path.stem}.bin"
            _, cmd = build_chd_extract_command(
                chd_path, tmp_cue, mode="cd", chdman_path=exe, temp_bin_path=tmp_bin
            )
            if progress:
                progress(0.0, f"Running {Path(exe).name} extractcd...")
            _run_chdman_with_progress(cmd, progress=progress, cancel=cancel, progress_scale=0.6)

            def iso_progress(pct: float, msg: str) -> None:
                if progress:
                    progress(0.6 + pct * 0.4, msg)

            bin_cue_to_iso(tmp_cue, out_path, progress=iso_progress, cancel=cancel)
    else:
        raise ValueError(f"Unsupported CHD extraction mode: {mode}")

    if progress:
        progress(1.0, f"Created {out_path.name}")
    return out_path


# =============================================================================
# 5. Archive to ZIP & Extract ZIP
# =============================================================================


def archive_to_zip(
    input_paths: list[Path],
    output_zip: Path,
    *,
    compression_level: int = 6,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Compress one or more files/folders into a .zip archive with progress."""
    if not input_paths:
        raise ValueError("No input files or folders selected.")

    entries: list[tuple[Path, str]] = []
    for raw_p in input_paths:
        p = Path(raw_p)
        if not p.exists():
            raise FileNotFoundError(f"Input path not found: {p}")
        if p.is_file():
            entries.append((p, p.name))
        elif p.is_dir():
            for root, _dirs, files in os.walk(p):
                for fname in sorted(files):
                    full = Path(root) / fname
                    arcname = str(full.relative_to(p.parent))
                    entries.append((full, arcname))

    if not entries:
        raise ValueError("Selected folder(s) contain no files to archive.")

    output_zip = Path(output_zip)
    output_zip.parent.mkdir(parents=True, exist_ok=True)

    total_bytes = sum(p.stat().st_size for p, _ in entries) or 1
    compression = zipfile.ZIP_STORED if compression_level == 0 else zipfile.ZIP_DEFLATED
    processed = 0
    chunk_size = 1024 * 1024  # 1 MiB

    with zipfile.ZipFile(
        output_zip,
        mode="w",
        compression=compression,
        compresslevel=None if compression == zipfile.ZIP_STORED else compression_level,
        allowZip64=True,
    ) as zf:
        for file_path, arcname in entries:
            check_cancel(cancel)
            zinfo = zipfile.ZipInfo.from_file(file_path, arcname)
            zinfo.compress_type = compression
            with file_path.open("rb") as src, zf.open(zinfo, "w") as dst:
                while True:
                    check_cancel(cancel)
                    chunk = src.read(chunk_size)
                    if not chunk:
                        break
                    dst.write(chunk)
                    processed += len(chunk)
                    if progress:
                        progress(
                            min(1.0, processed / total_bytes),
                            f"Zipping {arcname} ({processed / (1024 * 1024):.1f} / {total_bytes / (1024 * 1024):.1f} MiB)",
                        )

    if progress:
        progress(1.0, f"Created {output_zip.name}")
    return output_zip


def extract_zip(
    zip_path: Path,
    output_dir: Path,
    *,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> Path:
    """Safely extract a .zip archive into output_dir."""
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise FileNotFoundError(f"ZIP file not found: {zip_path}")

    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        members = zf.infolist()
        total = len(members) or 1
        for idx, member in enumerate(members, start=1):
            check_cancel(cancel)
            target = (output_dir / member.filename).resolve()
            if not target.is_relative_to(output_dir):
                raise ValueError(f"Unsafe path in ZIP archive: {member.filename}")
            zf.extract(member, output_dir)
            if progress:
                progress(idx / total, f"Extracting {member.filename} ({idx}/{total})")

    if progress:
        progress(1.0, f"Extracted to {output_dir}")
    return output_dir
