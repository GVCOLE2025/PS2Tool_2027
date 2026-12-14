"""Unit and integration tests for PS2Tool_2027."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

import converters
import mp4_splitter
import tool_env


def _make_raw_sector(mode: int, payload: bytes) -> bytes:
    assert len(payload) == 2048
    sync = converters.CD_SYNC_PATTERN
    header = bytes([0, 2, 0, mode])
    if mode == 1:
        return sync + header + payload + (b"\x00" * 288)
    # mode 2 XA
    subheader = bytes([0, 0, 8, 0, 0, 0, 8, 0])
    return sync + header + subheader + payload + (b"\x00" * 280)


class TestMp4Splitter(unittest.TestCase):
    def test_plan_split_outputs_naming(self):
        inp = Path("/tmp/My Movie.mp4")
        outs = mp4_splitter.plan_split_outputs(inp, 4, Path("/tmp/out"))
        self.assertEqual(
            [p.name for p in outs],
            [
                "My Movie - Part 1.mp4",
                "My Movie - Part 2.mp4",
                "My Movie - Part 3.mp4",
                "My Movie - Part 4.mp4",
            ],
        )

    def test_split_mp4_end_to_end(self):
        ffmpeg = tool_env.find_ffmpeg()
        if not ffmpeg:
            self.skipTest("ffmpeg not available")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src = tmp_dir / "sample.mp4"
            res = subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=duration=6:size=160x120:rate=10",
                    "-c:v",
                    "libx264",
                    "-g",
                    "10",
                    "-pix_fmt",
                    "yuv420p",
                    str(src),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

            out_dir = tmp_dir / "parts"
            parts = mp4_splitter.split_mp4(src, 3, out_dir, reencode=False)
            self.assertEqual(len(parts), 3)
            for idx, p in enumerate(parts, start=1):
                self.assertEqual(p.name, f"sample - Part {idx}.mp4")
                self.assertTrue(p.is_file())
                self.assertGreater(p.stat().st_size, 0)
                dur = mp4_splitter.get_video_duration(p)
                self.assertGreater(dur, 0.5)

    def test_split_mkv_and_avi_end_to_end(self):
        ffmpeg = tool_env.find_ffmpeg()
        if not ffmpeg:
            self.skipTest("ffmpeg not available")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for ext, vcodec in (("mkv", "libx264"), ("avi", "mpeg4")):
                src = tmp_dir / f"clip.{ext}"
                res = subprocess.run(
                    [
                        ffmpeg,
                        "-y",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        "testsrc=duration=4:size=160x120:rate=10",
                        "-c:v",
                        vcodec,
                        "-g",
                        "10",
                        str(src),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, res.stderr)

                parts = mp4_splitter.split_video(src, 2, tmp_dir / f"out_{ext}", reencode=False)
                self.assertEqual(len(parts), 2)
                for idx, p in enumerate(parts, start=1):
                    self.assertEqual(p.name, f"clip - Part {idx}.{ext}")
                    self.assertTrue(p.is_file())
                    self.assertGreater(p.stat().st_size, 0)
                    self.assertGreater(mp4_splitter.get_video_duration(p), 0.5)


class TestVcdAndBinCue(unittest.TestCase):
    def test_vcd_to_bin_cue_single_and_multitrack(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            header = bytearray(converters.VCD_HEADER_SIZE)
            # Track 1 data at 00:02:00 (BCD)
            header[0:10] = bytes([0x41, 0x00, 0x01, 0, 0, 0, 0, 0x00, 0x02, 0x00])
            # Track 2 audio at 00:12:00 (BCD) -> 00:10:00 in BIN
            header[10:20] = bytes([0x01, 0x00, 0x02, 0, 0, 0, 0, 0x00, 0x12, 0x00])

            payload = b"".join(_make_raw_sector(2, bytes([i % 256]) * 2048) for i in range(10))
            vcd = tmp_dir / "PS1Game.VCD"
            vcd.write_bytes(bytes(header) + payload)

            bin_p, cue_p = converters.vcd_to_bin_cue(vcd, tmp_dir / "out")
            self.assertEqual(bin_p.read_bytes(), payload)
            cue_text = cue_p.read_text(encoding="utf-8")
            self.assertIn('FILE "PS1Game.bin" BINARY', cue_text)
            self.assertIn("TRACK 01 MODE2/2352", cue_text)
            self.assertIn("INDEX 01 00:00:00", cue_text)
            self.assertIn("TRACK 02 AUDIO", cue_text)
            self.assertIn("INDEX 01 00:10:00", cue_text)

    def test_bin_cue_to_iso_mode2_and_mode1(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # 20 sectors of MODE2/2352, with CD001 at sector 16
            expected_sectors = []
            raw_sectors = []
            for i in range(20):
                data = bytearray(2048)
                data[0] = i
                if i == 16:
                    data[1:6] = b"CD001"
                expected_sectors.append(bytes(data))
                raw_sectors.append(_make_raw_sector(2, bytes(data)))

            bin_p = tmp_dir / "disc.bin"
            bin_p.write_bytes(b"".join(raw_sectors))
            cue_p = tmp_dir / "disc.cue"
            cue_p.write_text(
                'FILE "disc.bin" BINARY\n'
                "  TRACK 01 MODE2/2352\n"
                "    INDEX 01 00:00:00\n"
                "  TRACK 02 AUDIO\n"
                "    INDEX 01 00:00:18\n",
                encoding="utf-8",
            )

            iso_p = converters.bin_cue_to_iso(cue_p, tmp_dir / "disc.iso")
            # Track 02 starts at frame 18, so ISO should contain exactly 18 sectors
            self.assertEqual(iso_p.read_bytes(), b"".join(expected_sectors[:18]))

            # Test direct .bin auto-detection with MODE1/2352
            m1_expected = [bytes([(i * 7) % 256]) * 2048 for i in range(8)]
            m1_bin = tmp_dir / "mode1.bin"
            m1_bin.write_bytes(b"".join(_make_raw_sector(1, d) for d in m1_expected))
            m1_iso = converters.bin_cue_to_iso(m1_bin, tmp_dir / "mode1.iso")
            self.assertEqual(m1_iso.read_bytes(), b"".join(m1_expected))

    def test_combine_bin_cue_and_manual_bins(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            t1_data = b"".join(_make_raw_sector(2, bytes([1]) * 2048) for _ in range(75))  # 1 sec
            t2_data = b"".join(_make_raw_sector(2, bytes([2]) * 2048) for _ in range(150))  # 2 sec
            t3_data = b"".join(_make_raw_sector(2, bytes([3]) * 2048) for _ in range(75))  # 1 sec

            (tmp_dir / "Game (Track 1).bin").write_bytes(t1_data)
            (tmp_dir / "Game (Track 2).bin").write_bytes(t2_data)
            (tmp_dir / "Game (Track 3).bin").write_bytes(t3_data)

            cue = tmp_dir / "Game.cue"
            cue.write_text(
                'FILE "Game (Track 1).bin" BINARY\n'
                "  TRACK 01 MODE2/2352\n"
                "    INDEX 01 00:00:00\n"
                'FILE "Game (Track 2).bin" BINARY\n'
                "  TRACK 02 AUDIO\n"
                "    INDEX 01 00:00:00\n"
                'FILE "Game (Track 3).bin" BINARY\n'
                "  TRACK 03 AUDIO\n"
                "    INDEX 01 00:00:00\n",
                encoding="utf-8",
            )

            out_bin, out_cue = converters.combine_bin_cue(cue, tmp_dir / "merged")
            self.assertEqual(out_bin.read_bytes(), t1_data + t2_data + t3_data)
            cue_text = out_cue.read_text(encoding="utf-8")
            self.assertEqual(cue_text.count("FILE "), 1)
            self.assertIn("INDEX 01 00:00:00", cue_text)
            self.assertIn("INDEX 01 00:01:00", cue_text)
            self.assertIn("INDEX 01 00:03:00", cue_text)

            # Manual BIN file combination
            manual_bin, manual_cue = converters.combine_bin_files(
                [tmp_dir / "Game (Track 1).bin", tmp_dir / "Game (Track 2).bin"],
                tmp_dir / "manual.bin",
                generate_cue=True,
            )
            self.assertEqual(manual_bin.read_bytes(), t1_data + t2_data)
            self.assertIsNotNone(manual_cue)
            assert manual_cue is not None
            self.assertIn("TRACK 02 AUDIO", manual_cue.read_text(encoding="utf-8"))

    def test_bin_cue_to_vcd_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            t1 = b"".join(_make_raw_sector(2, bytes([10]) * 2048) for _ in range(75))  # 1 sec
            t2 = b"".join(_make_raw_sector(2, bytes([20]) * 2048) for _ in range(75))  # 1 sec
            (tmp_dir / "Disc (Track 1).bin").write_bytes(t1)
            (tmp_dir / "Disc (Track 2).bin").write_bytes(t2)
            cue = tmp_dir / "Disc.cue"
            cue.write_text(
                'FILE "Disc (Track 1).bin" BINARY\n'
                "  TRACK 01 MODE2/2352\n"
                "    INDEX 01 00:00:00\n"
                'FILE "Disc (Track 2).bin" BINARY\n'
                "  TRACK 02 AUDIO\n"
                "    INDEX 01 00:00:00\n",
                encoding="utf-8",
            )

            vcd_path = converters.bin_cue_to_vcd(cue, tmp_dir / "Disc.VCD")
            self.assertEqual(
                vcd_path.stat().st_size,
                converters.VCD_HEADER_SIZE + len(t1) + len(t2),
            )

            bin_back, cue_back = converters.vcd_to_bin_cue(vcd_path, tmp_dir / "back")
            self.assertEqual(bin_back.read_bytes(), t1 + t2)
            cue_back_text = cue_back.read_text(encoding="utf-8")
            self.assertIn("TRACK 01 MODE2/2352", cue_back_text)
            self.assertIn("TRACK 02 AUDIO", cue_back_text)
            self.assertIn("INDEX 01 00:01:00", cue_back_text)


class TestZsoRoundTrip(unittest.TestCase):
    def test_iso_zso_iso_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # Mix compressible blocks (zeros/repeating) and incompressible random blocks
            blocks = [
                b"\x00" * 2048,
                b"PLAYSTATION2" * 170 + b"\x00" * 8,
                os.urandom(2048),
                b"\xff" * 2048,
                os.urandom(2048),
                b"A" * 2048,
            ]
            original = b"".join(blocks)
            iso_in = tmp_dir / "game.iso"
            iso_in.write_bytes(original)

            zso_path = converters.iso_to_zso(iso_in, tmp_dir / "game.zso", high_compression=True)
            self.assertTrue(zso_path.read_bytes().startswith(b"ZISO"))
            self.assertLess(zso_path.stat().st_size, iso_in.stat().st_size)

            iso_out = converters.zso_to_iso(zso_path, tmp_dir / "restored.iso")
            self.assertEqual(iso_out.read_bytes(), original)


class TestChdAndZip(unittest.TestCase):
    def test_build_chdman_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cue = tmp_dir / "ps1.cue"
            cue.write_text("", encoding="utf-8")
            iso = tmp_dir / "ps2.iso"
            iso.write_bytes(b"\x00" * 1024)

            cmd_cue = converters.build_chdman_command(
                cue, tmp_dir / "ps1.chd", mode="auto", chdman_path="/usr/bin/chdman"
            )
            self.assertEqual(cmd_cue[1], "createcd")

            cmd_dvd = converters.build_chdman_command(
                iso, tmp_dir / "ps2.chd", mode="dvd", chdman_path="/usr/bin/chdman"
            )
            self.assertEqual(cmd_dvd[1], "createdvd")

    def test_build_chd_extract_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            chd = tmp_dir / "game.chd"
            chd.write_bytes(b"")

            mode_dvd, cmd_dvd = converters.build_chd_extract_command(
                chd, tmp_dir / "game.iso", mode="dvd", chdman_path="/usr/bin/chdman"
            )
            self.assertEqual(mode_dvd, "dvd")
            self.assertEqual(cmd_dvd[1], "extractdvd")

            mode_cd, cmd_cd = converters.build_chd_extract_command(
                chd,
                tmp_dir / "game.cue",
                mode="cd",
                chdman_path="/usr/bin/chdman",
                temp_bin_path=tmp_dir / "game.bin",
            )
            self.assertEqual(mode_cd, "cd")
            self.assertEqual(cmd_cd[1], "extractcd")
            self.assertIn("-ob", cmd_cd)

    def test_zip_archive_and_extract(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            f1 = tmp_dir / "a.txt"
            f1.write_text("hello ps2", encoding="utf-8")
            sub = tmp_dir / "folder"
            sub.mkdir()
            (sub / "b.bin").write_bytes(b"\x01\x02\x03" * 500)

            zip_path = tmp_dir / "bundle.zip"
            converters.archive_to_zip([f1, sub], zip_path, compression_level=6)
            self.assertTrue(zip_path.is_file())

            extract_dir = tmp_dir / "extracted"
            converters.extract_zip(zip_path, extract_dir)
            self.assertEqual((extract_dir / "a.txt").read_text(encoding="utf-8"), "hello ps2")
            self.assertEqual((extract_dir / "folder" / "b.bin").read_bytes(), b"\x01\x02\x03" * 500)

    def test_extract_zip_blocks_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            bad_zip = tmp_dir / "bad.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "nope")
            with self.assertRaises(ValueError):
                converters.extract_zip(bad_zip, tmp_dir / "out")


class TestGuiSmoke(unittest.TestCase):
    def test_dashboard_and_pages_mount(self):
        import tkinter as tk

        import ps2_tools_gui

        try:
            app = ps2_tools_gui.PS2ToolsApp()
        except tk.TclError:
            self.skipTest("No display available for Tkinter smoke test")
        try:
            for key in (
                "dashboard",
                "mp4_splitter",
                "mkv_splitter",
                "avi_splitter",
                "bin_combine",
                "bin_to_vcd",
                "vcd_to_bin",
                "bin_to_iso",
                "iso_to_zso",
                "zso_to_iso",
                "iso_to_chd",
                "chd_to_iso",
                "zip_tool",
                "settings",
                "dashboard",
            ):
                app.show_page(key)
                app.update_idletasks()
        finally:
            app.destroy()


if __name__ == "__main__":
    unittest.main()
