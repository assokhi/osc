#import "template.typ": *
#show: doc.with(title: "Networking", number: "04", owner: "Network engineer")

= Traffic map

#table(
  columns: (auto, 1fr, 1fr),
  [Flow], [Protocol], [Notes],
  [tdl → Telegram], [MTProto over TCP to Telegram data centers], [Encrypted in transit. Outbound only. tdl picks the data center.],
  [mpv → tdl serve], [HTTP on `127.0.0.1:8765`, *only while playing*], [Local loopback only in practice. tdl binds all interfaces, so a firewall rule *blocks inbound connections to tdl.exe* from the network (doc 05). Loopback traffic isn't affected by that rule.],
  [Inbound from the network], [*None allowed*], [`osc doctor` refuses playback if the block rule is missing.],
)

= Upload budget

Each byte is uploaded *once*: there's no mirror and no deep-verify download.

```
hours = GB * 8 / upload_Mbps / 3.6
docs:   10 GB at 20 Mbps up  ->  ~1.1 h   (one-time)
movie:   2 GB at 20 Mbps up  ->  ~13 min
```

The docs backlog is a single sitting. Movies are occasional, since you choose what to keep. Record your measured upload speed from M0 here.

= Streaming budget

`osc` streams through tdl while you watch (the Telegram app would too), so download speed from Telegram must beat the video's bitrate:

#table(
  columns: (auto, auto, 1fr),
  [Quality], [Typical bitrate], [Download needed],
  [720p], [2–4 Mbps], [5 Mbps or more],
  [1080p (a movie under 2 GB)], [2–8 Mbps], [10 Mbps or more],
  [4K], [15–25 Mbps], [30 Mbps or more, and 4K rarely fits in 2 GB],
)

#note[Telegram sells faster downloads as a *Premium* feature, so a free account may stream slower than your line allows. The M0 streaming test measures this. If 1080p buffers: raise mpv's cache (`--cache-secs=120`, `--demuxer-max-bytes=500M`) so it reads ahead, use `osc play --download` (download first, no buffering), or get Premium (D-7).]

*Seeking cost:* each jump in mpv becomes a new ranged request that tdl turns into Telegram chunk downloads. Expect 1–3 s after each seek. M0 records the real figure.

= Telegram limits

#table(
  columns: (auto, 1fr),
  [Limit], [osc response],
  [2 GB per file (4 GB with Premium)], [Media over the limit after remux is refused and kept local (`TOO_BIG`). Documents over 2 GB are refused too, since they're very rare.],
  [`FLOOD_WAIT_n` (wait n seconds)], [Wait exactly n seconds; never retry early. Start with low parallelism: docs `-l 2 -t 4`, media `-l 1`.],
  [Terms of service], [Personal storage in a private group is normal use. No bots, no public links, no mass automation.],
)

= Resilience

- *Stalls:* if tdl shows no progress for 5 minutes, osc kills it and retries with backoff.
- *Offline:* `osc doctor`'s connectivity check fails, so the run exits with code 1 without touching state.
- *Metered connection:* scheduled runs skip uploads unless `allow_metered = true`.
- *Clock:* `osc doctor` warns about drift over 60 s. tdl has `--ntp`.
- *Proxy/VPN:* not needed. tdl's `--proxy` is available through `osc.toml` if ever wanted.

#gate[M0 upload speed and streaming result recorded here; a Wi-Fi-drop test during upload recovers cleanly (doc 06, T-06).]
