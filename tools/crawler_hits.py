#!/usr/bin/env python3
"""crawler_hits.py - are search and AI crawlers reaching askmaddi.com, and what do they get?

Read-only. Python 3.9 compatible. Run as root (reads /var/log/httpd):
    python3 /opt/askmaddi-prod/tools/crawler_hits.py [DAYS]   (default 30)
    python3 /opt/askmaddi-prod/tools/crawler_hits.py 30 --404 ChatGPT-User,OAI-SearchBot

Why (2026-12-14): the December prompt panel found AskMaddi cited nowhere by
ChatGPT or Google AI Mode. Before anything else: do the crawlers those
engines draw on (Bingbot feeds ChatGPT search; OAI-SearchBot / ChatGPT-User
are OpenAI's own; Googlebot feeds AI Mode) reach the ORIGIN, and get 200s?
A crawler that robots.txt invites but that never appears here is being
stopped before Apache (for instance by a Cloudflare bot setting).

Per crawler: hits, distinct pages, status codes, last seen, and how many of
its hits were on the money pages (/cards/, /vs/, /gear-for/, /deals/).
User-agent strings can be faked; this counts what the log says.
"""
import collections
import datetime
import glob
import gzip
import os
import re
import sys

LOG_GLOB = os.environ.get("CH_LOG", "/var/log/httpd/askmaddi.com-access.log*")

LINE = re.compile(r'^(\S+) \S+ \S+ \[([^\]]+)\] "(\S+) (\S+)[^"]*" (\d{3}) \S+ "([^"]*)" "([^"]*)"')
# Order matters: the first pattern a user-agent matches names it.
CRAWLERS = [
    ("OAI-SearchBot", re.compile(r"oai-searchbot", re.I)),
    ("ChatGPT-User", re.compile(r"chatgpt-user", re.I)),
    ("GPTBot", re.compile(r"gptbot", re.I)),
    ("Bingbot", re.compile(r"bingbot", re.I)),
    ("Googlebot", re.compile(r"googlebot", re.I)),
    ("Google-other", re.compile(r"google-inspectiontool|googleother|google-read-aloud|"
                                r"google-cloudvertexbot", re.I)),
    ("PerplexityBot", re.compile(r"perplexitybot|perplexity-user", re.I)),
    ("ClaudeBot", re.compile(r"claudebot|claude-searchbot|claude-user", re.I)),
    ("Applebot", re.compile(r"applebot", re.I)),
    ("DuckDuckBot", re.compile(r"duckduckbot|duckassist", re.I)),
]
MONEY = re.compile(r"^/(cards|vs|gear-for|deals)/")


def name_of(ua):
    for name, pat in CRAWLERS:
        if pat.search(ua):
            return name
    return None


def parse_when(s):
    try:
        return datetime.datetime.strptime(s, "%d/%b/%Y:%H:%M:%S %z")
    except ValueError:
        return None


def tally(lines, cutoff):
    stats = {}
    for line in lines:
        m = LINE.match(line)
        if not m:
            continue
        name = name_of(m.group(7))
        if not name:
            continue
        when = parse_when(m.group(2))
        if when is None or when < cutoff:
            continue
        s = stats.setdefault(name, {"hits": 0, "pages": set(), "status": collections.Counter(),
                                    "money": 0, "last": None, "missing": collections.Counter()})
        path = m.group(4).split("?")[0]
        s["hits"] += 1
        s["pages"].add(path)
        s["status"][m.group(5)] += 1
        if m.group(5) == "404":
            s["missing"][path] += 1
        if MONEY.match(path):
            s["money"] += 1
        if s["last"] is None or when > s["last"]:
            s["last"] = when
    return stats


def read_lines(files):
    for fn in files:
        opener = gzip.open if fn.endswith(".gz") else open
        try:
            with opener(fn, "rt", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    yield line
        except OSError as e:
            print("skip", fn, e, file=sys.stderr)


def report(stats, days):
    out = [f"Crawler visits to the origin, last {days} days"]
    out.append(f"{'crawler':<15}{'hits':>7}{'pages':>7}{'money':>7}  {'status':<36}last seen")
    for name, _ in CRAWLERS:
        s = stats.get(name)
        if not s:
            out.append(f"{name:<15}{0:>7}{0:>7}{0:>7}  {'-':<36}never")
            continue
        st = " ".join(f"{k}:{v}" for k, v in sorted(s["status"].items()))
        out.append(f"{name:<15}{s['hits']:>7}{len(s['pages']):>7}{s['money']:>7}  {st:<35} "
                   f"{s['last'].strftime('%Y-%m-%d')}")
    return "\n".join(out)


def report_missing(stats, names, top=25):
    """The pages these crawlers asked for and got 404 — across them, most-asked first."""
    total = collections.Counter()
    for n in names:
        total.update((stats.get(n) or {}).get("missing") or {})
    out = [f"404s for {', '.join(names)}: {sum(total.values())} hits on {len(total)} paths"]
    out += [f"{c:>6}  {p}" for p, c in total.most_common(top)]
    return "\n".join(out)


def main():
    # crawler_hits.py [DAYS] [--404 NAME[,NAME...]]
    args = sys.argv[1:]
    missing_for = None
    if "--404" in args:
        i = args.index("--404")
        missing_for = (args[i + 1] if i + 1 < len(args) else "").split(",")
        args = args[:i] + args[i + 2:]
    days = int(args[0]) if args else 30
    files = sorted(glob.glob(LOG_GLOB))
    if not files:
        sys.exit("No log files match " + LOG_GLOB + " (run as root?)")
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    stats = tally(read_lines(files), cutoff)
    print(report(stats, days))
    if missing_for:
        print()
        print(report_missing(stats, [n for n in missing_for if n]))


if __name__ == "__main__":
    main()
