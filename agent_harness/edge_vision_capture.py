"""Bounded in-memory PNG capture for an identity-checked Edge article."""
from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256
import struct
import time
import zlib


MAX_TILES = 6
MAX_TILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
Rect = tuple[int, int, int, int]


class CaptureBlocked(Exception):
    """A safety check failed. Discard the entire image series."""


def intersection(a, b):
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[2], b[2]), min(a[3], b[3])
    if left < right and top < bottom:
        return left, top, right, bottom


@dataclass(frozen=True)
class Frame:
    document: Rect
    article: Rect
    exclusions: tuple[Rect, ...]
    scroller: Rect | None = None
    percent: float = 0
    view_size: float = 100
    self_scroll: bool = False
    bars: tuple[Rect, ...] = ()
    images: tuple[Rect, ...] = ()
    anchors: tuple = ()

    @property
    def viewport(self):
        area = intersection(self.document, self.scroller or self.document)
        if not area:
            raise CaptureBlocked("The article scroll area is not visible.")
        # A sticky header may cover the first lines after a scroll. Derive
        # both the crop and the next scroll increment from the unobscured area.
        for bar in self.bars:
            overlap = intersection(area, bar)
            if not overlap:
                continue
            left, top, right, bottom = area
            x, y, x2, y2 = overlap
            if x2 - x >= (right - left) / 2:
                if y == top:
                    area = (left, y2, right, bottom)
                elif y2 == bottom:
                    area = (left, top, right, y)
            elif y2 - y >= (bottom - top) / 2:
                if x == left:
                    area = (x2, top, right, bottom)
                elif x2 == right:
                    area = (left, top, x, bottom)
        if area[2] <= area[0] or area[3] <= area[1]:
            raise CaptureBlocked("Navigation obscured the article.")
        return area

    def advance(self, distance):
        if not self.scroller or not 0 < self.view_size < 100 or not 0 <= self.percent <= 100:
            raise CaptureBlocked("Edge did not expose a reliable vertical scroll range.")
        travel = (self.scroller[3] - self.scroller[1]) * (100 / self.view_size - 1)
        return min(100.0, max(0.0, self.percent + distance * 100 / travel))

    def crop(self):
        area = intersection(self.article, self.viewport)
        if not area:
            raise CaptureBlocked("The article is outside the visible document.")
        # Leave a margin for rounding at fractional display scales. Never
        # include a control merely because its accessibility flag says hidden.
        left, top, right, bottom = area
        crop = left + 2, top + 2, right - 2, bottom - 2
        if crop[2] - crop[0] < 32 or crop[3] - crop[1] < 16:
            return None
        if any(intersection(crop, obstacle) for obstacle in self.exclusions):
            return None
        return crop

    def isolated_image(self):
        area = intersection(self.article, self.viewport)
        if not area:
            return None
        for image in self.images:
            l, t, r, b = image
            if (r - l >= 80 and b - t >= 32 and intersection(image, area) == image
                    and not any(intersection(image, other) for other in self.exclusions)):
                return image
        return None


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _png(width, height, pixels):
    """Encode top-down BGRA pixels as RGB without metadata or external tools."""
    if not pixels or len(pixels) != 4 * width * height:
        raise CaptureBlocked("The selected Edge image was unavailable or blocked.")
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = pixels[2::4], pixels[1::4], pixels[0::4]
    if rgb.count(rgb[:3]) == width * height:
        return b""
    stride = 3 * width
    rows = b"".join(b"\0" + rgb[i:i + stride] for i in range(0, len(rgb), stride))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header)
            + _chunk(b"IDAT", zlib.compress(rows, 4)) + _chunk(b"IEND", b""))


def capture_batch(snapshot, move, render, options):
    """Return one small batch and a deterministic continuation. Rebuild the plan on each new probe."""
    if __package__:
        from .article_plan import starts, window
    else:
        from article_plan import starts, window
    deadline = time.monotonic() + 28
    frame = snapshot()
    if frame.scroller and frame.percent > 0:
        move(0)
        frame = snapshot()
    x, y, right, bottom = frame.viewport
    left, top, end, last = frame.article
    width = min(right, end) - max(x, left)
    height = bottom - y
    if width <= 20 or height <= 20:
        raise CaptureBlocked("The article bounds could not be verified.")
    total_height = last - top
    if frame.self_scroll and 0 < frame.view_size < 100:
        total_height = round((last - top) * 100 / frame.view_size)
    overlap = options["overlap"]
    viewport = min(650, height)
    column = min(950, width)
    columns = starts(width, column, overlap)
    rows = starts(total_height, viewport, overlap)
    if not rows or len(columns) * len(rows) >= 4096:
        raise CaptureBlocked("The article exceeds the visual planning limit.")
    rects = [(i, j, column, min(viewport, total_height)) for j in rows for i in columns]
    anchors = [(a - max(x, left), b - top, score) for a, b, score in frame.anchors]
    try:
        batch, progress = window(rects, anchors, options)
    except ValueError as exc:
        raise CaptureBlocked(str(exc)) from None
    base = frame
    tiles, gaps, size = [], set(), 0
    if left < x or end > right:
        gaps.add("Some content extends beyond the visible width.")
    for region, (dx, dy, w, h) in batch:
        if time.monotonic() > deadline:
            gaps.add("The browser reached the capture time limit.")
            break
        if base.scroller:
            target = base.advance(dy if base.self_scroll else top + dy - y)
            if abs(target - frame.percent) > .01:
                move(target)
                frame = snapshot()
            if abs(target - frame.percent) > .35:
                raise CaptureBlocked("The requested scroll position was not reached.")
        if frame.viewport != base.viewport or frame.article[0::2] != base.article[0::2]:
            raise CaptureBlocked("The article moved or resized during the visual read.")
        tx = max(x, left) + dx
        ty = frame.article[1] + dy
        if base.self_scroll:
            ty -= round((total_height - (last - top)) * frame.percent / 100)
        region_rect = (tx, ty, tx + w, ty + h)
        area = intersection(frame.article, frame.viewport)
        clip = intersection(region_rect, area) if area else None
        if not clip or clip[3] - clip[1] < h - 4:
            gaps.add("Some article content was outside the visible area.")
        if clip and any(intersection(clip, obstacle) for obstacle in frame.exclusions):
            clip = frame.isolated_image()
            if clip and not intersection(clip, region_rect):
                clip = None
            gaps.add("Views with controls were omitted or restricted to an isolated image.")
        if clip and clip[2] - clip[0] >= 24 and clip[3] - clip[1] >= 24:
            l, t, r, b = clip
            clip = l+2, t+2, r-2, b-2
            pixels = render(clip)
            if snapshot() != frame:
                raise CaptureBlocked("The article changed while capturing an image.")
            png = _png(r-l-4, b-t-4, pixels)
            if len(png) > MAX_TILE_BYTES:
                gaps.add("A high-density view exceeded the per-image size limit.")
            elif size + len(png) > MAX_TOTAL_BYTES:
                break
            elif png:
                tiles.append(b64encode(png).decode("ascii"))
                size += len(png)
                progress["regions"].append(region)
            else:
                gaps.add("A blank article view was omitted.")
        else:
            gaps.add("An article region could not be safely isolated.")
        progress["scanned"] += 1
    return {"vision_tiles": tiles, "vision_gaps": sorted(gaps), "vision_progress": progress}


def capture_article(snapshot, move, render):
    """Take only stable, overlapping views. All callbacks are scoped to one document."""
    tiles, gaps, seen = [], set(), set()
    total = 0
    deadline = time.monotonic() + 28
    frame = snapshot()
    start = frame.percent
    top = frame.article[1] - frame.viewport[1]
    if frame.scroller and (frame.self_scroll or top < 0 or frame.article[1] >= frame.viewport[3]):
        target = 0 if frame.self_scroll else frame.advance(top)
        if target != start:
            move(target)
            frame = snapshot()
    if frame.article[1] < frame.viewport[1] - 2 or frame.self_scroll and frame.percent > 0:
        gaps.add("The beginning of the article was outside the captured area.")
    for index in range(MAX_TILES):
        if time.monotonic() >= deadline:
            gaps.add("The visual read reached its time limit.")
            break
        if frame.article[0] < frame.viewport[0] or frame.article[2] > frame.viewport[2]:
            gaps.add("Some content extends beyond the visible width.")
        area = intersection(frame.article, frame.viewport)
        rect = frame.crop()
        if not rect:
            rect = frame.isolated_image()
            if rect:
                gaps.add("Only a verified image was included from a view containing other controls.")
        if rect:
            pixels = render(rect)
            if snapshot() != frame:
                raise CaptureBlocked("The article layout changed during capture. Retry on a stable page.")
            data = _png(rect[2] - rect[0], rect[3] - rect[1], pixels)
            digest = sha256(data).digest()
            if not data:
                gaps.add("A blank article view was omitted.")
            elif digest in seen:
                gaps.add("Edge repeated a view. The visual read stopped before the end.")
                break
            elif len(data) > MAX_TILE_BYTES:
                gaps.add("An article view exceeded the per-image size limit.")
            elif total + len(data) > MAX_TOTAL_BYTES:
                gaps.add("The visual read reached the combined image size limit.")
                break
            else:
                seen.add(digest)
                tiles.append(b64encode(data).decode("ascii"))
                total += len(data)
        else:
            gaps.add("A view containing excluded controls or too little article content was omitted.")
        if not frame.self_scroll and frame.article[3] <= frame.viewport[3] + 2:
            break
        if not frame.scroller or frame.percent >= 100:
            if not frame.self_scroll:
                gaps.add("Edge could not show the remainder of the article.")
            break
        if index == MAX_TILES - 1:
            gaps.add("The article continues beyond the six-view limit.")
            break
        previous = frame
        step = area[3] - area[1]
        target = frame.advance(step * 0.80)
        move(target)
        frame = snapshot()
        if frame.percent <= previous.percent:
            gaps.add("The article did not scroll forward. The visual read stopped.")
            break
        if frame.percent > previous.advance(step * 0.95):
            gaps.add("Some content between article views may be missing.")
    if not tiles:
        gaps.add("No verified article images were available.")
    return {"vision_tiles": tiles, "vision_gaps": sorted(gaps)}
