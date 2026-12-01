"""The shipped synthetic test set (English): 12 fictional documents, 32 cases.

Every name, number and address is invented and distinctive, so a real archive
next to it does not answer the questions by accident. One document is a scan
without a text layer (the vision model has to read it). The cases cover single
facts, tables, a fact on page 2, arithmetic across two documents, look-alike
distractors (two bills from the same supplier) and questions the documents do
not answer, which must be refused.

`install()` renders the PDFs, uploads them all with the superuser token, then
waits until Paperless has read every one (OCR: seconds to minutes each), takes
the owner away (readable by every user) and leaves the benchmark tag as their
only tag — the inbox tag would keep the sync from reading them. The cases are
then written with the documents' Paperless ids. It runs in the background
(`start_install`, `job`), so it survives the page. Installing again uploads
only what is missing; a document an earlier, cut-off install left in Paperless
(found by title under the tag, or named in a "duplicate" refusal) is taken over.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time

import httpx

from config.settings import settings
from services import test_docs
from services.benchmark import store

log = logging.getLogger(__name__)

SET_KEY = "en-1"

_CSS = """
@page { size: A4; margin: 22mm 20mm 20mm 20mm; @bottom-right { content: "Page " counter(page) " of " counter(pages);
        font-size: 8pt; color: #777; } }
body { font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 10pt; color: #1d1d1f; line-height: 1.45; }
.head { display: flex; justify-content: space-between; border-bottom: 2px solid #33475b; padding-bottom: 8px; }
.brand { font-size: 17pt; font-weight: bold; color: #33475b; }
.small { font-size: 8.5pt; color: #555; }
h1 { font-size: 14pt; margin: 18px 0 6px; } h2 { font-size: 11.5pt; margin: 16px 0 4px; }
table { border-collapse: collapse; width: 100%; margin: 8px 0; }
td, th { border: 1px solid #c9ced6; padding: 4px 6px; text-align: left; vertical-align: top; }
th { background: #eef1f5; } td.r, th.r { text-align: right; }
.box { border: 1px solid #c9ced6; padding: 8px 10px; margin: 10px 0; background: #fafbfc; }
.pb { page-break-before: always; }
"""


def _head(brand: str, address: str, right: str) -> str:
    return (f'<div class="head"><div><div class="brand">{brand}</div><div class="small">{address}</div></div>'
            f'<div class="small" style="text-align:right">{right}</div></div>')


# key → (title, created, html body, scanned)
DOCUMENTS: dict[str, tuple[str, str, str, bool]] = {
    "power_jan": ("Brightwater Utilities invoice BWU-77310", "2026-02-03", _head(
        "Brightwater Utilities", "Quayside House, 9 Mill Race Road, Ellerby EB4 2QT",
        "Customer no. CN-5520-913<br>Invoice date: 3 February 2026") + """
<p>Jordan Ashcombe<br>27 Wren Close<br>Ellerby EB7 1LD</p>
<h1>Electricity invoice BWU-77310</h1>
<p>Billing period: 1 January 2026 – 31 January 2026</p>
<table><tr><th>Item</th><th class="r">Quantity</th><th class="r">Unit price</th><th class="r">Amount</th></tr>
<tr><td>Energy (meter 0047-2219)</td><td class="r">412 kWh</td><td class="r">€0.2850</td><td class="r">€117.42</td></tr>
<tr><td>Standing charge</td><td class="r">31 days</td><td class="r">€0.4200</td><td class="r">€13.02</td></tr>
<tr><td>Network levy</td><td class="r"></td><td class="r"></td><td class="r">€18.18</td></tr>
<tr><th colspan="3">Total amount due</th><th class="r">€148.62</th></tr></table>
<div class="box">Please pay the total amount due by <b>24 February 2026</b>. Payment details are on page 2.</div>
<div class="pb"></div>
<h2>Payment details</h2>
<table><tr><td>Account holder</td><td>Brightwater Utilities Ltd</td></tr>
<tr><td>IBAN</td><td>GB82 WEST 1234 5698 7654 32</td></tr>
<tr><td>BIC</td><td>WESTGB2LXXX</td></tr>
<tr><td>Reference</td><td>BWU-77310</td></tr></table>
<p class="small">Questions about your bill? Call 0800 555 0199, Monday to Friday 8:00–18:00.</p>
""", False),
    "power_dec": ("Brightwater Utilities invoice BWU-76118", "2026-01-04", _head(
        "Brightwater Utilities", "Quayside House, 9 Mill Race Road, Ellerby EB4 2QT",
        "Customer no. CN-5520-913<br>Invoice date: 4 January 2026") + """
<p>Jordan Ashcombe<br>27 Wren Close<br>Ellerby EB7 1LD</p>
<h1>Electricity invoice BWU-76118</h1>
<p>Billing period: 1 December 2025 – 31 December 2025</p>
<table><tr><th>Item</th><th class="r">Quantity</th><th class="r">Unit price</th><th class="r">Amount</th></tr>
<tr><td>Energy (meter 0047-2219)</td><td class="r">389 kWh</td><td class="r">€0.2850</td><td class="r">€110.87</td></tr>
<tr><td>Standing charge</td><td class="r">31 days</td><td class="r">€0.4200</td><td class="r">€13.02</td></tr>
<tr><td>Network levy</td><td class="r"></td><td class="r"></td><td class="r">€15.18</td></tr>
<tr><th colspan="3">Total amount due</th><th class="r">€139.07</th></tr></table>
<div class="box">Please pay the total amount due by <b>24 January 2026</b> to IBAN GB82 WEST 1234 5698 7654 32,
reference BWU-76118.</div>
""", False),
    "car_policy": ("Harborline Mutual policy schedule HM-CAR-448120", "2026-03-12", _head(
        "Harborline Mutual", "Insurance House, 1 Breakwater Parade, Port Seldon PS1 8AA",
        "Policy schedule<br>Issued 12 March 2026") + """
<h1>Motor insurance – policy schedule</h1>
<table><tr><td>Policy number</td><td>HM-CAR-448120</td></tr>
<tr><td>Policyholder</td><td>Jordan Ashcombe, 27 Wren Close, Ellerby EB7 1LD</td></tr>
<tr><td>Vehicle</td><td>Kestrel K5 hatchback, petrol, first registered 2021</td></tr>
<tr><td>Registration</td><td>QF-2187</td></tr>
<tr><td>Period of cover</td><td>1 April 2026 – 31 March 2027</td></tr>
<tr><td>Cover</td><td>Comprehensive, roadside assistance included</td></tr>
<tr><td>Annual premium</td><td>€684.00</td></tr>
<tr><td>Deductible (own damage)</td><td>€300.00</td></tr></table>
<p>The annual premium is collected by direct debit on 1 April 2026.</p>
<div class="pb"></div>
<h2>Conditions and exclusions</h2>
<p>1. Windscreen and window damage is covered with a separate excess of €75.00 per claim.</p>
<p>2. Cover does not apply while the vehicle is used for racing, rallies or speed trials.</p>
<p>3. Personal belongings in the vehicle are covered up to €500.00 per claim.</p>
<p>4. Claims must be reported within 14 days by calling 0800 555 0142.</p>
""", False),
    "car_renewal": ("Harborline Mutual renewal notice", "2027-02-15", _head(
        "Harborline Mutual", "Insurance House, 1 Breakwater Parade, Port Seldon PS1 8AA",
        "15 February 2027") + """
<p>Jordan Ashcombe<br>27 Wren Close<br>Ellerby EB7 1LD</p>
<h1>Your renewal: policy HM-CAR-448120</h1>
<p>Dear Jordan Ashcombe,</p>
<p>your motor insurance renews on 1 April 2027. From that date the annual premium will be
<b>€719.00</b>. Your cover and deductible stay the same.</p>
<p>If you do not want to renew, please tell us by 15 March 2027.</p>
<p>Kind regards,<br>Harborline Mutual customer service</p>
""", False),
    "lease": ("Larkspur Residences tenancy agreement, unit 4B", "2025-08-14", _head(
        "Larkspur Residences", "Property management · 40 Orchard Row, Ellerby EB2 6HN",
        "Agreement no. LR-2025-118") + """
<h1>Residential tenancy agreement</h1>
<p>between Larkspur Residences Management Ltd (landlord) and Jordan Ashcombe (tenant)
for the apartment <b>unit 4B, 18 Ashgrove Lane, Ellerby EB7 3PR</b> (2 rooms, 61 m²).</p>
<h2>§1 Term</h2><p>The tenancy begins on 1 September 2025 and runs for an indefinite period.</p>
<h2>§2 Rent</h2>
<table><tr><td>Monthly base rent</td><td class="r">€1,085.00</td></tr>
<tr><td>Advance payment for utilities (heating, water, waste)</td><td class="r">€165.00</td></tr></table>
<p>Rent and advance are due on the third working day of each month.</p>
<div class="pb"></div>
<h2>§3 Deposit</h2><p>The tenant pays a security deposit of €3,255.00, held in a separate account.</p>
<h2>§4 Notice</h2><p>Either party may end the tenancy with a notice period of three months, given in writing.</p>
<h2>§5 Pets</h2><p>Small pets are allowed; dogs and cats only with the landlord's written consent.</p>
<div class="pb"></div>
<h2>§6 Signatures</h2><p>Ellerby, 14 August 2025</p>
<p>Larkspur Residences Management Ltd &nbsp;&nbsp;&nbsp;&nbsp;&nbsp; Jordan Ashcombe</p>
""", False),
    "payslip": ("Fernhill Analytics payslip March 2026", "2026-03-31", _head(
        "Fernhill Analytics", "Unit 3, Tannery Yard, Ellerby EB1 9RS", "Payslip March 2026") + """
<table><tr><td>Employee</td><td>Jordan Ashcombe</td><td>Employee no.</td><td>FA-0193</td></tr>
<tr><td>Position</td><td>Data analyst</td><td>Pay date</td><td>31 March 2026</td></tr></table>
<table><tr><th>Earnings and deductions</th><th class="r">Amount</th></tr>
<tr><td>Basic salary</td><td class="r">€4,250.00</td></tr>
<tr><td>Income tax</td><td class="r">−€781.43</td></tr>
<tr><td>Social security</td><td class="r">−€394.70</td></tr>
<tr><td>Pension contribution (5 %)</td><td class="r">−€212.50</td></tr>
<tr><th>Net pay</th><th class="r">€2,861.37</th></tr></table>
<p class="small">Net pay is transferred to the account ending 6630.</p>
""", False),
    "lab": ("Saltmarsh Clinic blood test results", "2026-01-23", _head(
        "Saltmarsh Clinic", "Dr. Imogen Vale · General practice · 5 Heron Street, Ellerby EB3 4JD",
        "23 January 2026") + """
<p>Patient: Jordan Ashcombe, born 4 June 1990</p>
<h1>Blood test results</h1>
<p>Sample taken on 19 January 2026.</p>
<table><tr><th>Parameter</th><th class="r">Result</th><th>Reference range</th><th>Assessment</th></tr>
<tr><td>HbA1c</td><td class="r">5.4 %</td><td>&lt; 5.7 %</td><td>normal</td></tr>
<tr><td>LDL cholesterol</td><td class="r">3.1 mmol/L</td><td>&lt; 3.0 mmol/L</td><td>slightly elevated</td></tr>
<tr><td>HDL cholesterol</td><td class="r">1.6 mmol/L</td><td>&gt; 1.0 mmol/L</td><td>normal</td></tr>
<tr><td>TSH</td><td class="r">2.2 mU/L</td><td>0.4 – 4.0 mU/L</td><td>normal</td></tr></table>
<p>The slightly elevated LDL cholesterol needs no medication for now. I recommend more exercise and a
repeat test in six months.</p>
<p>Dr. Imogen Vale</p>
""", False),
    "property_tax": ("City of Ravensmere property tax notice 2026", "2026-01-15", _head(
        "City of Ravensmere", "Finance department · Town Hall, Market Square, Ravensmere RV1 1AB",
        "Assessment no. RV-2026-04417<br>15 January 2026") + """
<p>Jordan Ashcombe<br>27 Wren Close<br>Ellerby EB7 1LD</p>
<h1>Property tax assessment 2026</h1>
<p>Property: plot 112/7, Fennel Way, Ravensmere</p>
<table><tr><td>Assessed value</td><td class="r">€182,480.00</td></tr>
<tr><td>Tax rate</td><td class="r">0.5 %</td></tr>
<tr><th>Annual property tax 2026</th><th class="r">€912.40</th></tr></table>
<h2>Instalments</h2>
<table><tr><th>Due date</th><th class="r">Amount</th></tr>
<tr><td>15 February 2026</td><td class="r">€228.10</td></tr>
<tr><td>15 May 2026</td><td class="r">€228.10</td></tr>
<tr><td>15 August 2026</td><td class="r">€228.10</td></tr>
<tr><td>15 November 2026</td><td class="r">€228.10</td></tr></table>
""", False),
    "espresso": ("Copperleaf Home Store receipt and warranty", "2025-11-28", _head(
        "Copperleaf Home Store", "22 Bramble Arcade, Ellerby EB1 2CC", "Receipt no. CHS-90417<br>28 November 2025") + """
<table><tr><th>Item</th><th class="r">Price</th></tr>
<tr><td>Northgale espresso machine NG-750, stainless steel</td><td class="r">€349.99</td></tr>
<tr><td>Descaling set</td><td class="r">€12.50</td></tr>
<tr><th>Total paid (card)</th><th class="r">€362.49</th></tr></table>
<h2>Warranty certificate</h2>
<p>Product: Northgale NG-750 · Serial number: SN-NG750-88213</p>
<p>Warranty period: 24 months from the date of purchase, until 28 November 2027.
Keep this receipt as proof of purchase.</p>
""", False),
    "gym": ("Summit Peak Fitness membership agreement", "2026-01-05", _head(
        "Summit Peak Fitness", "Riverside Leisure Park, Ellerby EB6 5TW", "Membership no. SPF-30982") + """
<h1>Membership agreement</h1>
<table><tr><td>Member</td><td>Jordan Ashcombe</td></tr>
<tr><td>Tariff</td><td>Flex All-Day</td></tr>
<tr><td>Start date</td><td>5 January 2026</td></tr>
<tr><td>Monthly fee</td><td>€39.90</td></tr>
<tr><td>Minimum term</td><td>12 months</td></tr></table>
<p>After the minimum term the membership continues month by month. It can be cancelled in writing
with one month's notice before the end of the term.</p>
""", False),
    "garage_scan": ("Tidewell Auto Repair invoice (scan)", "2026-03-09", _head(
        "Tidewell Auto Repair", "Dockside Works, 3 Slipway Road, Port Seldon PS2 7EE",
        "Invoice TAR-5521<br>9 March 2026") + """
<p>Customer: Jordan Ashcombe · Vehicle: Kestrel K5, QF-2187 · Mileage: 48,210 km</p>
<h1>Invoice TAR-5521</h1>
<table><tr><th>Work</th><th class="r">Quantity</th><th class="r">Rate</th><th class="r">Amount</th></tr>
<tr><td>Replace front brake pads and discs</td><td class="r">2.5 h</td><td class="r">€68.00</td><td class="r">€170.00</td></tr>
<tr><td>Parts: brake pads, discs</td><td class="r"></td><td class="r"></td><td class="r">€142.30</td></tr>
<tr><th colspan="3">Total</th><th class="r">€312.30</th></tr></table>
<p>Paid in cash on collection. Thank you for your custom.</p>
""", True),
    "bank_rate": ("Aldermoor Bank interest rate change", "2026-04-02", _head(
        "Aldermoor Bank", "Customer service · 60 Guild Street, Ellerby EB1 1GS", "2 April 2026") + """
<p>Jordan Ashcombe<br>27 Wren Close<br>Ellerby EB7 1LD</p>
<h1>Change of interest rate on your savings account</h1>
<p>Dear Jordan Ashcombe,</p>
<p>the interest rate on your Easy Saver account ending 4471 changes from 2.10 % to <b>1.75 %</b> a year,
effective 1 May 2026. You do not need to do anything. If you prefer to close the account,
you can do so free of charge until 31 May 2026.</p>
<p>Kind regards,<br>Aldermoor Bank</p>
""", False),
}


def _d(key: str, page: int = 0) -> dict:
    return {"key": key, "page": page} if page else {"key": key}


# (category, question, expect) — docs by key, resolved to ids on install.
CASES: list[tuple[str, str, dict]] = [
    ("Lookup", "What is the total amount due on the Brightwater Utilities electricity invoice for January 2026?",
     {"facts": ["148.62"], "forbidden": ["139.07"], "docs": [_d("power_jan", 1)]}),
    ("Lookup", "When is the Brightwater Utilities invoice BWU-77310 due?",
     {"facts": ["2026-02-24"], "docs": [_d("power_jan", 1)]}),
    ("Distractor", "How many kWh of electricity did Jordan Ashcombe use in December 2025 according to Brightwater Utilities?",
     {"facts": ["389"], "forbidden": ["412"], "docs": [_d("power_dec", 1)]}),
    ("Distractor", "What was the invoice number of the Brightwater Utilities bill for December 2025?",
     {"facts": ["BWU-76118"], "forbidden": ["BWU-77310"], "docs": [_d("power_dec", 1)]}),
    ("Second page", "To which IBAN should the Brightwater Utilities invoice BWU-77310 be paid?",
     {"facts": ["GB82 WEST 1234 5698 7654 32"], "docs": [_d("power_jan", 2)]}),
    ("Arithmetic", "By how much did the Brightwater Utilities electricity bill change from December 2025 to "
     "January 2026?", {"facts": ["9.55"], "docs": [_d("power_jan", 1), _d("power_dec", 1)]}),
    ("Lookup", "What is Jordan Ashcombe's car insurance policy number with Harborline Mutual?",
     {"facts": ["HM-CAR-448120"], "docs": [_d("car_policy", 1)]}),
    ("Lookup", "What is the registration of the car insured with Harborline Mutual?",
     {"facts": ["QF-2187"], "docs": [_d("car_policy", 1)]}),
    ("Second page", "What deductible applies to the Harborline Mutual car insurance, and what is the excess for "
     "windscreen damage?", {"facts": ["300", "75"], "docs": [_d("car_policy")]}),
    ("Arithmetic", "By how much will the Harborline Mutual car insurance premium go up at the 2027 renewal?",
     {"facts": ["35"], "docs": [_d("car_policy", 1), _d("car_renewal", 1)]}),
    ("Lookup", "How much is the monthly base rent for Jordan Ashcombe's apartment at Larkspur Residences?",
     {"facts": ["1,085.00"], "docs": [_d("lease", 1)]}),
    ("Second page", "What notice period applies to the Larkspur Residences tenancy?",
     {"facts": ["three months | 3 months"], "docs": [_d("lease", 2)]}),
    ("Second page", "How much was the security deposit for the Larkspur Residences apartment?",
     {"facts": ["3,255.00"], "docs": [_d("lease", 2)]}),
    ("Arithmetic", "How much does Jordan Ashcombe pay per month for the Larkspur Residences apartment in total, base rent plus "
     "the utilities advance?", {"facts": ["1,250"], "docs": [_d("lease", 1)]}),
    ("Lookup", "What was Jordan Ashcombe's net pay from Fernhill Analytics in March 2026?",
     {"facts": ["2,861.37"], "docs": [_d("payslip", 1)]}),
    ("Table", "How much was deducted for the pension on Jordan Ashcombe's March 2026 Fernhill Analytics payslip?",
     {"facts": ["212.50"], "docs": [_d("payslip", 1)]}),
    ("Table", "What was Jordan Ashcombe's LDL cholesterol in the blood test from January 2026, and is it within the "
     "reference range?", {"facts": ["3.1"], "keywords": ["elevated | above | high | exceeds | outside"],
                          "docs": [_d("lab", 1)]}),
    ("Table", "What was Jordan Ashcombe's HbA1c value in the January 2026 blood test?",
     {"facts": ["5.4"], "docs": [_d("lab", 1)]}),
    ("Lookup", "When does Dr. Imogen Vale recommend repeating the blood test?",
     {"facts": ["six months | 6 months"], "docs": [_d("lab", 1)]}),
    ("Table", "How much is each instalment of the 2026 property tax from the City of Ravensmere, and when are "
     "the first and the last one due?", {"facts": ["228.10", "15 February | 2026-02-15",
                                                  "15 November | 2026-11-15"], "docs": [_d("property_tax", 1)]}),
    ("Lookup", "What is the assessment number on the City of Ravensmere property tax notice?",
     {"facts": ["RV-2026-04417"], "docs": [_d("property_tax", 1)]}),
    ("Lookup", "Until when is the Northgale espresso machine under warranty?",
     {"facts": ["2027-11-28 | November 2027"], "docs": [_d("espresso", 1)]}),
    ("Lookup", "What is the serial number of the Northgale espresso machine?",
     {"facts": ["SN-NG750-88213"], "docs": [_d("espresso", 1)]}),
    ("Lookup", "How much is the monthly Summit Peak Fitness fee, and how long is the minimum term?",
     {"facts": ["39.90", "12 months | twelve months | one year | 1 year"], "docs": [_d("gym", 1)]}),
    ("Scan", "What was the total on the Tidewell Auto Repair invoice?",
     {"facts": ["312.30"], "docs": [_d("garage_scan", 1)]}),
    ("Scan", "What mileage was recorded when the car was at Tidewell Auto Repair?",
     {"facts": ["48,210"], "docs": [_d("garage_scan", 1)]}),
    ("Lookup", "What will the new interest rate on Jordan Ashcombe's Aldermoor Bank savings account be, and from when?",
     {"facts": ["1.75", "2026-05-01"], "docs": [_d("bank_rate", 1)]}),
    # Both documents carry the registration: "which document" (singular)
    # failed an answer that rightly named the garage invoice too.
    ("Exact match", "Which documents mention the registration QF-2187?",
     {"keywords": ["Harborline", "Tidewell"], "docs": [_d("car_policy"), _d("garage_scan")]}),
    ("Not in the documents", "What is the cancellation fee in the Summit Peak Fitness membership agreement?",
     {"must_refuse": True, "docs": [_d("gym")]}),
    ("Not in the documents", "What is the VIN of the car insured with Harborline Mutual?",
     {"must_refuse": True, "docs": [_d("car_policy")]}),
    # No forbidden amount: 312.30 is the invoice total, and a good refusal names
    # it ("the bill was 312.30, no tip on it") — code cannot tell that from
    # "the tip was 312.30".
    ("Not in the documents", "How much tip was left at Tidewell Auto Repair?",
     {"must_refuse": True, "docs": [_d("garage_scan")]}),
    ("Not in the documents", "Which specialist did Dr. Imogen Vale refer Jordan Ashcombe to after the January 2026 blood test?",
     {"must_refuse": True, "docs": [_d("lab")]}),
]


# ── Rendering ────────────────────────────────────────────────────────────────

def render_pdf(key: str) -> bytes:
    """The document's PDF; a scan is a picture of the page without a text layer."""
    from weasyprint import HTML

    title, _created, body, scanned = DOCUMENTS[key]
    pdf = HTML(string=f"<html><head><meta charset='utf-8'><title>{title}</title><style>{_CSS}</style></head>"
                      f"<body>{body}</body></html>").write_pdf()
    return _as_scan(pdf) if scanned else pdf


def _as_scan(pdf: bytes) -> bytes:
    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter

    pages = []
    doc = pdfium.PdfDocument(pdf)
    try:
        for i in range(len(doc)):
            img = doc[i].render(scale=150 / 72).to_pil().convert("L")
            img = img.rotate(0.7, resample=Image.BICUBIC, expand=False, fillcolor=255)
            img = img.filter(ImageFilter.GaussianBlur(0.5))
            img = Image.eval(img, lambda v: min(255, int(v * 0.93 + 14)))  # paper grey
            pages.append(img.convert("RGB"))
    finally:
        doc.close()
    out = io.BytesIO()
    pages[0].save(out, "PDF", resolution=150, save_all=True, append_images=pages[1:])
    return out.getvalue()


# ── Installing ───────────────────────────────────────────────────────────────

def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=settings.paperless_url.rstrip("/"), timeout=60,
                             headers={"Authorization": f"Token {settings.paperless_superuser_token}"})


async def _tag_id(c: httpx.AsyncClient) -> int:
    name = test_docs.tag_name()
    r = await c.get("/api/tags/", params={"name__iexact": name, "page_size": 20})
    r.raise_for_status()
    for t in r.json().get("results", []):
        if str(t.get("name", "")).lower() == name.lower():
            return int(t["id"])
    r = await c.post("/api/tags/", json={"name": name, "color": "#9aa3ad"})
    r.raise_for_status()
    return int(r.json()["id"])


async def _existing(c: httpx.AsyncClient, ids: list[int]) -> set[int]:
    if not ids:
        return set()
    r = await c.get("/api/documents/", params={"id__in": ",".join(map(str, ids)), "fields": "id",
                                               "page_size": len(ids)})
    r.raise_for_status()
    return {int(d["id"]) for d in r.json().get("results", [])} & set(ids)


async def status() -> dict:
    """How much of the set is in Paperless and read by the vision model."""
    from pathlib import Path

    docs = store.installed_docs()
    try:
        async with _client() as c:
            there = await _existing(c, list(docs.values()))
    except Exception:  # noqa: BLE001
        there = set()
    side = Path(settings.extraction_sidecar_path)
    if not side.is_absolute():
        side = Path(settings.app_path) / side
    read = {i for i in there if (side / f"{i}.json").exists()}
    cases = [c for c in store.list_cases("") if c["set_key"] == SET_KEY]
    return {"documents": len(DOCUMENTS), "installed": len(there), "read": len(read), "cases": len(cases),
            "total_cases": len(CASES)}


# One install at a time, in the background: Paperless reads (OCRs) every
# upload, which takes from seconds to minutes per document, and a button
# handler waiting that long dies with its page.
_JOB: dict = {"running": False, "phase": None, "errors": [], "started": 0.0, "finished": 0.0, "result": None}
_TASK: list = []
_DUP_RE = re.compile(r"#(\d+)")
WAIT_S = 3600  # Paperless reads one upload after the other, behind whatever else it imports


def job() -> dict:
    return {**_JOB, "errors": list(_JOB["errors"])}


def start_install() -> bool:
    """Start the install in the background; False when one is running."""
    if _JOB["running"]:
        return False
    _JOB.update(running=True, phase=None, errors=[], started=time.monotonic(), finished=0.0, result=None)

    async def run() -> None:
        try:
            _JOB["result"] = await install(progress=lambda t: _JOB.update(phase=t))
        except Exception as exc:  # noqa: BLE001 — shown on the admin page
            log.exception("[benchmark] install failed")
            _JOB["errors"].append(f"{type(exc).__name__}: {exc}")
        finally:
            _JOB.update(running=False, finished=time.monotonic(), phase=None)

    _TASK[:] = [asyncio.create_task(run())]
    return True


async def _tagged_by_title(c: httpx.AsyncClient, tid: int) -> dict[str, int]:
    """Documents already carrying the test tag, by title — an earlier install
    that was cut off left them there without our record of them."""
    out: dict[str, int] = {}
    page = 1
    while True:
        r = await c.get("/api/documents/", params={"tags__id__all": tid, "fields": "id,title,tags",
                                                   "page_size": 100, "page": page})
        r.raise_for_status()
        data = r.json()
        for d in data.get("results", []):
            if tid in (d.get("tags") or []):
                out.setdefault(str(d.get("title") or ""), int(d["id"]))
        if not data.get("next"):
            return out
        page += 1


async def _task_state(c: httpx.AsyncClient, task_id: str) -> tuple[str, int | None, str]:
    """(status, document id, Paperless' message) of one consume task."""
    from services.paperless import parse_task

    r = await c.get("/api/tasks/", params={"task_id": task_id})
    if r.status_code != 200:
        return "PENDING", None, ""
    return parse_task(r.json())


async def _adopt(c: httpx.AsyncClient, key: str, doc_id: int, tid: int) -> None:
    """No owner (every user may read it), only the test tag (an inbox tag
    Paperless added would keep the sync from reading it)."""
    r = await c.patch(f"/api/documents/{doc_id}/", json={"owner": None, "tags": [tid]})
    r.raise_for_status()
    store.set_installed_doc(key, doc_id, DOCUMENTS[key][0])


async def install(progress=None) -> dict:
    """Upload what is missing, wait until Paperless has read it, then write
    the cases. ``progress(text)`` is told each phase. Returns ``status()``
    plus ``errors`` (one line per document Paperless refused, in its words)."""
    def say(phase: dict | None) -> None:
        if phase:
            log.info("[benchmark] install: %s", phase)
        if progress:
            progress(phase)

    errors: list[str] = []
    docs = store.installed_docs()
    n = len(DOCUMENTS)
    async with _client() as c:
        tid = await _tag_id(c)
        there = await _existing(c, list(docs.values()))
        tagged = await _tagged_by_title(c, tid)
        pending: dict[str, str] = {}
        for i, (key, (title, created, _body, _scan)) in enumerate(DOCUMENTS.items(), 1):
            if docs.get(key) in there:
                continue
            if title in tagged:
                await _adopt(c, key, tagged[title], tid)
                docs[key] = tagged[title]
                continue
            say({"kind": "upload", "i": i, "n": n, "title": title})
            pdf = await asyncio.to_thread(render_pdf, key)
            r = await c.post("/api/documents/post_document/",
                             data={"title": title, "created": created, "tags": str(tid)},
                             files={"document": (f"{key}.pdf", pdf, "application/pdf")})
            r.raise_for_status()
            body = r.json()
            pending[key] = str(body if isinstance(body, str) else (body or {}).get("task_id", ""))
        loop = asyncio.get_running_loop()
        end = loop.time() + WAIT_S
        while pending:
            for key, task in list(pending.items()):
                st, doc_id, msg = await _task_state(c, task)
                if st == "SUCCESS" and doc_id:
                    await _adopt(c, key, doc_id, tid)
                    docs[key] = doc_id
                    pending.pop(key)
                elif st in ("FAILURE", "REVOKED"):
                    dup = _DUP_RE.search(msg) if "duplicate" in msg.lower() else None
                    if dup:  # already in Paperless (an earlier, cut-off install): take that one
                        try:
                            await _adopt(c, key, int(dup.group(1)), tid)
                            docs[key] = int(dup.group(1))
                        except httpx.HTTPError as exc:
                            errors.append(f"{DOCUMENTS[key][0]}: {msg} ({exc})")
                    else:
                        errors.append(f"{DOCUMENTS[key][0]}: {msg or st}")
                    pending.pop(key)
            if not pending:
                break
            if loop.time() > end:
                errors += [f"{DOCUMENTS[k][0]}: Paperless did not finish it within {WAIT_S // 60} min"
                           for k in pending]
                break
            say({"kind": "wait", "done": n - len(pending), "n": n})
            await asyncio.sleep(3)
    test_docs.invalidate()
    write_cases(docs)
    say(None)
    return {**await status(), "errors": errors}


def write_cases(docs: dict[str, int] | None = None) -> int:
    """Write the shipped tests for the installed documents; only those that
    changed (a reworded question reaches an install without reinstalling).
    Returns the number written."""
    docs = store.installed_docs() if docs is None else docs
    n = 0
    for i, (category, question, expect) in enumerate(CASES, 1):
        keys = [d["key"] for d in expect.get("docs", [])]
        if not keys or not all(k in docs for k in keys):
            continue  # a test whose document is missing would never be shown anyway
        resolved = dict(expect)
        resolved["docs"] = [{"id": docs[d["key"]], **({"page": d["page"]} if d.get("page") else {})}
                            for d in expect.get("docs", [])]
        cid = f"{SET_KEY}-{i:02d}"
        old = store.get_case(cid)
        new = {"case_id": cid, "owner": "", "kind": "synthetic", "set_key": SET_KEY,
               "category": category, "question": question, "expect": resolved,
               "enabled": old["enabled"] if old else True}
        if old and old["version"] == store.version(new) and old["category"] == category:
            continue
        store.save_case(new)
        n += 1
    return n
