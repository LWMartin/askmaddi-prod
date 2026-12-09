/**
 * Node test for cards.js matchCards — which review cards a search shows.
 * Run: node browser/js/test_card_match.mjs   (from the repo root)
 *
 * Guards the 2026-12-09 defect: "film for fujifilm instax mini" showed all 28
 * Fujifilm cards, because a query with no model number matched any card on
 * the brand alone. A query asking for a kind we don't card (film, strap, cap,
 * battery …) now shows only the exact product it fits, named after "for".
 * (Imports cards.js, which imports './precise.js?v=N'; node resolves that, so
 * run it from a copy with the ?v= stripped, as the runner below does.)
 */
import fs from 'fs';
import os from 'os';
import path from 'path';
import { fileURLToPath, pathToFileURL } from 'url';

const here = path.dirname(fileURLToPath(import.meta.url));
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'cardmatch-'));
for (const f of ['cards.js', 'precise.js']) {
    fs.writeFileSync(path.join(tmp, f),
        fs.readFileSync(path.join(here, f), 'utf8').replace(/\.js\?v=\d+/g, '.js'));
}
const { matchCards } = await import(pathToFileURL(path.join(tmp, 'cards.js')).href);

const card = (display_name, brand, category, subcategory = '') =>
    ({ display_name, brand, category, subcategory });
const manifest = { cards: [
    card('Fujifilm X-T4', 'Fujifilm', 'Body', 'Mirrorless'),
    card('Fujifilm X100VI', 'Fujifilm', 'Body', 'Compact'),
    card('Fujifilm XF 23mm f/1.4 R', 'Fujifilm', 'Lens', 'Prime'),
    card('Sony A7 IV', 'Sony', 'Body', 'Mirrorless'),
    card('Sony A7R IV', 'Sony', 'Body', 'Mirrorless'),
    card('Sigma 35mm f/1.4 DG DN Art', 'Sigma', 'Lens', 'Prime'),
    card('Nikon FE2', 'Nikon', 'Body', 'Film'),
    card('Nikon Z8', 'Nikon', 'Body', 'Mirrorless'),
    card('DJI Mini 4 Pro', 'DJI', 'Drone'),
    card('DJI Osmo Action 5 Pro', 'DJI', 'Action_Cam'),
    card('DJI RS 4', 'DJI', 'Gimbal'),
    card('Peak Design Travel Tripod', 'Peak Design', 'Support', 'Tripod'),
] };

let fails = 0;
function shows(query, want) {
    const got = matchCards(query, manifest).map(c => c.display_name).sort();
    const w = [...want].sort();
    if (JSON.stringify(got) !== JSON.stringify(w)) {
        console.error(`FAIL "${query}"\n  got  ${JSON.stringify(got)}\n  want ${JSON.stringify(w)}`);
        fails++;
    }
}
const FUJI = ['Fujifilm X-T4', 'Fujifilm X100VI', 'Fujifilm XF 23mm f/1.4 R'];

// --- the defect: a kind we don't card never pulls cards in by brand ---------
shows('Film for fugifilm instax mini', []);
shows('film for fujifilm instax mini', []);
shows('fujifilm instax mini film', []);
shows('instax mini 12', []);                 // not the DJI Mini drone
shows('strap for nikon', []);
shows('lens cap for sigma', []);             // head is "cap", not "lens"
shows('35mm film', []);                      // not every 35mm lens

// --- an accessory FOR an exact model shows that model's card ----------------
shows('battery for sony a7 iv', ['Sony A7 IV']);   // not the A7R IV
shows('lens cap for sigma 35mm', ['Sigma 35mm f/1.4 DG DN Art']);

// --- camera queries that share a word with the list stay camera queries -----
shows('film camera', ['Nikon FE2']);
shows('fujifilm', FUJI);                     // brand alone: all of that brand
shows('fujifilm cameras', ['Fujifilm X-T4', 'Fujifilm X100VI']);
shows('fujifilm x100vi', ['Fujifilm X100VI']);
shows('sony a7 iv', ['Sony A7 IV']);
shows('sigma 35mm lens', ['Sigma 35mm f/1.4 DG DN Art']);
shows('travel tripod under $400', ['Peak Design Travel Tripod']);

// --- drones / gimbals are their own categories ------------------------------
shows('dji drone', ['DJI Mini 4 Pro']);
shows('dji gimbal', ['DJI RS 4']);

fs.rmSync(tmp, { recursive: true, force: true });
if (fails) { console.error(`${fails} failing`); process.exit(1); }
console.log('card match: all pass');
