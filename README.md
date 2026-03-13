# cursor-git-projects
Collection of projects built with Cursor AI

## Slack channel dump helper

If you want to summarize a Slack channel, you can dump the last 7 days of messages to JSON and then summarize that output.

1) Provide a Slack token via env var (any one of these):
- `SLACK_BOT_TOKEN`
- `SLACK_TOKEN`
- `SLACK_USER_TOKEN`

The token needs access to the target channel and typically requires `channels:history` (and `channels:read`). For private channels, you may need `groups:history`/`groups:read` instead.

2) Run:

```bash
python3 scripts/slack_channel_dump.py --channel C0ADNBLHBKJ --days 7 --include-threads --out slack_dump.json
```
