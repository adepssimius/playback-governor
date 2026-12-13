# playback-governor

Hold back background work while a media server is playing.

When someone starts a film in Emby or Jellyfin, playback-governor stops the
things that compete with it for the disks: torrent seeding, Usenet downloads,
Ceph scrubs. When playback ends, it puts everything back the way it was.

It is one small process with one config file. It runs in Docker or Kubernetes.

## Why

On a home server, the media library usually shares its disks with the tools
that fill it. A stream needs little bandwidth, but it needs its reads to
arrive on time. Seeding and scrubbing read from the same spinning disks in
bursts, and a burst at the wrong moment is a frozen picture.

Speed limits do not fix this, because the problem is disk access, not
bandwidth. Stopping the background work for the length of the film does.

## How it works

Every 20 seconds the governor asks each media server which sessions are
playing. A session counts while it plays and is not paused.

- **While a session plays,** each action is engaged. The action is applied
  again on every poll, so work that appears during the film is held back too.
- **When nothing has played for 3 minutes,** each action is released. The
  delay covers an episode change or a seek.
- **Each action remembers what it changed,** and changes nothing else back.
  A torrent that you stopped yourself stays stopped. A queue that you paused
  yourself stays paused.
- **That memory is saved before the change is made.** If the governor
  restarts during a film, it reads the saved state and finishes the job.

## Actions

| Type | What it does while media plays | Needs |
|---|---|---|
| `qbittorrent` | Stops finished torrents (seeding). Downloads keep running. With `scope: all`, stops every torrent. | qBittorrent 4 or 5 |
| `sabnzbd` | Pauses the download queue. | An API key |
| `ceph-scrub` | Sets `noscrub` and `nodeep-scrub`, within safety limits. | A `ceph-vNN` image |

### qbittorrent

- Only torrents that are running are stopped. The governor saves their IDs,
  and starts exactly those again.
- The force-started state is put back after the start.
- A download that finishes during playback is stopped on the next poll.
- qBittorrent 5 renamed "pause" to "stop". The governor reads the API version
  and uses the right call.
- Authentication: give `username` and `password_file`, or leave both out if
  qBittorrent bypasses authentication for the governor's address
  (*Options → Web UI → Bypass authentication for clients in whitelisted IP
  subnets*).

Limits:

- If the governor stopped a torrent and you then stop it by hand during
  playback, it starts again at the end. The API gives no way to tell your
  stop from the governor's.
- If you start a torrent by hand during playback, it is stopped again on the
  next poll.
- Trackers see the torrents as inactive during playback.

### sabnzbd

- If the queue is already paused when playback starts, the governor leaves it
  alone and does not resume it.
- The API key is never written to the log.

### ceph-scrub

A scrub that never runs trades a problem you can see (a freeze) for one you
cannot (bit rot that nobody detected). So this action refuses to pause, and
lifts a pause that is active, when one of its guards trips:

- **`max_deep_scrub_age_days`** (45): a placement group has gone longer than
  this without a deep scrub.
- **`max_backlog_fraction`** (0.25): more than this share of placement groups
  is past `osd_deep_scrub_interval`.
- **`daily_cap_seconds`** (21600): scrubs have been paused for this long
  today (UTC).

If the governor cannot read the backlog, the guard counts as tripped.

- Flags that someone else set are never cleared.
- This is the one action that releases at shutdown. A governor that is gone
  must not leave scrubs off.
- Set `min_bitrate_mbps` so that only streams heavy enough to be hurt by a
  scrub trigger the pause. A low-bitrate stream usually plays through one.
- Set `max_deep_scrub_age_days` above your cluster's current worst case. If
  it is below, the guard is always tripped and the action never engages.
  The heartbeat log line shows the current oldest age.

## Install

There are two images. Both are built for `amd64` and `arm64`.

| Image | Use it for |
|---|---|
| `ghcr.io/adepssimius/playback-governor:latest` | Everything except `ceph-scrub`. Small. |
| `ghcr.io/adepssimius/playback-governor:ceph-v19` | `ceph-scrub`. Contains the `ceph` command from Ceph 19 (Squid). |

Releases are also tagged by version: `0.1.0` and `0.1.0-ceph-v19`.

The second image exists only because the scrub action runs the `ceph`
command, and that command must match the cluster's release. It is built on
`quay.io/ceph/ceph:v19`, which makes it large. The tag names the Ceph
release it contains. Both images hold the same governor code.

To build it for another release:

```
docker build -f Dockerfile.ceph --build-arg CEPH_VERSION=v18 -t playback-governor:ceph-v18 .
```

### Docker Compose

1. Copy [`config.example.yaml`](config.example.yaml) to `config.yaml` and
   edit it.
2. Put each API key in its own file.
3. Start it with [`examples/docker-compose.yaml`](examples/docker-compose.yaml).

### Kubernetes

- Without Ceph: [`examples/kubernetes.yaml`](examples/kubernetes.yaml).
- With Rook Ceph and the scrub action:
  [`examples/kubernetes-rook-ceph.yaml`](examples/kubernetes-rook-ceph.yaml).

Run one replica only. Two governors would each keep their own list.

### Check a config file

```
docker run --rm -v ./config.yaml:/etc/playback-governor/config.yaml:ro \
  ghcr.io/adepssimius/playback-governor:latest --check
```

## Configuration

[`config.example.yaml`](config.example.yaml) shows every key with a comment.
The short version:

```yaml
state:
  type: file
  path: /state/state.json

sources:
  - name: main
    type: emby                 # or jellyfin
    url: http://emby:8096
    api_key_file: /run/secrets/emby-api-key

actions:
  - name: seeding
    type: qbittorrent
    url: http://qbittorrent:8080
```

**Secrets** (`api_key`, `password`) can be given three ways: `api_key_file`
(a path), `api_key_env` (the name of an environment variable), or `api_key`
(the value itself). Prefer the file.

**Thresholds.** Every action accepts `min_bitrate_mbps`. With the default of
0, any playing session triggers it. With 8, only a session whose *source
file* is 8 Mb/s or more does. The source bitrate is used because the disk
serves the source file even when the server transcodes it.

**State.** `file` needs a volume that outlives the container.
`ceph-config-key` keeps the state in the Ceph cluster and needs no volume.
`memory` forgets everything at a restart; use it only to try things out.

The API key for Emby or Jellyfin comes from *Dashboard → API Keys*.

## What happens when something fails

- **A media server cannot be reached:** it counts as "nothing playing". After
  the grace period, the actions release.
- **A downloader cannot be reached:** a warning is logged, the error counter
  goes up, and the governor tries again on the next poll. The other actions
  are not affected.
- **A release fails:** the saved list is kept, and the release is tried again
  on every poll until it works.
- **The governor is stopped during a film:** torrents and queues stay as they
  are, and the next run picks them up. Scrubs are turned back on.
- **The governor is removed during a film:** torrents and queues it stopped
  stay stopped. Remove it while nothing is playing.

## Metrics

Prometheus metrics are served on `:9090/metrics`.

| Metric | Meaning |
|---|---|
| `playback_governor_source_up{source}` | 1 if the last query worked |
| `playback_governor_sessions{source,play_method}` | Sessions playing now |
| `playback_governor_stream_bitrate_bits{source}` | Sum of source bitrates |
| `playback_governor_action_engaged{action}` | 1 while the action holds work back |
| `playback_governor_action_qualifying_sessions{action}` | Sessions over the action's threshold |
| `playback_governor_action_guard_tripped{action}` | 1 while a guard refuses the action |
| `playback_governor_action_errors_total{action}` | Failed calls |
| `playback_governor_qbittorrent_stopped_torrents{action}` | Torrents the governor stopped |
| `playback_governor_ceph_scrub_suppressed_seconds_today{action}` | Pause time used today |
| `playback_governor_ceph_scrub_oldest_deep_scrub_age_days{action}` | Oldest deep scrub; -1 if unknown |
| `playback_governor_ceph_scrub_deep_scrub_backlog_fraction{action}` | Share of PGs past the interval |

`/healthz` answers 200 while the process runs.

## What has been tested

- **Automated tests** run every action against fake services, on Python 3.9
  and 3.13. They cover a restart during playback, failed calls, and the
  cases where the user had already stopped or paused something.
- **Against real services:** the session query on Emby 4.9; the stop, start
  and force-start calls on qBittorrent 5.0; the flag and backlog reads on
  Ceph 19 (Squid). The scrub pause logic ran in production in an earlier
  form before it became this project.
- **Against fakes only, so far:** Jellyfin, SABnzbd and qBittorrent 4. If one
  of them does not work for you, please open an issue.

## Development

```
pip install -e .
python -m unittest discover -s tests -t . -v
```

To add an action, write a class in `playback_governor/actions/` that follows
[`base.py`](playback_governor/actions/base.py), and add it to
`actions/__init__.py`. The rule that matters: save what you are about to
change before you change it.

## License

[MIT](LICENSE)
