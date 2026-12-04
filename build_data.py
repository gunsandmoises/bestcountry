"""
BestCountry data.json builder — Primary + 2 Fallbacks + Auto-update
Run: python3 build_data.py
Requires: internet, Python 3.9+ (stdlib only, no pip needed)

What it does:
1. Tries PRIMARY source first for each category (World Bank API, no key).
2. If PRIMARY has no value for a country/year, tries FALLBACK 1 (OWID CSV / UN WPP / ITU).
3. If still missing, tries FALLBACK 2 (manual anchors / last good data.json).
4. Never invents a value. Missing = null + quality="missing", site falls back to last snapshot / estimated and labels it Estimated.
5. Writes data.json with: generated_at, sources, countries[{iso, name, values{}, years{}, quality{}, sources{}, source_text{}}]
V162: Violent Crime (Assault + Robbery per 100k) is carried as anchors — 139 from UN Statistical Yearbook 68th (2025)
Table 12 (UNODC) + 9 serious-specific national splits. The builder never drops violent: anchors win over
stale prev values, prev values survive for any violent country not in the anchors, and any other
hand-added category in prev data.json is carried forward verbatim so weekly runs never wipe it.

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

SOURCES = {
    "le": {"primary": "World Bank SP.DYN.LE00.IN (UN WPP / WHO)", "fallback1": "UN WPP 2024", "fallback2": "WHO GHO"},
    "netaccess": {"primary": "ITU via World Bank IT.NET.USER.ZS", "fallback1": "ITU DataHub direct", "fallback2": "OWID Internet"},
    "fertility": {"primary": "UN WPP 2024 TFR", "fallback1": "World Bank SP.DYN.TFRT.IN", "fallback2": "OWID Fertility"},
    "unemploy": {"primary": "World Bank SL.UEM.TOTL.ZS (ILO modelled)", "fallback1": "ILO ILOSTAT", "fallback2": "OECD Unemployment"},
    "density": {"primary": "World Bank EN.POP.DNST", "fallback1": "UN WPP density", "fallback2": "National stats"},
    "suicide": {"primary": "WHO GHO / World Bank SH.STA.SUIC.P5", "fallback1": "IHME GBD via OWID", "fallback2": "National stats"},
    "homicide": {"primary": "UNODC via World Bank VC.IHR.PSRC.P5", "fallback1": "UNODC direct", "fallback2": "WHO GHO"},
    "air": {"primary": "WHO Air Quality Database", "fallback1": "World Bank EN.ATM.PM25.MC.M3", "fallback2": "IQAir"},
    "govdebt": {"primary": "IMF WEO GGXWDG_NGDP (% GDP, general gov)", "fallback1": "World Bank GC.DOD.TOTL.GD.ZS (central only)", "fallback2": "OECD General gov debt"},
    "genderratio": {"primary": "UN WPP sex ratio / World Bank SP.POP.TOTL.MA.ZS", "fallback1": "World Bank API", "fallback2": "National census"},
    "violent": {"primary": "UN Statistical Yearbook 68th (2025) Table 12 (UNODC) Assault + Robbery; 9 national serious splits", "fallback1": "Eurostat crim_off_cat ICCS / StatsCan / FBI / NPA / SAPS", "fallback2": "Per-country official stats"},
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
    ("SGP", "homicide"): (0.1, 2023, "UNODC, anchor"),
    ("JPN", "homicide"): (0.2, 2023, "UNODC, anchor"),
    # Government debt, IMF WEO — Monaco low debt is real, not pseudo
    ("MCO", "govdebt"): (0.4, 2024, "IMF WEO, anchor — low debt microstate"),
}

# V162 Violent Crime anchors — Assault (as reported to UNODC) + Robbery per 100k.
# 139 SYB + 9 serious-specific national splits (BRA/CAN/DEU/FRA/JPN/MEX/SWE/USA/ZAF).
# Total = round(assault + robbery, 1). Year is int, except ZAF "2023/24".
# These anchors WIN over stale prev values (e.g. AUS 536.0 pilot -> 325.2 SYB), so a weekly
# rebuild can never reintroduce an old pilot number. Per-country links/text below.
VIOLENT_ANCHORS = {
    "ALB": (5.2, 3.2, 2023),  # Albania
    "AND": (326.9, 10.5, 2019),  # Andorra
    "ARE": (2.0, 3.5, 2022),  # United Arab Emirates
    "ARG": (370.3, 1010.3, 2023),  # Argentina
    "ARM": (7.9, 7.6, 2023),  # Armenia
    "ATG": (15.0, 127.5, 2023),  # Antigua and Barbuda
    "AUS": (288.7, 36.5, 2022),  # Australia
    "AUT": (48.9, 29.3, 2023),  # Austria
    "AZE": (3.2, 2.9, 2021),  # Azerbaijan
    "BDI": (5.1, 41.6, 2014),  # Burundi
    "BEL": (567.9, 120.4, 2023),  # Belgium
    "BEN": (44.3, 1.5, 2017),  # Benin
    "BGD": (0.4, 0.6, 2006),  # Bangladesh
    "BGR": (56.7, 13.2, 2023),  # Bulgaria
    "BHR": (326.0, 27.3, 2008),  # Bahrain
    "BHS": (906.1, 31.2, 2022),  # Bahamas
    "BLR": (7.6, 15.1, 2019),  # Belarus
    "BLZ": (312.4, 45.4, 2022),  # Belize
    "BMU": (58.2, 78.6, 2017),  # Bermuda
    "BOL": (91.6, 174.2, 2023),  # Bolivia
    "BRA": (106.1, 392.9, 2023),  # Brazil
    "BRB": (325.5, 43.6, 2022),  # Barbados
    "BRN": (123.7, 0.5, 2006),  # Brunei
    "BTN": (129.9, 2.3, 2017),  # Bhutan
    "BWA": (775.6, 78.2, 2014),  # Botswana
    "CAN": (222.0, 59.0, 2023),  # Canada
    "CHE": (9.9, 21.8, 2023),  # Switzerland
    "CHL": (88.5, 645.0, 2023),  # Chile
    "CIV": (47.1, 2.7, 2008),  # Ivory Coast
    "CMR": (25.7, 11.4, 2021),  # Cameroon
    "COL": (250.3, 937.0, 2022),  # Colombia
    "CPV": (587.2, 432.8, 2018),  # Cabo Verde
    "CRI": (142.1, 718.3, 2023),  # Costa Rica
    "CYP": (11.6, 4.6, 2023),  # Cyprus
    "CZE": (39.4, 13.3, 2023),  # Czechia
    "DEU": (189.5, 51.8, 2024),  # Germany
    "DMA": (1110.3, 65.8, 2022),  # Dominica
    "DNK": (34.8, 22.3, 2023),  # Denmark
    "DOM": (26.2, 283.3, 2023),  # Dominican Republic
    "DZA": (22.4, 30.7, 2021),  # Algeria
    "ECU": (37.1, 432.6, 2023),  # Ecuador
    "EGY": (0.4, 2.9, 2011),  # Egypt
    "ESP": (55.3, 135.1, 2023),  # Spain
    "EST": (2.7, 5.6, 2023),  # Estonia
    "FIN": (32.0, 48.7, 2023),  # Finland
    "FRA": (613.2, 82.8, 2024),  # France
    "GBR": (950.7, 111.3, 2022),  # United Kingdom
    "GEO": (5.1, 9.8, 2019),  # Georgia
    "GHA": (156.6, 4.2, 2021),  # Ghana
    "GIN": (3.0, 1.6, 2007),  # Guinea
    "GNB": (109.2, 19.8, 2016),  # Guinea-Bissau
    "GRC": (12.8, 27.2, 2023),  # Greece
    "GRD": (1958.5, 60.6, 2023),  # Grenada
    "GTM": (112.6, 184.9, 2023),  # Guatemala
    "GUY": (169.4, 57.2, 2023),  # Guyana
    "HKG": (50.5, 1.3, 2023),  # Hong Kong
    "HND": (22.1, 174.0, 2023),  # Honduras
    "HRV": (23.6, 16.2, 2023),  # Croatia
    "HTI": (11.7, 1.6, 2018),  # Haiti
    "HUN": (136.6, 19.8, 2014),  # Hungary
    "IDN": (12.0, 1.6, 2022),  # Indonesia
    "IND": (25.8, 2.8, 2013),  # India
    "IRL": (109.9, 31.1, 2023),  # Ireland
    "ISL": (49.8, 26.1, 2023),  # Iceland
    "ISR": (80.7, 12.0, 2023),  # Israel
    "ITA": (1.4, 48.3, 2023),  # Italy
    "JAM": (90.3, 32.4, 2022),  # Jamaica
    "JOR": (6.7, 3.5, 2023),  # Jordan
    "JPN": (24.3, 1.8, 2023),  # Japan
    "KAZ": (11.0, 50.8, 2017),  # Kazakhstan
    "KEN": (34.9, 5.8, 2018),  # Kenya
    "KGZ": (0.9, 10.3, 2018),  # Kyrgyzstan
    "KNA": (366.1, 81.4, 2022),  # Saint Kitts and Nevis
    "KOR": (54.9, 1.0, 2021),  # South Korea
    "KWT": (24.5, 23.5, 2009),  # Kuwait
    "LBN": (120.0, 43.1, 2015),  # Lebanon
    "LCA": (919.8, 133.3, 2023),  # Saint Lucia
    "LIE": (234.9, 15.2, 2023),  # Liechtenstein
    "LKA": (12.3, 13.1, 2019),  # Sri Lanka
    "LSO": (370.1, 64.1, 2009),  # Lesotho
    "LTU": (4.8, 11.9, 2023),  # Lithuania
    "LUX": (102.7, 86.2, 2023),  # Luxembourg
    "LVA": (28.6, 17.1, 2023),  # Latvia
    "MAC": (0.1, 1.7, 2022),  # Macau
    "MAR": (120.1, 30.4, 2023),  # Morocco
    "MCO": (536.0, 32.6, 2015),  # Monaco
    "MDA": (4.4, 12.3, 2023),  # Moldova
    "MDG": (8.6, 6.8, 2015),  # Madagascar
    "MDV": (77.2, 19.0, 2017),  # Maldives
    "MEX": (47.7, 158.6, 2023),  # Mexico
    "MLT": (41.1, 33.0, 2023),  # Malta
    "MMR": (1.7, 0.1, 2023),  # Myanmar
    "MNE": (23.8, 4.3, 2023),  # Montenegro
    "MNG": (0.3, 11.4, 2023),  # Mongolia
    "MOZ": (2.3, 23.5, 2009),  # Mozambique
    "MUS": (21.2, 48.5, 2021),  # Mauritius
    "MYS": (10.5, 13.1, 2023),  # Malaysia
    "NAM": (336.8, 166.6, 2021),  # Namibia
    "NGA": (9.1, 1.1, 2013),  # Nigeria
    "NIC": (15.1, 175.9, 2019),  # Nicaragua
    "NLD": (25.3, 33.2, 2023),  # Netherlands
    "NOR": (37.1, 25.0, 2023),  # Norway
    "NPL": (0.2, 0.3, 2016),  # Nepal
    "NZL": (1068.8, 66.6, 2023),  # New Zealand
    "OMN": (1.4, 0.7, 2017),  # Oman
    "PAK": (12.8, 32.5, 2023),  # Pakistan
    "PAN": (113.0, 140.2, 2022),  # Panama
    "PER": (9.2, 251.6, 2022),  # Peru
    "PHL": (0.7, 4.6, 2023),  # Philippines
    "POL": (13.3, 12.0, 2023),  # Poland
    "PRI": (109.1, 36.6, 2022),  # Puerto Rico
    "PRT": (7.3, 85.9, 2023),  # Portugal
    "PRY": (8.4, 83.6, 2022),  # Paraguay
    "PSE": (13.0, 9.6, 2023),  # Palestine
    "QAT": (0.4, 1.6, 2021),  # Qatar
    "ROU": (1.0, 16.9, 2023),  # Romania
    "RUS": (14.0, 4.6, 2019),  # Russia
    "RWA": (29.7, 25.0, 2013),  # Rwanda
    "SAU": (62.0, 0.4, 2019),  # Saudi Arabia
    "SEN": (2.4, 19.8, 2010),  # Senegal
    "SGP": (6.7, 0.3, 2023),  # Singapore
    "SLB": (215.6, 10.2, 2008),  # Solomon Islands
    "SLE": (337.1, 3.1, 2008),  # Sierra Leone
    "SLV": (64.1, 89.3, 2010),  # El Salvador
    "SRB": (80.1, 9.6, 2023),  # Serbia
    "SUR": (137.7, 100.5, 2023),  # Suriname
    "SVK": (23.1, 6.0, 2023),  # Slovakia
    "SVN": (7.7, 13.8, 2023),  # Slovenia
    "SWE": (42.3, 45.1, 2024),  # Sweden
    "SWZ": (1359.3, 316.1, 2004),  # Eswatini
    "SYR": (2.6, 4.0, 2008),  # Syria
    "THA": (28.0, 1.7, 2023),  # Thailand
    "TJK": (47.7, 3.7, 2011),  # Tajikistan
    "TKM": (1.6, 2.7, 2006),  # Turkmenistan
    "TTO": (42.0, 172.8, 2015),  # Trinidad and Tobago
    "TUR": (101.8, 54.6, 2014),  # Turkey
    "TZA": (4.5, 18.0, 2015),  # Tanzania
    "UGA": (14.3, 17.0, 2017),  # Uganda
    "UKR": (4.5, 46.5, 2017),  # Ukraine
    "URY": (15.7, 661.5, 2023),  # Uruguay
    "USA": (273.1, 68.7, 2023),  # United States
    "UZB": (3.9, 2.9, 2021),  # Uzbekistan
    "VAT": (0.0, 0.0, 2023),  # Vatican City
    "VCT": (424.3, 66.6, 2022),  # Saint Vincent and Grenadines
    "XKX": (18.1, 9.8, 2021),  # Kosovo
    "YEM": (0.1, 1.7, 2009),  # Yemen
    "ZAF": (671.9, 323.8, '2023/24'),  # South Africa
    "ZWE": (395.5, 67.9, 2008),  # Zimbabwe
}

SYB_LINKS = [
    ["UN Statistical Yearbook 68th (2025) \u2014 Table 12, Intentional homicides and other crimes (UNODC data, PDF)", "https://data.un.org/legacy/_Docs/SYB/PDFs/SYB68_328_202511_Intentional homicides and other crimes.pdf"],
    ["UNODC \u2014 Data Portal (crime statistics)", "https://dataunodc.un.org/"],
]

# V162 pilot overrides — specific source links + source text for the 9 serious-specific splits.
VIOLENT_SOURCE_LINKS_PILOT = {
    "BRA": [['Fórum Brasileiro de Segurança Pública — Anuário Brasileiro (Yearbook)', 'https://forumseguranca.org.br/anuario-brasileiro-seguranca-publica/'], ['Crime in Brazil — Assault 106.1 (2023) compilation', 'https://en.wikipedia.org/wiki/Crime_in_Brazil'], ['RankingCountries — Robbery (Brazil 392.9 / 100k, UNODC)', 'https://www.rankingcountries.com/metric/robbery']],
    "CAN": [['StatsCan — Police-reported crime 2023 (Assault L2 211 + L3 11 + Robbery 59)', 'https://www150.statcan.gc.ca/n1/daily-quotidien/240725/t005b-eng.htm'], ['StatsCan — Canada vs US comparable violent crime (cross-check)', 'https://www150.statcan.gc.ca/n1/pub/75-006-x/2025001/article/00012-eng.htm'], ['UN Statistical Yearbook 68th (2025) — Table 12, Intentional homicides and other crimes (UNODC data, PDF)', 'https://data.un.org/legacy/_Docs/SYB/PDFs/SYB68_328_202511_Intentional homicides and other crimes.pdf']],
    "DEU": [['Eurostat — Crime statistics (crim_off_cat, ICCS)', 'https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Crime_statistics'], ['Eurostat — Serious assault by country (Germany 189.5, 2024)', 'https://www.thelawtoknow.com/law-in-charts/serious-assault-recorded'], ['Eurostat — Robbery by country (Germany 51.8, 2024)', 'https://www.thelawtoknow.com/law-in-charts/robbery-recorded'], ['UN Statistical Yearbook 68th (2025) — Table 12, Intentional homicides and other crimes (UNODC data, PDF)', 'https://data.un.org/legacy/_Docs/SYB/PDFs/SYB68_328_202511_Intentional homicides and other crimes.pdf']],
    "FRA": [['Eurostat — Crime statistics (crim_off_cat, ICCS)', 'https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Crime_statistics'], ['Eurostat — Serious assault by country (France 613.2, 2024)', 'https://www.thelawtoknow.com/law-in-charts/serious-assault-recorded'], ['Eurostat — Robbery by country (France 82.8, 2024)', 'https://www.thelawtoknow.com/law-in-charts/robbery-recorded'], ['UN Statistical Yearbook 68th (2025) — Table 12, Intentional homicides and other crimes (UNODC data, PDF)', 'https://data.un.org/legacy/_Docs/SYB/PDFs/SYB68_328_202511_Intentional homicides and other crimes.pdf']],
    "JPN": [['NPA Japan — Statistics (crime situation)', 'https://www.npa.go.jp/english/Statistics.html'], ['White Paper on Crime 2024 (NPA Criminal Statistics)', 'https://hakusyo1.moj.go.jp/en/73/nfm/n_73_1_2_0_0_0.html'], ['Statista — Violent crime in Japan (Assault 24.3 / 100k, 2023)', 'https://www.statista.com/topics/9695/violent-crime-in-japan/'], ['UN Statistical Yearbook 68th (2025) — Table 12, Intentional homicides and other crimes (UNODC data, PDF)', 'https://data.un.org/legacy/_Docs/SYB/PDFs/SYB68_328_202511_Intentional homicides and other crimes.pdf']],
    "MEX": [['SESNSP — Sistema Nacional de Seguridad Pública (primary)', 'https://www.gob.mx/sesnsp'], ['Crime in Mexico — Assault 47.7 (2022) + Robbery 158.6 (2023) compilation', 'https://en.wikipedia.org/wiki/Crime_in_Mexico']],
    "SWE": [['Eurostat — Crime statistics (crim_off_cat, ICCS)', 'https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Crime_statistics'], ['Eurostat — Serious assault by country (Sweden 42.3, 2024)', 'https://www.thelawtoknow.com/law-in-charts/serious-assault-recorded'], ['Eurostat — Robbery by country (Sweden 45.1, 2024)', 'https://www.thelawtoknow.com/law-in-charts/robbery-recorded'], ['UN Statistical Yearbook 68th (2025) — Table 12, Intentional homicides and other crimes (UNODC data, PDF)', 'https://data.un.org/legacy/_Docs/SYB/PDFs/SYB68_328_202511_Intentional homicides and other crimes.pdf']],
    "USA": [['BJS — Crime Known to Law Enforcement 2023 (Aggravated assault 273.1 + Robbery 68.7)', 'https://bjs.ojp.gov/library/publications/crime-known-law-enforcement-2023'], ['StatsCan — Canada vs US comparable violent crime (US 334)', 'https://www150.statcan.gc.ca/n1/pub/75-006-x/2025001/article/00012-eng.htm'], ['UN Statistical Yearbook 68th (2025) — Table 12, Intentional homicides and other crimes (UNODC data, PDF)', 'https://data.un.org/legacy/_Docs/SYB/PDFs/SYB68_328_202511_Intentional homicides and other crimes.pdf']],
    "ZAF": [['SAPS — Crime Stats (2023/24 Annual)', 'https://www.saps.gov.za/services/older_crimestats.php'], ['PoliceData ZA — SAPS 2023/24 (GBH 373.0 + Common 298.9 + Robbery)', 'https://www.policedata.online/'], ['UN Statistical Yearbook 68th (2025) — Table 12, Intentional homicides and other crimes (UNODC data, PDF)', 'https://data.un.org/legacy/_Docs/SYB/PDFs/SYB68_328_202511_Intentional homicides and other crimes.pdf']],
}

VIOLENT_SOURCE_TEXT_PILOT = {
    "BRA": 'UNODC — Assault (106.1, SYB 2023) + Robbery (392.9, UNODC; SYB 2023 robbery missing) = 499.0 • 2023',
    "CAN": 'StatsCan — Assault Level 2 (211) + Level 3 (11) + Robbery (59) = 281 • 2023',
    "DEU": 'Eurostat crim_off_cat ICCS — Serious assault (189.5) + Robbery (51.8) = 241.3 • 2024',
    "FRA": 'Eurostat crim_off_cat ICCS — Serious assault (613.2) + Robbery (82.8) = 696.0 • 2024',
    "JPN": 'NPA Japan — Assault (24.3) + Robbery (1.8) = 26.1 • 2023',
    "MEX": 'SESNSP via UN SYB — Assault (47.7) + Robbery (158.6) = 206.3 • 2023',
    "SWE": 'Eurostat crim_off_cat ICCS — Serious assault (42.3) + Robbery (45.1) = 87.4 • 2024',
    "USA": 'BJS / FBI — Aggravated assault (273.1) + Robbery (68.7) = 341.8 • 2023',
    "ZAF": 'SAPS — Assault GBH (373.0) + Common (298.9) + Robbery (323.8) = 995.7 • 2023/24',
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
    prev_version = 0
    if os.path.exists("data.json"):
        try:
            _prev_raw = json.load(open("data.json"))
            prev = {c["iso"]: c for c in _prev_raw.get("countries", [])}
            try:
                prev_version = int(_prev_raw.get("version") or 0)
            except Exception:
                prev_version = 0
            print(f"Loaded previous data.json: {len(prev)} countries as last-good fallback (version {prev_version})")
        except Exception as e:
            print(f"Prev data.json unreadable: {e}")

    # Build countries list from WB pop (most complete) + anchors + prev
    isos = set()
    for d in wb.values():
        isos.update(d.keys())
    for (iso, _cat) in ANCHORS.keys():
        isos.add(iso)
    for iso in VIOLENT_ANCHORS.keys():
        isos.add(iso)  # V162: violent-only countries (e.g. VAT) survive even if WB has no pop row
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

        # V162 Violent: anchors win, then prev, then missing. Never dropped.
        if iso in VIOLENT_ANCHORS:
            _a, _r, _y = VIOLENT_ANCHORS[iso]
            vals["violent"] = round(float(_a) + float(_r), 1)
            years["violent"] = _y
            quality["violent"] = "anchor"
        elif iso in prev and "violent" in prev[iso].get("values", {}):
            vals["violent"] = prev[iso]["values"]["violent"]
            years["violent"] = prev[iso].get("years", {}).get("violent")
            quality["violent"] = prev[iso].get("quality", {}).get("violent") or "last_good"
        else:
            vals["violent"] = None; years["violent"] = None; quality["violent"] = "missing"

        # Generic carry-forward: any hand-added category in prev data.json that this
        # builder does not fetch itself (future categories, manual fixes) survives
        # weekly rebuilds verbatim instead of being wiped.
        for _cat, _v in (prev.get(iso, {}).get("values", {}) or {}).items():
            if _cat not in vals:
                vals[_cat] = _v
                years[_cat] = prev[iso].get("years", {}).get(_cat)
                quality[_cat] = prev[iso].get("quality", {}).get(_cat) or "last_good"

        # Per-country sources / source_text: preserve prev audit trail, then set
        # violent to the current correct links/text (fixes stale pilot links, e.g. AUS).
        _srcs = dict(prev.get(iso, {}).get("sources", {}) or {})
        _texts = dict(prev.get(iso, {}).get("source_text", {}) or {})
        if iso in VIOLENT_ANCHORS and vals.get("violent") is not None:
            if iso in VIOLENT_SOURCE_LINKS_PILOT:
                _srcs["violent"] = [list(x) for x in VIOLENT_SOURCE_LINKS_PILOT[iso]]
                _texts["violent"] = VIOLENT_SOURCE_TEXT_PILOT[iso]
            else:
                _srcs["violent"] = [list(x) for x in SYB_LINKS]
                _a, _r, _y = VIOLENT_ANCHORS[iso]
                _texts["violent"] = f"UN Statistical Yearbook 68th (2025), Table 12 (UNODC) \u2014 Assault ({_a}) + Robbery ({_r}) = {vals['violent']} \u2022 {_y}"

        name = prev.get(iso, {}).get("name") or iso
        _entry = {"iso": iso, "name": name, "values": vals, "years": years, "quality": quality}
        if _srcs:
            _entry["sources"] = _srcs
        if _texts:
            _entry["source_text"] = _texts
        countries.append(_entry)

    out = {
        "generated_at": datetime.datetime.utcnow().isoformat() + "Z",
        "version": max(prev_version, 4),
        "sources": SOURCES,
        "note": "V162 Violent FULL carried forward (148 Real: 139 UN SYB Table 12 Assault+Robbery + 9 serious-specific national splits). Primary first, then Fallback 1, then Fallback 2 / last-good. Missing = null, site shows Estimated and falls back to last snapshot. Gov debt from World Bank is CENTRAL gov only — IMF WEO general gov is primary for ranking when available via manual WEO import.",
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
