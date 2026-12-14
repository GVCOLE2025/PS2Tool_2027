"""Video Splitter: split an MP4, MKV, or AVI file into Part 1, Part 2, ..., Part N."""

from __future__ import annotations

import re
import subprocess
import threading
from pathlib import Path

from tool_env import (
    CancelledError,
    ProgressCallback,
    check_cancel,
    find_ffmpeg,
    find_ffprobe,
)

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def _no_window_kwargs() -> dict:
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def get_video_duration(
    input_path: Path,
    ffmpeg_path: str | None = None,
    ffprobe_path: str | None = None,
) -> float:
    """Return total duration of a video in seconds using ffprobe or ffmpeg fallback."""
    probe = ffprobe_path or find_ffprobe()
    if probe:
        res = subprocess.run(
            [
                probe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(input_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            **_no_window_kwargs(),
        )
        if res.returncode == 0 and res.stdout.strip():
            try:
                dur = float(res.stdout.strip())
                if dur > 0:
                    return dur
            except ValueError:
                pass

    ffmpeg = ffmpeg_path or find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError(
            "Neither ffmpeg nor ffprobe was found. Install ffmpeg or imageio-ffmpeg."
        )

    res = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(input_path)],
        capture_output=True,
        text=True,
        check=False,
        **_no_window_kwargs(),
    )
    match = _DURATION_RE.search(res.stderr)
    if not match:
        raise RuntimeError(f"Could not determine duration of '{input_path.name}'.")
    hours, minutes, seconds = match.groups()
    dur = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    if dur <= 0:
        raise RuntimeError(f"Invalid video duration ({dur}s) for '{input_path.name}'.")
    return dur


def plan_split_outputs(
    input_path: Path,
    num_parts: int,
    output_dir: Path | None = None,
) -> list[Path]:
    """Return the output file paths: '<stem> - Part 1.mp4', ..., '<stem> - Part N.mp4'."""
    if num_parts < 2:
        raise ValueError("Number of parts must be at least 2.")
    out_dir = output_dir if output_dir is not None else input_path.parent
    stem = input_path.stem
    suffix = input_path.suffix or ".mp4"
    return [out_dir / f"{stem} - Part {i}{suffix}" for i in range(1, num_parts + 1)]


def _reencode_args_for_suffix(suffix: str) -> list[str]:
    ext = suffix.lower()
    if ext == ".avi":
        return ["-c:v", "mpeg4", "-qscale:v", "3", "-c:a", "mp2", "-b:a", "192k"]
    if ext in (".mp4", ".m4v", ".mov"):
        return [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
        ]
    # MKV and other containers
    return [
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
    ]


def split_video(
    input_path: Path,
    num_parts: int,
    output_dir: Path | None = None,
    *,
    reencode: bool = False,
    ffmpeg_path: str | None = None,
    ffprobe_path: str | None = None,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> list[Path]:
    """Split a video (MP4, MKV, AVI, etc.) into `num_parts` equal-duration parts."""
    input_path = Path(input_path)
    if not input_path.is_file():
        raise FileNotFoundError(f"Input video not found: {input_path}")
    if num_parts < 2:
        raise ValueError("Number of parts must be at least 2.")

    ffmpeg = ffmpeg_path or find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg not found. Install ffmpeg or pip install imageio-ffmpeg."
        )

    out_dir = Path(output_dir) if output_dir is not None else input_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs = plan_split_outputs(input_path, num_parts, out_dir)

    if progress:
        progress(0.0, "Reading video duration...")
    total_duration = get_video_duration(input_path, ffmpeg_path=ffmpeg, ffprobe_path=ffprobe_path)
    part_duration = total_duration / num_parts

    ext = (input_path.suffix or ".mp4").lower()
    created: list[Path] = []
    for idx, out_file in enumerate(outputs):
        check_cancel(cancel)
        part_num = idx + 1
        start_sec = idx * part_duration
        if progress:
            progress(idx / num_parts, f"Creating Part {part_num}/{num_parts}: {out_file.name}")

        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
        if reencode:
            cmd += ["-i", str(input_path), "-ss", f"{start_sec:.3f}"]
            if part_num < num_parts:
                cmd += ["-t", f"{part_duration:.3f}"]
            cmd += _reencode_args_for_suffix(ext) + [str(out_file)]
        else:
            cmd += ["-ss", f"{start_sec:.3f}", "-i", str(input_path)]
            if part_num < num_parts:
                cmd += ["-t", f"{part_duration:.3f}"]
            cmd += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
            if ext in (".mp4", ".m4v", ".mov"):
                cmd += ["-movflags", "+faststart"]
            cmd += [str(out_file)]

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            **_no_window_kwargs(),
        )
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                proc.wait(timeout=5)
                raise CancelledError("Video split cancelled by user.")
            try:
                proc.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                pass
        _, stderr = proc.communicate()

        if proc.returncode != 0:
            raise RuntimeError(
                f"ffmpeg failed on Part {part_num}/{num_parts}: {stderr.strip() or 'unknown error'}"
            )
        created.append(out_file)
        if progress:
            progress(part_num / num_parts, f"Finished Part {part_num}/{num_parts}")

    return created


# Backwards-compatible alias
split_mp4 = split_video
