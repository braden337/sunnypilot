# Bench Podcast

Open `http://COMMA_IP:8791/` on the same private LAN as the 3X. Submit
a single YouTube URL for spoken-word audio you are authorized to download and
serve. The **RSS feed** link is the subscription URL. The feed and episode MP3s
are available whenever the service is running. Clients need to be able to
reach the device over the local network. New episodes use a low-bitrate audio
source and are converted to 48 kbps mono MP3 at 24 kHz.

Podcast runs as `comma-podcast.service` in its own systemd slice. The sunnypilot
manager starts the small supervisor offroad. The supervisor only permits the
web server and worker to run when ignition is off, input is 4.5–5.5 V, and Wi-Fi
is unmetered. Podcast settings, queue and finished files are under
`/data/comma-podcast`, separate from Archive.

The worker installs its pinned tools on the first submitted episode. It
handles one job at a time and recovers a job interrupted by shutdown, starting
that episode again. Re-submit a failed URL to retry. Episodes have no duration or per-download size limit. The queue is limited to
32 jobs and the finished library to 2 GiB. Conversions stop if available device
storage falls below the free-space reserve.
Diagnostics are available in `journalctl -u comma-podcast.service`. Avoid
forwarding port 8791 to the internet. The UI and feed use LAN HTTP.

The episode list refreshes in place and shows the current stage, elapsed time,
and download progress when YouTube reports a size. **Remove** deletes one
episode or queued job. **Reset feed** under Podcast settings removes all
episodes, queued jobs, and MP3s while retaining the feed title and URL.
Wait for an active conversion to finish before removing it or resetting.
