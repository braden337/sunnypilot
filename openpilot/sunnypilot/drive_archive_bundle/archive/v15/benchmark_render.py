"""Compare on-device compositor throughput without any YouTube transfer."""
import argparse
from copy import deepcopy
import importlib.util
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time

spec=importlib.util.spec_from_file_location("comma_v15",Path(__file__).with_name("server.py"))
server=importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
import fragments
from power import performance_lease
from store import Store


def report(stage,message,**kwargs):
    if stage!="rendering":
        print(stage,message,flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("route")
    parser.add_argument("--first",type=int,default=0)
    parser.add_argument("--last",type=int,default=2)
    parser.add_argument("--mode",choices=["both","ffmpeg","native"],default="both")
    args=parser.parse_args()
    server.configure()
    store=Store(server.ROOT/"state")
    catalog=server.LocalCatalog("comma@127.0.0.1",server.ROOT/"state",store)
    catalog.scan()
    route=next(r for r in catalog.rows() if r["id"]==args.route)
    leg=deepcopy(route)
    leg["ranges"]=[[args.first,args.last]]
    leg["duration_seconds"]=60*(args.last-args.first+1)
    settings=dict(store.get("settings"),layout="grid",audio=True,street=True)
    trip={"id":"render-test","start":leg["start"],"legs":[leg]}
    with TemporaryDirectory(prefix="v15-render-benchmark-",dir=server.ROOT/"state") as tmp:
        directory=Path(tmp)
        start=time.monotonic()
        data=fragments.prepare_job(trip,settings,catalog.host,directory,report)
        print(f"Preflight and audio: {time.monotonic()-start:.3f}s",flush=True)
        for mode in ("ffmpeg","native") if args.mode=="both" else (args.mode,):
            if mode=="ffmpeg":
                os.environ["COMMA_FFMPEG_GRID"]="1"
            else:
                os.environ.pop("COMMA_FFMPEG_GRID",None)
            state={}
            elapsed=0
            total=0
            output=directory/f"{mode}.mp4"
            with output.open("wb") as handle:
                for i in range(len(data["segments"])):
                    start=time.monotonic()
                    combined,frames,packets=fragments.encode_checkpoint(data,i,catalog.host,directory,report)
                    payload,state=fragments.assemble(combined,state,frames,packets)
                    handle.write(payload)
                    combined.unlink()
                    seconds=time.monotonic()-start
                    elapsed+=seconds
                    total+=frames
                    print(f"{mode} segment {data['segments'][i]['segment']}: {frames} frames, {seconds:.3f}s, {frames/20/seconds:.3f}x",flush=True)
            print(f"{mode} total: {total} frames, {elapsed:.3f}s, {total/20/elapsed:.3f}x",flush=True)
            subprocess.run(["ffprobe","-v","error","-count_packets","-show_entries",
                            "stream=codec_name,width,height,duration,nb_read_packets","-of","compact",str(output)],check=True)


if __name__=="__main__":
    with performance_lease():
        main()
