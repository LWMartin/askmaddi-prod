#!/usr/bin/env python3
"""who_visits.py - estimate HUMAN visitors to askmaddi.com from the Apache log.

Read-only. Python 3.9 compatible. Run as root (reads /var/log/httpd):
    python3 /opt/askmaddi-prod/tools/who_visits.py [DAYS]   (default 14)
WV_LOG / WV_ANALYTICS override the log glob and analytics path (tests use them).

Tiers, counted per day as unique (IP, user-agent) pairs:
  all        every visitor that requested anything
  non-bot    user-agent doesn't look like a crawler/script
  browser    non-bot AND loaded a page AND fetched its CSS/JS (a real browser render)
  engaged    browser AND did something only a person does: searched, clicked an
             affiliate button (POST /ping), or subscribed
"""
import collections, datetime, glob, gzip, json, os, re, sys
from urllib.parse import urlparse

LOG_GLOB = os.environ.get("WV_LOG", "/var/log/httpd/askmaddi.com-access.log*")
ANALYTICS = os.environ.get("WV_ANALYTICS", "/opt/askmaddi-prod/data/analytics_log.jsonl")
DAYS = int(sys.argv[1]) if len(sys.argv) > 1 else 14

LINE = re.compile(r'^(\S+) \S+ \S+ \[([^\]]+)\] "(\S+) (\S+)[^"]*" (\d{3}) \S+ "([^"]*)" "([^"]*)"')
BOT = re.compile(r'bot|crawl|spider|slurp|scrap|fetch|preview|python|curl|wget|httpclient|'
                 r'go-http|java/|okhttp|axios|node|headless|lighthouse|monitor|uptime|'
                 r'facebookexternalhit|bytespider|petalbot|ahrefs|semrush|mj12|dotbot|'
                 r'gptbot|chatgpt|oai-search|claude|anthropic|perplexity|ccbot|amazonbot|'
                 r'applebot|duckassist|meta-external|^-?$', re.I)
PAGE = re.compile(r'^/([^?]*/|[^?]*\.html)?(\?.*)?$')
ASSET = re.compile(r'^/(css|js)/')
ENGAGE = re.compile(r'^/(search|ping|subscribe)\b')

cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=DAYS)
days = collections.defaultdict(lambda: collections.defaultdict(set))  # day -> flag -> visitors
landing = collections.Counter()
refs = collections.Counter()
browser_pages = collections.defaultdict(list)  # (day, visitor) -> [(path, referrer)]
parsed = skipped = 0

files = sorted(glob.glob(LOG_GLOB))
if not files:
    sys.exit("No log files match " + LOG_GLOB + " (run as root?)")
for fn in files:
    opener = gzip.open if fn.endswith(".gz") else open
    try:
        fh = opener(fn, "rt", encoding="utf-8", errors="replace")
    except OSError as e:
        print("skip", fn, e)
        continue
    with fh:
        for line in fh:
            m = LINE.match(line)
            if not m:
                skipped += 1
                continue
            ip, ts, method, path, status, ref, ua = m.groups()
            try:
                t = datetime.datetime.strptime(ts, "%d/%b/%Y:%H:%M:%S %z")
            except ValueError:
                skipped += 1
                continue
            if t < cutoff:
                continue
            parsed += 1
            day = t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d")
            v = (ip, ua)
            d = days[day]
            d["all"].add(v)
            if BOT.search(ua):
                continue
            d["nonbot"].add(v)
            if method == "GET" and PAGE.match(path) and status.startswith(("2", "3")):
                d["page"].add(v)
                browser_pages[(day, v)].append((path.split("?")[0], ref))
            if ASSET.match(path):
                d["asset"].add(v)
            if ENGAGE.match(path):
                d["engage"].add(v)

print("Parsed %d requests from the last %d days (%d unparseable lines)" % (parsed, DAYS, skipped))
print("\n%-10s %8s %8s %8s %8s" % ("day UTC", "all", "non-bot", "browser", "engaged"))
tot = collections.Counter()
for day in sorted(days):
    d = days[day]
    browser = d["page"] & d["asset"]
    engaged = browser & d["engage"]
    row = (len(d["all"]), len(d["nonbot"]), len(browser), len(engaged))
    for k, n in zip(("all", "nonbot", "browser", "engaged"), row):
        tot[k] += n
    print("%-10s %8d %8d %8d %8d" % ((day,) + row))
    for v in browser:
        hits = browser_pages[(day, v)]
        landing[hits[0][0]] += 1
        for _, r in hits:
            host = urlparse(r).netloc.lower()
            if host and "askmaddi.com" not in host:
                refs[host] += 1
print("%-10s %8d %8d %8d %8d   (sum of daily uniques)" % ("TOTAL", tot["all"], tot["nonbot"], tot["browser"], tot["engaged"]))

print("\nTop landing pages for browser visitors:")
for p, n in landing.most_common(10):
    print("  %5d  %s" % (n, p))
print("\nExternal referrers for browser visitors:")
for h, n in refs.most_common(10) or [("(none)", 0)]:
    print("  %5d  %s" % (n, h))

if os.path.exists(ANALYTICS):
    out = collections.Counter()
    ai = collections.Counter()
    with open(ANALYTICS, encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            try:
                t = datetime.datetime.strptime(r.get("ts", ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
            except ValueError:
                continue
            if t < cutoff:
                continue
            if r.get("event") == "outbound":
                out[r.get("retailer", "other")] += 1
            elif r.get("event") == "ai_referral":
                ai[r.get("engine", "other")] += 1
    print("\nAffiliate clicks (outbound) by retailer:", dict(out) or "none")
    print("Arrivals from AI engines:", dict(ai) or "none")
else:
    print("\n(no analytics_log.jsonl at %s)" % ANALYTICS)
