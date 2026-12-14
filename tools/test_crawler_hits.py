"""crawler_hits.py — counts crawler visits from the Apache combined log."""
import datetime
import gzip
import os
import subprocess
import sys

import crawler_hits as C

NOW = datetime.datetime(2026, 12, 14, 12, 0, tzinfo=datetime.timezone.utc)
CUT = NOW - datetime.timedelta(days=30)


def line(ua, path="/cards/sony-a7iv/", status="200", when="14/Dec/2026:10:00:00 +0000"):
    return f'1.2.3.4 - - [{when}] "GET {path} HTTP/1.1" {status} 512 "-" "{ua}"'


OAI = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot"
GPT = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; GPTBot/1.2; +https://openai.com/gptbot"
BING = "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)"
GOOG = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
HUMAN = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1"


def test_names_each_crawler_and_ignores_humans():
    assert C.name_of(OAI) == "OAI-SearchBot"
    assert C.name_of(GPT) == "GPTBot"          # not swallowed by a looser pattern
    assert C.name_of(BING) == "Bingbot"
    assert C.name_of(GOOG) == "Googlebot"
    assert C.name_of(HUMAN) is None


def test_tally_hits_pages_status_money_and_window():
    lines = [
        line(BING), line(BING, "/vs/sony-a7iv-vs-sony-a7s-iii/"), line(BING, "/about", "404"),
        line(GOOG, "/robots.txt"),
        line(OAI, when="01/Nov/2026:00:00:00 +0000"),   # outside the 30-day window
        line(HUMAN), "garbage line",
    ]
    s = C.tally(lines, CUT)
    assert s["Bingbot"]["hits"] == 3 and len(s["Bingbot"]["pages"]) == 3
    assert s["Bingbot"]["money"] == 2 and s["Bingbot"]["status"]["404"] == 1
    assert s["Googlebot"]["money"] == 0
    assert "OAI-SearchBot" not in s and len(s) == 2


def test_report_lists_never_seen_crawlers():
    rep = C.report(C.tally([line(BING)], CUT), 30)
    assert "Bingbot" in rep and "2026-12-14" in rep
    assert any(l.startswith("OAI-SearchBot") and l.rstrip().endswith("never")
               for l in rep.splitlines())


def test_cli_reads_plain_and_gz_logs(tmp_path):
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%d/%b/%Y:%H:%M:%S +0000")
    (tmp_path / "askmaddi.com-access.log").write_text(line(BING, when=today) + "\n")
    with gzip.open(tmp_path / "askmaddi.com-access.log.1.gz", "wt") as fh:
        fh.write(line(OAI, when=today) + "\n")
    env = dict(os.environ, CH_LOG=str(tmp_path / "askmaddi.com-access.log*"))
    out = subprocess.run([sys.executable, C.__file__, "30"], env=env,
                         capture_output=True, text=True, check=True).stdout
    rows = {l.split()[0]: l.split()[1] for l in out.splitlines()[2:]}
    assert rows["Bingbot"] == "1" and rows["OAI-SearchBot"] == "1" and rows["Googlebot"] == "0"
