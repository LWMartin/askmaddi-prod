"""Pins tools/who_visits.py against synthetic Apache logs with the known edge cases:
rendering crawlers, AI crawlers, blank UA, a script with a browser UA, IPv6, the bare
homepage, a gzipped rotated log, an out-of-window day, malformed lines, a torn jsonl tail."""
import datetime, gzip, json, os, subprocess, sys
from pathlib import Path

SCRIPT = Path(__file__).with_name("who_visits.py")
CH = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
GB = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
GPT = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2; +https://openai.com/gptbot)"
NOW = datetime.datetime.now(datetime.timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)


def _ts(hours_ago):
    return (NOW - datetime.timedelta(hours=hours_ago)).strftime("%d/%b/%Y:%H:%M:%S +0000")


def _line(ip, h, method, path, status, ref, ua):
    return '%s - - [%s] "%s %s HTTP/1.1" %s 123 "%s" "%s"\n' % (ip, _ts(h), method, path, status, ref, ua)


def _run(tmp, days="14"):
    cur = [
        _line("1.1.1.1", 1, "GET", "/cards/sony-a7iv/", "200", "https://www.google.com/", CH),
        _line("1.1.1.1", 1, "GET", "/css/maddi.css", "200", "https://askmaddi.com/", CH),
        _line("1.1.1.1", 1, "POST", "/ping", "200", "https://askmaddi.com/", CH),
        _line("2a01:4f8::1", 2, "GET", "/?q=x", "200", "-", CH),
        _line("2a01:4f8::1", 2, "GET", "/js/app.js?v=7", "200", "https://askmaddi.com/", CH),
        _line("2a01:4f8::1", 2, "GET", "/search?q=sony", "200", "https://askmaddi.com/", CH),
        _line("3.3.3.3", 3, "GET", "/aspect/x/y/", "200", "-", CH),          # page, no assets
        _line("66.249.1.1", 3, "GET", "/cards/x/", "200", "-", GB),          # rendering crawler
        _line("66.249.1.1", 3, "GET", "/css/maddi.css", "200", "-", GB),
        _line("20.1.1.1", 4, "GET", "/cards/y/", "200", "-", GPT),
        _line("5.5.5.5", 4, "GET", "/cards/y/", "200", "-", "-"),
        '5.5.5.6 - - [%s] "-" 408 - "-" "-"\n' % _ts(4),
        "garbage line\n",
        _line("7.7.7.7", 26, "GET", "/nope/", "404", "https://chatgpt.com/", CH),
        _line("7.7.7.7", 26, "GET", "/vs/a-vs-b/", "200", "https://chatgpt.com/", CH),
        _line("7.7.7.7", 26, "GET", "/css/maddi.css", "200", "-", CH),
    ]
    (tmp / "askmaddi.com-access.log").write_text("".join(cur))
    with gzip.open(tmp / "askmaddi.com-access.log-20261201.gz", "wt") as fh:
        fh.write(_line("8.8.8.8", 120, "GET", "/", "200", "https://bing.com/", CH))
        fh.write(_line("8.8.8.8", 120, "GET", "/css/maddi.css", "200", "-", CH))
        fh.write(_line("9.9.9.9", 960, "GET", "/", "200", "-", CH))          # 40 days old
        fh.write(_line("9.9.9.9", 960, "GET", "/css/maddi.css", "200", "-", CH))
    stamp = lambda h: (NOW - datetime.timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (tmp / "analytics_log.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"ts": stamp(2), "event": "outbound", "category": "camera", "retailer": "adorama"},
        {"ts": stamp(1440), "event": "outbound", "category": "camera", "retailer": "amazon"},
        {"ts": stamp(24), "event": "ai_referral", "category": "lens", "engine": "chatgpt"},
    ]) + "\n{torn")
    env = dict(os.environ, WV_LOG=str(tmp / "askmaddi.com-access.log*"),
               WV_ANALYTICS=str(tmp / "analytics_log.jsonl"))
    return subprocess.run([sys.executable, str(SCRIPT), days], env=env,
                          capture_output=True, text=True)


def _total(out):
    row = [l for l in out.splitlines() if l.startswith("TOTAL")][0].split()
    return dict(zip(("all", "nonbot", "browser", "engaged"), map(int, row[1:5])))


def test_tiers_count_only_rendering_humans(tmp_path):
    r = _run(tmp_path)
    assert r.returncode == 0, r.stderr
    # humans: 1.1.1.1, IPv6 homepage, 7.7.7.7 (yesterday), 8.8.8.8 (5 days, gz)
    # excluded from browser: script 3.3.3.3, Googlebot, GPTBot, blank UA; 9.9.9.9 out of window
    assert _total(r.stdout) == {"all": 8, "nonbot": 5, "browser": 4, "engaged": 2}
    assert "2 unparseable lines" in r.stdout


def test_landing_referrers_and_clicks(tmp_path):
    out = _run(tmp_path).stdout
    assert "/vs/a-vs-b/" in out and "/cards/sony-a7iv/" in out
    assert "/nope/" not in out.split("Top landing pages")[1].split("External")[0]
    assert "chatgpt.com" in out and "www.google.com" in out and "bing.com" in out
    assert "{'adorama': 1}" in out          # the 60-day-old amazon click is out of window
    assert "{'chatgpt': 1}" in out


def test_window_argument(tmp_path):
    assert _total(_run(tmp_path, "60").stdout)["browser"] == 5    # 9.9.9.9 now in


def test_no_logs_exits_nonzero(tmp_path):
    env = dict(os.environ, WV_LOG=str(tmp_path / "nothing*"))
    r = subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "No log files match" in r.stderr
