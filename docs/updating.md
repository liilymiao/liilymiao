# Updating the activity card

Run this on the Mac where Codex / Antigravity is used, using Python 3.9 or later:

```sh
/usr/bin/python3 scripts/update_activity.py --expected-profile lilymiao
```

To refresh, commit only the three generated files, and publish to this profile repository:

```sh
/usr/bin/python3 scripts/update_activity.py --expected-profile lilymiao --publish
```

Automatic publishing requires a clean `main` branch and an authenticated Git remote. It pulls with `--ff-only`, never force-pushes, and checks that the remote revision matches. A failed push can be retried without generating a duplicate commit.

## Data sources and limitations

1. **Codex**: Attempts to fetch profile statistics from `GET https://chatgpt.com/backend-api/wham/profiles/me` using the local Codex sign-in (`~/.codex/auth.json`). If Codex authentication has expired or the endpoint is unavailable, the script preserves the previously verified Codex daily history stored in `data/token-activity.json` so updates continue uninterrupted.
2. **Antigravity**: Scans local `~/.gemini/antigravity/brain/*/.system_generated/logs/transcript.jsonl` files and sums `input_tokens + cache_read_tokens + output_tokens` per day in `Asia/Hong_Kong` time. Cached Antigravity daily totals in `data/token-activity.json` are retained as a floor (`max(cached, scanned)`) so historical days are never lost if local logs are pruned.

The script publishes a strict allowlist: statistics date, lifetime tokens, peak daily tokens, current and longest streaks, and per-day aggregate token counts. It does not publish credentials, account IDs, model names, conversations, task titles, file paths, or raw API responses.

SVG content is deterministic, so rerunning against unchanged totals creates no changes. Credentials and raw session logs stay on the local computer only.
