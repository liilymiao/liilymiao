#!/usr/bin/env python3
"""Export aggregate token statistics from Codex and local Antigravity logs.

Codex statistics use a private desktop endpoint observed on 2026-09-14; when
unavailable (for example after Codex sign-in expires), the last verified Codex
history in data/token-activity.json is preserved. Antigravity daily totals are
aggregated from local transcript.jsonl files under ~/.gemini/antigravity/brain.
No third-party dependencies; credentials and chat contents never leave this Mac.
"""
import argparse
import colorsys
import datetime as dt
import html
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = 'https://chatgpt.com/backend-api/wham/profiles/me'
REPOSITORY = 'liilymiao/liilymiao'
OUTPUTS = ('data/token-activity.json', 'assets/token-activity.svg',
           'assets/token-activity-dark.svg')
DEFAULT_TZ = 'Asia/Hong_Kong'


def integer(value, name):
    if type(value) is not int or value < 0:
        raise ValueError('Invalid nonnegative integer: ' + name)
    return value


def iso_date(value):
    if not isinstance(value, str):
        raise ValueError('Missing source date')
    parsed = dt.date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError('Invalid source date format')
    return value


def sanitize(response, expected_profile):
    if response.get('profile', {}).get('username') != expected_profile:
        raise ValueError('Signed-in Codex profile does not match expected profile')
    meta = response['metadata']
    if meta.get('stats_error'):
        raise ValueError('Codex reports statistics unavailable')
    as_of = iso_date(meta['stats_as_of'])
    stats = response['stats']
    names = ('lifetime_tokens', 'peak_daily_tokens', 'current_streak_days',
             'longest_streak_days')
    summary = {name: integer(stats[name], name) for name in names}
    raw = stats['daily_usage_buckets']
    if not isinstance(raw, list) or not raw:
        raise ValueError('Daily token history is unavailable')
    daily = []
    seen = set()
    for bucket in raw:
        date = iso_date(bucket['start_date'])
        if date in seen or date > as_of:
            raise ValueError('Duplicate or future daily bucket')
        seen.add(date)
        daily.append({'date': date, 'tokens': integer(bucket['tokens'], 'tokens')})
    daily.sort(key=lambda row: row['date'])
    # The present endpoint returns full daily history. Reject a changed/truncated
    # schema rather than silently publishing a graph with missing activity.
    if sum(row['tokens'] for row in daily) != summary['lifetime_tokens']:
        raise ValueError('Daily history does not reconcile with lifetime tokens')
    if max(row['tokens'] for row in daily) != summary['peak_daily_tokens']:
        raise ValueError('Daily peak does not reconcile with source summary')
    if summary['current_streak_days'] > summary['longest_streak_days']:
        raise ValueError('Invalid streak summary')
    return {'schema_version': 1, 'source': 'Codex profile statistics',
            'stats_as_of': as_of,
            'date_basis': 'Source-provided dates; no timezone conversion',
            'summary': summary, 'daily': daily}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Unexpected redirect from statistics endpoint')


def load_cached_sources(data_path):
    if not data_path.exists():
        return None, {}
    existing = json.loads(data_path.read_text())
    version = existing.get('schema_version', 1)
    if version == 1:
        codex_daily = {row['date']: integer(row['tokens'], 'tokens')
                       for row in existing.get('daily', []) if row.get('tokens', 0) > 0}
        codex_as_of = iso_date(existing['stats_as_of']) if existing.get('stats_as_of') else None
        return ({'stats_as_of': codex_as_of, 'daily': codex_daily} if codex_daily else None), {}
    sources = existing.get('sources', {})
    codex_raw = sources.get('codex')
    codex_cached = None
    if isinstance(codex_raw, dict) and codex_raw.get('daily'):
        codex_daily = {iso_date(row['date']): integer(row['tokens'], 'tokens')
                       for row in codex_raw['daily'] if row.get('tokens', 0) > 0}
        codex_cached = {'stats_as_of': iso_date(codex_raw['stats_as_of']), 'daily': codex_daily}
    ag_raw = sources.get('antigravity')
    ag_cached = {}
    if isinstance(ag_raw, dict) and ag_raw.get('daily'):
        ag_cached = {iso_date(row['date']): integer(row['tokens'], 'tokens')
                     for row in ag_raw['daily'] if row.get('tokens', 0) > 0}
    return codex_cached, ag_cached


def fetch_codex_usage(codex_dir, expected_profile):
    auth_path = codex_dir / 'auth.json'
    if not auth_path.exists():
        raise ValueError('Codex auth.json not found')
    with auth_path.open() as stream:
        tokens = json.load(stream)['tokens']
    access = tokens.get('access_token')
    if not access:
        raise ValueError('Sign in to Codex on this Mac before updating')
    headers = {'Authorization': 'Bearer ' + access,
               'Accept': 'application/json',
               'User-Agent': 'Codex-token-activity-export/1.0'}
    if tokens.get('account_id'):
        headers['ChatGPT-Account-Id'] = tokens['account_id']
    request = urllib.request.Request(ENDPOINT, headers=headers)
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
        payload = json.load(response)
    return sanitize(payload, expected_profile)


def scan_antigravity_usage(brain_dir, tz_name):
    if not brain_dir.exists():
        return {}
    tz = ZoneInfo(tz_name)
    totals = {}
    for transcript in sorted(brain_dir.glob('*/.system_generated/logs/transcript.jsonl')):
        try:
            content = transcript.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        for line in content.splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            if not any(k in entry for k in ('input_tokens', 'cache_read_tokens', 'output_tokens')):
                continue
            created_at = entry.get('created_at')
            if not isinstance(created_at, str) or not created_at:
                continue
            try:
                timestamp = dt.datetime.fromisoformat(created_at.replace('Z', '+00:00'))
            except ValueError:
                continue
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=dt.timezone.utc)
            day = timestamp.astimezone(tz).date().isoformat()
            step_tokens = (max(0, int(entry.get('input_tokens') or 0))
                           + max(0, int(entry.get('cache_read_tokens') or 0))
                           + max(0, int(entry.get('output_tokens') or 0)))
            if step_tokens > 0:
                totals[day] = totals.get(day, 0) + step_tokens
    return totals


def compute_streaks(daily_rows, as_of_iso):
    dates = sorted(dt.date.fromisoformat(row['date']) for row in daily_rows if row['tokens'] > 0)
    if not dates:
        return 0, 0
    longest = current = 0
    prev = None
    for day in dates:
        if prev is not None and (day - prev).days == 1:
            current += 1
        else:
            current = 1
        if current > longest:
            longest = current
        prev = day
    as_of = dt.date.fromisoformat(as_of_iso)
    active_current = current if (as_of - dates[-1]).days <= 1 else 0
    return active_current, longest


def merge_sources(codex_data, ag_daily, tz_name):
    codex_daily = codex_data['daily'] if codex_data else {}
    all_dates = sorted(set(codex_daily) | set(ag_daily))
    if not all_dates:
        raise ValueError('No token usage data available from Codex or Antigravity')
    merged_daily = []
    for day in all_dates:
        total = codex_daily.get(day, 0) + ag_daily.get(day, 0)
        if total > 0:
            merged_daily.append({'date': day, 'tokens': integer(total, 'tokens')})
    if not merged_daily:
        raise ValueError('Merged daily token history is empty')
    as_of_candidates = [merged_daily[-1]['date']]
    if codex_data and codex_data.get('stats_as_of'):
        as_of_candidates.append(codex_data['stats_as_of'])
    as_of = max(as_of_candidates)
    lifetime = sum(row['tokens'] for row in merged_daily)
    peak = max(row['tokens'] for row in merged_daily)
    current_streak, longest_streak = compute_streaks(merged_daily, as_of)
    sources = {}
    if codex_daily:
        sources['codex'] = {
            'stats_as_of': codex_data['stats_as_of'],
            'daily': [{'date': d, 'tokens': codex_daily[d]} for d in sorted(codex_daily)]
        }
    if ag_daily:
        sources['antigravity'] = {
            'stats_as_of': max(ag_daily),
            'timezone': tz_name,
            'daily': [{'date': d, 'tokens': ag_daily[d]} for d in sorted(ag_daily)]
        }
    return {
        'schema_version': 2,
        'source': 'Codex profile statistics + Antigravity local logs',
        'stats_as_of': as_of,
        'date_basis': f'Codex source dates + Antigravity local dates ({tz_name})',
        'summary': {
            'lifetime_tokens': lifetime,
            'peak_daily_tokens': peak,
            'current_streak_days': current_streak,
            'longest_streak_days': longest_streak,
        },
        'daily': merged_daily,
        'sources': sources,
    }


def compact(number):
    for divisor, suffix in ((1e9, 'B'), (1e6, 'M'), (1e3, 'K')):
        if number >= divisor:
            return ('%.2f' % (number / divisor)).rstrip('0').rstrip('.') + suffix
    return str(number)


def level(tokens, peak):
    if not tokens or not peak:
        return 0
    return 4 if tokens > peak * .75 else 3 if tokens > peak * .5 else 2 if tokens > peak * .25 else 1


def rainbow(position, dark=False):
    # Hue advances across the visible active dates; intensity encodes usage.
    hue = (8 + 272 * max(0, min(1, position))) / 360
    rgb = colorsys.hls_to_rgb(hue, .65 if dark else .52, .78)
    return '#' + ''.join(f'{round(channel * 255):02x}' for channel in rgb)


def render(data, dark=False):
    if dark:
        bg, border, fg, muted, panel = '#0d1117', '#30363d', '#e6edf3', '#919ba8', '#161b22'
        empty = '#21262d'
    else:
        bg, border, fg, muted, panel = '#ffffff', '#dce2ea', '#1f2937', '#687386', '#f7f9fc'
        empty = '#eef1f5'
    intensities = (0, .38, .58, .79, 1)
    as_of = dt.date.fromisoformat(data['stats_as_of'])
    sunday = as_of - dt.timedelta(days=(as_of.weekday() + 1) % 7)
    start = sunday - dt.timedelta(weeks=51)
    values = {row['date']: row['tokens'] for row in data['daily']}
    peak = max((v for k, v in values.items() if start.isoformat() <= k <= as_of.isoformat()), default=0)
    active = [dt.date.fromisoformat(k) for k, v in values.items()
              if v > 0 and start.isoformat() <= k <= as_of.isoformat()]
    first_active = min(active, default=start)
    active_span = max(1, (max(active, default=as_of) - first_active).days)
    summary = data['summary']
    e = html.escape
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="900" height="356" viewBox="0 0 900 356" role="img" aria-labelledby="title desc">',
             '<title id="title">Token activity</title>',
             f'<desc id="desc">Statistics as of {as_of}: {summary["lifetime_tokens"]:,} lifetime tokens, {summary["peak_daily_tokens"]:,} peak daily tokens, {summary["current_streak_days"]} day current streak. Rainbow hue progresses across active dates; color intensity indicates daily token usage. Exact counts appear in cell titles.</desc>',
             f'<rect x="0.5" y="0.5" width="899" height="355" rx="18" fill="{bg}" stroke="{border}"/>',
             '<g font-family="-apple-system,BlinkMacSystemFont,Segoe UI,Arial,sans-serif">']

    def text(x, y, value, size=12, color=muted, weight=400, extra=''):
        parts.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" font-weight="{weight}" {extra}>{e(str(value))}</text>')

    text(28, 39, 'TOKEN ACTIVITY', 17, fg, 650, 'letter-spacing="1.3"')
    text(872, 39, 'CODEX + ANTIGRAVITY  /  @liilymiao', 12, muted, 500, 'text-anchor="end"')
    parts.append(f'<rect x="28" y="59" width="844" height="80" rx="12" fill="{panel}"/>')
    metrics = [('LIFETIME TOKENS', compact(summary['lifetime_tokens']), f'{summary["lifetime_tokens"]:,} tokens'),
               ('PEAK DAY', compact(summary['peak_daily_tokens']), f'{summary["peak_daily_tokens"]:,} tokens'),
               ('CURRENT STREAK', str(summary['current_streak_days']) + ' days', 'Source-reported consecutive days'),
               ('LONGEST STREAK', str(summary['longest_streak_days']) + ' days', 'Source-reported consecutive days')]
    for index, (label, value, title) in enumerate(metrics):
        x = 48 + index * 211
        parts.append(f'<g><title>{e(title)}</title>')
        text(x, 90, value, 25, fg, 600)
        text(x, 116, label, 10, muted, 500, 'letter-spacing=".7"')
        parts.append('</g>')
    grid_x, grid_y, step, cell = 77, 186, 15, 11
    month = None
    for week in range(52):
        day = start + dt.timedelta(weeks=week)
        if day.month != month:
            text(grid_x + week * step, 174, day.strftime('%b'), 11)
            month = day.month
    for row, label in ((1, 'Mon'), (3, 'Wed'), (5, 'Fri')):
        text(31, grid_y + row * step + 9, label, 10)
    for index in range(52 * 7):
        day = start + dt.timedelta(days=index)
        if day > as_of:
            continue
        tokens = values.get(day.isoformat(), 0)
        x, y = grid_x + index // 7 * step, grid_y + index % 7 * step
        color = rainbow((day - first_active).days / active_span, dark) if tokens else empty
        opacity = intensities[level(tokens, peak)] if tokens else 1
        parts.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3" fill="{color}" fill-opacity="{opacity}"><title>{day.isoformat()}: {tokens:,} tokens</title></rect>')
    text(28, 326, 'Statistics as of ' + as_of.isoformat(), 11)
    text(450, 326, 'Daily tokens · past 52 weeks', 11, muted, 400, 'text-anchor="middle"')
    text(732, 326, 'Less', 10)
    stops = ''.join(f'<stop offset="{i / 6:.3f}" stop-color="{rainbow(i / 6, dark)}"/>' for i in range(7))
    parts.append(f'<defs><linearGradient id="rainbow-key">{stops}</linearGradient></defs>')
    for i, opacity in enumerate(intensities):
        color = 'url(#rainbow-key)' if i else empty
        parts.append(f'<rect x="{763+i*15}" y="317" width="11" height="11" rx="3" fill="{color}" fill-opacity="{opacity if i else 1}"/>')
    text(842, 326, 'More', 10)
    parts.append('</g></svg>')
    svg = '\n'.join(parts) + '\n'
    ET.fromstring(svg)
    return svg


def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args], text=True,
                                   stderr=subprocess.PIPE, timeout=60).strip()


def publish_ready():
    if git('status', '--porcelain'):
        raise ValueError('Working tree contains changes; refusing automatic publish')
    if git('branch', '--show-current') != 'main':
        raise ValueError('Automatic publishing requires the main branch')
    remote = git('remote', 'get-url', 'origin')
    if remote not in ('git@github.com:' + REPOSITORY + '.git',
                      'ssh://git@ssh.github.com:443/' + REPOSITORY + '.git',
                      'https://github.com/' + REPOSITORY + '.git'):
        raise ValueError('Unexpected publishing repository')
    git('pull', '--ff-only', 'origin', 'main')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-profile', required=True)
    parser.add_argument('--codex-dir', type=Path, default=Path.home() / '.codex')
    parser.add_argument('--antigravity-brain-dir', type=Path,
                        default=Path.home() / '.gemini' / 'antigravity' / 'brain')
    parser.add_argument('--timezone', default=DEFAULT_TZ)
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    if args.publish:
        publish_ready()

    codex_cached, ag_cached = load_cached_sources(ROOT / OUTPUTS[0])
    codex_status = 'live'
    try:
        fresh_codex = fetch_codex_usage(args.codex_dir, args.expected_profile)
        codex_data = {
            'stats_as_of': fresh_codex['stats_as_of'],
            'daily': {row['date']: row['tokens'] for row in fresh_codex['daily'] if row['tokens'] > 0},
        }
    except (urllib.error.URLError, ValueError, KeyError, TypeError, OSError) as err:
        if codex_cached is not None:
            codex_data = codex_cached
            codex_status = f'cached ({type(err).__name__})'
        else:
            raise

    ag_scanned = scan_antigravity_usage(args.antigravity_brain_dir, args.timezone)
    ag_daily = dict(ag_cached)
    for day, tokens in ag_scanned.items():
        if tokens > ag_daily.get(day, 0):
            ag_daily[day] = tokens

    data = merge_sources(codex_data, ag_daily, args.timezone)
    rendered = (json.dumps(data, indent=2, ensure_ascii=False) + '\n', render(data), render(data, True))
    changed = []
    # Validate the complete response and both SVGs before replacing any artifact.
    for relative, content in zip(OUTPUTS, rendered):
        path = ROOT / relative
        if path.exists() and path.read_text() == content:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + '.tmp')
        temporary.write_text(content)
        os.replace(temporary, path)
        changed.append(relative)
    if args.publish and changed:
        git('add', '--', *OUTPUTS)
        git('commit', '-m', 'Update token activity: ' + data['stats_as_of'])
    if args.publish:
        # Also retries a preceding push failure with a clean local commit.
        git('push', 'origin', 'main')
        local = git('rev-parse', 'HEAD')
        remote = git('ls-remote', 'origin', 'refs/heads/main').split()[0]
        if local != remote:
            raise ValueError('Published revision could not be verified')
    print(json.dumps({'changed': changed, 'stats_as_of': data['stats_as_of'],
                      'lifetime_tokens': data['summary']['lifetime_tokens'],
                      'current_streak_days': data['summary']['current_streak_days'],
                      'codex_status': codex_status,
                      'antigravity_days': len(ag_daily),
                      'published': args.publish}, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except urllib.error.HTTPError as error:
        print('Statistics request failed (HTTP %d); previous card preserved. Check Codex sign-in.' % error.code, file=sys.stderr)
        sys.exit(1)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        # Never log request headers, authentication responses, or raw API bodies.
        print('Update failed: ' + (str(error) if isinstance(error, ValueError) else type(error).__name__), file=sys.stderr)
        sys.exit(1)
