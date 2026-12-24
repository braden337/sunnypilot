"""Exercise real hardware with a throttled local resumable upload simulator."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

spec=importlib.util.spec_from_file_location("comma_v15",Path(__file__).with_name("server.py"))
server=importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)

import parallel_upload
from power import performance_lease
from store import Store
from test_parallel_upload import Response, VIDEO


class LocalEndpoint:
    def __init__(self,path):
        self.path=path
        self.count=0
        self.transfer_seconds=0.0

    def put(self,url,headers,data,**kwargs):
        content=headers["Content-Range"]
        if content.startswith("bytes */"):
            return Response(308,self.count)
        offset=int(content.split()[1].split("-")[0])
        assert offset==self.count
        start=time.monotonic()
        with self.path.open("ab") as out:
            out.write(data)
        # Simulate a roughly 40 Mbps connection independently of the encoder.
        time.sleep(len(data)/5_000_000)
        self.transfer_seconds+=time.monotonic()-start
        self.count+=len(data)
        if content.endswith("/*"):
            return Response(308,self.count)
        return Response(200,video=VIDEO)


def main():
    server.configure()
    store=Store(server.ROOT/"state")
    catalog=server.LocalCatalog("comma@127.0.0.1",server.ROOT/"state",store)
    catalog.scan()
    route=next(r for r in catalog.rows() if r["id"]==sys.argv[1])
    leg=deepcopy(route)
    leg["ranges"]=[[0,1]]
    leg["duration_seconds"]=120
    settings=dict(store.get("settings"),layout="grid",audio=True,street=True)
    trip={"id":"parallel-local-test","start":leg["start"],"legs":[leg]}
    observed=False
    def report(stage,message,**kwargs):
        nonlocal observed
        observed=observed or "uploading previous segment" in message or "rendering next segment" in message
        print(stage,message,flush=True)
    with TemporaryDirectory(prefix="v15-parallel-check-",dir=server.ROOT/"state") as temporary:
        directory=Path(temporary)
        output=directory/"received.mp4"
        endpoint=LocalEndpoint(output)
        start=time.monotonic()
        with patch.object(parallel_upload,"open_session",return_value="local"),patch.object(parallel_upload,"upload_metadata",return_value={}):
            result=parallel_upload.recover_upload(endpoint,trip,settings,catalog.host,directory,"test",report,lambda:False)
        assert result==VIDEO
        assert observed,"No reported overlapping render/upload"
        print(f"Parallel simulation elapsed {time.monotonic()-start:.2f}s, transfer {endpoint.transfer_seconds:.2f}s, {endpoint.count} bytes",flush=True)
        subprocess.run(["ffprobe","-v","error","-count_packets","-show_entries",
                        "stream=codec_name,width,height,duration,nb_read_packets","-of","compact",str(output)],check=True)


if __name__=="__main__":
    with performance_lease():
        main()
