# Watch for stuck runs

`scripts/watchdog.py` runs beside `serve`. A human hears about typed reasons only, but a stuck process always
reaches a human: this is the last line.

```
python3 scripts/watchdog.py --state STATE [--inbox INBOX] [--stale-minutes 30] [--poll 60] [--once] [--notify-cmd CMD]
python3 scripts/watchdog.py --state STATE --test-notify | --list-channels
```

## The conditions (reason `blocker`, or an escalation's own reason)

| kind              | when                                                                                                  |
| ----------------- | ----------------------------------------------------------------------------------------------------- |
| `stale-run`       | a pair is 'starting' and its ledger has had no new entry for more than `--stale-minutes`              |
| `dead-serve`      | `serve.lock` names a pid that is not alive while a pair is still 'starting'                           |
| `refused-run`     | a pair ended refused or in error (or failed to start)                                                 |
| `escalation`      | a pair ended in a typed escalation: the reason is the run's own and the line adds `page` (1500 chars) |
| `unhandled-event` | `serve.lock` is absent and an inbox event (`*.json`) is older than `--stale-minutes`; needs `--inbox` |

A run waiting at a gate is 'starting' with a quiet ledger, so it counts as stale after `--stale-minutes`.

## Output

Each escalation appends one line to `STATE/escalations.jsonl`: `{ts, reason, kind, run, evidence, age_minutes}`, plus
`notified` (channel name to `ok`, `failed: <reason>`, `misconfigured`, `pending` or `gave_up`, as of the first attempt), plus
`notify_failed: true` when channels are configured and none delivered. The file is the source of truth. `run` is the ledger file name
(the inbox file name for `unhandled-event`). One escalation per (run, kind) until the run makes progress or the
condition clears; the state is `STATE/watchdog.json`.

## Notify channels

Every escalation fires every configured channel at once, each in its own thread with its own timeout (default 10 s,
`timeout` up to 60). A hung or failing channel never blocks the others or the poll loop. The escalation counts as
delivered when at least one channel is `ok`. A channel that is not `ok` is retried on the next poll, then every 5th
poll, up to 20 attempts, then recorded `gave_up`; a channel that is `ok` is never sent again. The retry state is in
`STATE/watchdog.json`; the escalation line is not rewritten.

Channels live in `STATE/notify.json`, read like the other state files (no symlink, regular file, 64 KiB cap, strict
JSON, at most 16 channels). An unreadable or invalid file is an error (exit 2), never a silent no-op. Names are
unique, `[A-Za-z0-9_.-]`, up to 32 characters.

```json
{
  "channels": [
    { "name": "mac", "type": "macos" },
    {
      "name": "phone",
      "type": "ntfy",
      "server": "https://ntfy.sh",
      "topic_env": "ORG_NTFY_TOPIC",
      "token_env": "ORG_NTFY_TOKEN"
    },
    {
      "name": "chat",
      "type": "webhook",
      "url_env": "ORG_CHAT_WEBHOOK",
      "body": "{\"text\": ${message}}",
      "headers": { "Authorization": { "env": "ORG_CHAT_AUTH" } }
    },
    {
      "name": "x",
      "type": "command",
      "argv": ["/path/prog", "--flag"],
      "timeout": 20
    }
  ]
}
```

| type      | what it does                                                                                                                                             |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `macos`   | `osascript` shows a notification; the message is an argument of the script, never part of its text                                                       |
| `ntfy`    | POSTs the message text to `server/topic`; the topic comes from `topic_env`, an optional token from `token_env` (bearer)                                  |
| `webhook` | POSTs JSON; `${message}` in `body` becomes the JSON-encoded message (default body `{"text": ${message}}`); header values are literals or `{"env": NAME}` |
| `command` | runs `argv` without a shell, the message as text on stdin, exit 0 is delivered                                                                           |

Network channels need https; `http` is accepted only for `localhost` and `127.0.0.1`. Redirects are not followed.
Responses are read up to 64 KiB. `--notify-cmd` and `ORG_NOTIFY_CMD` (argv split with shlex) still work: they add one
`command` channel named `cmd`.

### Secrets stay in the environment

The file holds names of environment variables (`*_env`), never a URL with a token, a topic or a token. Values are
never logged or written to `escalations.jsonl`, `watchdog.json` or the heartbeat; failures are recorded as short
reasons such as `HTTP 404`, `timeout`, `exit 3`. A channel whose variable is unset is `misconfigured`: it is reported
on stderr (naming the variable) and the other channels still fire.

### Loudness

With no channel delivering an escalation (or none configured), its text goes to stderr on every poll and the
heartbeat's second line reads `notify_health: degraded`. `--list-channels` prints `name type` per channel.
`--test-notify` sends one labelled test message through every channel, prints one line per channel (`mac ok`,
`chat failed: HTTP 404`) and exits 0 when all are ok, 1 otherwise, 2 on a config error. Run it after every change to
`notify.json` or the environment, with the same environment the watchdog gets.

### Recipes

- Slack: an incoming webhook; `{"name": "chat", "type": "webhook", "url_env": "ORG_CHAT_WEBHOOK"}` with the default body.
- Discord: a webhook whose body key is `content`: `"body": "{\"content\": ${message}}"`.
- Telegram: `url_env` holds `https://api.telegram.org/bot<TOKEN>/sendMessage` and the body carries the chat id (the
  id is not a secret): `"body": "{\"chat_id\": \"123456\", \"text\": ${message}}"`. For anything fancier use a
  `command` channel that reads stdin.
- macOS notification: `{"name": "mac", "type": "macos"}`; it only reaches a logged-in desktop, so pair it with a
  remote channel.
- ntfy: `{"name": "phone", "type": "ntfy", "server": "https://ntfy.sh", "topic_env": "ORG_NTFY_TOPIC"}`; pick an
  unguessable topic, or self-host and use `token_env`.

## Heartbeat

Each poll writes the time (UTC, ISO 8601) to the first line of `STATE/watchdog.heartbeat` and `notify_health: ok` or
`notify_health: degraded` to the second. A supervisor treats a heartbeat older than
a few `--poll` periods as a dead watchdog. The watchdog exits 2 when a state file is a symlink or unreadable.

## Safety

It reads state with `O_NOFOLLOW`, compares ledger sizes without reading entries or the ledger key, writes only under
`STATE`, and never locks or changes `serve.lock`.

## launchd example

```xml
<key>Label</key><string>org.watchdog</string>
<key>ProgramArguments</key><array>
  <string>/usr/bin/python3</string><string>/path/to/scripts/watchdog.py</string>
  <string>--state</string><string>/path/to/STATE</string>
  <string>--inbox</string><string>/path/to/INBOX</string>
</array>
<key>EnvironmentVariables</key><dict>
  <key>ORG_NTFY_TOPIC</key><string>an-unguessable-topic</string>
  <key>ORG_CHAT_WEBHOOK</key><string>https://hooks.example.com/services/...</string>
  <key>ORG_NOTIFY_CMD</key><string>/path/to/notify-human</string></dict>
<key>KeepAlive</key><true/>
```

A launchd plist is readable by the user, so keep it mode 600 or have the job source the variables from a protected
file. A second launchd job (or cron) checks that `STATE/watchdog.heartbeat` is fresh and that its second line is not
`notify_health: degraded`, and alerts when either fails.
