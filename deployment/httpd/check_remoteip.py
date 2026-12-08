#!/usr/bin/env python3
"""check_remoteip.py - is Apache logging visitors, or Cloudflare edges?

Read-only. Python 3.9 compatible. Run as root (reads /var/log/httpd):

    python3 /opt/askmaddi-prod/deployment/httpd/check_remoteip.py

Reads the client field of the last N lines of the askmaddi access log and
counts how many fall inside the Cloudflare ranges declared in the tracked
cloudflare-remoteip.conf beside this file. Before mod_remoteip is active the
answer is ~100% Cloudflare; after, ~0%. Lines written before the reload still
show edges, so read the result a few minutes after the change — or pass a
smaller N.

Exit 0 when under 10% of the lines are Cloudflare addresses, 1 otherwise,
2 when it cannot read the log or the conf.
"""
import ipaddress
import os
import sys
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.environ.get("CR_CONF", os.path.join(HERE, "cloudflare-remoteip.conf"))
LOG = os.environ.get("CR_LOG", "/var/log/httpd/askmaddi.com-access.log")
THRESHOLD = 0.10


def cloudflare_networks(conf_path):
    nets = []
    with open(conf_path) as f:
        for line in f:
            parts = line.split()
            if len(parts) == 2 and parts[0] == "RemoteIPTrustedProxy":
                nets.append(ipaddress.ip_network(parts[1]))
    return nets


def main(argv):
    n = int(argv[1]) if len(argv) > 1 else 200
    try:
        nets = cloudflare_networks(CONF)
    except OSError as e:
        print("cannot read conf %s: %s" % (CONF, e))
        return 2
    if not nets:
        print("no RemoteIPTrustedProxy ranges found in %s" % CONF)
        return 2
    try:
        with open(LOG, errors="replace") as f:
            tail = deque(f, maxlen=n)
    except OSError as e:
        print("cannot read log %s: %s (run as root?)" % (LOG, e))
        return 2
    total = edge = 0
    for line in tail:
        field = line.split(" ", 1)[0]
        try:
            ip = ipaddress.ip_address(field)
        except ValueError:
            continue
        total += 1
        if any(ip in net for net in nets):
            edge += 1
    if not total:
        print("no parseable lines in the last %d of %s" % (n, LOG))
        return 2
    share = edge / total
    print("last %d lines: %d from Cloudflare edges, %d from visitors (%.0f%% edge)"
          % (total, edge, total - edge, share * 100))
    if share < THRESHOLD:
        print("OK: the log records visitors")
        return 0
    print("NOT YET: the log still records Cloudflare edges")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
