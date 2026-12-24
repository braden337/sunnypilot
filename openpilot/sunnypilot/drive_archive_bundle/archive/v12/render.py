"""Render synchronized optional telemetry as full-resolution PNG frames."""
from bisect import bisect_right
from datetime import datetime
from io import BytesIO
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).resolve().parents[2] / "telemetry" / "v05"
WIDTH, HEIGHT = 1928, 1208


def font(size, weight=700):
    face = ImageFont.truetype(str(ASSETS / "orbitron.ttf"), size)
    face.set_variation_by_axes([weight])
    return face


class Overlay:
    def __init__(self, settings):
        self.settings = settings
        self.grid = settings["layout"] == "grid"
        self.margin = 124 if self.grid else 54
        self.speed_font = font(445 if self.grid else 118, 900)
        self.units_font = font(56 if self.grid else 34)
        self.street_font = font(50 if self.grid else 42)
        self.direction_font = font(30 if self.grid else 29)
        self.time_font = font(72 if self.grid else 45)
        self.date_font = font(46 if self.grid else 34)
        self.digit_pitch = max(self.speed_font.getlength(d) for d in "0123456789") + 5
        with Image.open(ASSETS / "comma-mark-white.png") as image:
            mark = image.convert("RGBA")
            mark = mark.crop(mark.getbbox())
            height = 158 if self.grid else 100
            self.logo = mark.resize((round(mark.width * height / mark.height), height), Image.Resampling.LANCZOS)

    def text(self, image, text, x, y, face, anchor="lt"):
        draw = ImageDraw.Draw(image)
        if not self.grid:
            bounds = draw.textbbox((x, y), text, font=face, anchor=anchor)
            draw.rounded_rectangle((bounds[0] - 12, bounds[1] - 10, bounds[2] + 12, bounds[3] + 10),
                                   radius=7, fill=(0, 0, 0, 185))
        draw.text((x, y), text, font=face, anchor=anchor, fill="white")

    def frame(self, second, speed, road, zone):
        image = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 255 if self.grid else 0))
        left, right = self.margin, WIDTH - self.margin
        top = self.margin
        if self.settings["street"] and road:
            street, direction = road
            face = self.street_font
            if face.getlength(street) > 840:
                face = font(max(18, round(face.size * 840 / face.getlength(street))))
            self.text(image, street, left, top, face)
            self.text(image, direction, left, top + face.size + 22, self.direction_font)
        if self.settings["speed"] and speed is not None:
            speed_text = str(speed)
            draw = ImageDraw.Draw(image)
            speed_top = 218 if self.grid else top
            if not self.grid:
                bounds = draw.textbbox((right, speed_top), speed_text, font=self.speed_font, anchor="rt")
                draw.rounded_rectangle((right - self.digit_pitch * len(speed_text) - 10, bounds[1] - 10,
                                        right + 12, bounds[3] + 10), radius=7, fill=(0, 0, 0, 185))
            for i, digit in enumerate(reversed(speed_text)):
                draw.text((right - i * self.digit_pitch, speed_top), digit, font=self.speed_font,
                          anchor="rt", fill="white")
            units_top = 680 if self.grid else speed_top + self.speed_font.size + 12
            self.text(image, "KM/H", right, units_top, self.units_font, "rt")
        if self.settings["clock"]:
            stamp = datetime.fromtimestamp(second, zone)
            self.text(image, stamp.strftime("%H:%M:%S"), left, HEIGHT - self.margin - self.time_font.size - self.date_font.size - 24, self.time_font)
            self.text(image, stamp.strftime("%Y-%m-%d"), left, HEIGHT - self.margin - self.date_font.size, self.date_font)
        if self.settings["logo"]:
            image.alpha_composite(self.logo, (right - self.logo.width, HEIGHT - self.margin - self.logo.height))
        output = BytesIO()
        if self.grid:
            image = image.convert("RGB")
        image.save(output, format="PNG", compress_level=1)
        return output.getvalue()


def main():
    data = json.loads(Path(sys.argv[1]).read_text())
    overlay = Overlay(data["settings"])
    zone = ZoneInfo(data["timezone"])
    zones = data.get("timezones", [])
    zone_times = [time for time, _ in zones]
    timeline = data["locations"]
    timestamps = [time for time, _ in timeline]
    previous = None
    for wall_ns, speed in data["frames"]:
        index = bisect_right(timestamps, wall_ns) - 1
        road = timeline[index][1] if index >= 0 and wall_ns - timestamps[index] <= 1600000000 else None
        zone_index = bisect_right(zone_times, wall_ns) - 1
        current_zone = ZoneInfo(zones[zone_index][1]) if zone_index >= 0 else zone
        state = (wall_ns // 1000000000, speed, road, current_zone)
        if previous != state:
            frame = overlay.frame(*state)
            previous = state
        sys.stdout.buffer.write(frame)


if __name__ == "__main__":
    main()
