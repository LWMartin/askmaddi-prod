"""deals.py — Adorama coupon deals: paste-in, and the nightly "still holds?" check.

Adorama's affiliate desk emails coupon deals (product, original price, price
after a coupon code, the code, a product link and a tracked link). The emails
carry NO end date, so whether a code still works at checkout is unknowable.
What IS knowable every night, from the Adorama feed snapshot the box already
pulls, is whether the email's numbers still describe the product. A deal is
shown only while ALL of these hold (otherwise hidden, with the reason):

  1. age      — sent on or after today minus MAX_AGE_DAYS (Lee 2026-12-09: 14);
                re-pasting the same deal from a newer email resets the clock;
                and not past a promotion end the email states ("11/27-11/30"
                -> ends_on, 2026-12-11), when it states one
  2. snapshot — a feed snapshot no older than MAX_SNAPSHOT_AGE_DAYS exists
                (no snapshot = fail closed: nothing is shown, nothing guessed)
  3. listed   — the product (its Adorama SKU, the /p/<sku> tail) is in that
                snapshot, New and in stock
  4. price    — the feed price still equals the email's original price (±$1);
                if Adorama moved the price, the email's "was $X" no longer holds

The page states only what stays true even after a code dies: who sent it and
when, and that a refusal at checkout means the promotion ended.

    python3 tools/deals.py add --email email.txt [--sent-on 2026-12-09] [--apply]

`add` is a dry run unless --apply; it validates before writing data/deals.json.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

DEALS_PATH = Path(__file__).resolve().parent.parent / "data" / "deals.json"
MAX_AGE_DAYS = 14            # Lee 2026-12-09
MAX_SNAPSHOT_AGE_DAYS = 2    # a feed older than this cannot vouch for today
PRICE_TOLERANCE = 1.00       # dollars, for "feed price == email's original price"
CAMREF = "camref:1101l5Pw9q" # our Partnerize account; a link without it earns nothing

_FIELDS = {
    "orig_price": r"Orig(?:inal)?\.?\s*Price\s*:\s*\$?\s*([\d,]+(?:\.\d{1,2})?)",
    "deal_price": r"Price\s+After\s+Coupon(?:\s+Code)?\s*:\s*\$?\s*([\d,]+(?:\.\d{1,2})?)",
    "coupon_code": r"Coupon\s+Code\s*:\s*([A-Za-z0-9_-]+)",
    "product_url": r"(?m)^\s*Link\s*:\s*(https?://\S+)",
    "affiliate_url": r"Link\s+with\s+Tracking\s*:\s*(https?://\S+)",
    "creative_id": r"Partnerize\s+Creative\s+ID\s*:\s*(\S+)",
}
_LABEL = re.compile(r"^\s*(Orig|Price After|Coupon Code|Link|COPY ENTIRE|Partnerize)", re.I)


def sku_of(url):
    """Adorama SKU from a product URL, prf.hn destination-wrapped or not:
    the segment after /p/, lowercased. '' when the URL carries none."""
    u = urllib.parse.unquote(url or "")
    u = u.split("destination:", 1)[-1].split("?")[0].split("#")[0].rstrip("/")
    m = re.search(r"/p/([A-Za-z0-9_-]+)$", u)
    return m.group(1).lower() if m else ""


def _money(s):
    return float(s.replace(",", ""))


def parse_email(text):
    """One deal from the pasted email text. Returns (entry, problems): entry
    holds whatever parsed; problems lists every reason it can't be added."""
    entry, problems = {}, []
    title = next((ln.strip() for ln in text.splitlines()
                  if ln.strip() and not _LABEL.match(ln)), "")
    title = re.sub(r"^Save\s+\$[\d,.]+\s+on\s+(the\s+)?", "", title, flags=re.I)  # the product, not the pitch
    if title:
        entry["title"] = title
    else:
        problems.append("no product title line")
    for key, pat in _FIELDS.items():
        m = re.search(pat, text, flags=re.I)
        if not m:
            if key != "creative_id":
                problems.append(f"missing {key}")
            continue
        val = m.group(1).strip()
        entry[key] = _money(val) if key.endswith("_price") else val
    if "product_url" in entry:
        entry["sku"] = sku_of(entry["product_url"])
        host = urllib.parse.urlparse(entry["product_url"]).netloc.lower()
        if not host.endswith("adorama.com") or not entry["sku"]:
            problems.append("product link is not an Adorama /p/<sku> page")
    if "affiliate_url" in entry:
        a = entry["affiliate_url"]
        if not urllib.parse.urlparse(a).netloc.lower().endswith("prf.hn") or CAMREF not in a:
            problems.append(f"tracked link is not a prf.hn link on our account ({CAMREF})")
    w = re.search(r"(?<![\d/])(\d{1,2})/(\d{1,2})\s*[-\u2013\u2014]\s*(\d{1,2})/(\d{1,2})(?![\d/])", text)
    if w:
        entry["window_mmdd"] = [int(w.group(1)), int(w.group(2)), int(w.group(3)), int(w.group(4))]
    o, d = entry.get("orig_price"), entry.get("deal_price")
    if o is not None and d is not None and not (0 < d < o):
        problems.append(f"price after code ${d:g} is not below the original ${o:g}")
    return entry, problems


def resolve_window(mmdd, around):
    """[m1, d1, m2, d2] from an email ("11/27-11/30") -> (starts_on, ends_on)
    ISO dates in the year that puts the window nearest `around` (the date the
    email was sent); an end month before the start month crosses New Year."""
    m1, d1, m2, d2 = mmdd
    best = None
    for y in (around.year - 1, around.year, around.year + 1):
        try:
            start = date(y, m1, d1)
            end = date(y + (1 if (m2, d2) < (m1, d1) else 0), m2, d2)
        except ValueError:
            return None
        dist = 0 if start <= around <= end else min(abs((around - start).days), abs((around - end).days))
        if best is None or dist < best[0]:
            best = (dist, start, end)
    return best[1].isoformat(), best[2].isoformat()


def load_deals(path=DEALS_PATH):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")).get("deals", [])
    except (OSError, ValueError):
        return []


def add_deal(deals, entry):
    """New list with `entry` added. The same SKU + code pasted again REPLACES
    the earlier one (a newer email re-confirms the deal and resets its clock)."""
    key = (entry["sku"], entry["coupon_code"].upper())
    kept = [d for d in deals if (d.get("sku"), str(d.get("coupon_code", "")).upper()) != key]
    return kept + [entry]


def snapshot_rows(store, wanted, today):
    """(snapshot_date, {sku: [rows]}) from the newest dated snapshot in `store`,
    or (None, reason) when there is none fresh enough to vouch for today."""
    snaps = sorted(Path(store).glob("20*.jsonl")) if store and Path(store).is_dir() else []
    if not snaps:
        return None, f"no feed snapshot in {store}"
    snap = snaps[-1]
    try:
        sdate = date.fromisoformat(snap.stem)
    except ValueError:
        return None, f"snapshot {snap.name} has no date name"
    if (today - sdate).days > MAX_SNAPSHOT_AGE_DAYS:
        return None, f"newest snapshot {snap.name} is older than {MAX_SNAPSHOT_AGE_DAYS} days"
    index = {s: [] for s in wanted}
    with open(snap, encoding="utf-8") as fh:
        for line in fh:
            if not any(s in line.lower() for s in wanted):
                continue                     # cheap pre-filter on an ~84MB file
            try:
                row = json.loads(line)
            except ValueError:
                continue
            s = sku_of(row.get("product_url"))
            if s in index:
                index[s].append(row)
    return sdate, index


def _https(url):
    """An image URL safe to put on an https page; '' when there is none."""
    u = str(url or "").strip()
    if u.startswith("//"):
        u = "https:" + u
    if u.startswith("http://"):
        u = "https://" + u[len("http://"):]
    return u if u.startswith("https://") else ""


def our_link(feed_url, email_url):
    """The link a deal's button uses: the feed row's own tracked deep link when
    it is a prf.hn link on our account (it carries the site-wide creative ID
    and the exact product as its destination, so it lands where we checked),
    else the tracked link from Adorama's email."""
    f = str(feed_url or "")
    if "prf.hn/click" in f and CAMREF in f and sku_of(f):
        return f
    return email_url


def _feed_price(row):
    try:
        return float(str(row.get("price") or "").replace("$", "").replace(",", ""))
    except ValueError:
        return None


def _in_stock_new(row):
    stock = str(row.get("stock_status") or "").strip().lower()
    return str(row.get("condition")) == "N" and bool(stock) and "out" not in stock


def judge(deals, today, snapshot):
    """Split deals into (live, hidden). `snapshot` is snapshot_rows()'s result.
    hidden rows carry a `reason`. Pure: no I/O, no clock."""
    sdate, index = snapshot
    live, hidden = [], []
    for d in deals:
        def hide(reason):
            hidden.append(dict(d, reason=reason))
        try:
            sent = date.fromisoformat(d.get("sent_on", ""))
        except ValueError:
            hide("no valid sent_on date")
            continue
        age = (today - sent).days
        if age > MAX_AGE_DAYS:
            hide(f"sent {age} days ago (cap {MAX_AGE_DAYS})")
            continue
        ends = d.get("ends_on")
        if ends:
            try:
                if today > date.fromisoformat(ends):
                    hide(f"promotion ended {ends} (stated in Adorama's email)")
                    continue
            except ValueError:
                hide(f"bad ends_on {ends!r}")
                continue
        if sdate is None:
            hide(f"no fresh feed snapshot: {index}")
            continue
        rows = [r for r in index.get(d.get("sku"), []) if _in_stock_new(r)]
        if not rows:
            hide(f"{d.get('sku')} not listed New and in stock in the {sdate} feed")
            continue
        prices = [p for p in (_feed_price(r) for r in rows) if p is not None]
        orig = d.get("orig_price")
        if not any(abs(p - orig) <= PRICE_TOLERANCE for p in prices):
            hide(f"feed price {sorted(set(prices))} no longer matches the email's original ${orig:g}")
            continue
        # no check date on the row: it would change every night and turn the
        # page into a daily heartbeat commit; the page says "checked nightly"
        cap = sent + timedelta(days=MAX_AGE_DAYS)
        if ends:
            cap = min(cap, date.fromisoformat(ends))
        row = next((r for r in rows if abs((_feed_price(r) or -1) - orig) <= PRICE_TOLERANCE), rows[0])
        live.append(dict(d, expires_on=cap.isoformat(),
                         image_url=_https(row.get("image_url")),
                         link_url=our_link(row.get("product_url"), d.get("affiliate_url"))))
    live.sort(key=lambda d: (d["sent_on"], d["title"]), reverse=True)
    return live, hidden


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add a deal from a pasted Adorama email")
    a.add_argument("--email", required=True, help="file holding the email text ('-' = stdin)")
    a.add_argument("--sent-on", default=date.today().isoformat(),
                   help="date Adorama sent it, YYYY-MM-DD (default today)")
    a.add_argument("--card-id", default="", help="our card for this product, if any")
    a.add_argument("--ends-on", default="", help="promotion end date YYYY-MM-DD, when the "
                   "email states one (a 'MM/DD-MM/DD' line in the email is read automatically)")
    a.add_argument("--deals", default=str(DEALS_PATH))
    a.add_argument("--apply", action="store_true", help="write data/deals.json (default: dry run)")
    args = ap.parse_args(argv)

    text = sys.stdin.read() if args.email == "-" else Path(args.email).read_text(encoding="utf-8")
    entry, problems = parse_email(text)
    try:
        date.fromisoformat(args.sent_on)
    except ValueError:
        problems.append(f"--sent-on {args.sent_on!r} is not YYYY-MM-DD")
    entry["sent_on"] = args.sent_on
    window = entry.pop("window_mmdd", None)
    if args.ends_on:
        entry["ends_on"] = args.ends_on
    elif window and not problems:
        resolved = resolve_window(window, date.fromisoformat(args.sent_on))
        if resolved:
            entry["starts_on"], entry["ends_on"] = resolved
        else:
            problems.append(f"window {window} is not a real date range")
    if args.card_id:
        entry["card_id"] = args.card_id
    print(json.dumps(entry, indent=2))
    if problems:
        print("NOT ADDED:\n  - " + "\n  - ".join(problems), file=sys.stderr)
        return 1
    deals = add_deal(load_deals(args.deals), entry)
    if not args.apply:
        print(f"dry run: would write {len(deals)} deal(s) to {args.deals}")
        return 0
    Path(args.deals).write_text(json.dumps({"deals": deals}, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(deals)} deal(s) to {args.deals}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
