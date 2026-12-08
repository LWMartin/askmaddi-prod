"""check_remoteip.py reads the tracked conf's ranges and classifies log lines."""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "check_remoteip.py")
CONF = os.path.join(HERE, "cloudflare-remoteip.conf")


def _line(ip):
    return ('%s - - [08/Dec/2026:21:00:00 +0000] "GET / HTTP/1.1" 200 5 "-" '
            '"Mozilla/5.0"\n' % ip)


def run(tmp_path, ips, n=None):
    log = tmp_path / "access.log"
    log.write_text("".join(_line(i) for i in ips))
    env = dict(os.environ, CR_LOG=str(log), CR_CONF=CONF)
    args = [sys.executable, SCRIPT] + ([str(n)] if n else [])
    return subprocess.run(args, env=env, capture_output=True, text=True)


def test_all_edges_is_not_yet(tmp_path):
    r = run(tmp_path, ["172.68.1.1", "162.158.4.4", "2606:4700::1"])
    assert r.returncode == 1
    assert "3 from Cloudflare edges, 0 from visitors" in r.stdout


def test_visitors_is_ok(tmp_path):
    r = run(tmp_path, ["203.0.113.5", "2001:db8::7", "198.51.100.1"])
    assert r.returncode == 0
    assert "0 from Cloudflare edges, 3 from visitors" in r.stdout


def test_only_the_tail_is_read(tmp_path):
    # Old edge lines before the reload, visitors after: the tail decides.
    r = run(tmp_path, ["172.68.1.1"] * 50 + ["203.0.113.5"] * 20, n=20)
    assert r.returncode == 0


def test_conf_ranges_are_all_parsed():
    sys.path.insert(0, HERE)
    import check_remoteip
    nets = check_remoteip.cloudflare_networks(CONF)
    assert len(nets) == 22
    assert sum(1 for n in nets if n.version == 6) == 7


def test_unreadable_log_exits_2(tmp_path):
    env = dict(os.environ, CR_LOG=str(tmp_path / "missing.log"), CR_CONF=CONF)
    r = subprocess.run([sys.executable, SCRIPT], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 2
