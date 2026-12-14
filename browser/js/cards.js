/* AskMaddi — Review Card Grid Renderer
 * Loads cards-manifest.json and renders teaser cards on the homepage.
 * Also exports matching utilities for search results integration (Phase 5).
 */

import { relevance } from './precise.js?v=7';

const MANIFEST_URL = 'cards-manifest.json';
let _manifestCache = null;

// Category display metadata for the anchor nav + section headings. Keyed by the
// card's own lowercase category. Order here is only a fallback — the buckets
// follow the manifest, which build_site already groups body -> lens -> support.
const CATEGORY_META = {
    body: { id: 'cat-bodies', label: 'Bodies', one: 'Body', noun: 'bodies' },
    lens: { id: 'cat-lenses', label: 'Lenses', one: 'Lens', noun: 'lenses' },
    support: { id: 'cat-support', label: 'Support', one: 'Support', noun: 'support items' },
    drone: { id: 'cat-drones', label: 'Drones', one: 'Drone', noun: 'drones' },
    action_cam: { id: 'cat-action-cams', label: 'Action cams', one: 'Action cam', noun: 'action cams' },
    gimbal: { id: 'cat-gimbals', label: 'Gimbals', one: 'Gimbal', noun: 'gimbals' },
    flash: { id: 'cat-flash', label: 'Flash', one: 'Flash', noun: 'flashes' },
    accessories: { id: 'cat-accessories', label: 'Accessories', one: 'Accessory', noun: 'accessories' },
};

// Categories with only a handful of cards share one homepage section until
// they grow: a "Flash (1)" tab made the catalog look thin (Lee, 2026-12-14).
// Only the homepage grouping changes; each card keeps its own category.
const HOME_GROUP = { support: 'accessories', gimbal: 'accessories', flash: 'accessories' };

// Tiles shown per category before "Show all": the full grid made the homepage
// a ~45,000px scroll (2026-12-08). The rest render on demand, in place.
// Four on a phone, where the grid is one column.
const SECTION_PREVIEW = (typeof matchMedia === 'function'
    && matchMedia('(max-width: 640px)').matches) ? 4 : 8;

// Mirror of build_site.retailer_from_url for the client-rendered tiles: the
// beacon needs data-retailer to attribute a click (the gateway whitelists too).
function retailerOf(url) {
    let host = '';
    try { host = new URL(url, location.href).hostname.toLowerCase(); } catch (e) { return 'other'; }
    if (host === 'prf.hn' || host.endsWith('.prf.hn') || host.endsWith('adorama.com')) return 'adorama';
    if (host.endsWith('ebay.com')) return 'ebay';
    if (host.endsWith('amazon.com')) return 'amazon';
    return 'other';
}

function prettyCategory(cat) {
    const meta = CATEGORY_META[(cat || '').toLowerCase()];
    return meta ? meta.one : (cat || '').replace(/_/g, ' ');
}

/**
 * Load the card manifest (cached after first fetch).
 */
export async function loadManifest() {
    if (_manifestCache) return _manifestCache;
    try {
        const resp = await fetch(MANIFEST_URL);
        if (!resp.ok) return null;
        _manifestCache = await resp.json();
        return _manifestCache;
    } catch (e) {
        console.warn('Cards manifest not available:', e.message);
        return null;
    }
}

/**
 * Render a single sentiment axis bar.
 * Axes may carry a `role` (most_discussed / highest_rated / lowest_rated)
 * rendered as a micro-label above the bar. Entries without a role (older
 * manifest entries, sparse-card fallback fills) render exactly as before.
 */
const AXIS_ROLE_LABELS = {
    most_discussed: ['most discussed', 'role-volume'],
    highest_rated: ['highest rated', 'role-high'],
    // Renamed from biggest_gripe 2026-07-28: the role is the low end of the
    // same positive-share measure as highest_rated, not a criticism claim.
    lowest_rated: ['lowest rated', 'role-low'],
};

function renderAxisBar(axis) {
    const { pos, neg, total } = axis;
    if (!total) return '';
    // neu arrives on the manifest from 2026-07-28; older entries are derived
    // rather than assumed away, so the triple is always complete.
    const neu = axis.neu != null ? axis.neu : Math.max(0, total - pos - neg);
    const posPct = Math.round((pos / total) * 100);
    const negPct = Math.round((neg / total) * 100);
    const neuPct = Math.max(0, 100 - posPct - negPct);
    // The visible figure is a positive share in a 36px slot. It travels with
    // its siblings in the accessible label so the number is never a bare,
    // unqualified share -- same rule the card body follows.
    const grounded = `${posPct}% positive, ${neuPct}% neutral, ${negPct}% negative of ${total} claims`;

    const roleMeta = AXIS_ROLE_LABELS[axis.role];
    const roleHtml = roleMeta
        ? `<span class="axis-role ${roleMeta[1]}">${roleMeta[0]}</span>`
        : '';

    return `
        <div class="axis-group">
            ${roleHtml}
            <div class="axis-row">
                <span class="axis-label">${axis.axis}</span>
                <div class="axis-bar">
                    <div class="bar-pos" style="width: ${posPct}%"></div>
                    <div class="bar-neg" style="width: ${negPct}%"></div>
                </div>
                <span class="axis-pct" title="${grounded}" aria-label="${grounded}"><b class="pct-pos">${posPct}</b><i>/</i><b class="pct-neu">${neuPct}</b><i>/</i><b class="pct-neg">${negPct}</b></span>
            </div>
        </div>
    `;
}

/**
 * Format price for display. Returns "Check price" if zero/null.
 */
function formatPrice(price) {
    if (!price || price <= 0) return '';
    return '$' + price.toLocaleString('en-US', { maximumFractionDigits: 0 });
}

/**
 * Render a single teaser card.
 */
function renderTeaserCard(card, opts = {}) {
    const axes = (card.top_axes || []).slice(0, 3).map(renderAxisBar).join('');
    const heroClass = opts.hero ? ' teaser-card--hero' : '';
    const heroBadge = opts.hero ? '<span class="hero-badge">★ Latest</span>' : '';

    const imageContent = card.image_thumb
        ? `<img src="${card.image_thumb}" alt="${card.display_name}" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='block'"><div class="image-placeholder" style="display:none">📷</div>`
        : `<div class="image-placeholder">📷</div>`;

    // "$699 new" / "$525 used" when priced; otherwise a plain verb rather than
    // the old "Check price new" (a price word with no price).
    const newPrice = formatPrice(card.pricing?.new_price);
    const usedPrice = formatPrice(card.pricing?.used_price);
    const newLabel = newPrice ? `${newPrice} new` : 'Check price';
    const usedLabel = usedPrice ? `${usedPrice} used` : 'See used';
    const cat = (card.category || 'unknown').toLowerCase();

    const newUrl = card.pricing?.new_url || '#';
    const usedUrl = card.pricing?.used_url || '#';

    // Amazon rung — omitted entirely when the build emitted no URL (absent-list
    // card). The label is a CONSTANT: we hold no Creators API credentials, so
    // Amazon price / rating / review count may not be displayed. Never swap
    // this for formatPrice(...) — see the doctrine block in build_site.py.
    const amazonUrl = card.pricing?.amazon_url || '';
    const amazonBtn = amazonUrl
        ? `<a href="${amazonUrl}" target="_blank" rel="nofollow noopener sponsored"
              data-out data-retailer="amazon" data-category="${cat}" class="btn-affiliate btn-buy-amazon">
               See price on Amazon
           </a>`
        : '';

    return `
        <article class="teaser-card${heroClass}">
            ${heroBadge}
            <div class="card-image">
                ${imageContent}
                <a href="${card.card_url || '#'}#sources" class="source-badge" title="See all ${card.source_count} source reviews">${card.source_count} reviews</a>
            </div>
            <div class="card-body">
                <h3 class="product-name">${card.display_name}</h3>
                <p class="product-meta">${[card.brand, prettyCategory(card.category), card.subcategory].filter(Boolean).join(' · ')}</p>

                <div class="axes-list">
                    ${axes}
                </div>
                ${axes ? '<p class="axis-legend">% <span class="pct-pos">positive</span> / <span class="pct-neu">neutral</span> / <span class="pct-neg">negative</span></p>' : ''}

                <div class="card-actions">
                    <a href="${newUrl}" target="_blank" rel="nofollow noopener sponsored" class="btn-affiliate btn-buy-new"
                       data-out data-retailer="${retailerOf(newUrl)}" data-category="${cat}">
                        ${newLabel}
                    </a>
                    <a href="${usedUrl}" target="_blank" rel="nofollow noopener sponsored" class="btn-affiliate btn-buy-used"
                       data-out data-retailer="${retailerOf(usedUrl)}" data-category="${cat}">
                        ${usedLabel}
                    </a>
                    ${amazonBtn}
                </div>
            </div>
            <a href="${card.card_url || '#'}" class="card-link">View full review card →</a>
        </article>
    `;
}

/**
 * Render the card grid into a container element.
 */
export async function renderCardGrid(containerSelector) {
    const manifest = await loadManifest();
    if (!manifest || !manifest.cards || manifest.cards.length === 0) return;

    const container = document.querySelector(containerSelector);
    if (!container) return;

    // Own the whole review-cards region: the first (newest) card is pulled out
    // as a full-width hero, the rest are grouped into category sections with an
    // anchor nav. Hidden by default until we have cards.
    const section = container.closest('.review-cards');
    if (!section) return;
    section.style.display = 'block';

    const cards = manifest.cards;
    const hero = cards[0];
    const rest = cards.slice(1);

    // Bucket the rest by category, preserving the manifest order (build_site
    // already grouped body -> lens -> support, newest-first within each).
    const buckets = [];
    const byKey = {};
    for (const card of rest) {
        const own = (card.category || 'other').toLowerCase();
        const key = HOME_GROUP[own] || own;
        const meta = CATEGORY_META[key]
            || { id: 'cat-' + key.replace(/\s+/g, '-'), label: (card.category || 'Other') };
        if (!byKey[key]) {
            byKey[key] = { key, id: meta.id, label: meta.label, cards: [] };
            buckets.push(byKey[key]);
        }
        byKey[key].cards.push(card);
    }

    // Nav only earns its space when there's more than one section to jump to.
    const navHtml = buckets.length > 1
        ? `<nav class="cat-nav" aria-label="Jump to category">
               ${buckets.map(b =>
                   `<a href="#${b.id}" data-cat="${b.id}">${b.label}<span class="cat-count">${b.cards.length}</span></a>`
               ).join('')}
           </nav>`
        : '';

    const heroHtml = `
        <div class="hero-feature">${renderTeaserCard(hero, { hero: true })}</div>
        <hr class="hero-rule">`;

    const sectionsHtml = buckets.map(b => {
        const more = b.cards.length - SECTION_PREVIEW;
        const noun = (CATEGORY_META[b.key] || {}).noun || b.label.toLowerCase();
        return `
        <section class="cat-section" id="${b.id}">
            <h3 class="cat-heading">${b.label}</h3>
            <div class="card-grid">${b.cards.slice(0, SECTION_PREVIEW).map(c => renderTeaserCard(c)).join('')}</div>
            ${more > 0 ? `<button type="button" class="cat-more" data-cat-key="${b.key}">Show all ${b.cards.length} ${noun}</button>` : ''}
        </section>`;
    }).join('');

    section.innerHTML =
        '<h2 class="section-heading">Recent review comparisons</h2>'
        + navHtml + heroHtml + sectionsHtml;

    // "Show all": render the rest of that section in place, then drop the button.
    section.querySelectorAll('.cat-more').forEach(btn => {
        btn.addEventListener('click', () => {
            const b = byKey[btn.getAttribute('data-cat-key')];
            const grid = btn.previousElementSibling;
            grid.insertAdjacentHTML('beforeend',
                b.cards.slice(SECTION_PREVIEW).map(c => renderTeaserCard(c)).join(''));
            btn.remove();
        });
    });

    _initScrollSpy(section);
    _initToTop();
}

// Highlight the nav link for the category section currently in view.
function _initScrollSpy(section) {
    const nav = section.querySelector('.cat-nav');
    if (!nav || !('IntersectionObserver' in window)) return;
    const links = new Map();
    nav.querySelectorAll('a[data-cat]').forEach(a => links.set(a.dataset.cat, a));
    const obs = new IntersectionObserver((entries) => {
        entries.forEach(e => {
            if (!e.isIntersecting) return;
            links.forEach(a => a.classList.remove('active'));
            const a = links.get(e.target.id);
            if (a) a.classList.add('active');
        });
    }, { rootMargin: '-40% 0px -55% 0px', threshold: 0 });
    section.querySelectorAll('.cat-section').forEach(s => obs.observe(s));
}

// A floating back-to-top button, injected once and shown past a scroll threshold.
function _initToTop() {
    let btn = document.getElementById('to-top');
    if (!btn) {
        btn = document.createElement('button');
        btn.id = 'to-top';
        btn.className = 'to-top';
        btn.type = 'button';
        btn.setAttribute('aria-label', 'Back to top');
        btn.innerHTML = '↑';
        btn.addEventListener('click', () => window.scrollTo({ top: 0, behavior: 'smooth' }));
        document.body.appendChild(btn);
    }
    const onScroll = () => btn.classList.toggle('visible', window.scrollY > 400);
    window.addEventListener('scroll', onScroll, { passive: true });
    onScroll();
}

/**
 * Match a search query against card identity fields, using the SAME
 * model-anchored relevance as the marketplace results (precise.js `relevance`):
 * every model token must match exactly and glued forms are normalized, so
 * "r6ii" and "r6 ii" both surface the Canon R6 II card — and only the R6 II,
 * not the R6 III. Returns matching cards, best-first.
 */
// Category intent: a query word that names a product class restricts the cards
// to that class, keyed to the card `category` value (Body/Lens/Support/
// Action_Cam). So "sony full frame camera" shows Bodies (not the Sony lenses that
// merely share "Sony"), "sigma 35mm lens" shows Lenses. A query with no such word
// is unrestricted.
const CATEGORY_INTENT = {
    camera: ['body', 'action_cam'], cameras: ['body', 'action_cam'],
    body: ['body'], bodies: ['body'], mirrorless: ['body'], dslr: ['body'], slr: ['body'],
    lens: ['lens'], lenses: ['lens'],
    tripod: ['support'], tripods: ['support'], support: ['support'], monopod: ['support'],
    // drones / gimbals / flashes are their own card categories (they were once
    // folded into action_cam; "dji drone" then surfaced Osmo action cams, not drones)
    gimbal: ['gimbal'], gimbals: ['gimbal'], drone: ['drone'], drones: ['drone'],
    flash: ['flash'], flashes: ['flash'], speedlight: ['flash'],
    action: ['action_cam'],
};

// Kinds of product we do NOT card: accessories, consumables, and the instant /
// print lines. A query whose head is one of these is asking for THAT thing, so
// a brand or a stray word ("fujifilm", "mini") must not pull in review cards:
// "film for fujifilm instax mini" once showed all 28 Fujifilm cards. Words that
// also describe cameras ("light", "screen", "grip", "kit", "mic") are left out
// on purpose: "low light camera" and "flip screen camera" are camera queries.
const UNCARDED_KINDS = new Set([
    'film', 'films', 'instax', 'polaroid', 'printer', 'printers', 'paper', 'ink',
    'strap', 'straps', 'battery', 'batteries', 'charger', 'chargers',
    'cap', 'caps', 'hood', 'hoods', 'filter', 'filters', 'adapter', 'adapters',
    'bag', 'bags', 'backpack', 'backpacks', 'case', 'cases', 'cage', 'cages',
    'plate', 'plates', 'cable', 'cables', 'memory', 'sd', 'sdxc', 'microsd',
    'cfexpress', 'card', 'cards', 'protector', 'protectors', 'cleaning',
]);

// What a query is asking for. With "for" ("film for fujifilm instax mini"), the
// thing sought is BEFORE it and the product it fits is AFTER it; without "for",
// the sought thing is the query itself. A query is FOREIGN when the sought part
// names an uncarded kind and its head word (last non-number word) is not a kind
// we card: "film camera" asks for a camera, "lens cap" asks for a cap.
function queryIntent(qTokens) {
    const forAt = qTokens.indexOf('for');
    const sought = forAt > 0 ? qTokens.slice(0, forAt) : qTokens;
    const host = forAt > 0 ? qTokens.slice(forAt + 1) : [];
    const words = sought.filter(t => !/^\d+$/.test(t));
    const head = words[words.length - 1] || '';
    const foreign = !CATEGORY_INTENT[head] && sought.some(t => UNCARDED_KINDS.has(t));
    return { foreign, host };
}

export function matchCards(query, manifest) {
    if (!manifest || !manifest.cards || !query) return [];

    let qTokens = (query.toLowerCase().match(/[a-z0-9]+/g) || []);

    // A foreign query (an accessory / consumable we don't card) shows a card
    // only for the exact product it FITS, named by model after "for"
    // ("battery for sony a7 iv" -> the A7 IV card); never a brand-wide or
    // loose-word match, and nothing at all without a "for <model>".
    const intent = queryIntent(qTokens);
    if (intent.foreign) {
        query = intent.host.join(' ');      // empty host -> no model token -> []
        qTokens = intent.host;
        if (!qTokens.some(t => /[a-z]/.test(t) && /\d/.test(t))) return [];
    }

    // Brand agreement: if the query names a brand we card, ONLY that brand's
    // cards qualify — so "sony full frame camera" never surfaces a GoPro card.
    const brandSet = new Set(
        manifest.cards.map(c => (c.brand || '').toLowerCase()).filter(Boolean));
    const queryBrands = qTokens.filter(t => brandSet.has(t));

    // Category intent: union of the classes named in the query (empty = any).
    const wantedCats = new Set();
    for (const t of qTokens) for (const c of (CATEGORY_INTENT[t] || [])) wantedCats.add(c);

    const scored = manifest.cards.map(card => {
        const haystack = [
            card.display_name,
            card.brand,
            card.category,
            card.subcategory
        ].filter(Boolean).join(' ');
        return { card, s: relevance(query, haystack) };
    });

    return scored
        .filter(x => x.s > 0)          // relevance() rejects with -1
        .filter(x => queryBrands.length === 0
            || queryBrands.includes((x.card.brand || '').toLowerCase()))
        .filter(x => wantedCats.size === 0
            || wantedCats.has((x.card.category || '').toLowerCase()))
        .sort((a, b) => b.s - a.s)
        .map(x => x.card);
}

/**
 * Render matched cards in the search results area.
 * Call this from the results state when cards match the query.
 */
// ─── Gear guides in search ────────────────────────────────────────────────
// cards-manifest.json carries `guides` (build_site --manifest): one per
// /gear-for/ page, with its use-case name and the kind it ranks (body | lens).
// A search names a guide's use case -> link that guide above the review cards
// ("camera for street photography" -> Cameras for Street Photography).
// Triggers are the words of the guide's OWN name and id — never its search
// aliases, whose generic words ("compact", "low", "light") span several
// guides. "action" is not a trigger: it names action cameras (Osmo Action);
// "sports" still reaches Sports & Action.
const GUIDE_GENERIC = new Set(['cameras', 'camera', 'lenses', 'lens', 'for', 'and',
    'photography', 'action']);
const stem = w => (w.length > 3 && w.endsWith('s') ? w.slice(0, -1) : w);

export function matchGuides(query, manifest) {
    const guides = (manifest && manifest.guides) || [];
    if (!query || !guides.length) return [];
    const qTokens = query.toLowerCase().match(/[a-z0-9]+/g) || [];
    if (queryIntent(qTokens).foreign) return [];
    const qStems = new Set(qTokens.map(stem));
    // The kinds the query asks for; none named -> any kind of guide fits.
    const kinds = new Set();
    for (const t of qTokens) {
        for (const c of (CATEGORY_INTENT[t] || [])) kinds.add(c);
    }
    const out = [];
    for (const g of guides) {
        if (kinds.size && !kinds.has(g.kind)) continue;
        const words = `${g.name} ${g.topic}`.toLowerCase().match(/[a-z0-9]+/g) || [];
        const triggers = words.filter(w => !GUIDE_GENERIC.has(w)).map(stem);
        if (triggers.some(w => qStems.has(w))) out.push(g);
    }
    return out;
}

// A use-case search ("best lens for street") once showed every lens card the
// category filter let through (153). When the query names a guide's use case
// and no model number, the cards shown are that guide's top-ranked ones, in
// its rank order, kept to the brand the query names (if any).
export function queryHasModel(query) {
    return (String(query).toLowerCase().match(/[a-z0-9]+/g) || [])
        .some(t => /[a-z]/.test(t) && /\d/.test(t));
}

export function guideCards(guides, query, manifest, limit = 8) {
    const byId = new Map(((manifest && manifest.cards) || []).map(c => [c.card_id, c]));
    const brands = new Set(((manifest && manifest.cards) || [])
        .map(c => (c.brand || '').toLowerCase()).filter(Boolean));
    const qBrands = (String(query).toLowerCase().match(/[a-z0-9]+/g) || [])
        .filter(t => brands.has(t));
    const out = [], seen = new Set();
    for (const g of guides) {
        for (const id of (g.ranked || [])) {
            const c = byId.get(id);
            if (!c || seen.has(id)) continue;
            if (qBrands.length && !qBrands.includes((c.brand || '').toLowerCase())) continue;
            seen.add(id);
            out.push(c);
        }
    }
    return out.slice(0, limit);
}

export function renderMatchedGuides(guides, containerSelector) {
    const container = document.querySelector(containerSelector);
    if (!container) return;
    if (!guides.length) { container.style.display = 'none'; container.innerHTML = ''; return; }
    const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    container.style.display = 'block';
    container.innerHTML = guides.map(g =>
        `<a class="guide-callout" href="${esc(g.url)}">` +
        `<span class="guide-callout-label">Gear guide</span> ` +
        `<span class="guide-callout-title">${esc(g.title)}</span> ` +
        `<span class="guide-callout-sub">ranked on reviewer evidence →</span></a>`).join('');
}

export function renderMatchedCards(cards, containerSelector) {
    const container = document.querySelector(containerSelector);
    if (!container || !cards.length) {
        if (container) container.style.display = 'none';
        return;
    }

    container.style.display = 'block';
    container.innerHTML = `
        <h3 class="section-heading">★ AskMaddi Review Cards</h3>
        <div class="card-grid">
            ${cards.map(renderTeaserCard).join('')}
        </div>
    `;
}
