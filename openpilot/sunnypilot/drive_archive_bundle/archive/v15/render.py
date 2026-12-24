"""Render the grid's monochrome panel as raw gray frames with cached artwork."""
from bisect import bisect_right
from datetime import datetime
from functools import lru_cache
import importlib.util
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageChops

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("archive_overlay", HERE.parent/"v12"/"render.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)

WIDTH, HEIGHT = base.WIDTH, base.HEIGHT
LIMITED = bytes((219*value+127)//255+16 for value in range(256))


def artwork(draw):
    """Cache only the bounding rectangle of a monochrome element."""
    image = Image.new("L", (WIDTH, HEIGHT))
    draw(ImageDraw.Draw(image))
    bounds = image.getbbox()
    return None if bounds is None else (bounds[:2], image.crop(bounds))


def paste(panel, piece):
    if piece is not None:
        (x, y), image = piece
        bounds = (x, y, x+image.width, y+image.height)
        panel.paste(ImageChops.lighter(panel.crop(bounds), image), (x, y))


class GridPanel(base.Overlay):
    def __init__(self, settings):
        super().__init__(settings)
        self.right = WIDTH-self.margin
        self.mark = Image.new("L", self.logo.size)
        self.mark.paste(self.logo.convert("L"), mask=self.logo.getchannel("A"))

    @lru_cache(maxsize=16)
    def street(self, road):
        if not road or not self.settings["street"]:
            return None
        name, direction = road
        face = self.street_font
        if face.getlength(name)>840:
            face = base.font(max(18,round(face.size*840/face.getlength(name))))
        def draw(d):
            d.text((self.margin,self.margin),name,font=face,anchor="lt",fill=255)
            d.text((self.margin,self.margin+face.size+22),direction,font=self.direction_font,anchor="lt",fill=255)
        return artwork(draw)

    @lru_cache(maxsize=16)
    def speed(self, value):
        if value is None or not self.settings["speed"]:
            return None
        def draw(d):
            for i,digit in enumerate(reversed(str(value))):
                d.text((self.right-i*self.digit_pitch,218),digit,font=self.speed_font,anchor="rt",fill=255)
            d.text((self.right,680),"KM/H",font=self.units_font,anchor="rt",fill=255)
        return artwork(draw)

    @lru_cache(maxsize=4)
    def date(self, value):
        return artwork(lambda d:d.text((self.margin,HEIGHT-self.margin-self.date_font.size),value,
                                       font=self.date_font,anchor="lt",fill=255))

    def frame(self,second,speed,road,zone):
        panel=Image.new("L",(WIDTH,HEIGHT))
        paste(panel,self.street(tuple(road) if road else None))
        paste(panel,self.speed(speed))
        if self.settings["clock"]:
            stamp=datetime.fromtimestamp(second,zone)
            ImageDraw.Draw(panel).text((self.margin,HEIGHT-self.margin-self.time_font.size-self.date_font.size-24),
                                        stamp.strftime("%H:%M:%S"),font=self.time_font,anchor="lt",fill=255)
            paste(panel,self.date(stamp.strftime("%Y-%m-%d")))
        if self.settings["logo"]:
            panel.paste(self.mark,(self.right-self.mark.width,HEIGHT-self.margin-self.mark.height))
        return panel.tobytes()


def main():
    data=json.loads(Path(sys.argv[1]).read_text())
    panel=GridPanel(data["settings"])
    zone=ZoneInfo(data["timezone"])
    zones=data.get("timezones",[])
    zone_times=[stamp for stamp,_ in zones]
    locations=data["locations"]
    location_times=[stamp for stamp,_ in locations]
    previous=None
    for wall_ns,speed in data["frames"]:
        i=bisect_right(location_times,wall_ns)-1
        road=locations[i][1] if i>=0 and wall_ns-location_times[i]<=1600000000 else None
        z=bisect_right(zone_times,wall_ns)-1
        current_zone=ZoneInfo(zones[z][1]) if z>=0 else zone
        state=(wall_ns//1000000000,speed,road,current_zone)
        if state!=previous:
            frame=panel.frame(*state)
            if "--limited" in sys.argv[2:]:
                frame=frame.translate(LIMITED)
            previous=state
        sys.stdout.buffer.write(frame)


if __name__=="__main__":
    main()
