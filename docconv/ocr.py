"""ocr.py - reads text from pictures with the Tesseract OCR program.

Tesseract runs as a separate program on this computer; nothing is sent
anywhere. For every word it reports the position and a confidence from
0 to 100. DocConv uses that confidence to decide what to trust:

  confident text     kept as text
  doubtful text      kept as text, with a warning to check it
  unreadable areas   (handwriting, smudges) kept only as a picture, with a
                     warning; their guessed text is never used

Words are grouped into lines and paragraphs the way Tesseract found them.
"""

from __future__ import annotations

import csv
import io
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from PIL import Image

DPI = 300                      # pages are rendered at this resolution for OCR
LANGUAGE = "eng"
TIMEOUT_SECONDS = 180          # per page; a 4 GB laptop can be slow

GOOD = 80                      # mean confidence at or above this: no doubt
UNREADABLE = 55                # below this: the area cannot be trusted at all
WEAK_WORD = 40                 # a word below this is a guess
NUMBER_DOUBT = 75              # a number below this must be checked

MIN_SKEW = 0.4                 # degrees; a smaller tilt counts as level
MAX_SKEW = 10.0                # degrees; a larger "tilt" is a misreading, ignored

_WINDOWS_PLACES = [Path(r"C:\Program Files\Tesseract-OCR"),
                   Path(r"C:\Program Files (x86)\Tesseract-OCR")]


@dataclass
class Word:
    text: str
    left: int
    top: int
    width: int
    height: int
    conf: float
    key: tuple[int, int, int]           # (block, paragraph, line) numbers

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height


@dataclass
class OcrLine:
    words: list[Word]
    text: str = ""

    @property
    def box(self) -> tuple[int, int, int, int]:
        return _box(self.words)

    @property
    def height(self) -> float:
        return statistics.median(w.height for w in self.words)


@dataclass
class OcrParagraph:
    lines: list[OcrLine] = field(default_factory=list)

    @property
    def words(self) -> list[Word]:
        return [w for line in self.lines for w in line.words]

    @property
    def box(self) -> tuple[int, int, int, int]:
        return _box(self.words)

    @property
    def confidence(self) -> float:
        """Mean word confidence, weighted by word length (0-100)."""
        words = self.words
        total = sum(len(w.text) for w in words) or 1
        return sum(w.conf * len(w.text) for w in words) / total

    @property
    def unreadable(self) -> bool:
        words = self.words
        weak = sum(1 for w in words if w.conf < WEAK_WORD)
        return self.confidence < UNREADABLE or weak > 0.5 * len(words)

    @property
    def doubtful_numbers(self) -> list[str]:
        return [w.text for w in self.words
                if any(ch.isdigit() for ch in w.text) and w.conf < NUMBER_DOUBT]


# ---------- Finding the program ----------

class OcrEngine:
    def __init__(self, program: Path, tessdata: Path | None) -> None:
        self.program = program
        self.tessdata = tessdata
        self.version = _first_line(self._run(["--version"], timeout=30)) or "unknown"
        self.can_rotate = self._has_language("osd")

    def _base(self) -> list[str]:
        command = [str(self.program)]
        if self.tessdata:
            command += ["--tessdata-dir", str(self.tessdata)]
        return command

    def _run(self, arguments: list[str], timeout: int = TIMEOUT_SECONDS) -> str:
        """Run Tesseract with a fixed list of arguments (never through a shell)."""
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no black window on Windows
        result = subprocess.run(self._base() + arguments, capture_output=True,
                                timeout=timeout, creationflags=flags)
        output = result.stdout or result.stderr
        return output.decode("utf-8", errors="replace")

    def _has_language(self, name: str) -> bool:
        try:
            return name in self._run(["--list-langs"], timeout=30).split()
        except (OSError, subprocess.SubprocessError):
            return False

    def words(self, image: Image.Image) -> list[Word]:
        """Every word Tesseract finds in the picture, with position and confidence."""
        with tempfile.TemporaryDirectory(prefix="docconv_ocr_") as folder:
            picture = Path(folder) / "page.png"
            image.save(picture)
            output = self._run([str(picture), "stdout", "-l", LANGUAGE,
                                "--psm", "3", "--dpi", str(DPI), "tsv"])
        return _parse_tsv(output)

    def rotation(self, image: Image.Image) -> int:
        """Degrees to turn the picture clockwise so its text stands upright."""
        if not self.can_rotate:
            return 0
        small = image.copy()
        small.thumbnail((1600, 1600))
        with tempfile.TemporaryDirectory(prefix="docconv_osd_") as folder:
            picture = Path(folder) / "page.png"
            small.save(picture)
            try:
                output = self._run([str(picture), "stdout", "--psm", "0",
                                    "--dpi", str(DPI)], timeout=60)
            except subprocess.SubprocessError:
                return 0
        values = dict(line.split(":", 1) for line in output.splitlines() if ":" in line)
        try:
            angle = int(values.get("Rotate", "0").strip())
            confidence = float(values.get("Orientation confidence", "0").strip())
        except ValueError:
            return 0
        return angle if confidence >= 2 else 0


def skew_of(words: list[Word]) -> float:
    """How many degrees the lines of text slope (positive: down to the right).

    The slope of each long line is measured from its words' centres, and the
    middle value is used. Returns 0 when the lines are level or too few.
    """
    lines: dict[tuple[int, int, int], list[Word]] = {}
    for word in words:
        if word.conf >= 60 and len(word.text) >= 2:
            lines.setdefault(word.key, []).append(word)
    slopes = []
    for line in lines.values():
        if len(line) < 3:
            continue
        xs = [w.left + w.width / 2 for w in line]
        ys = [w.top + w.height / 2 for w in line]
        height = statistics.median(w.height for w in line)
        if max(xs) - min(xs) < 5 * height:
            continue                        # too short to show a slope
        mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
        spread = sum((x - mean_x) ** 2 for x in xs)
        slopes.append(sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / spread)
    if len(slopes) < 4:
        return 0.0
    angle = math.degrees(math.atan(statistics.median(slopes)))
    return angle if MIN_SKEW <= abs(angle) <= MAX_SKEW else 0.0


@lru_cache(maxsize=1)
def get_engine() -> OcrEngine | None:
    """Find Tesseract: inside the packaged app first, then the usual places."""
    candidates: list[Path] = []
    bundle = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    candidates.append(bundle / "tesseract" / "tesseract.exe")
    found = shutil.which("tesseract")
    if found:
        candidates.append(Path(found))
    candidates += [place / "tesseract.exe" for place in _WINDOWS_PLACES]

    for program in candidates:
        if program.is_file():
            tessdata = program.parent / "tessdata"
            if not (tessdata / f"{LANGUAGE}.traineddata").is_file():
                tessdata = _tessdata_from_environment()
            try:
                return OcrEngine(program, tessdata)
            except (OSError, subprocess.SubprocessError):
                continue
    return None


def _tessdata_from_environment() -> Path | None:
    value = os.environ.get("TESSDATA_PREFIX")
    if not value:
        return None                         # Tesseract will use its own default
    for folder in (Path(value), Path(value) / "tessdata"):
        if (folder / f"{LANGUAGE}.traineddata").is_file():
            return folder
    return None


# ---------- Reading Tesseract's output ----------

def _parse_tsv(output: str) -> list[Word]:
    words: list[Word] = []
    reader = csv.DictReader(io.StringIO(output), delimiter="\t", quoting=csv.QUOTE_NONE)
    for row in reader:
        try:
            if row.get("level") != "5":
                continue                    # level 5 rows are single words
            text = (row.get("text") or "").strip()
            conf = float(row.get("conf") or -1)
            if not text or conf < 0:
                continue
            words.append(Word(text=text, left=int(row["left"]), top=int(row["top"]),
                              width=int(row["width"]), height=int(row["height"]),
                              conf=conf, key=(int(row["block_num"]), int(row["par_num"]),
                                              int(row["line_num"]))))
        except (KeyError, ValueError):
            continue
    return words


def paragraphs(words: list[Word]) -> list[OcrParagraph]:
    """Group words into lines and paragraphs, keeping Tesseract's order."""
    result: list[OcrParagraph] = []
    by_paragraph: dict[tuple[int, int], OcrParagraph] = {}
    by_line: dict[tuple[int, int, int], OcrLine] = {}
    for word in words:
        paragraph_key = word.key[:2]
        if paragraph_key not in by_paragraph:
            by_paragraph[paragraph_key] = OcrParagraph()
            result.append(by_paragraph[paragraph_key])
        if word.key not in by_line:
            by_line[word.key] = OcrLine(words=[])
            by_paragraph[paragraph_key].lines.append(by_line[word.key])
        by_line[word.key].words.append(word)

    for line in by_line.values():
        line.words.sort(key=lambda w: w.left)
        line.text = _line_text(line.words)
    return result


def join_labels_to_values(found: list[OcrParagraph], slope_degrees: float) -> int:
    """Put a form's label and its value back on one line. Returns how many joined.

    On a tilted photo, OCR can read "Age/Gender" as one block and
    ": 18Yrs, Female" as another, and they end up far apart. Two lines are
    joined only when all of these hold, so that columns of ordinary text are
    never mixed:
      - after correcting for the tilt, they sit on the same row;
      - the second starts just to the right of the first (within 8 letter
        heights);
      - a colon marks them as label and value: the first ends with ':' or
        the second starts with ':'.
    """
    tilt = math.tan(math.radians(slope_degrees))

    def row_and_height(line: OcrLine) -> tuple[float, float]:
        rows = [w.top + w.height / 2 - (w.left + w.width / 2) * tilt for w in line.words]
        return statistics.median(rows), line.height

    joined = 0
    while True:
        pair = _next_label_pair(found, row_and_height)
        if pair is None:
            return joined
        (label, _), (value, value_paragraph) = pair
        label.words = sorted(label.words + value.words, key=lambda w: w.left)
        label.text = _line_text(label.words)
        value_paragraph.lines.remove(value)
        if not value_paragraph.lines:
            found.remove(value_paragraph)
        joined += 1


def _next_label_pair(found: list[OcrParagraph], row_and_height):
    lines = [(line, paragraph) for paragraph in found for line in paragraph.lines]
    for label, label_paragraph in lines:
        row, height = row_and_height(label)
        right = max(w.right for w in label.words)
        best = None
        for value, value_paragraph in lines:
            if value_paragraph is label_paragraph:
                continue
            left = min(w.left for w in value.words)
            if left <= right:
                continue
            value_row, value_height = row_and_height(value)
            size = max(height, value_height)
            if abs(row - value_row) > 0.5 * size or left - right > 8 * size:
                continue
            if not (label.text.rstrip().endswith(":") or value.text.lstrip().startswith(":")):
                continue
            if best is None or left < best[2]:
                best = (value, value_paragraph, left)
        if best is not None:
            return (label, label_paragraph), (best[0], best[1])
    return None


def _line_text(words: list[Word]) -> str:
    """Join words with spaces; a wide gap (as between columns) becomes a tab."""
    height = statistics.median(w.height for w in words)
    parts = [words[0].text]
    for previous, word in zip(words, words[1:]):
        gap = word.left - previous.right
        parts.append("\t" if gap > 2.5 * height else " ")
        parts.append(word.text)
    return "".join(parts)


def paragraph_text(paragraph: OcrParagraph) -> str:
    """Lines that end early keep their line break; wrapped lines join with a space."""
    left, _, right, _ = paragraph.box
    width = max(right - left, 1)
    text = paragraph.lines[0].text
    for previous, line in zip(paragraph.lines, paragraph.lines[1:]):
        ended_early = previous.box[2] < right - 0.15 * width
        if previous.text.endswith("-") and line.text[:1].islower():
            joiner = ""
        else:
            joiner = "\n" if ended_early else " "
        text += joiner + line.text
    return text


# ---------- Pictures inside a scanned page ----------

def figure_regions(image: Image.Image, words: list[Word],
                   skip: list[tuple[int, int, int, int]]) -> list[tuple[int, int, int, int]]:
    """Find photographs and X-rays on a scanned page or a photo of a page.

    1. Find the sheet: bright, nearly grey paper. Only areas on it count,
       so a table cloth or shadow around a photographed page is ignored.
    2. Estimate the paper's own brightness everywhere (photos are lit
       unevenly) and mark what is clearly darker, or coloured, as ink.
    3. Remove every word OCR found, readable or not, so text and
       handwriting do not count as figures.
    4. What remains in large, well-filled areas away from the edges is a
       figure. Charts made of thin lines are often missed; the whole page
       is always kept as a picture anyway.

    Returns boxes in pixels. Needs OpenCV; without it, no figures are cut out.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []

    width, height = image.size
    scale = 600 / max(width, height)
    small = np.asarray(image.convert("RGB").resize(
        (max(1, int(width * scale)), max(1, int(height * scale)))))
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    sheet = _sheet_mask(small, cv2, np)
    if sheet is None:
        return []

    size = max(31, int(0.35 * max(gray.shape)) | 1)          # wider than any figure
    background = cv2.morphologyEx(gray, cv2.MORPH_CLOSE,
                                  cv2.getStructuringElement(cv2.MORPH_RECT, (size, size)))
    darker = background.astype(np.int16) - gray.astype(np.int16)
    colour = small.max(axis=2).astype(np.int16) - small.min(axis=2).astype(np.int16)
    ink = ((darker > 45) | (colour > 50)).astype(np.uint8) & sheet

    for word in words:                      # remove all text, readable or not
        pad = word.height * 0.4
        ink[max(0, int((word.top - pad) * scale)):int((word.bottom + pad) * scale) + 1,
            max(0, int((word.left - pad) * scale)):int((word.right + pad) * scale) + 1] = 0
    for x0, y0, x1, y1 in skip:             # areas already kept as pictures
        ink[int(y0 * scale):int(y1 * scale) + 1, int(x0 * scale):int(x1 * scale) + 1] = 0

    joined = cv2.dilate(ink, np.ones((7, 7), np.uint8))
    count, _, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    small_w, small_h = ink.shape[1], ink.shape[0]
    regions = []
    for index in range(1, count):
        x, y, w, h, _ = stats[index]
        if w < 0.08 * small_w or h < 0.06 * small_h:
            continue                        # too small: a speck, a stamp, a tick mark
        if w * h > 0.85 * small_w * small_h:
            continue                        # the whole page
        if x <= 0.01 * small_w or y <= 0.01 * small_h or \
                x + w >= 0.99 * small_w or y + h >= 0.99 * small_h:
            continue                        # touches the edge: shadow or background
        if ink[y:y + h, x:x + w].mean() < 0.08:
            continue                        # mostly empty: a frame or ruled lines
        regions.append((int(x / scale), int(y / scale),
                        int((x + w) / scale), int((y + h) / scale)))
    return regions


def _sheet_mask(small, cv2, np):
    """1 on the sheet of paper (its outline, filled), 0 on the background."""
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    paper = ((hsv[:, :, 2] > 120) & (hsv[:, :, 1] < 60)).astype(np.uint8)
    paper = cv2.morphologyEx(paper, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(paper, connectivity=8)
    if count < 2:
        return None
    largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    outlines, _ = cv2.findContours((labels == largest).astype(np.uint8),
                                   cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    sheet = np.zeros_like(paper)
    cv2.drawContours(sheet, [cv2.convexHull(max(outlines, key=cv2.contourArea))], -1, 1, -1)
    return sheet


class PaperCheck:
    """Tells whether an area lies on the sheet of paper or on the background.

    The area must sit inside the sheet's outline, and its typical pixel must
    be about as bright and grey as the paper. Otherwise it is the table
    cloth or desk around a photographed sheet, not part of the document.
    Without OpenCV every area counts as paper.
    """

    def __init__(self, image: Image.Image) -> None:
        self.ready = False
        try:
            import cv2
            import numpy as np
        except ImportError:
            return
        self.np = np
        self.scale = 600 / max(image.size)
        small = np.asarray(image.convert("RGB").resize(
            (max(1, int(image.width * self.scale)), max(1, int(image.height * self.scale)))))
        self.sheet = _sheet_mask(small, cv2, np)
        hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
        self.value, self.saturation = hsv[:, :, 2], hsv[:, :, 1]
        self.paper_level = float(np.percentile(self.value, 90))
        self.ready = self.sheet is not None

    def on_paper(self, box: tuple[int, int, int, int]) -> bool:
        if not self.ready:
            return True
        x0, y0, x1, y1 = (int(v * self.scale) for v in box)
        if x1 <= x0 or y1 <= y0:
            return True
        np = self.np
        inside = self.sheet[y0:y1, x0:x1].mean()
        values = self.value[y0:y1, x0:x1].astype(float)
        saturation = float(np.median(self.saturation[y0:y1, x0:x1]))
        # Paper with writing: mostly paper-bright, with a few dark strokes.
        # Patterned cloth: mostly mid-grey all over.
        level = self.paper_level
        mid_grey = ((values < level - 15) & (values >= level - 40)).mean()
        return (inside >= 0.9 and float(np.median(values)) >= 0.88 * level
                and mid_grey < 0.4 and saturation < 60)


# ---------- Small helpers ----------

def _box(words: list[Word]) -> tuple[int, int, int, int]:
    return (min(w.left for w in words), min(w.top for w in words),
            max(w.right for w in words), max(w.bottom for w in words))


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0].strip() if text.strip() else ""
