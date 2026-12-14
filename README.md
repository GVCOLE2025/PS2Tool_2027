# PS2Tool_2027

Desktop dashboard of PlayStation 2 media and disc-image utilities built in Python (Tkinter).

## Included Tools

- **MP4 Splitter** — Split an MP4 into `Part 1`, `Part 2`, ..., `Part N` equal segments (stream-copy or re-encode).
- **MKV Splitter** — Split an MKV video into `Part 1`, `Part 2`, ..., `Part N` equal segments.
- **AVI Splitter** — Split an AVI video into `Part 1`, `Part 2`, ..., `Part N` equal segments.
- **BIN Combine** — Merge multi-track `.bin`/`.cue` files into a single unified `.bin` + `.cue`.
- **BIN/CUE → VCD** — Convert PS1 `.cue`/`.bin` images (single or multi-BIN) into POPStarter `.VCD`.
- **VCD → BIN/CUE** — Strip the POPStarter 1 MiB header from PS1 `.vcd` images and reconstruct `.bin` + `.cue`.
- **BIN/CUE → ISO** — Convert raw CD/DVD `.bin` / `.cue` images (MODE1/2352, MODE2/2352, MODE2/2336, 2048) to standard 2048-byte `.iso`.
- **ISO → ZSO** — Compress PS2 `.iso` images to OPL-compatible `.zso` (LZ4).
- **ZSO → ISO** — Decompress `.zso` images back to `.iso`.
- **ISO → CHD** — Compress `.iso` / `.cue` disc images to `.chd` via `chdman`.
- **CHD → ISO** — Decompress `.chd` disc images back to `.iso` via `chdman`.
- **Archive to ZIP** — Compress files or folders to `.zip` (or extract `.zip`).

## Quick Start

### Linux / macOS
```sh
chmod +x run.sh
./run.sh
```

### Windows
Double-click `PS2 Tools.cmd`.

First run creates `.venv` and installs `lz4` and `imageio-ffmpeg`.

### Optional System Tools
- **CHD conversion**: install `chdman` (`sudo apt install mame-tools` on Ubuntu/Debian, or place `chdman.exe` on PATH / configure its path in Settings).
- **MP4 Splitter**: uses system `ffmpeg`/`ffprobe` if installed, or falls back automatically to the bundled `imageio-ffmpeg` binary.

## Tests

```sh
.venv/bin/python -B -m unittest discover -v
```
