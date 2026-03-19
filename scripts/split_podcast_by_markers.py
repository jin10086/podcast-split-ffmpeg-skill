#!/usr/bin/env python3
import argparse
import json
import subprocess
import sys
from pathlib import Path


def parse_timecode(raw: str) -> float:
    text = raw.strip()
    if not text:
        raise ValueError("empty timestamp")
    parts = text.split(":")
    if len(parts) > 3:
        raise ValueError(f"invalid timestamp: {raw}")
    try:
        numbers = [float(part) for part in parts]
    except ValueError as exc:
        raise ValueError(f"invalid timestamp: {raw}") from exc
    while len(numbers) < 3:
        numbers.insert(0, 0.0)
    hours, minutes, seconds = numbers
    if minutes >= 60 or seconds >= 60:
        raise ValueError(f"invalid timestamp: {raw}")
    return hours * 3600 + minutes * 60 + seconds


def format_timecode(seconds: float) -> str:
    total_ms = int(round(seconds * 1000))
    whole_seconds, ms = divmod(total_ms, 1000)
    hours, remainder = divmod(whole_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if ms:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def load_markers(args: argparse.Namespace) -> list[float]:
    markers: list[str] = []
    if args.markers:
        markers.extend(args.markers)
    if args.markers_file:
        for line in Path(args.markers_file).read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            markers.append(stripped)
    if not markers:
        raise SystemExit("need at least one marker via --markers or --markers-file")
    parsed = sorted({parse_timecode(marker) for marker in markers})
    return parsed


def probe_media(input_file: Path) -> dict:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration,size,bit_rate",
        "-of",
        "json",
        str(input_file),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    payload = json.loads(result.stdout)
    fmt = payload["format"]
    return {
        "duration": float(fmt["duration"]),
        "size": int(fmt["size"]),
        "bit_rate": float(fmt.get("bit_rate") or 0),
    }


def choose_split_points(duration: float, total_size: int, max_bytes: int, markers: list[float]) -> list[float]:
    if total_size <= max_bytes:
        return []
    if not markers:
        raise ValueError("markers are required when the file exceeds the limit")

    selected: list[float] = []
    segment_start = 0.0
    available = [marker for marker in markers if 0 < marker < duration]
    bytes_per_second = total_size / duration

    while True:
        remaining_duration = duration - segment_start
        estimated_remaining_bytes = remaining_duration * bytes_per_second
        if estimated_remaining_bytes <= max_bytes:
            break

        target_end = segment_start + max_bytes / bytes_per_second
        candidates = [marker for marker in available if segment_start < marker <= target_end]
        if not candidates:
            next_candidates = [marker for marker in available if marker > segment_start]
            if not next_candidates:
                raise ValueError("not enough markers to keep every segment under the size limit")
            raise ValueError(
                "no candidate marker is early enough to keep the current segment under the size limit; "
                f"need a marker before {format_timecode(target_end)}"
            )
        choice = candidates[-1]
        selected.append(choice)
        segment_start = choice
    return selected


def build_segments(duration: float, split_points: list[float]) -> list[tuple[float, float]]:
    points = [0.0] + split_points + [duration]
    return list(zip(points, points[1:]))


def estimate_bytes(start: float, end: float, total_size: int, duration: float) -> int:
    return int(round((end - start) / duration * total_size))


def detect_silence_centers(
    input_file: Path,
    marker: float,
    window: float,
    noise_db: float,
    min_duration: float,
) -> list[float]:
    start = max(0.0, marker - window)
    end = marker + window
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-ss",
        format_timecode(start),
        "-to",
        format_timecode(end),
        "-i",
        str(input_file),
        "-af",
        f"silencedetect=noise={noise_db}dB:d={min_duration}",
        "-f",
        "null",
        "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    centers: list[float] = []
    silence_start: float | None = None
    for line in result.stderr.splitlines():
        line = line.strip()
        if "silence_start:" in line:
            silence_start = float(line.rsplit("silence_start:", 1)[1].strip())
        elif "silence_end:" in line and silence_start is not None:
            rel_end = float(line.split("silence_end:", 1)[1].split("|", 1)[0].strip())
            centers.append(start + (silence_start + rel_end) / 2)
            silence_start = None
    return centers


def snap_markers_to_silence(
    input_file: Path,
    markers: list[float],
    window: float,
    noise_db: float,
    min_duration: float,
) -> list[float]:
    snapped: list[float] = []
    for marker in markers:
        centers = detect_silence_centers(input_file, marker, window, noise_db, min_duration)
        if not centers:
            snapped.append(marker)
            continue
        choice = min(centers, key=lambda center: abs(center - marker))
        snapped.append(choice)
    return sorted({round(point, 3) for point in snapped})


def run_ffmpeg(input_file: Path, output_file: Path, start: float, end: float, force_reencode: bool) -> None:
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-ss",
        format_timecode(start),
        "-to",
        format_timecode(end),
        "-i",
        str(input_file),
    ]
    if force_reencode:
        cmd.extend(["-c:a", "aac", "-b:a", "128k"])
    else:
        cmd.extend(["-c", "copy"])
    cmd.append(str(output_file))
    subprocess.run(cmd, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Split a podcast file at timeline markers and validate each segment size.")
    parser.add_argument("input_file", help="source audio file")
    parser.add_argument("--markers", nargs="*", help="candidate split markers, e.g. 01:20:00 02:35:10")
    parser.add_argument("--markers-file", help="text file containing one marker per line")
    parser.add_argument("--output-dir", help="directory for output files")
    parser.add_argument("--max-mb", type=float, default=200.0, help="maximum size per segment in MB, default: 200")
    parser.add_argument("--plan-only", action="store_true", help="only print the proposed plan without running ffmpeg")
    parser.add_argument("--force-reencode", action="store_true", help="re-encode to AAC 128k instead of stream copy")
    parser.add_argument(
        "--no-snap-to-silence",
        action="store_true",
        help="disable silence snapping and cut exactly at the provided markers",
    )
    parser.add_argument("--silence-window", type=float, default=30.0, help="seconds to inspect before and after each marker, default: 30")
    parser.add_argument("--silence-noise-db", type=float, default=-35.0, help="silencedetect noise threshold in dB, default: -35")
    parser.add_argument("--silence-duration", type=float, default=0.35, help="minimum silence duration in seconds, default: 0.35")
    args = parser.parse_args()

    input_file = Path(args.input_file).expanduser().resolve()
    if not input_file.exists():
        raise SystemExit(f"input file not found: {input_file}")

    max_bytes = int(args.max_mb * 1024 * 1024)
    info = probe_media(input_file)
    markers = load_markers(args)
    original_markers = markers[:]
    if not args.no_snap_to_silence:
        markers = snap_markers_to_silence(
            input_file,
            markers,
            args.silence_window,
            args.silence_noise_db,
            args.silence_duration,
        )
    split_points = choose_split_points(info["duration"], info["size"], max_bytes, markers)
    segments = build_segments(info["duration"], split_points)

    print(f"input_file={input_file}")
    print(f"duration={format_timecode(info['duration'])}")
    print(f"size_bytes={info['size']}")
    print(f"max_bytes={max_bytes}")
    if not args.no_snap_to_silence:
        print(
            "snapped_markers="
            + ", ".join(
                f"{format_timecode(before)}=>{format_timecode(after)}"
                for before, after in zip(original_markers, markers)
            )
        )
    print("selected_markers=" + (", ".join(format_timecode(point) for point in split_points) if split_points else "(none)"))

    violations: list[str] = []
    for index, (start, end) in enumerate(segments, start=1):
        estimated = estimate_bytes(start, end, info["size"], info["duration"])
        line = (
            f"segment_{index}: {format_timecode(start)} -> {format_timecode(end)} "
            f"estimated_bytes={estimated}"
        )
        if estimated > max_bytes:
            line += " estimated_status=OVER_LIMIT"
        print(line)

    if args.plan_only:
        return 0

    output_dir = Path(args.output_dir or input_file.parent / f"{input_file.stem}_split").expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    suffix = input_file.suffix or ".m4a"
    for index, (start, end) in enumerate(segments, start=1):
        output_file = output_dir / f"{input_file.stem}_part{index:02d}{suffix}"
        run_ffmpeg(input_file, output_file, start, end, args.force_reencode)
        actual_size = output_file.stat().st_size
        status = "OK" if actual_size <= max_bytes else "OVER_LIMIT"
        print(f"wrote={output_file} actual_bytes={actual_size} status={status}")
        if actual_size > max_bytes:
            violations.append(str(output_file))

    if violations:
        print("segments_over_limit:")
        for path in violations:
            print(path)
        return 2
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(exc.returncode)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
