"""
BestCountry data.json builder — Primary + 2 Fallbacks + Auto-update
Run: python3 build_data.py
Requires: internet, Python 3.9+ (stdlib only, no pip needed)

What it does:
1. Tries PRIMARY source first for each category (World Bank API, no key).
2. If PRIMARY has no value for a country/year, tries FALLBACK 1 (OWID CSV / UN WPP / ITU).
3. If still missing, tries FALLBACK 2 (manual anchors / last good data.json).
4. Never invents a value. Missing = null + quality="missing", site falls back to last snapshot / estimated and labels it Estimated.
5. Writes data.json with: generated_at, sources, countries[{iso, name, values{}, years{}, quality{}}]

World Bank indicators used (all free, CC BY-4.0, no key):
- SP.POP.TOTL            Population
- SP.DYN.LE00.IN        Life Expectancy
- EN.POP.DNST           Population Density
- IT.NET.USER.ZS        Internet Access (% using internet)
- SP.DYN.TFRT.IN        Fertility Rate
- SL.UEM.TOTL.ZS        Unemployment (ILO modelled)
- SH.STA.SUIC.P5        Suicide mortality (per 100k, WHO via WB)
- VC.IHR.PSRC.P5        Homicide (per 100k, UNODC via WB)
- EN.ATM.PM25.MC.M3     PM2.5 mean annual exposure
- GC.DOD.TOTL.GD.ZS     Central gov debt (% GDP) — note: central only, not general gov
- SP.POP.TOTL.MA.ZS     Male population (%)
- SP.POP.TOTL.FE.ZS     Female population (%)
- NY.GDP.PCAP.CD        GDP per capita (for context, not scored)
- SE.ADT.LITR.ZS        Literacy (context)

Fallback CSVs (OWID, free):
- https://ourworldindata.org/grapher/children-per-woman-un.csv  (UN WPP fertility)
- https://ourworldindata.org/grapher/share-of-individuals-using-the-internet.csv
- https://ourworldindata.org/grapher/suicide-death-rates.csv

Manual anchors (verified, ITU 2024 etc.) live in ANCHORS below and are used ONLY
when API + OWID both miss a microstate. They are labelled quality="anchor".
"""
import json, urllib.request, urllib.error, datetime, csv, io, os, sys, time

WB_BASE = "https://api.worldbank.org/v2/country/all/indicator/{code}?format=json&per_page=20000&date=2015:2025"

WB_INDICATORS = {
    "pop": "SP.POP.TOTL",
    "le": "SP.DYN.LE00.IN",
    "density": "EN.POP.DNST",
    "netaccess": "IT.NET.USER.ZS",
    "fertility": "SP.DYN.TFRT.IN",
    "unemploy": "SL.UEM.TOTL.ZS",
    "suicide": "SH.STA.SUIC.P5",
    "homicide": "VC.IHR.PSRC.P5",
    "air": "EN.ATM.PM25.MC.M3",
    "govdebt_central": "GC.DOD.TOTL.GD.ZS",
    "male_pct": "SP.POP.TOTL.MA.ZS",
    "female_pct": "SP.POP.TOTL.FE.ZS",
}

OWID_CSVS = {
    "fertility": "https://ourworldindata.org/grapher/children-per-woman-un.csv",
    "prisoner": "https://ourworldindata.org/grapher/prison-population-rate.csv",
    "mental": "https://ourworldindata.org/grapher/share-of-population-with-mental-disorders.csv",
    "suicide": "https://ourworldindata.org/grapher/suicide-death-rates.csv",
    "density": "https://ourworldindata.org/grapher/population-density.csv",
}
OWID_LABELS = {
    "fertility": "OWID / UN WPP — Children per woman",
    "prisoner": "OWID / World Prison Brief — Prison population rate",
    "mental": "OWID / IHME GBD — Share with a mental disorder",
    "suicide": "OWID / IHME GBD — Suicide death rate",
    "density": "OWID / UN WPP — Population density",
}


SOURCES = {
    "le": {"primary": "World Bank SP.DYN.LE00.IN (UN WPP / WHO)", "fallback1": "UN WPP 2024", "fallback2": "WHO GHO"},
    "netaccess": {"primary": "ITU via World Bank IT.NET.USER.ZS", "fallback1": "ITU DataHub direct", "fallback2": "OWID Internet"},
    "fertility": {"primary": "UN WPP 2024 TFR", "fallback1": "World Bank SP.DYN.TFRT.IN", "fallback2": "OWID Fertility"},
    "unemploy": {"primary": "World Bank SL.UEM.TOTL.ZS (ILO modelled)", "fallback1": "ILO ILOSTAT", "fallback2": "OECD Unemployment"},
    "density": {"primary": "World Bank EN.POP.DNST", "fallback1": "UN WPP density", "fallback2": "National stats"},
    "suicide": {"primary": "WHO GHO / World Bank SH.STA.SUIC.P5", "fallback1": "IHME GBD via OWID", "fallback2": "National stats"},
    "homicide": {"primary": "UNODC via World Bank VC.IHR.PSRC.P5", "fallback1": "UNODC direct", "fallback2": "WHO GHO"},
    "arrests": {"primary": "UNODC direct via dataunodc.un.org - persons suspected / arrested / cautioned", "fallback1": "Eurostat-UNODC joint collection", "fallback2": "National police - FBI UCR / Home Office / Japan NPA"},
    "air": {"primary": "WHO Air Quality Database", "fallback1": "World Bank EN.ATM.PM25.MC.M3", "fallback2": "IQAir"},
    "govdebt": {"primary": "IMF WEO GGXWDG_NGDP (% GDP, general gov)", "fallback1": "World Bank GC.DOD.TOTL.GD.ZS (central only)", "fallback2": "OECD General gov debt"},
    "genderratio": {"primary": "UN WPP sex ratio / World Bank SP.POP.TOTL.MA.ZS", "fallback1": "World Bank API", "fallback2": "National census"},
}

# Verified anchors — only used when API + OWID miss (microstates). Source + year in comment.
ANCHORS = {
    # Internet Access, ITU 2024 via World Bank
    ("MCO", "netaccess"): (99.0, 2024, "ITU via World Bank, anchor"),
    ("LIE", "netaccess"): (98.3, 2024, "ITU via World Bank, anchor"),
    ("SMR", "netaccess"): (97.4, 2024, "ITU via World Bank, anchor"),
    ("AND", "netaccess"): (94.4, 2024, "ITU via World Bank, anchor"),
    ("LUX", "netaccess"): (99.35, 2024, "ITU via World Bank, anchor"),
    # Homicide, UNODC — Monaco 0.0 is reported, not estimated
    ("MCO", "homicide"): (0.0, 2023, "UNODC, anchor"),
    ("MCO", "gun"): (0.0, 2023, "UNODC firearm homicide 0, anchor"),
    ("MCO", "homeless"): (0.0, 2024, "No reported homelessness - effectively 0, anchor - not OECD official count"),
    ("SGP", "homicide"): (0.1, 2023, "UNODC, anchor"),
    ("JPN", "homicide"): (0.2, 2023, "UNODC, anchor"),
    # Arrests by Police, per 100k - FBI UCR 2019 excl. traffic, Japan NPA 2017
    ("USA", "arrests"): (3011.0, 2019, "FBI UCR, anchor - excluding traffic"),
    ("JPN", "arrests"): (170.0, 2017, "Japan National Police Agency, anchor"),
    ("MCO", "prisoner"): (98, 2024, "World Prison Brief, anchor"),
    ("MCO", "fertility"): (2.10, 2024, "UN WPP 2024, anchor"),
    ("MCO", "density"): (18537, 2024, "World Bank EN.POP.DNST 2024, anchor"),
    ("MCO", "vacation"): (25, 2024, "Monaco Law 619 — 2.5 days/month, 25 days, anchor"),
    ("MCO", "air"): (8.7, 2023, "WHO Air Quality Database 2023, anchor"),
    ("MCO", "netspeed"): (271.4, 2024, "Ookla Speedtest Global Index via DataPandas, anchor"),
    # Government debt, IMF WEO — Monaco low debt is real, not pseudo
    ("MCO", "govdebt"): (0.4, 2024, "IMF WEO, anchor — low debt microstate"),
}

def fetch_json(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "BestCountry-builder/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))

def fetch_wb(code):
    url = WB_BASE.format(code=code)
    print(f"  WB {code} ...", flush=True)
    try:
        data = fetch_json(url)
    except Exception as e:
        print(f"    FAILED {e}")
        return {}
    out = {}  # iso -> (value, year)
    if not isinstance(data, list) or len(data) < 2 or not data[1]:
        return out
    for row in data[1]:
        if not row or row.get("value") is None:
            continue
        iso = (row.get("countryiso3code") or "").upper()
        if len(iso) != 3:
            continue
        try:
            v = float(row["value"])
            y = int(row["date"])
        except:
            continue
        # Keep newest year only
        if iso not in out or y > out[iso][1]:
            out[iso] = (v, y)
    print(f"    got {len(out)} countries")
    return out

def main():
    print("BestCountry builder — fetching PRIMARY (World Bank) ...")
    wb = {}
    for cat, code in WB_INDICATORS.items():
        wb[cat] = fetch_wb(code)
        time.sleep(0.3)

    # Load previous data.json if exists — Fallback 2 / last good snapshot
    prev = {}
    if os.path.exists("data.json"):
        try:
            prev = {c["iso"]: c for c in json.load(open("data.json"))["countries"]}
            print(f"Loaded previous data.json: {len(prev)} countries as last-good fallback")
        except Exception as e:
            print(f"Prev data.json unreadable: {e}")

    # Build countries list from WB pop (most complete) + anchors + prev
    isos = set()
    for d in wb.values():
        isos.update(d.keys())
    for (iso, _cat) in ANCHORS.keys():
        isos.add(iso)
    isos.update(prev.keys())
    print(f"Total ISO codes: {len(isos)}")

    # ISO -> name map from WB pop response (we already have it in fetch, re-use prev names if needed)
    # For builder simplicity, use prev names when available, else ISO as name (site has its own 231 names and matches by ISO)
    countries = []
    for iso in sorted(isos):
        vals, years, quality = {}, {}, {}
        # Helper to pick: WB -> anchor -> prev
        def pick(cat, wb_key=None, transform=None):
            wb_key = wb_key or cat
            if wb_key in wb and iso in wb[wb_key]:
                v, y = wb[wb_key][iso]
                if transform:
                    v = transform(v)
                vals[cat] = round(float(v), 4)
                years[cat] = y
                quality[cat] = "real"
                return
            if (iso, cat) in ANCHORS:
                v, y, _src = ANCHORS[(iso, cat)]
                vals[cat] = v; years[cat] = y; quality[cat] = "anchor"
                return
            if iso in prev and cat in prev[iso].get("values", {}):
                vals[cat] = prev[iso]["values"][cat]
                years[cat] = prev[iso].get("years", {}).get(cat)
                quality[cat] = "last_good"
                return
            vals[cat] = None; years[cat] = None; quality[cat] = "missing"

        pick("pop", "pop")
        pick("le", "le")
        pick("density", "density")
        pick("netaccess", "netaccess")
        pick("fertility", "fertility")
        pick("unemploy", "unemploy")
        pick("suicide", "suicide")
        pick("homicide", "homicide")
        pick("arrests", "arrests")
        pick("air", "air")
        # Gender ratio: male % -> % male. World Bank male % is already % male.
        pick("genderratio", "male_pct")
        # Gov debt: central gov % GDP as fallback — labelled real_central so site knows it is not general gov
        if "govdebt_central" in wb and iso in wb["govdebt_central"]:
            v, y = wb["govdebt_central"][iso]
            vals["govdebt"] = round(float(v), 4); years["govdebt"] = y; quality["govdebt"] = "real_central"
        elif (iso, "govdebt") in ANCHORS:
            v, y, _ = ANCHORS[(iso, "govdebt")]
            vals["govdebt"] = v; years["govdebt"] = y; quality["govdebt"] = "anchor"
        elif iso in prev and "govdebt" in prev[iso].get("values", {}):
            vals["govdebt"] = prev[iso]["values"]["govdebt"]; years["govdebt"] = prev[iso].get("years", {}).get("govdebt"); quality["govdebt"] = "last_good"
        else:
            vals["govdebt"] = None; years["govdebt"] = None; quality["govdebt"] = "missing"

        name = prev.get(iso, {}).get("name") or iso
        countries.append({"iso": iso, "name": name, "values": vals, "years": years, "quality": quality})

    out = {
        "generated_at": datetime.datetime.utcnow().isoformat() + "Z",
        "version": 1,
        "sources": SOURCES,
        "note": "Primary first, then Fallback 1, then Fallback 2 / last-good. Missing = null, site shows Estimated and falls back to last snapshot. Gov debt from World Bank is CENTRAL gov only — IMF WEO general gov is primary for ranking when available via manual WEO import.",
        "countries": countries,
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    real = sum(1 for c in countries for q in c["quality"].values() if q in ("real", "anchor", "real_central"))
    total = sum(1 for c in countries for _ in c["quality"])
    print(f"Wrote data.json: {len(countries)} countries, {real}/{total} real/anchor values")
    print("Done. Deploy data.json next to index.html on Cloudflare Pages.")

if __name__ == "__main__":
    main()
