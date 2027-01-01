# V15 Drive Archive on comma 3X

The sunnypilot branch ships the native Drive Archive panel, SvelteKit web
app, Python server, upload recovery, and Qualcomm codec adapter. It reads
original recordings from `/data/media/0/realdata/`.

## First start

With the 3X offroad, on a 5 V supply, and on unmetered Wi-Fi, open
the web **YouTube** page using the setup QR in the native **Archive** panel.
Select **Import OAuth client** and choose your Google **TVs and Limited Input
devices** OAuth client JSON. Use a trusted local network because the archive
page uses HTTP. The import stores only the client ID and secret in the
device's owner-only `state/device-client.json`. The JSON contains no
reliable client type marker. Google verifies device-flow compatibility
when the native panel requests the sign-in code. After importing, open
**Archive → YouTube → Connect** on the 3X. Enable **Automatic YouTube
Archival** after connecting. The web UI is available for setup even when
uploads are disabled. The app uses the 3X's measured input voltage (4.5–5.5 V)
to allow the integrated archive service to run. If the voltage is outside
that range or the reading is unavailable, the service stays stopped.
Pending jobs resume from their saved checkpoints the next time the
power and network conditions are met.
On first start it downloads a checksum-verified ARM64 FFmpeg build and
installs the pinned direct Python dependencies if needed. It builds the
codec adapter against the AGNOS FFmpeg libraries. Allow a few minutes for
initial setup. Subsequent starts reuse the installed tools.

Open `http://COMMA_IP:8790/` from a device on your network to configure Home,
video options, and automatic queueing. Inspect first-start logs on the 3X
with `journalctl -u comma-archive.service`.

## State and updates

The app launches from the sunnypilot checkout. Runtime binaries and Python
dependencies are cached under `/data/comma-archive`. SQLite, OAuth,
checkpoints, and map cache are kept in `/data/comma-archive/state`.
The database retains the filename `archive-v12.sqlite3` for schema
compatibility. The native enable switch uses an owner-only marker in that
state directory, so the tizi prebuilt Params library needs no rebuild.

Before a factory reset, make a consistent SQLite snapshot and save the
OAuth files separately on your computer. Restore them before enabling the
archive. Existing uploads and saved places come back with SQLite. Renders
in progress also need their checkpoint files and original recordings.

Frontend changes are built inside `frontend` with `npm ci`, `npm run check`,
and `npm run build`. Include the resulting static build in the branch so the
3X can serve it without Node. The bundled Winnipeg neighbourhood data is from
the [City of Winnipeg](https://data.winnipeg.ca/dataset/Neighbourhoods/8k6x-xxsy)
under the Open Government Licence – Winnipeg. Orbitron is supplied with its
SIL Open Font License.

## Offline maps

V15 reads sunnypilot mapd v1.12 packed Cap'n Proto tiles in
`/data/media/0/osm/offline/` and falls back to the inherited cached/online
road provider for missing or unreadable tiles. It preserves the existing
bearing and distance-based road matcher and three-fix confirmation.
The original map files are read-only from the archive's perspective.
The public mapd schema and MIT license are included. See
[mapd v1.12.0](https://github.com/pfeiferj/mapd/tree/v1.12.0).

## Validation

Two real 60-second checkpoints from route 00000000--e99b8106cd were encoded
using the three Qualcomm HEVC decoders and the full-size H.264 encoder; the
assembled fragment stream had 2400 H.264 packets at 3856 × 2416, 120.000 seconds,
and 1875 AAC packets also spanning 120.000 seconds. The existing ten grouped
trip and recovery tests passed on-device. Authorization and channel identity
were verified using a read-only API call. Actual YouTube upload testing is
left to the user; automatic archival starts disabled on the migrated copy.

### AGNOS service memory limit

AGNOS defaults ordinary services to 128 MiB and `system.slice` to 512 MiB.
The first live V15 upload hit the 128 MiB cap during log extraction and its
metadata subprocess was killed by the kernel. The runtime supervisor installs
an isolated `archive.slice` with a 1536 MiB ceiling and a service-specific
override of the AGNOS background memory limit. It still stops the entire
archive cgroup on the onroad transition. Restarting the service recovers the
original SQLite job and its durable fragments rather than enqueueing a new
upload.

### Offroad processing optimization

During each archive job V15 acquires an exclusive CPU lease. On a dark-screen,
offroad and disengaged comma it detects sunnypilot's ondemand power-saving
policy and enables the four offline CPU cores if temperatures permit. The
lease restores the cores it enabled when processing finishes with the screen
dark. On an onroad transition it leaves CPU policy to sunnypilot. A systemd
stop hook restores an abandoned lease. The archive does not adjust CPU clock
limits, governors or thermal protection, and it does not repeatedly force
cores online after a thermal or kernel hotplug event.

Grid telemetry now uses a raw monochrome panel with a bounded cache of street,
speed and date artwork. The existing single-camera transparent overlay retains
the prior PNG path. In a 120-changing-panel device test, original PNG rendering
took 13.909 seconds and the optimized panel took 0.673 seconds (20.68×). Four
test panels were pixel-identical before YUV conversion; the converted panel
differed by at most one 8-bit sample value. A two-segment 3856 × 2416 hardware
checkpoint test verified 2400 H.264 packets and 1875 AAC packets over 120 seconds.
The CPU state was 0–3 before, 0–7 during, and 0–3 after the test.

### Concurrent checkpoint rendering and transfer

V15 now renders one next segment concurrently with transfer of the previous
durable upload buffer. The upload worker is the sole owner of the SQLite
checkpoint, acknowledged byte offset and outgoing buffer. The render worker
writes a separate validated stage and durable descriptor, with the previous
MP4 timing state, byte length and SHA-256. It cannot overwrite outgoing bytes.
When only a sub-chunk tail of outgoing data remains, the stage is appended
atomically and promoted. Only one extra segment may be rendered ahead, so a
network outage cannot cause an unbounded queue of video files. The bounded
fragment limit remains 256 MiB per encoded segment, plus normal muxing scratch
and the existing continuous AAC track.

If a request loses its acknowledgement, recovery reconciles the server byte
offset and reuses the next staged segment. A crash during rendering discards
only incomplete stage artifacts. A completed stage with an invalid checksum is
regenerated before sending. A lost final response is reconciled against the
same private upload session.

Four deterministic device unit tests passed (concurrent rendering and upload,
lost acknowledgement and staged reuse, invalid staged payload regeneration,
lost final response). A real 120-second 3856 × 2416 two-segment run against a
throttled local upload simulator completed in 108.98 s, including 29.90 s of
simulated transfer time at approximately 40 Mbps; the final output contained
2,400 H.264 video packets and 1,875 AAC packets with matching 120.000 s durations.
The final live YouTube benchmark remains user initiated.

### Direct native grid composition

The full-resolution grid now uses the Qualcomm adapter's native NV12
compositor by default. Each decoded camera retains its recorded NV12 format,
and its Y and interleaved UV rows are copied directly into the appropriate
quadrant of a single 3856 × 2416 encoder input buffer. The grayscale
telemetry panel is converted to limited-range luma using the same verified
mapping as the previous FFmpeg filter; chroma is neutral. The adapter
preserves saved quadrant order and inserts black leading frames, duplicates
verified missing frames and holds the final frame as required by recorded
camera alignment. FFmpeg remains in the single-camera overlay and MP4 muxing
paths. Set `COMMA_FFMPEG_GRID=1` for the prior grid compositor in diagnostic
runs.

Render-only comparison of segments 0–2 of route 00000000--e99b8106cd,
using the same full-resolution grid, street telemetry, audio, offroad CPU
lease, AGNOS archive slice and nice value. FFmpeg: 218.546 s for 180 s
(0.824×). Native compositor: 129.968 s for 180 s (1.385×). Both produced
3,600 video packets at 3856 × 2416 and 2,813 AAC packets. A separate six-frame
synthetic test verified the grid's arbitrary quadrant order, luma/chroma,
leading black frame and internal and trailing frame holds. The benchmark
requires no YouTube upload.

### SvelteKit server preview

Use Node.js 22.13 or later for the built-in SQLite module. From `frontend/`,
run `npm ci` and `npm run build:server`. Start the preview
with a disposable state directory:

```sh
preview_state=$(mktemp -d)
HOST=127.0.0.1 PORT=8792 ORIGIN=http://127.0.0.1:8792 \
  COMMA_ARCHIVE_ROOT="$preview_state" node build-node/index.js
```

The preview serves the existing pages and accepts OAuth client JSON at
`POST /api/youtube/device-client`. The file format and location relative to
the state root match the native 3X sign-in flow.

`GET /api/trip-map/<trip-id>` reads a saved map from the existing v12 SQLite
format. Point `COMMA_ARCHIVE_ROOT` at a development copy of the archive state
to test saved maps. The preview reads saved history and cached GPS. Live
discovery, GPS backfill, and the upload queue still use the deployed Python
server. Use the normal static build and launcher for production archival.

To exercise the complete HTTP interface on a 3X, stage a Linux ARM64 Node.js
runtime and the server build, then start the service with
`COMMA_ARCHIVE_SERVER=sveltekit`. The SvelteKit server starts the local worker
automatically. The worker uses stdin and stdout for requests, takes the existing
SQLite state lock, and retains the existing drive discovery and upload recovery
logic. The opt-in server and the legacy server cannot share the same live state
directory. The normal managed launcher still selects the Python server.
