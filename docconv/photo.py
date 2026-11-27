"""photo.py - prepares a phone photo of a paper document for OCR.

Steps:
1. Turn the photo the way the phone meant (the EXIF orientation tag).
2. Find the sheet of paper: it is brighter and less colourful than a
   table cloth or desk. Crop to the rectangle around it, with a margin,
   so the background does not confuse OCR.
3. Enlarge small photos, because OCR reads letters best when they are
   about 30 pixels tall.

The photo is never bent or "straightened". Straightening needs four
exact corners; with a curled page or a second sheet nearby it can cut
through text, and that loss would be silent. A plain crop around the
whole sheet cannot lose anything on it, and OCR copes with a slight tilt.

If OpenCV is missing or no sheet is found, the photo is used as it is.
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image, ImageOps

TARGET_WIDTH = 2400            # pixels across the cropped sheet
MIN_SHEET_SHARE = 0.25         # the sheet must fill at least a quarter of the photo
MARGIN = 0.02                  # extra border kept around the sheet


@dataclass
class PreparedPhoto:
    image: Image.Image
    cropped: bool = False        # the background around the sheet was cut away


def prepare_photo(image: Image.Image) -> PreparedPhoto:
    image = ImageOps.exif_transpose(image).convert("RGB")
    prepared = _crop_to_sheet(image)
    width, height = prepared.image.size
    if width < TARGET_WIDTH:
        factor = TARGET_WIDTH / width
        prepared.image = prepared.image.resize((TARGET_WIDTH, int(height * factor)),
                                               Image.LANCZOS)
    return prepared


def _crop_to_sheet(image: Image.Image) -> PreparedPhoto:
    try:
        import cv2
        import numpy as np
    except ImportError:
        return PreparedPhoto(image)

    width, height = image.size
    scale = 1000 / max(width, height)
    small = cv2.resize(np.asarray(image), (int(width * scale), int(height * scale)))
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    # Paper: bright and nearly grey. Allow slightly tinted or shaded paper.
    paper = ((hsv[:, :, 2] > 140) & (hsv[:, :, 1] < 60)).astype(np.uint8) * 255
    paper = cv2.morphologyEx(paper, cv2.MORPH_CLOSE, np.ones((25, 25), np.uint8))
    paper = cv2.morphologyEx(paper, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))

    contours, _ = cv2.findContours(paper, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return PreparedPhoto(image)
    sheet = max(contours, key=cv2.contourArea)
    if cv2.contourArea(sheet) < MIN_SHEET_SHARE * small.shape[0] * small.shape[1]:
        return PreparedPhoto(image)

    x, y, w, h = cv2.boundingRect(sheet)
    pad_x, pad_y = MARGIN * w, MARGIN * h
    box = (max(0, int((x - pad_x) / scale)), max(0, int((y - pad_y) / scale)),
           min(width, int((x + w + pad_x) / scale)), min(height, int((y + h + pad_y) / scale)))
    if (box[2] - box[0]) * (box[3] - box[1]) > 0.9 * width * height:
        return PreparedPhoto(image)          # the sheet already fills the photo
    return PreparedPhoto(image.crop(box), cropped=True)
