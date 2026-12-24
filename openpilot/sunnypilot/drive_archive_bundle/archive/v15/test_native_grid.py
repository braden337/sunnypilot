"""On-device synthetic check of grid positions and missing-frame alignment."""
from contextlib import ExitStack
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile

from hardware import CODEC
from power import performance_lease

W,H=1928,1208
LUMA=W*H
OUT_W,OUT_H=2*W,2*H
OUT_LUMA=OUT_W*OUT_H


def camera(handle,values,u,v):
    for value in values:
        handle.write(bytes([value])*LUMA)
        handle.write(bytes([u,v])*(LUMA//4))
    handle.seek(0)


def main():
    with performance_lease(), ExitStack() as stack:
        directory=Path(stack.enter_context(TemporaryDirectory(prefix="grid-timing-")))
        files=[stack.enter_context(TemporaryFile()) for _ in range(4)]
        # Camera 0 has one leading black frame, one internal missing frame,
        # and one trailing repeated frame. Camera 2 has one trailing repeat.
        camera(files[0],[50,90,130],96,160)
        camera(files[1],[30,50,70,90,110,130],160,96)
        camera(files[2],[210,190,170,150,130],128,128)
        for value in [20,40,60,80,100,120]:
            files[3].write(bytes([value])*LUMA)
        files[3].seek(0)
        fds=[f.fileno() for f in files]
        plan=directory/"plan.txt"
        # Arbitrary layout exercises positions different from the default.
        plan.write_text(f"6\nc {fds[2]} 5 0 1 0\np {fds[3]}\nc {fds[0]} 3 1 1 1 1 1\nc {fds[1]} 6 0 0 0\n")
        encoded=directory/"test.h264"
        with encoded.open("wb") as out:
            subprocess.run([str(CODEC),"grid","9842000",str(plan),str(directory/"progress.txt")],
                           pass_fds=tuple(fds),stdout=out,check=True,timeout=30)
        decode=subprocess.Popen(["ffmpeg","-v","error","-i",str(encoded),"-pix_fmt","yuv420p",
                                 "-f","rawvideo","pipe:1"],stdout=subprocess.PIPE)
        expected=[
            [210,20,16,30],
            [190,40,50,50],
            [170,60,50,70],
            [150,80,90,90],
            [130,100,130,110],
            [130,120,130,130],
        ]
        try:
            for index,values in enumerate(expected):
                frame=decode.stdout.read(OUT_LUMA*3//2)
                assert len(frame)==OUT_LUMA*3//2,f"Missing frame {index}"
                actual=[frame[(H//2+(q//2)*H)*OUT_W+W//2+(q%2)*W] for q in range(4)]
                assert all(abs(a-b)<=3 for a,b in zip(actual,values)),(index,actual,values)
                # Verify chroma in the center of the bottom-right camera.
                chroma_index=(H//2+H//4)*(OUT_W//2)+W//2+W//4
                u=frame[OUT_LUMA+chroma_index]
                v=frame[OUT_LUMA+OUT_LUMA//4+chroma_index]
                assert abs(u-160)<=3 and abs(v-96)<=3,(u,v)
            assert not decode.stdout.read(1),"Unexpected extra frame"
            assert decode.wait(timeout=10)==0
        finally:
            if decode.poll() is None:
                decode.kill()
                decode.wait()
        print("Verified native quadrant order, YUV colors, leading black, internal hold and trailing hold across six frames.")


if __name__=="__main__":
    main()
