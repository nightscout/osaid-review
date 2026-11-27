"""Writes the two invented media files that the fixture pull request refers to.

    python webapp/fixtures/media/make_media.py

pump-settings.png: a 390 x 520 picture of a phone settings screen in neutral greys, drawn
pixel by pixel here (zlib and struct, no imaging library). pump-settings.mp4: a four second
clip made from that picture with ffmpeg (a progress bar crawls along the bottom edge), under
300 KB. Nothing in either is a real screenshot of anything.

github_pulls.toml says which URL in a pull request's HTML each file stands in for.
"""

import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
WIDTH, HEIGHT = 390, 520

PAPER, BAR, ROW, LINE = (242, 242, 244), (250, 250, 250), (255, 255, 255), (216, 216, 220)
INK, MUTED, ACCENT = (44, 44, 48), (130, 130, 138), (70, 70, 78)
HILITE = (236, 236, 240)

# A 5 x 7 font for the characters the picture uses: each glyph is seven rows of five bits.
FONT = {
    "A": "01110 10001 10001 11111 10001 10001 10001",
    "B": "11110 10001 10001 11110 10001 10001 11110",
    "C": "01110 10001 10000 10000 10000 10001 01110",
    "D": "11110 10001 10001 10001 10001 10001 11110",
    "E": "11111 10000 10000 11110 10000 10000 11111",
    "F": "11111 10000 10000 11110 10000 10000 10000",
    "G": "01110 10001 10000 10111 10001 10001 01111",
    "H": "10001 10001 10001 11111 10001 10001 10001",
    "I": "01110 00100 00100 00100 00100 00100 01110",
    "J": "00111 00010 00010 00010 00010 10010 01100",
    "K": "10001 10010 10100 11000 10100 10010 10001",
    "L": "10000 10000 10000 10000 10000 10000 11111",
    "M": "10001 11011 10101 10101 10001 10001 10001",
    "N": "10001 11001 10101 10011 10001 10001 10001",
    "O": "01110 10001 10001 10001 10001 10001 01110",
    "P": "11110 10001 10001 11110 10000 10000 10000",
    "Q": "01110 10001 10001 10001 10101 10010 01101",
    "R": "11110 10001 10001 11110 10100 10010 10001",
    "S": "01111 10000 10000 01110 00001 00001 11110",
    "T": "11111 00100 00100 00100 00100 00100 00100",
    "U": "10001 10001 10001 10001 10001 10001 01110",
    "V": "10001 10001 10001 10001 10001 01010 00100",
    "W": "10001 10001 10001 10101 10101 10101 01010",
    "X": "10001 10001 01010 00100 01010 10001 10001",
    "Y": "10001 10001 01010 00100 00100 00100 00100",
    "Z": "11111 00001 00010 00100 01000 10000 11111",
    "0": "01110 10001 10011 10101 11001 10001 01110",
    "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00010 00100 01000 11111",
    "3": "11110 00001 00001 01110 00001 00001 11110",
    "4": "00010 00110 01010 10010 11111 00010 00010",
    "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110",
    "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110",
    "9": "01110 10001 10001 01111 00001 00010 01100",
    " ": "00000 00000 00000 00000 00000 00000 00000",
    ".": "00000 00000 00000 00000 00000 01100 01100",
    ">": "10000 01000 00100 00010 00100 01000 10000",
}


class Canvas:
    def __init__(self, width: int, height: int, fill: tuple[int, int, int]) -> None:
        self.width, self.height = width, height
        self.rows = [bytearray(bytes(fill) * width) for _ in range(height)]

    def rect(self, x: int, y: int, w: int, h: int, color: tuple[int, int, int]) -> None:
        for row in range(max(y, 0), min(y + h, self.height)):
            for col in range(max(x, 0), min(x + w, self.width)):
                self.rows[row][col * 3 : col * 3 + 3] = bytes(color)

    def text(self, x: int, y: int, words: str, color: tuple[int, int, int], scale: int = 2) -> int:
        """Draw upper-case text; returns the x just after it."""
        for char in words.upper():
            glyph = FONT.get(char, FONT[" "]).split()
            for line, bits in enumerate(glyph):
                for col, bit in enumerate(bits):
                    if bit == "1":
                        self.rect(x + col * scale, y + line * scale, scale, scale, color)
            x += 6 * scale
        return x

    def width_of(self, words: str, scale: int = 2) -> int:
        return len(words) * 6 * scale - scale

    def png(self) -> bytes:
        raw = b"".join(b"\x00" + bytes(row) for row in self.rows)

        def chunk(kind: bytes, data: bytes) -> bytes:
            body = kind + data
            return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b"")
        )


def section(canvas: Canvas, top: int, rows: list[tuple[str, str]], hilite: int = -1) -> int:
    """A white block of label / value rows; returns the y below it."""
    height = 44 * len(rows)
    canvas.rect(0, top, WIDTH, height, ROW)
    canvas.rect(0, top, WIDTH, 1, LINE)
    canvas.rect(0, top + height - 1, WIDTH, 1, LINE)
    for index, (label, value) in enumerate(rows):
        y = top + index * 44
        if index == hilite:
            canvas.rect(0, y + 1, WIDTH, 42, HILITE)
        if index:
            canvas.rect(16, y, WIDTH - 16, 1, LINE)
        canvas.text(16, y + 15, label, INK)
        canvas.text(WIDTH - 16 - canvas.width_of(value) - 14, y + 15, value, MUTED)
        canvas.text(WIDTH - 22, y + 15, ">", MUTED)
    return top + height


def draw() -> Canvas:
    canvas = Canvas(WIDTH, HEIGHT, PAPER)
    canvas.rect(0, 0, WIDTH, 44, BAR)  # the status bar
    canvas.text(24, 15, "9.41", INK)
    canvas.rect(WIDTH - 62, 17, 38, 12, INK)
    canvas.rect(WIDTH - 60, 19, 34, 8, BAR)
    canvas.rect(0, 44, WIDTH, 52, BAR)  # the navigation bar
    canvas.text(16, 62, "SETTINGS", ACCENT)
    canvas.text(WIDTH // 2 - canvas.width_of("PUMP") // 2, 62, "PUMP", INK)
    canvas.rect(0, 95, WIDTH, 1, LINE)
    y = section(
        canvas,
        120,
        [
            ("STATUS", "CONNECTED"),
            ("LAST CONTACT", "5 MINUTES AGO"),
            ("RESERVOIR", "142 U"),
        ],
        hilite=1,
    )
    canvas.text(16, y + 20, "DELIVERY", MUTED)
    y = section(canvas, y + 44, [("BASAL RATES", "2 PROFILES"), ("MAX BOLUS", "10 U")])
    canvas.text(16, y + 20, "DEVICE", MUTED)
    section(canvas, y + 44, [("PUMP NAME", "EMULATOR")])
    canvas.rect(WIDTH // 2 - 67, HEIGHT - 16, 134, 5, INK)  # the home indicator
    return canvas


def video(source: Path, target: Path) -> None:
    """Four seconds at 15 frames a second: the picture, a bar creeping across its foot."""
    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    bar = "drawbox=x=0:y=ih-10:w=iw*t/4:h=6:color=0x464650:t=fill:replace=1"
    command = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-loop",
        "1",
        "-framerate",
        "15",
        "-t",
        "4",
        "-i",
        str(source),
        "-vf",
        f"scale=390:520,{bar},format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "slow",
        "-crf",
        "34",
        "-movflags",
        "+faststart",
        "-fflags",
        "+bitexact",
        "-flags:v",
        "+bitexact",
        "-an",
        str(target),
    ]
    subprocess.run(command, check=True)  # noqa: S603


def main() -> None:
    png = HERE / "pump-settings.png"
    png.write_bytes(draw().png())
    mp4 = HERE / "pump-settings.mp4"
    video(png, mp4)
    for path in (png, mp4):
        print(path.name, path.stat().st_size, "bytes")
    if mp4.stat().st_size > 300_000:
        sys.exit("the clip is over 300 KB")


if __name__ == "__main__":
    main()
