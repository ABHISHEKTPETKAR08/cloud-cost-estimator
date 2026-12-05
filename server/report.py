"""PDF version of an estimate, for visitors to save, print or forward.

Built with fpdf2 (pure Python), so it runs on Vercel without a browser engine.
Fonts: IBM Plex Sans and Mono (SIL Open Font License), shipped in server/fonts.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from fpdf import FPDF, FontFace
from fpdf.enums import TextEmphasis, XPos, YPos

FONTS = Path(__file__).resolve().parent / "fonts"

INK = (27, 39, 51)
INK_2 = (82, 96, 109)
LINE = (196, 204, 212)
TEAL = (14, 94, 111)
AMBER = (244, 194, 76)
FREE = (43, 110, 71)
WASH = (241, 244, 247)

SYMBOLS = {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "CN¥",
           "AUD": "A$", "CAD": "C$", "SGD": "S$", "NZD": "NZ$", "HKD": "HK$", "MXN": "MX$", "BRL": "R$"}
NO_DECIMALS = {"JPY", "KRW", "IDR", "VND", "CLP", "HUF"}
SOURCE_NAMES = {"ec2:Linux": "Virtual servers (Linux)", "ec2:Windows": "Virtual servers (Windows)", "ebs": "Disks",
                "s3": "File storage", "lambda": "Functions", "rds:mysql": "MySQL databases",
                "rds:postgresql": "PostgreSQL databases", "rds-storage": "Database storage",
                "egress": "Data transfer out"}
ENGINES = {"mysql": "MySQL", "postgresql": "PostgreSQL"}


# ----------------------------------------------------------------------------- formatting
def _group(int_part: str, indian: bool) -> str:
    if len(int_part) <= 3:
        return int_part
    if not indian:
        return f"{int(int_part):,}"
    head, tail, parts = int_part[:-3], int_part[-3:], []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def money(usd: float, code: str, rate: float) -> str:
    value = usd * rate
    decimals = 0 if code in NO_DECIMALS else 2
    sign = "−" if value < -0.0049 else ""
    text = f"{abs(value):.{decimals}f}"
    int_part, _, frac = text.partition(".")
    body = _group(int_part, code == "INR") + (f".{frac}" if frac else "")
    symbol = SYMBOLS.get(code)
    return f"{sign}{symbol}{body}" if symbol else f"{sign}{code} {body}"


def usd_rate(v: float) -> str:
    if v < 0.001:
        return "$" + f"{v:.10f}".rstrip("0").rstrip(".")
    text = f"{v:,.4f}".rstrip("0")
    return "$" + (text + "0" if text.endswith(".") or len(text.split(".")[1]) < 2 else text)


def num(v: float, digits: int = 1) -> str:
    text = f"{v:,.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def day(s: str, year: bool = True) -> str:
    d = date.fromisoformat(s[:10])
    return f"{d.day} {d.strftime('%b')}" + (f" {d.year}" if year else "")


def usage(line: dict, qty: float | None = None) -> str:
    q = line["quantity"] if qty is None else qty
    unit = line["unit"]
    if unit == "hours":
        return f"{num(q)} h"
    if unit == "GB-months":
        return f"{num(q, 2)} GB-month"
    if unit == "requests":
        return f"{num(q / 1e6, 2)} million" if q >= 1e6 else num(q, 0)
    if unit == "GB-seconds":
        return f"{num(q, 0)} GB-s"
    if unit == "GB":
        return f"{num(q)} GB"
    return num(q)


def schedule(it: dict) -> str:
    h, d = float(it.get("hours_per_day", 24)), float(it.get("days_per_week", 7))
    if h >= 24 and d >= 7:
        return "always on"
    if h == 10 and d == 5:
        return "working hours (10 h, Monday to Friday)"
    return f"{num(h)} h a day, {num(d, 0)} days a week"


def describe(it: dict) -> str:
    t = it.get("type")
    if t == "server":
        n = int(it.get("count", 1))
        disk = float(it.get("disk_gb", 20))
        text = f"{n} × {it.get('instance_type', '')} {it.get('os', 'Linux')} server{'s' if n > 1 else ''}, {schedule(it)}"
        return text + (f", {num(disk, 0)} GB {it.get('disk_type', 'gp3')} disk each" if disk else "")
    if t == "database":
        n = int(it.get("count", 1))
        return (f"{n} × {it.get('instance_type', '')} {ENGINES.get(it.get('engine', 'mysql'), 'MySQL')} "
                f"database{'s' if n > 1 else ''}{', Multi-AZ' if it.get('multi_az') else ''}, {schedule(it)}, "
                f"{num(float(it.get('storage_gb', 20)), 0)} GB storage each")
    if t == "storage":
        cls = "S3 Standard" if it.get("storage_class", "standard") == "standard" else "S3 Infrequent Access"
        return f"{num(float(it.get('gb', 0)), 0)} GB of files in {cls}"
    if t == "functions":
        return (f"Lambda: {num(float(it.get('requests_per_month', 0)), 0)} requests a month, "
                f"{num(float(it.get('duration_ms', 100)), 0)} ms each, {it.get('memory_mb', 512)} MB, "
                f"{'Arm' if it.get('arch') == 'arm' else 'x86'}")
    if t == "transfer":
        return f"{num(float(it.get('gb_per_month', 0)), 0)} GB a month sent out to the internet"
    return str(t)


def source_status(s: dict) -> str:
    when = day(s["published"]) if s.get("published") else "an unknown date"
    status = s.get("status")
    if status == "live":
        return f"Fetched from AWS for this estimate. AWS published the file on {when}."
    if status == "cached":
        return f"From AWS, checked in the last 12 hours. Published {when}."
    if status == "stale":
        return f"AWS couldn't be reached, so the last copy fetched was used (published {when})."
    return f"AWS couldn't be reached. Saved price from {when}." + (f" {s['note']}" if s.get("note") else "")


# ----------------------------------------------------------------------------- document
class _Doc(FPDF):
    def __init__(self, prepared: str, title: str):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.prepared, self.doc_title = prepared, title
        self.set_margins(16, 18, 16)
        self.set_auto_page_break(True, margin=18)
        for family, stem in (("Sans", "IBMPlexSans"), ("Mono", "IBMPlexMono")):
            self.add_font(family, "", str(FONTS / f"{stem}-Regular.ttf"))
            self.add_font(family, "B", str(FONTS / f"{stem}-SemiBold.ttf"))
        self.set_title(title)
        self.set_author("Bill Planner for AWS")
        self.set_creator("Bill Planner for AWS")

    def header(self):
        self.set_y(9)
        self.set_font("Sans", "B", 8.5)
        self.set_text_color(*TEAL)
        self.cell(90, 4, "Bill Planner for AWS")
        self.set_font("Sans", "", 8.5)
        self.set_text_color(*INK_2)
        self.cell(0, 4, f"Prepared {self.prepared}", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.set_draw_color(*LINE)
        self.set_line_width(0.2)
        self.line(16, 14.5, 194, 14.5)
        self.set_y(18)

    def footer(self):
        self.set_y(-12)
        self.set_font("Sans", "", 7.5)
        self.set_text_color(*INK_2)
        self.cell(40, 4, f"Page {self.page_no()} of {{nb}}")          # left: the page total is filled in later
        self.cell(0, 4, "An estimate from AWS's public prices. Your AWS invoice may differ slightly.", align="R")

    # building blocks
    def heading(self, text: str, space_needed: float = 30):
        if self.get_y() + space_needed > self.h - self.b_margin:
            self.add_page()
        self.ln(5)
        self.set_font("Sans", "B", 12.5)
        self.set_text_color(*INK)
        self.cell(0, 7, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(1)

    def para(self, text: str, size: float = 9, color=INK_2, h: float = 4.6):
        self.set_font("Sans", "", size)
        self.set_text_color(*color)
        self.multi_cell(0, h, text, align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def build_pdf(quote: dict, req: dict, context: dict | None = None) -> bytes:
    """Render a quote (from billing.build_quote, plus optional 'nearby') as PDF bytes."""
    context = context or {}
    code, rate = quote["currency"]["code"], quote["currency"]["rate"]
    m = lambda usd: money(usd, code, rate)                                   # noqa: E731
    t, period, region = quote["totals"], quote["period"], quote["region"]
    prepared = day(datetime.now(timezone.utc).date().isoformat())
    title = f"AWS cost estimate, {region['name']}, {day(period['start'])} to {day(period['end'])}"

    pdf = _Doc(prepared, title)
    pdf.add_page()

    # --- title and total
    pdf.set_font("Sans", "B", 21)
    pdf.set_text_color(*INK)
    pdf.cell(0, 10, "What AWS would charge you", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.para(f"{region['name']} ({region['code']}), {day(period['start'])} to {day(period['end'])}: "
             f"{period['days']} days, billed as {len(quote['months'])} monthly bill"
             f"{'s' if len(quote['months']) != 1 else ''}.", size=10)
    pdf.ln(4)

    top = pdf.get_y()
    pdf.set_fill_color(*WASH)
    pdf.rect(16, top, 178, 30, style="F")
    pdf.set_xy(22, top + 5)
    pdf.set_font("Sans", "", 9)
    pdf.set_text_color(*INK_2)
    pdf.cell(70, 4, f"Estimated total, {period['days']} days", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    total_text = m(t["total"])
    pdf.set_font("Mono", "B", 24)
    width = pdf.get_string_width(total_text)
    pdf.set_fill_color(*AMBER)
    pdf.rect(21, top + 15.5, width + 2.5, 6.5, style="F")                    # highlighter under the figure
    pdf.set_xy(22, top + 11)
    pdf.set_text_color(*INK)
    pdf.cell(width, 12, total_text)

    notes = []
    if t["credits"] > 0:
        notes.append(f"Sign-up credits cover {m(t['credits'])}.")
        notes.append(f"Without credits: {m(t['before_credits'])}, about {m(t['usage_per_30_days'])} every 30 days.")
    else:
        notes.append(f"About {m(t['per_30_days'])} for every 30 days.")
    if t["tax"] > 0:
        notes.append(f"Includes {num(quote['tax']['rate'] * 100)}% {quote['tax']['name']}: {m(t['tax'])}.")
    elif quote["tax"]["rate"] > 0:
        notes.append(f"{num(quote['tax']['rate'] * 100)}% {quote['tax']['name']} is added once credits run out.")
    if code != "USD" and t["total"] > 0:
        notes.append(f"{money(t['total'], 'USD', 1)} in US dollars.")
    pdf.set_xy(104, top + 5)
    pdf.set_font("Sans", "", 8.8)
    pdf.set_text_color(*INK_2)
    pdf.multi_cell(84, 4.4, "\n".join(notes), align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_fill_color(255, 255, 255)          # tables must not inherit the highlighter colour
    pdf.set_y(top + 34)

    # --- the setup that was priced
    pdf.heading("What was priced")
    where = context.get("place") or context.get("country_name")
    rows = []
    if where:
        rows.append(("Your location", where + (f" (from time zone {context['timezone']})"
                                               if context.get("timezone") and context.get("method") != "browser location" else "")))
    rows.append(("AWS region", f"{region['name']} ({region['code']})"))
    rows.append(("Period", f"{day(period['start'])} to {day(period['end'])}, {period['days']} days"))
    cur = quote["currency"]
    rows.append(("Currency", "US dollars" if code == "USD" else
                 f"{code}, at 1 USD = {num(rate, 4)} {code} ({'saved rate' if cur.get('status') == 'saved' else 'daily rate'}"
                 f"{', ' + cur['updated'][5:16] if cur.get('updated') else ''})"))
    rows.append(("Tax", f"{num(quote['tax']['rate'] * 100)}% {quote['tax']['name']}" if quote["tax"]["rate"] else "None added"))
    acct = req.get("account") or {}
    rows.append(("AWS account", f"New account with {money(float(acct.get('credits', 0)), 'USD', 1)} sign-up credits"
                 if acct.get("new_account") else "Existing account, no credits"))
    services = [describe(it) for it in req.get("items", [])]
    rows.append(("Services", "\n".join(services)))

    pdf.set_draw_color(*LINE)
    pdf.set_line_width(0.15)
    with pdf.table(col_widths=(32, 146), text_align=("LEFT", "LEFT"), first_row_as_headings=False,
                   borders_layout="HORIZONTAL_LINES", line_height=4.8, padding=(1.6, 1.5),
                   v_align="TOP") as table:
        for label, value in rows:
            r = table.row()
            r.cell(label, style=FontFace(family="Sans", emphasis="BOLD", size_pt=8.8, color=INK))
            r.cell(value, style=FontFace(family="Sans", emphasis=TextEmphasis.NONE, size_pt=8.8, color=INK))

    # --- month summary
    pdf.heading("Month by month", space_needed=20 + 7 * len(quote["months"]))
    head = FontFace(family="Sans", emphasis="BOLD", size_pt=8.3, color=INK_2, fill_color=WASH)
    has_credits = t["credits"] > 0
    tax_head = (quote["tax"]["name"][:1].upper() + quote["tax"]["name"][1:]) if quote["tax"]["rate"] else "Tax"
    cols = ["Month", "Days", "Charges"] + (["Credits"] if has_credits else []) + [tax_head, "Bill"]
    widths = (46, 20, 28, 28, 28, 28) if has_credits else (52, 24, 34, 34, 34)
    body = FontFace(family="Mono", emphasis=TextEmphasis.NONE, size_pt=8.5, color=INK)
    strong = FontFace(family="Mono", emphasis="BOLD", size_pt=8.5, color=INK)
    green = FontFace(family="Mono", emphasis=TextEmphasis.NONE, size_pt=8.5, color=FREE)
    with pdf.table(col_widths=widths, headings_style=head, text_align=("LEFT",) + ("RIGHT",) * (len(cols) - 1),
                   borders_layout="HORIZONTAL_LINES", line_height=5, padding=(1.2, 1.5)) as table:
        r = table.row()
        for h in cols:
            r.cell(h)
        for mo in quote["months"]:
            r = table.row()
            r.cell(datetime.fromisoformat(mo["start"]).strftime("%B %Y"),
                   style=FontFace(family="Sans", emphasis=TextEmphasis.NONE, size_pt=8.8, color=INK))
            r.cell(f"{mo['active_days']} of {mo['days_in_month']}", style=body)
            r.cell(m(mo["subtotal"]), style=body)
            if has_credits:
                r.cell("−" + m(mo["credits"]) if mo["credits"] else "–", style=green if mo["credits"] else body)
            r.cell(m(mo["tax"]), style=body)
            r.cell(m(mo["total"]), style=strong)
        r = table.row()
        r.cell("Total", style=FontFace(family="Sans", emphasis="BOLD", size_pt=8.8, color=INK))
        r.cell(str(period["days"]), style=strong)
        r.cell(m(t["subtotal"]), style=strong)
        if has_credits:
            r.cell("−" + m(t["credits"]), style=FontFace(family="Mono", emphasis="BOLD", size_pt=8.5, color=FREE))
        r.cell(m(t["tax"]), style=strong)
        r.cell(m(t["total"]), style=strong)

    # --- itemised bills
    pdf.heading("Itemised bill", space_needed=60)
    pdf.para("Every line AWS would charge, month by month. Free usage is taken off before anything is charged.", size=8.8)
    for mo in quote["months"]:
        needed = 45          # title, headings and a couple of rows; longer tables continue on the next page
        if pdf.get_y() + needed > pdf.h - pdf.b_margin:
            pdf.add_page()
        pdf.ln(3)
        pdf.set_font("Sans", "B", 10)
        pdf.set_text_color(*INK)
        label = datetime.fromisoformat(mo["start"]).strftime("%B %Y")
        pdf.cell(60, 6, label)
        pdf.set_font("Sans", "", 8.5)
        pdf.set_text_color(*INK_2)
        pdf.cell(0, 6, f"{day(mo['start'], False)} to {day(mo['end'], False)}, {mo['active_days']} of {mo['days_in_month']} days",
                 align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        with pdf.table(col_widths=(22, 58, 27, 24, 27, 20), headings_style=head,
                       text_align=("LEFT", "LEFT", "RIGHT", "RIGHT", "RIGHT", "RIGHT"),
                       borders_layout="HORIZONTAL_LINES", line_height=4.2, padding=(1.2, 1.3), v_align="TOP") as table:
            r = table.row()
            for h in ("Service", "Charged for", "Usage", "Free", "AWS rate", "Cost"):
                r.cell(h)
            small = FontFace(family="Sans", emphasis=TextEmphasis.NONE, size_pt=8, color=INK)
            mono = FontFace(family="Mono", emphasis=TextEmphasis.NONE, size_pt=7.8, color=INK)
            for ln in mo["lines"]:
                r = table.row()
                r.cell(ln["service"], style=FontFace(family="Sans", emphasis="BOLD", size_pt=8, color=INK))
                saved = " (saved price)" if ln.get("source") == "saved" and quote["prices"]["overall"] == "mixed" else ""
                r.cell(f"{ln['item']}{saved}\n{ln['detail']}" if ln.get("detail") else ln["item"] + saved, style=small)
                r.cell(usage(ln), style=mono)
                r.cell(usage(ln, ln["free"]) if ln.get("free") else "–",
                       style=FontFace(family="Mono", emphasis=TextEmphasis.NONE, size_pt=7.8, color=FREE if ln.get("free") else INK_2))
                r.cell(f"{usd_rate(ln['rate'])}\n{ln['rate_unit']}", style=mono)
                r.cell(m(ln["cost"]), style=mono)
            for label_text, value, color in (
                    ("Charges", m(mo["subtotal"]), INK),
                    *((("Sign-up credits", "−" + m(mo["credits"]), FREE),) if mo["credits"] else ()),
                    *(((f"{quote['tax']['name']} at {num(quote['tax']['rate'] * 100)}%", m(mo["tax"]), INK),)
                      if quote["tax"]["rate"] else ()),
                    ("Bill for the month", m(mo["total"]), INK)):
                r = table.row()
                bold = label_text == "Bill for the month"
                r.cell(label_text, colspan=5, align="RIGHT",
                       style=FontFace(family="Sans", emphasis="BOLD" if bold else TextEmphasis.NONE, size_pt=8.3, color=color))
                r.cell(value, style=FontFace(family="Mono", emphasis="BOLD" if bold else TextEmphasis.NONE, size_pt=7.8, color=color))

    # --- nearby regions
    near = [r for r in quote.get("nearby") or []]
    if near:
        with_credits = t["credits"] > 0
        stand_in = all(r.get("total") is None or r.get("own_prices") is False for r in near)
        pdf.heading("The same setup in nearby regions", space_needed=22 + 7 * len(near))
        pdf.para("AWS couldn't be reached, so every region was priced with the same saved US East rates."
                 if stand_in else
                 ("Compared before sign-up credits. " if with_credits else "") +
                 "Closer regions usually respond faster; prices differ by region.", size=8.8)
        pdf.ln(1)
        with pdf.table(col_widths=(96, 40, 42), headings_style=head, text_align=("LEFT", "RIGHT", "RIGHT"),
                       borders_layout="HORIZONTAL_LINES", line_height=5, padding=(1.2, 1.5)) as table:
            r = table.row()
            for h in ("Region", "Distance from you", "Before credits" if with_credits else "Total"):
                r.cell(h)
            for n in near:
                current = n["code"] == region["code"]
                face = FontFace(family="Sans", emphasis="BOLD" if current else TextEmphasis.NONE, size_pt=8.8, color=INK)
                r = table.row()
                r.cell(f"{n['name']}{' (opt-in)' if n.get('opt_in') else ''}{' (this estimate)' if current else ''}", style=face)
                r.cell(f"{num(n['distance_km'], 0)} km" if n.get("distance_km") is not None else "–",
                       style=FontFace(family="Mono", emphasis=TextEmphasis.NONE, size_pt=8.3, color=INK))
                value = n.get("before_credits") if with_credits else n.get("total")
                r.cell(m(value) if value is not None else "not offered",
                       style=FontFace(family="Mono", emphasis="BOLD" if current else TextEmphasis.NONE, size_pt=8.3, color=INK))

    # --- sources and method
    pdf.heading("Where the prices come from", space_needed=40)
    groups: dict[str, list[tuple[str, str]]] = {}
    for key, s in quote["prices"]["sources"].items():
        groups.setdefault(source_status(s), []).append((SOURCE_NAMES.get(key, key), s.get("url") or ""))
    for status, parts in groups.items():
        pdf.set_font("Sans", "", 8.8)
        pdf.set_text_color(*INK)
        for i, (name, url) in enumerate(parts):
            if url:
                pdf.set_text_color(*TEAL)
                pdf.write(4.6, name, link=url)
                pdf.set_text_color(*INK)
            else:
                pdf.write(4.6, name)
            pdf.write(4.6, ", " if i < len(parts) - 1 else "")
        pdf.ln(4.6)
        pdf.para(status, size=8.3, h=4.2)
        pdf.ln(1.5)
    if code != "USD":
        pdf.para(f"Exchange rates from {cur.get('provider') or 'a daily rate feed'}. AWS converts at its own rate, "
                 "so a bill in local currency can differ slightly.", size=8.3, h=4.2)

    pdf.heading("How this estimate was worked out", space_needed=40)
    for text in (
        "AWS bills per calendar month, so the period is split into monthly bills. Servers and databases are charged "
        "for the hours they run; disks and database storage are charged for every day they exist, even while stopped.",
        "Free usage comes off first, every month: 100 GB of data sent to the internet, 1 million Lambda requests and "
        "400,000 GB-seconds of Lambda compute.",
        "Sign-up credits pay the earliest bills first. Tax is added to what is left after credits.",
        "On-Demand prices only. Savings Plans, Reserved Instances and Spot can lower the cost of servers that run all the time.",
    ):
        pdf.set_font("Sans", "", 8.8)
        pdf.set_text_color(*INK_2)
        pdf.cell(4, 4.6, "–")
        pdf.multi_cell(0, 4.6, text, align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(0.8)

    link = context.get("link")
    if link:
        pdf.ln(3)
        pdf.set_font("Sans", "B", 9)
        pdf.set_text_color(*TEAL)
        pdf.cell(0, 5, "Open this estimate online and change it", link=link, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    return bytes(pdf.output())


def filename(quote: dict) -> str:
    p = quote["period"]
    return f"aws-estimate-{quote['region']['code']}-{p['start']}-to-{p['end']}.pdf"
