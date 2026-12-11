/*
 * deals-badge.js — the red/orange starburst that points to /deals/.
 * ================================================================
 * Loaded on every page. It shows ONLY while /deals/ has at least one live
 * deal (browser/deals/live.json, rewritten nightly by build_deals_page.py),
 * so it never sends a reader to an empty page. Not shown on /deals/ itself.
 *
 * Privacy (same line as beacon.js): no cookies, no storage, no IDs. The ×
 * hides it for this page view only. A click is NOT sent as an outbound event
 * (it is an internal link, and would pollute the affiliate-click counts);
 * it shows in Cloudflare Web Analytics as a /deals/ visit instead.
 */
(function () {
  'use strict';
  if (location.pathname.indexOf('/deals') === 0) return;
  if (!window.fetch) return;

  var CSS = [
    '.mdb{position:fixed;right:14px;bottom:14px;z-index:9000;width:132px;height:132px;',
    'font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}',
    '.mdb a.mdb-star{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;',
    'justify-content:center;text-align:center;text-decoration:none;color:#fff;',
    'background:radial-gradient(circle at 50% 45%,#ffb347 0%,#ff7a1a 45%,#e0201b 100%);',
    'clip-path:polygon(50% 0%,59% 13%,74% 5%,76% 21%,93% 21%,87% 36%,100% 46%,88% 56%,96% 72%,',
    '79% 74%,76% 91%,61% 85%,50% 100%,39% 85%,24% 91%,21% 74%,4% 72%,12% 56%,0% 46%,13% 36%,',
    '7% 21%,24% 21%,26% 5%,41% 13%);',
    'transform:rotate(-8deg);filter:drop-shadow(0 4px 8px rgba(160,20,0,.35));',
    'animation:mdb-pulse 2.6s ease-in-out infinite}',
    '.mdb a.mdb-star:hover{animation-play-state:paused;transform:rotate(-8deg) scale(1.06)}',
    '.mdb-top{font-size:12px;font-weight:800;line-height:1.05;letter-spacing:.02em;',
    'text-transform:uppercase;text-shadow:0 1px 2px rgba(120,0,0,.55);max-width:84px}',
    '.mdb-cta{margin-top:4px;font-size:10px;font-weight:700;background:#fff;color:#d0281b;',
    'border-radius:999px;padding:2px 7px}',
    '.mdb-x{position:absolute;top:-4px;right:-4px;width:22px;height:22px;border-radius:50%;',
    'border:0;background:#2b2b2b;color:#fff;font-size:14px;line-height:22px;cursor:pointer;padding:0}',
    '@keyframes mdb-pulse{0%,100%{transform:rotate(-8deg) scale(1)}50%{transform:rotate(-8deg) scale(1.07)}}',
    '@media (prefers-reduced-motion:reduce){.mdb a.mdb-star{animation:none}}',
    '@media (max-width:600px){.mdb{width:104px;height:104px;right:8px;bottom:8px}',
    '.mdb-top{font-size:10px;max-width:68px}.mdb-cta{font-size:9px}}',
    '@media print{.mdb{display:none}}'
  ].join('');

  function show(n) {
    var style = document.createElement('style');
    style.textContent = CSS;
    document.head.appendChild(style);

    var box = document.createElement('div');
    box.className = 'mdb';
    box.innerHTML =
      '<a class="mdb-star" href="/deals/" aria-label="Camera gear deals and coupon codes — ' +
      n + (n === 1 ? ' live deal' : ' live deals') + '">' +
      '<span class="mdb-top">Camera gear deals &amp; coupon codes!</span>' +
      '<span class="mdb-cta">Click here</span></a>' +
      '<button class="mdb-x" type="button" aria-label="Hide deals badge">&times;</button>';
    box.querySelector('.mdb-x').addEventListener('click', function () {
      box.parentNode.removeChild(box);
    });
    document.body.appendChild(box);
  }

  function start() {
    fetch('/deals/live.json', { cache: 'no-cache' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        var n = j && Array.isArray(j.deals) ? j.deals.length : 0;
        if (n > 0) show(n);
      })
      .catch(function () { /* no badge is the safe default */ });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
