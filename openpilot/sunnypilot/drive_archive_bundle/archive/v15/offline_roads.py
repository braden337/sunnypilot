"""Read sunnypilot mapd v1.12 offline tiles without modifying their contents."""
from functools import lru_cache
import math
from pathlib import Path

import capnp
import geography

ROOT = Path("/data/media/0/osm/offline")
SCHEMA = capnp.load(str(Path(__file__).with_name("mapd.capnp")))
OnlineRoadTiles = geography.RoadTiles


def mapd_path(lat_index, lon_index):
    lat, lon = lat_index / 4, lon_index / 4
    return ROOT / str(math.floor(lat / 2) * 2) / str(math.floor(lon / 2) * 2) / (
        f"{lat:.6f}_{lon:.6f}_{lat+0.25:.6f}_{lon+0.25:.6f}")


@lru_cache(maxsize=3)
def load_tile(path, modified):
    # A tile contains ways with geographic bounds, names, route references
    # and ordered geographic nodes (mapd v1.12, offline.capnp).
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("Offline map tile exceeds the memory limit.")
    return SCHEMA.Offline.from_bytes_packed(path.read_bytes(),traversal_limit_in_words=64*1024*1024)


class OfflineRoadTiles(OnlineRoadTiles):
    def fetch(self, x, y):
        if not ROOT.is_dir():
            return super().fetch(x,y)
        left, top = geography.degree_point(x,y)
        right, bottom = geography.degree_point(x+1,y+1)
        # Include street geometry just outside the tile, as the online
        # provider does, so GPS points close to a boundary still match.
        margin = 0.001
        left, right, bottom, top = left-margin,right+margin,bottom-margin,top+margin
        paths = [mapd_path(a,b) for a in range(math.floor(bottom*4),math.floor(top*4)+1)
                 for b in range(math.floor(left*4),math.floor(right*4)+1)]
        if not all(path.is_file() for path in paths):
            return super().fetch(x,y)
        roads = []
        try:
            for path in paths:
                tile=load_tile(path,path.stat().st_mtime_ns)
                for way in tile.ways:
                    if way.maxLon < left or way.minLon > right or way.maxLat < bottom or way.minLat > top:
                        continue
                    name=str(way.name or way.ref).strip()
                    if not name:
                        continue
                    points=[(node.longitude,node.latitude) for node in way.nodes]
                    if len(points)>1:
                        roads.append((name,points))
            return roads
        except (OSError,ValueError,capnp.KjException):
            return super().fetch(x,y)
