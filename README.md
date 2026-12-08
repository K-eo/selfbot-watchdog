# selfbot-watchdog

A Discord bot that catches people running autoposters (selfbots) by looking at when they send messages. When someone's timing looks automated, the bot sends them a captcha. If nobody answers before the timer runs out, there was nobody at the keyboard, and the bot tells your mods (or times them out, if you want it to).

I built this after watching an account post the same forwarded ad in several channels every hour, around the clock. The owner swore they were doing it by hand. They had switched to forwarding and added a random delay, but the timestamps still gave it away.

![example captcha](docs/captcha.png)

## Contents

- [How it decides someone is a bot](#how-it-decides-someone-is-a-bot)
- [What happens when someone gets flagged](#what-happens-when-someone-gets-flagged)
- [Setup](#setup)
- [Configuration](#configuration)
- [Commands](#commands)
- [Tuning it for your server](#tuning-it-for-your-server)
- [Running it 24/7](#running-it-247)
- [Tests](#tests)
- [Limitations](#limitations)

## How it decides someone is a bot

People post whenever they feel like it. Autoposters post on a timer, and even the ones that add a random delay leave a pattern behind. The bot keeps the send time of every message (48 hours by default) and gives each member a score from these signals:

| Signal | Points | What it looks for |
|---|---|---|
| `clockwork` | 30 | A channel, or the account as a whole, gets a post on a steady beat. It allows for a skipped round, since a lot of autoposters skip posting when their last ad is still the newest message. |
| `exact_timing` | 20 | The beat is almost perfect, like 6:48, 7:48, 8:48, 9:48. People can't hold that for hours. |
| `channel_desync` | 30 | Two or more channels each run on their own timer. Someone promoting by hand drops their ad in all their channels in one go. A bot running one session per channel posts in #1 at :50 and #2 at :30 every hour, or the gap between the channels drifts by a few minutes every round because each one adds its own random delay. |
| `no_sleep` | 20 | Posting all day and night, with no break longer than 4.5 hours in the last 24. |
| `timestamp_nonce` | 25 | The message nonce is a 13-digit unix timestamp in milliseconds. The official client sends a 19-digit snowflake. Many selfbot scripts get this wrong, but Discord doesn't always pass the nonce to bots, so treat this one as a bonus. |
| forwards, duplicate messages, showing offline | 0 | Shown to mods as context. They don't add points because they're easy to fake and lots of normal people do them. |

At 50 points the member gets a captcha. At 30 points the bot posts a "keeping an eye on" note in your mod log with a button to send a check by hand. Each signal's points can be changed in the config.

The thresholds were tuned against simulated timelines (see [Tests](#tests)). Over 500 runs each, the common autoposter setups were caught 96 to 100% of the time and normal posting patterns were flagged 0 to 1% of the time.

## What happens when someone gets flagged

1. The bot DMs them a captcha image with an **enter code** button. If their DMs are closed it makes a private `#check-username` channel that only they and your mod roles can see, and pings them there.
2. They get 3 minutes, 3 tries, and 2 new pictures if they can't read one. Codes aren't case sensitive.
3. If they solve it, the message changes to "ur good" and they're left alone for a random 6 to 12 hours. After that the bot keeps watching. A bot that runs 24/7 will eventually get checked while its owner is asleep.
4. If they don't solve it, the bot does whatever `on_fail` says: log it (the default), time them out, give them a role, or kick them.

Every check gets one entry in your mod-log channel. That entry updates in place as the check moves along and shows the reasons with the points for each. It also has buttons: **call it off** while the check is open, and **timeout**, **undo timeout**, **kick**, **check again** and **ignore them** once it's done.

Open checks survive restarts. If the bot was down when someone's timer ran out, they get an extra minute when it comes back, since the buttons couldn't have worked while it was offline.

## Setup

You need Python 3.10 or newer and a server where you can add bots.

### 1. Create the bot

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications) and click **New Application**.
2. Open the **Bot** tab. Click **Reset Token**, copy the token and keep it somewhere safe. Anyone with it can control your bot.
3. On the same page, under **Privileged Gateway Intents**, turn on **Server Members Intent** and **Message Content Intent**. Presence Intent is only needed if you set `track_presence` to `true`.

### 2. Invite it

Copy your **Application ID** from the **General Information** tab and put it into this link:

```
https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot+applications.commands&permissions=1099511745552
```

That asks for View Channels, Send Messages, Embed Links, Attach Files, Read Message History, Manage Channels (for the private check channels) and Moderate Members (for timeouts). If you plan to use `"on_fail": "kick"`, add Kick Members. For `"on_fail": "role"`, add Manage Roles.

After it joins, drag the bot's role above the roles of the people it might time out. Discord won't let a bot time out anyone whose top role is higher than its own.

### 3. Install

```bash
git clone https://github.com/K-eo/selfbot-watchdog.git
cd selfbot-watchdog
python -m venv .venv
```

Activate the virtual environment. On Windows:

```powershell
.venv\Scripts\activate
```

On Linux or macOS:

```bash
source .venv/bin/activate
```

Then install the dependencies:

```bash
pip install -r requirements.txt
```

### 4. Fill in config.json

Turn on Developer Mode in Discord (User Settings, Advanced) so you can right-click things and copy their IDs. At minimum, set these:

```json
"guild_id": 123456789012345678,
"mod_log_channel_id": 123456789012345678,
"mod_role_ids": [123456789012345678],
```

Everything else has a working default. The full list is under [Configuration](#configuration).

### 5. Run it

The token is read from an environment variable so it never ends up in a file you might commit.

Windows (PowerShell):

```powershell
$env:DISCORD_TOKEN = "your-token-here"
python bot.py
```

Linux or macOS:

```bash
DISCORD_TOKEN="your-token-here" python bot.py
```

You should see `logged in as YourBot#1234`. The `/selfbot` commands show up in your server within a few seconds. If they don't, restart Discord.

Leave `on_fail` on `log` for the first few days. Look at what gets flagged and adjust the thresholds if needed before letting it punish anyone.

## Configuration

All settings live in `config.json`. Set an ID to `0` or a list to `[]` to leave it unset. To keep the file somewhere else, point the `WATCHDOG_CONFIG` environment variable at it.

### Server

| Key | Default | What it does |
|---|---|---|
| `guild_id` | `0` | Your server's ID. Commands are synced there instantly. With `0` the bot works in every server it's in, and commands can take up to an hour to appear. |
| `mod_log_channel_id` | `0` | Where check results and watch notes go. Without it the bot still works, but only prints to the console. |
| `mod_role_ids` | `[]` | Roles that can use the commands and buttons, and that can see private check channels. Anyone with Manage Messages counts as a mod too. Mods are never checked. |
| `exempt_role_ids` | `[]` | Roles that are never checked, like trusted partners or staff without Manage Messages. |
| `watched_channel_ids` | `[]` | Only watch these channels (threads count under their parent). Empty means every channel. Usually you'd list your self-promo channels. |
| `challenge_category_id` | `0` | Category to create private check channels in. |
| `track_presence` | `false` | Record whether people show as offline while posting. Needs the Presence intent. It's context only and scores 0 by default. |
| `database` | `watchdog.db` | SQLite file for message times, checks and the ignore list. Relative paths are relative to `bot.py`. |

### Detection (`detection`)

| Key | Default | What it does |
|---|---|---|
| `score_threshold` | `50` | Score that triggers an automatic captcha. |
| `watch_threshold` | `30` | Score that posts a "keeping an eye on" note for mods (at most once a day per person). |
| `window_hours` | `48` | How far back to look when scoring. |
| `keep_hours` | `72` | How long message times are stored before being deleted. |
| `min_messages_before_scoring` | `6` | Nobody gets scored with fewer messages than this in the window. |
| `check_cooldown_seconds` | `300` | Minimum time between rescoring the same person. |
| `burst_merge_seconds` | `90` | Messages closer together than this in one channel count as one post. |
| `weights` | see above | Points per signal. Set one to `0` to show it as context without scoring it. |

`cadence` controls what counts as a steady beat:

| Key | Default | What it does |
|---|---|---|
| `min_events` | `6` | Posts needed in a channel before it can count as on a timer. |
| `min_period_minutes` / `max_period_minutes` | `15` / `360` | Range of intervals to look for. |
| `tolerance` | `0.2` | How far a gap can be from the beat and still count, as a fraction of the beat. |
| `max_skipped_cycles` | `1` | A gap of two beats still counts (one skipped round). |
| `min_single_cycles` | `4` | At least this many gaps must be exactly one beat. Stops random gaps from fitting by pretending they're skipped rounds. |
| `min_fit` | `0.75` | Share of gaps that have to land on the beat. |
| `max_jitter` | `0.1` | Rhythms looser than this (as a fraction of the beat) are ignored. The common random-delay setups land around 0.07 to 0.09. |

The rest:

| Key | Default | What it does |
|---|---|---|
| `exact_timing.max_jitter` | `0.03` | How tight a beat has to be for `exact_timing`. 0.03 of an hour is under 2 minutes. |
| `channel_desync.sync_window_seconds` | `300` | Posts in two channels this close together count as "at the same time". |
| `channel_desync.max_sync_ratio` | `0.3` | Two timed channels that line up less often than this are flagged. |
| `channel_desync.max_sync_ratio_if_drifting` | `0.7` | Also flagged up to this ratio if the gap between them keeps drifting. |
| `channel_desync.min_drift_seconds` | `150` | How much the gap has to move per round to count as drifting. People posting everywhere at once stay well under a minute. |
| `channel_desync.min_overlap_hours` | `4` | Both channels have to be active over at least this much of the same time. |
| `channel_desync.stable_offset_jitter` | `0.05` | When the offset is this steady, the mod log says something like "#2 always ~20 min after #1". |
| `no_sleep.min_span_hours` | `20` | Activity has to span at least this much of the last day. |
| `no_sleep.min_active_hours` | `14` | Minimum number of different hours in the last day that had a post. |
| `no_sleep.max_idle_gap_hours` | `4.5` | Longest allowed break. Anything longer looks like sleep. |
| `timestamp_nonce.min_count` | `2` | Messages with a timestamp nonce needed to count. |
| `context.min_ratio` / `context.min_count` | `0.6` / `4` | When forwards, duplicates or offline posting are mentioned as context. |

### Checks (`challenge`)

| Key | Default | What it does |
|---|---|---|
| `method` | `dm_then_channel` | `dm`, `channel` (always a private channel) or `dm_then_channel`. |
| `timeout_seconds` | `180` | Time to solve it. Keep it short; the point is to see if someone is actually there. |
| `max_attempts` | `3` | Wrong answers allowed. |
| `max_new_images` | `2` | How many times they can ask for a new picture. |
| `code_length` | `5` | Characters in the captcha. Look-alikes (O/0, I/1, S/5 and so on) are never used. |
| `on_fail` | `log` | `log`, `timeout`, `role` or `kick`. |
| `timeout_minutes` | `1440` | Length of the timeout, both for `on_fail` and for the timeout button. |
| `fail_role_id` | `0` | Role given when `on_fail` is `role`. |
| `recheck_after_pass_hours` | `[6, 12]` | After passing, they're left alone for a random time in this range. |
| `delete_channel_after_seconds` | `30` | Private check channels are deleted this long after the check ends. |

## Commands

All commands are under `/selfbot`. They need Manage Messages or one of your mod roles, and every reply is only visible to you.

| Command | What it does |
|---|---|
| `/selfbot score @member` | Their current score, which signals fired, which channels they post in on a timer, and their check history. |
| `/selfbot check @member` | Sends them a captcha right now, whatever their score. |
| `/selfbot cancel @member` | Calls off their open check without any penalty. |
| `/selfbot ignore @member [undo]` | Never check them again, or undo that. |
| `/selfbot recent` | The last 10 checks in the server. |

## Tuning it for your server

Start with `on_fail` set to `log` and run it for a few days. Use `/selfbot score` on the people you already suspect, and on a few regulars who post a lot, to see where they land.

- If real people are getting checked, look at which signal is firing in the mod log. Raising `score_threshold` to 60 means it takes three signals instead of two. If `no_sleep` is the problem (night shift workers, people in other time zones), lower its weight.
- If a suspected bot isn't getting flagged, check `/selfbot score`. A score of 30 with only `clockwork` usually means one channel and a sleep schedule (see [Limitations](#limitations)). Send them a check by hand, or lower `score_threshold` to 30 if your channels are quiet enough.
- If your server has slow channels where an ad stays on top for hours, raise `max_skipped_cycles` to 2.
- If you only care about the promo channels, set `watched_channel_ids`. It cuts noise and keeps the database small.

Failing a captcha isn't proof by itself. Someone can step away from their computer for three minutes. The signals are what make a failed check meaningful, and the mod log shows both so you can decide.

## Running it 24/7

On a Linux server, a systemd unit is the simplest option. Save this as `/etc/systemd/system/selfbot-watchdog.service` and adjust the paths and user:

```ini
[Unit]
Description=selfbot-watchdog
After=network-online.target

[Service]
User=bot
WorkingDirectory=/home/bot/selfbot-watchdog
Environment=DISCORD_TOKEN=your-token-here
ExecStart=/home/bot/selfbot-watchdog/.venv/bin/python bot.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Then run:

```bash
sudo systemctl enable --now selfbot-watchdog
journalctl -u selfbot-watchdog -f
```

Back up `watchdog.db` if you care about check history. Losing it only means the bot needs a day or two of new messages before it can score anyone again.

## Tests

```bash
python -m pytest tests -q
```

There are three groups:

- `tests/test_detector.py` scores simulated message timelines 500 times each and checks the catch rates. `tests/sim.py` has the timelines: per-channel timers with random delays, fixed intervals on offset minutes, one pass over all channels then a wait, each with and without a sleep schedule, plus a bot owner chatting by hand in between. On the human side there's a promoter who posts everywhere at once, someone reposting off an hourly reminder, normal chatters, a night owl, and someone who posts in different channels at random times.
- `tests/test_flow.py` runs whole checks against fake Discord objects: passing, wrong codes, running out of time, closed DMs, a restart mid-check, mod buttons and the slash commands.
- `tests/test_boxes.py` renders every message the bot can send and checks the formatting.

## Limitations

- An autoposter on one channel with a random delay and a sleep schedule looks the same as a person reposting off a reminder. It only scores 30 (`clockwork`), so mods get a watch note instead of an automatic check.
- `timestamp_nonce` only works when Discord includes the nonce in the message event, which it doesn't always do.
- Someone who is online when the check arrives can solve it. That's why passing only buys a few hours. The next check might land while they're asleep.
- Everything here is based on timing. A bot that posts at truly random times, or only a few times a day, won't stand out.

## License

MIT, see [LICENSE](LICENSE).
