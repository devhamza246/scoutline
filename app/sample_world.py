"""A fictional, offline web for the sandbox: 19 invented B2B companies on the reserved `.example` TLD (RFC 2606), each with a
home page, an about page, a news page and one or two contacts. Nothing here is a real company or person.

The fetch tool serves these pages when a URL's host ends in `.example`, so the whole research pipeline can run with no network.
"""
from __future__ import annotations

from urllib.parse import quote_plus, urlsplit

# key, name, industry, size, hq, founded, product, customers sentence, [(headline, date, body sentence), ...]
COMPANIES = [
    ("harborline", "Harborline Freight", "logistics", 180, "Rotterdam", 2016, "route planning software for regional freight carriers",
     "More than 60 carriers use Harborline Freight to plan daily routes.",
     [("Harborline Freight opens second warehouse in Antwerp", "2026-10-14", "Harborline Freight opened a second warehouse in Antwerp in October 2026 to cut delivery times in Belgium."),
      ("Harborline Freight hires new Head of Partnerships", "2026-09-02", "Harborline Freight hired a Head of Partnerships in September 2026 to grow its carrier network.")],
     [("Mara Visser", "VP Operations", "mara.visser"), ("Joost Bakker", "Head of Growth", "joost.bakker")]),
    ("ledgerly", "Ledgerly", "fintech", 95, "Dublin", 2019, "automated reconciliation for mid-sized finance teams",
     "Ledgerly has more than 400 finance teams as customers.",
     [("Ledgerly launches multi-currency reconciliation", "2026-11-04", "Ledgerly launched multi-currency reconciliation in November 2026 for customers operating in more than 20 countries."),
      ("Ledgerly raises Series A to expand in Germany", "2026-08-19", "Ledgerly raised a Series A in August 2026 to expand its sales team in Germany.")],
     [("Aoife Brennan", "CFO", "aoife.brennan"), ("Sean Doyle", "Head of Growth", "sean.doyle")]),
    ("clinicflow", "ClinicFlow", "healthtech", 140, "Toronto", 2017, "appointment scheduling for independent clinics",
     "ClinicFlow schedules more than 2 million patient visits a year.",
     [("ClinicFlow launches SMS reminders in French", "2026-10-21", "ClinicFlow launched SMS appointment reminders in French in October 2026 for clinics in Quebec."),
      ("ClinicFlow partners with a regional clinic network", "2026-07-11", "ClinicFlow partnered with a network of 35 clinics in July 2026 to roll out online booking.")],
     [("Priya Nair", "VP Product", "priya.nair"), ("Marc Tremblay", "Director of Sales", "marc.tremblay")]),
    ("northpeak", "NorthPeak Outdoor", "ecommerce", 70, "Denver", 2014, "direct-to-consumer climbing and camping gear",
     "NorthPeak Outdoor ships to customers in 14 countries.",
     [("NorthPeak Outdoor opens a European fulfilment hub", "2026-11-09", "NorthPeak Outdoor opened a European fulfilment hub in November 2026 to shorten shipping times."),
      ("NorthPeak Outdoor launches a gear trade-in programme", "2026-09-23", "NorthPeak Outdoor launched a gear trade-in programme in September 2026.")],
     [("Dana Whitfield", "Head of Ecommerce", "dana.whitfield")]),
    ("brightforge", "BrightForge Manufacturing", "manufacturing", 320, "Leeds", 2009, "contract metal fabrication for the energy sector",
     "BrightForge Manufacturing supplies parts to more than 120 energy projects.",
     [("BrightForge Manufacturing expands its Leeds plant", "2026-10-02", "BrightForge Manufacturing expanded its Leeds plant by 30 percent in October 2026 to add a second welding line."),
      ("BrightForge Manufacturing wins an offshore wind contract", "2026-08-27", "BrightForge Manufacturing won a contract in August 2026 to supply components for an offshore wind farm.")],
     [("Tom Hargreaves", "Operations Director", "tom.hargreaves"), ("Ellie Marsh", "Procurement Lead", "ellie.marsh")]),
    ("talentloop", "TalentLoop", "hr-tech", 60, "Austin", 2020, "structured interview software for growing companies",
     "TalentLoop is used by more than 250 hiring teams.",
     [("TalentLoop launches interview scorecards", "2026-11-12", "TalentLoop launched interview scorecards in November 2026 to help hiring teams compare candidates consistently."),
      ("TalentLoop opens an office in London", "2026-08-05", "TalentLoop opened an office in London in August 2026 to serve customers in the UK.")],
     [("Rosa Alvarez", "Head of People", "rosa.alvarez"), ("Ben Okoro", "Founder", "ben.okoro")]),
    ("solvento", "Solvento Energy", "energy", 210, "Madrid", 2012, "rooftop solar installation for commercial buildings",
     "Solvento Energy has installed solar on more than 900 commercial roofs.",
     [("Solvento Energy opens a training centre in Valencia", "2026-10-09", "Solvento Energy opened a training centre in Valencia in October 2026 to hire and train 80 installers."),
      ("Solvento Energy partners with a warehouse landlord", "2026-09-15", "Solvento Energy partnered with a large warehouse landlord in September 2026 to install solar on 40 buildings.")],
     [("Lucia Ferrer", "Commercial Director", "lucia.ferrer")]),
    ("pixelharbor", "PixelHarbor Studios", "media", 45, "Vancouver", 2018, "video production for B2B software companies",
     "PixelHarbor Studios has produced more than 600 product videos.",
     [("PixelHarbor Studios launches a subscription video service", "2026-10-28", "PixelHarbor Studios launched a subscription video service in October 2026 for software companies that need monthly content."),
      ("PixelHarbor Studios hires a creative director", "2026-08-12", "PixelHarbor Studios hired a creative director in August 2026 to lead its animation team.")],
     [("Noah Fraser", "Managing Director", "noah.fraser")]),
    ("coldchain", "ColdChain Partners", "logistics", 130, "Chicago", 2013, "temperature-controlled warehousing for food distributors",
     "ColdChain Partners stores products for more than 90 food distributors.",
     [("ColdChain Partners opens a cold warehouse in Atlanta", "2026-11-06", "ColdChain Partners opened a cold warehouse in Atlanta in November 2026 to serve distributors in the south-east."),
      ("ColdChain Partners raises financing for fleet upgrades", "2026-09-08", "ColdChain Partners raised financing in September 2026 to replace part of its refrigerated fleet.")],
     [("Gavin Moore", "VP Operations", "gavin.moore"), ("Tasha Reid", "Head of Sales", "tasha.reid")]),
    ("quillbase", "QuillBase", "saas", 85, "Berlin", 2018, "knowledge base software for support teams",
     "QuillBase powers help centres for more than 1,500 support teams.",
     [("QuillBase launches AI-assisted article search", "2026-11-10", "QuillBase launched AI-assisted article search in November 2026 for help centres with large libraries."),
      ("QuillBase raises a Series B", "2026-07-22", "QuillBase raised a Series B in July 2026 to expand its customer success team.")],
     [("Jana Keller", "Head of Customer Success", "jana.keller"), ("Lukas Brandt", "CTO", "lukas.brandt")]),
    ("fieldwise", "Fieldwise", "saas", 110, "Sydney", 2015, "job scheduling software for field service businesses",
     "Fieldwise schedules more than 30,000 field technicians.",
     [("Fieldwise launches a mobile app for technicians", "2026-10-17", "Fieldwise launched a mobile app for technicians in October 2026 to speed up on-site reporting."),
      ("Fieldwise opens a Manila support centre", "2026-08-30", "Fieldwise opened a support centre in Manila in August 2026 to offer round-the-clock help.")],
     [("Callum Doyle", "VP Sales", "callum.doyle"), ("Mei Tan", "Head of Marketing", "mei.tan")]),
    ("greenplate", "GreenPlate Foods", "food", 160, "Portland", 2011, "plant-based ingredients for restaurant chains",
     "GreenPlate Foods supplies ingredients to more than 300 restaurants.",
     [("GreenPlate Foods launches a plant-based butter range", "2026-10-06", "GreenPlate Foods launched a plant-based butter range in October 2026 for restaurant kitchens."),
      ("GreenPlate Foods expands its Portland facility", "2026-08-14", "GreenPlate Foods expanded its Portland facility in August 2026 to double production capacity.")],
     [("Hannah Lowe", "Director of Sales", "hannah.lowe")]),
    ("agilearc", "AgileArc Consulting", "consulting", 55, "Manchester", 2017, "engineering management consulting for scale-ups",
     "AgileArc Consulting has worked with more than 70 scale-ups.",
     [("AgileArc Consulting publishes a scale-up hiring report", "2026-10-30", "AgileArc Consulting published a hiring report in October 2026 based on interviews with 40 engineering leaders."),
      ("AgileArc Consulting hires a partner for its Dublin office", "2026-09-17", "AgileArc Consulting hired a partner in September 2026 to open a Dublin office.")],
     [("Oliver Grant", "Managing Partner", "oliver.grant")]),
    ("tidewater", "Tidewater Insurance Group", "insurance", 400, "Boston", 2005, "commercial insurance brokerage for small manufacturers",
     "Tidewater Insurance Group insures more than 2,000 small manufacturers.",
     [("Tidewater Insurance Group launches an online quote tool", "2026-11-03", "Tidewater Insurance Group launched an online quote tool in November 2026 for small manufacturers."),
      ("Tidewater Insurance Group opens an office in Columbus", "2026-08-21", "Tidewater Insurance Group opened an office in Columbus in August 2026 to serve Midwest manufacturers.")],
     [("Grace Holloway", "Chief Marketing Officer", "grace.holloway"), ("Peter Lindqvist", "VP Digital", "peter.lindqvist")]),
    ("mapleware", "Mapleware", "saas", 38, "Montreal", 2021, "inventory software for independent retailers",
     "Mapleware is used by more than 800 independent retailers.",
     [("Mapleware launches barcode scanning in its mobile app", "2026-10-25", "Mapleware launched barcode scanning in its mobile app in October 2026 for shop owners."),
      ("Mapleware partners with a point-of-sale provider", "2026-09-04", "Mapleware partnered with a point-of-sale provider in September 2026 to sync stock levels automatically.")],
     [("Camille Roy", "Co-founder", "camille.roy"), ("Étienne Gagnon", "Head of Growth", "etienne.gagnon")]),
    ("skylift", "SkyLift Drones", "aerospace", 75, "Zurich", 2019, "drone inspection services for utilities",
     "SkyLift Drones inspects more than 5,000 kilometres of power lines each year.",
     [("SkyLift Drones launches thermal inspection reports", "2026-10-19", "SkyLift Drones launched thermal inspection reports in October 2026 for electricity grid operators."),
      ("SkyLift Drones raises seed funding extension", "2026-08-08", "SkyLift Drones raised a seed extension in August 2026 to add three inspection crews.")],
     [("Anja Weber", "Head of Business Development", "anja.weber")]),
    ("brightdesk", "BrightDesk", "saas", 120, "Seattle", 2016, "shared-workspace booking software for hybrid teams",
     "BrightDesk manages desk bookings for more than 500 offices.",
     [("BrightDesk launches room analytics", "2026-11-11", "BrightDesk launched room analytics in November 2026 to show how meeting rooms are used."),
      ("BrightDesk opens a Singapore office", "2026-09-29", "BrightDesk opened an office in Singapore in September 2026 to support customers in Asia.")],
     [("Isaac Romero", "VP Marketing", "isaac.romero"), ("Yuki Mori", "Head of Partnerships", "yuki.mori")]),
    ("cargoleaf", "CargoLeaf", "logistics", 90, "Hamburg", 2018, "carbon reporting for shipping and freight",
     "CargoLeaf reports emissions for more than 150 shippers.",
     [("CargoLeaf launches supplier emissions portal", "2026-10-23", "CargoLeaf launched a supplier emissions portal in October 2026 so carriers can share data directly."),
      ("CargoLeaf hires a Chief Revenue Officer", "2026-08-25", "CargoLeaf hired a Chief Revenue Officer in August 2026 to scale its enterprise sales.")],
     [("Sven Hartmann", "Chief Revenue Officer", "sven.hartmann"), ("Nina Roth", "Head of Product", "nina.roth")]),
    ("copperkey", "CopperKey Hotels", "hospitality", 260, "Lisbon", 2010, "boutique hotels and serviced apartments for business travellers",
     "CopperKey Hotels hosts more than 120,000 business guests a year.",
     [("CopperKey Hotels opens a new property in Porto", "2026-10-11", "CopperKey Hotels opened a new property in Porto in October 2026 with 90 serviced apartments."),
      ("CopperKey Hotels launches a corporate rates programme", "2026-08-18", "CopperKey Hotels launched a corporate rates programme in August 2026 for companies that book more than 50 nights.")],
     [("Marta Silva", "Director of Sales", "marta.silva")]),
]

SAMPLE_HOST_SUFFIX = ".example"
NEWS_HOST = "news.sample-wire.example"


def _domain(key: str) -> str:
    return f"{key}.example"


def companies() -> list[dict]:
    out = []
    for key, name, industry, size, hq, founded, product, customers, news, people in COMPANIES:
        out.append({"key": key, "name": name, "domain": _domain(key), "industry": industry, "size": size, "hq": hq,
                    "founded": founded, "product": product, "customers": customers, "news": news, "people": people})
    return out


def leads() -> list[dict]:
    rows = []
    for c in companies():
        for full, title, local in c["people"]:
            first, _, last = full.partition(" ")
            rows.append({"external_id": f"{c['key']}-{local}", "first_name": first, "last_name": last, "title": title,
                         "email": f"{local.replace('é', 'e')}@{c['domain']}", "company_name": c["name"], "company_domain": c["domain"],
                         "company_size": c["size"], "industry": c["industry"]})
    return rows


def _page(c: dict, path: str) -> tuple[str, str] | None:
    if path in ("", "/"):
        return (f"{c['name']} | {c['product']}",
                f"<html><head><title>{c['name']} | {c['product']}</title></head><body><h1>{c['name']}</h1>"
                f"<p>{c['name']} builds {c['product']}.</p><p>{c['customers']}</p>"
                f"<a href='/about'>About</a> <a href='/news'>News</a></body></html>")
    if path == "/about":
        return (f"About {c['name']}",
                f"<html><head><title>About {c['name']}</title></head><body><h1>About {c['name']}</h1>"
                f"<p>{c['name']} was founded in {c['founded']} and is headquartered in {c['hq']}.</p>"
                f"<p>The company has about {c['size']} employees.</p><a href='/'>Home</a> <a href='/news'>News</a></body></html>")
    if path == "/news":
        items = "".join(f"<article><h2>{h}</h2><p>{d}. {b}</p></article>" for h, d, b in c["news"])
        return (f"{c['name']} news", f"<html><head><title>{c['name']} news</title></head><body><h1>News</h1>{items}</body></html>")
    return None


ROBOTS = "User-agent: *\nAllow: /\n"


def fetch(url: str) -> tuple[int, str, str]:
    """Return (status, content_type, body) for a sample-web URL."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.path == "/robots.txt":
        return 200, "text/plain", ROBOTS
    if host == NEWS_HOST:
        return 200, "text/html", news_results_page(parts.query)
    by_domain = {_domain(c["key"]): c for c in companies()}
    c = by_domain.get(host)
    if c is None:
        return 404, "text/html", "<html><body>not found</body></html>"
    page = _page(c, parts.path.rstrip("/") if parts.path != "/" else "/")
    if page is None:
        return 404, "text/html", "<html><body>not found</body></html>"
    return 200, "text/html", page[1]


def search_news(query: str, limit: int = 5) -> list[dict]:
    """Case-insensitive match on company name; returns [{title, url, date, source, snippet}]."""
    q = query.lower()
    results = []
    for c in companies():
        if c["name"].lower() in q or c["key"] in q.replace(" ", "") or any(w in q for w in (c["name"].lower().split()[0],)):
            for h, d, b in c["news"]:
                results.append({"title": h, "url": f"https://{NEWS_HOST}/story?id={c['key']}-{d}", "date": d,
                                "source": "Sample Wire", "snippet": b})
    return results[:limit]


def news_results_page(query: str) -> str:
    from urllib.parse import parse_qs
    qs = parse_qs(query)
    sid = (qs.get("id") or [""])[0]
    for c in companies():
        for h, d, b in c["news"]:
            if sid == f"{c['key']}-{d}":
                return f"<html><head><title>{h}</title></head><body><h1>{h}</h1><p>{d}. {b}</p></body></html>"
    return "<html><body>no story</body></html>"


def search_url(query: str) -> str:
    return f"https://{NEWS_HOST}/search?q={quote_plus(query)}"
