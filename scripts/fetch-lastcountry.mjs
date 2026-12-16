// scripts/fetch-lastcountry.mjs
// Scrapes https://lastcountry.pages.dev/ Graveyard with Playwright (renders JS, no CORS issue in CI).
// Writes lastcountry.json. NEVER wipes existing data: if scrape finds <3 eliminations, keeps old file.
// Run: node scripts/fetch-lastcountry.mjs  (from repo root)
import fs from 'node:fs';
import { chromium } from 'playwright';

const OUT = 'lastcountry.json';
const KNOWN = {
  // Hard anchors from public reveals - never trust scrape to delete these.
  'Israel': { day: 1, votes: 561024, total: 708586 },
  'United States': { day: 2, votes: 274312, total: null },
  'India': { day: 3, votes: null, total: null },
};

function loadOld() {
  try {
    const j = JSON.parse(fs.readFileSync(OUT, 'utf-8'));
    return j.eliminated || {};
  } catch { return {}; }
}

const old = loadOld();
const merged = { ...KNOWN, ...old };

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
await page.goto('https://lastcountry.pages.dev/', { waitUntil: 'networkidle', timeout: 60000 });
await page.waitForTimeout(4000);

// Try every likely Graveyard selector - site is a SPA, DOM may change.
const candidates = await page.evaluate(() => {
  const text = document.body.innerText || '';
  const out = [];
  // 1) Any element mentioning "Graveyard" - grab its nearby text
  const all = Array.from(document.querySelectorAll('*'));
  for (const el of all) {
    const t = (el.innerText || '').trim();
    if (t && /graveyard/i.test(t) && t.length < 3000) out.push(t);
  }
  // 2) Full page text as fallback
  out.push(text.slice(0, 8000));
  return out;
});

// Country list - match against page text to find eliminated names in order.
// We look for "Day N" + country patterns, and for Graveyard list order.
const COUNTRIES = ['Afghanistan','Albania','Algeria','Andorra','Angola','Antigua and Barbuda','Argentina','Armenia','Australia','Austria','Azerbaijan','Bahamas','Bahrain','Bangladesh','Barbados','Belarus','Belgium','Belize','Benin','Bhutan','Bolivia','Bosnia and Herzegovina','Botswana','Brazil','Brunei','Bulgaria','Burkina Faso','Burundi','Cambodia','Cameroon','Canada','Cape Verde','Central African Republic','Chad','Chile','China','Colombia','Comoros','Congo','Costa Rica','Croatia','Cuba','Cyprus','Czech Republic','Denmark','Djibouti','Dominica','Dominican Republic','Ecuador','Egypt','El Salvador','Equatorial Guinea','Eritrea','Estonia','Eswatini','Ethiopia','Fiji','Finland','France','Gabon','Gambia','Georgia','Germany','Ghana','Greece','Grenada','Guatemala','Guinea','Guinea-Bissau','Guyana','Haiti','Honduras','Hungary','Iceland','India','Indonesia','Iran','Iraq','Ireland','Israel','Italy','Jamaica','Japan','Jordan','Kazakhstan','Kenya','Kiribati','Kuwait','Kyrgyzstan','Laos','Latvia','Lebanon','Lesotho','Liberia','Libya','Liechtenstein','Lithuania','Luxembourg','Madagascar','Malawi','Malaysia','Maldives','Mali','Malta','Marshall Islands','Mauritania','Mauritius','Mexico','Micronesia','Moldova','Monaco','Mongolia','Montenegro','Morocco','Mozambique','Myanmar','Namibia','Nauru','Nepal','Netherlands','New Zealand','Nicaragua','Niger','Nigeria','North Korea','North Macedonia','Norway','Oman','Pakistan','Palau','Palestine','Panama','Papua New Guinea','Paraguay','Peru','Philippines','Poland','Portugal','Qatar','Romania','Russia','Rwanda','Saint Kitts and Nevis','Saint Lucia','Saint Vincent and the Grenadines','Samoa','San Marino','Sao Tome and Principe','Saudi Arabia','Senegal','Serbia','Seychelles','Sierra Leone','Singapore','Slovakia','Slovenia','Solomon Islands','Somalia','South Africa','South Korea','South Sudan','Spain','Sri Lanka','Sudan','Suriname','Sweden','Switzerland','Syria','Taiwan','Tajikistan','Tanzania','Thailand','Timor-Leste','Togo','Tonga','Trinidad and Tobago','Tunisia','Turkey','Turkmenistan','Tuvalu','Uganda','Ukraine','United Arab Emirates','United Kingdom','United States','Uruguay','Uzbekistan','Vanuatu','Vatican City','Venezuela','Vietnam','Yemen','Zambia','Zimbabwe'];
// Also accept common aliases the site might use
const ALIASES = { 'USA': 'United States', 'US': 'United States', 'UK': 'United Kingdom', 'UAE': 'United Arab Emirates', 'Palestina': 'Palestine' };

let found = [];
for (const chunk of candidates) {
  // Pattern: "Day 1 ... Israel" / "Day 2 ... United States" - day number near country
  for (const m of chunk.matchAll(/Day\s*(\d+)\D{0,80}?([A-Z][A-Za-z \-']+)/g)) {
    const day = parseInt(m[1], 10);
    let name = m[2].trim();
    if (ALIASES[name]) name = ALIASES[name];
    if (COUNTRIES.includes(name) && day >= 1 && day <= 250) found.push({ name, day });
  }
  // Pattern: country + "Day N" or "Day N - Country" already covered. Also look for ordered Graveyard list: if chunk is a Graveyard block, countries appear in elimination order.
  if (/graveyard/i.test(chunk)) {
    const inOrder = [];
    for (const c of COUNTRIES) { const idx = chunk.indexOf(c); if (idx >= 0) inOrder.push({ name: c, idx }); }
    inOrder.sort((a,b) => a.idx - b.idx);
    // Only trust Graveyard order if it starts with Israel, USA, India (known Day 1-3)
    if (inOrder.length >= 3 && inOrder[0].name === 'Israel' && inOrder[1].name === 'United States' && inOrder[2].name === 'India') {
      inOrder.forEach((it, i) => found.push({ name: it.name, day: i + 1 }));
    }
  }
}

// Deduplicate, earliest day wins
const byName = new Map();
for (const f of found) { if (!byName.has(f.name) || f.day < byName.get(f.name).day) byName.set(f.name, f); }
for (const [name, f] of byName) {
  if (!merged[name]) merged[name] = { day: f.day, votes: null, total: null };
  else if (!merged[name].day) merged[name].day = f.day;
}

await browser.close();

// Safety: never write fewer than the known 3. If scrape found nothing new, keep old file (still counts as success - no wipe).
if (Object.keys(merged).length < 3) {
  console.log('Scrape found <3 eliminations, keeping existing lastcountry.json');
  process.exit(0);
}

const out = {
  source: 'lastcountry.pages.dev',
  updated: new Date().toISOString(),
  note: 'Auto-scraped Graveyard hourly by GitHub Action. Elimination order only - votes secret.',
  eliminated: merged,
};
fs.writeFileSync(OUT, JSON.stringify(out, null, 2) + '\n');
console.log('Wrote lastcountry.json with', Object.keys(merged).length, 'eliminated:', Object.keys(merged).join(', '));
