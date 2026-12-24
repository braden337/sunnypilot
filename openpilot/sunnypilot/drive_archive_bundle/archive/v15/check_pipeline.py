"""Render two real archive checkpoints and validate the assembled MP4 without uploading."""
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import importlib.util
spec=importlib.util.spec_from_file_location("comma_v15",Path(__file__).with_name("server.py"))
server=importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
configure,LocalCatalog,ROOT=server.configure,server.LocalCatalog,server.ROOT
import fragments
from power import performance_lease
from store import Store


def report(stage, message, **kwargs):
    print(stage, message, flush=True)


def main():
    configure()
    store=Store(ROOT/"state")
    catalog=LocalCatalog("comma@127.0.0.1",ROOT/"state",store)
    catalog.scan()
    route=next(r for r in catalog.rows() if r["id"]==sys.argv[1])
    leg=deepcopy(route)
    leg["ranges"]=[[0,1]]
    leg["duration_seconds"]=120
    settings=dict(store.get("settings"),layout="grid",audio=True,street=False)
    trip={"id":"local-test","start":leg["start"],"legs":[leg]}
    with TemporaryDirectory(prefix="v15-check-",dir=ROOT/"state") as temporary:
        directory=Path(temporary)
        data=fragments.prepare_job(trip,settings,catalog.host,directory,report)
        state={}
        output=directory/"joined.mp4"
        with output.open("wb") as handle:
            for i in range(2):
                combined,frames,packets=fragments.encode_checkpoint(data,i,catalog.host,directory,report)
                payload,state=fragments.assemble(combined,state,frames,packets)
                handle.write(payload)
                print(f"Verified checkpoint {i+1}: {frames} frames, {packets} audio packets",flush=True)
        subprocess.run(["ffprobe","-v","error","-count_packets","-show_entries",
                        "stream=codec_name,width,height,duration,nb_read_packets","-of","compact",str(output)],check=True)


if __name__=="__main__":
    with performance_lease():
        main()
