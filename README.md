# clip-engine

One package for the clip factory. Three old repos in, one tree out.

```
sources -> pick -> edit -> safety -> publish -> ops
```

- **sources** — Twitch discover/clips, live chat spikes, Google Drive ingest
- **pick** — transcribe, comedy score, rank
- **edit** — layout (facecam), captions, music, render
- **safety** — masks, nsfw, qa
- **publish** — queue, scheduler, veto, discord, buffer, hosting
- **ops** — worker loop, watchdog, gta main

## Run

```
python -m clip_engine live|worker|once|publisher|watchdog|uploader|gta
```

## Tests

```
PYTHONPATH= /home/zapitking/code/gta-clipper/.venv/bin/python -m pytest -q
```

## Deploy

Unit templates live in `deploy/`. Secrets live in `~/.config/clip-engine/secrets.env` and are **never** in git.

## Port map

| old | new |
|-----|-----|
| `/home/zapitking/code/stream-clipper/sc/config.py` | `clip_engine/config.py` |
| `/home/zapitking/code/stream-clipper/sc/captions.py` | `clip_engine/edit/captions.py` |
| `/home/zapitking/code/gta-clipper/clipper/clean.py` | `clip_engine/edit/clean.py` |
| `/home/zapitking/code/gta-clipper/clipper/edit.py` | `clip_engine/edit/gta_edit.py` |
| `/home/zapitking/code/stream-clipper/sc/facecam.py` | `clip_engine/edit/layout.py` |
| `/home/zapitking/code/stream-clipper/sc/music.py` | `clip_engine/edit/music.py` |
| `/home/zapitking/code/stream-clipper/sc/edit.py` | `clip_engine/edit/render.py` |
| `/home/zapitking/code/stream-clipper/sc/restyle.py` | `clip_engine/edit/restyle.py` |
| `/home/zapitking/code/gta-clipper/clipper/config.py` | `clip_engine/gta_config.py` |
| `/home/zapitking/code/gta-clipper/clipper/db.py` | `clip_engine/gta_db.py` |
| `/home/zapitking/code/gta-clipper/clipper/main.py` | `clip_engine/ops/gta_main.py` |
| `/home/zapitking/code/stream-clipper/sc/run.py` | `clip_engine/ops/run.py` |
| `/home/zapitking/code/stream-clipper/sc/watchdog.py` | `clip_engine/ops/watchdog.py` |
| `/home/zapitking/code/stream-clipper/sc/llm.py` | `clip_engine/pick/comedy.py` |
| `/home/zapitking/code/gta-clipper/clipper/rank.py` | `clip_engine/pick/rank.py` |
| `/home/zapitking/code/stream-clipper/sc/transcribe.py` | `clip_engine/pick/transcribe.py` |
| `/home/zapitking/code/uploader/buffer_post.py` | `clip_engine/publish/buffer.py` |
| `/home/zapitking/code/stream-clipper/sc/post_discord.py` | `clip_engine/publish/discord.py` |
| `/home/zapitking/code/uploader/discord_poll.py` | `clip_engine/publish/discord_poll.py` |
| `/home/zapitking/code/gta-clipper/clipper/discord_post.py` | `clip_engine/publish/gta_discord.py` |
| `/home/zapitking/code/uploader/cloudinary_up.py` | `clip_engine/publish/hosting.py` |
| `/home/zapitking/code/stream-clipper/sc/queue.py` | `clip_engine/publish/queue.py` |
| `/home/zapitking/code/stream-clipper/sc/assign.py` | `clip_engine/publish/scheduler.py` |
| `/home/zapitking/code/uploader/stats.py` | `clip_engine/publish/stats.py` |
| `/home/zapitking/code/uploader/config.py` | `clip_engine/publish/uploader_config.py` |
| `/home/zapitking/code/uploader/db.py` | `clip_engine/publish/uploader_db.py` |
| `/home/zapitking/code/uploader/main.py` | `clip_engine/publish/uploader_main.py` |
| `/home/zapitking/code/stream-clipper/sc/veto.py` | `clip_engine/publish/veto.py` |
| `/home/zapitking/code/uploader/veto_poll.py` | `clip_engine/publish/veto_poll.py` |
| `/home/zapitking/code/stream-clipper/sc/masks.py` | `clip_engine/safety/masks.py` |
| `/home/zapitking/code/stream-clipper/sc/nsfw.py` | `clip_engine/safety/nsfw.py` |
| `/home/zapitking/code/stream-clipper/sc/qa.py` | `clip_engine/safety/qa.py` |
| `/home/zapitking/code/gta-clipper/clipper/detect.py` | `clip_engine/sources/detect.py` |
| `/home/zapitking/code/gta-clipper/clipper/ingest.py` | `clip_engine/sources/drive.py` |
| `/home/zapitking/code/stream-clipper/sc/live.py` | `clip_engine/sources/live_chat.py` |
| `/home/zapitking/code/stream-clipper/sc/ingest.py` | `clip_engine/sources/twitch_clips.py` |
| `/home/zapitking/code/stream-clipper/sc/discover.py` | `clip_engine/sources/twitch_discover.py` |
| `/home/zapitking/code/stream-clipper/sc/state.py` | `clip_engine/store.py` |
