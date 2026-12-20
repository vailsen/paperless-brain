# services/cross_ref_index.py
"""Inverted index over sidecar cross-references.

Built once at startup; rebuilt after each sync.  All operations are
synchronous and fast (pure dict lookups after build).

Value normalisation: lower-cased, collapsed whitespace.
Trivial-value filter: bare years (1900-2099), numbers ≤ 4 digits, strings
shorter than 4 characters — these appear in almost every document and carry
no discriminating power.

Related-document matching depends on the value (`links_by_value`):

- **An identifier links on its value alone.** "31937800" is the same part
  whether one document labels it "Typ" and the next "SAP-Nr. Kopfteil" — the
  labels are whatever the form printed, and they differ from form to form.
  An identifier is a value with a digit, long enough not to recur by chance:
  letters and digits mixed from `ID_MIN_MIXED` characters ("D 042.0221",
  "VS 2026/226", "KE 52/6"), digits only from `ID_MIN_DIGITS` ("200257").
  Five digits alone stay label-bound: a German postcode is five digits, and so
  is many a small company's customer number.
- **Everything else needs the (normalised) type too**: a name, a word, a short
  number, a date, a statute ("§ 15 BGB"), an amount ("1.234,56 €"). "Hausverwaltung: Max Mustermann" must
  not link to "Patientenname: Max Mustermann". Normalisation collapses spelling
  variants like "Rechnungs-Nr." / "Rechnungsnummer".
"""

import json
import os
import re
from collections import defaultdict

_TRIVIAL_RE = re.compile(r"^(\d{1,4}|(19|20)\d{2})$")


#: A measured value: a number and nothing after it but a unit
#: ("35 mm²/s", "2140 cm²", "6,3 mg/cm²", "≈ 5 bar"). The same viscosity on two
#: test reports does not make them related.
_MEASURE_RE = re.compile(r"^[~≈<>≤≥±+\-]?\s*\d[\d\s.,]*\s*(?:[^\W\d_]{1,4}[µμ°%‰²³]*|[µμ°%‰²³]+[^\W\d_]{0,3})(?:\s*/\s*[^\W\d_]{1,4}[²³]?)?$")
#: A part of the document itself, not a reference to anything outside it:
#: "Diagramm 3", "Tabelle 1", "Abb. 2", "Seite 4", "KW48/26".
_SELF_PART_RE = re.compile(
    r"^(?:diagr(?:amm)?|diagram|tab(?:elle)?|table|abb(?:ildung)?|bild|fig(?:ure)?|"
    r"seite|page|anlage|anhang|annex|kw|cw)\.?\s*\d{1,3}(?:\s*/\s*\d{2,4})?"
    r"(?:\s+(?:zu|zum|zur|to|of|for)\b.*)?$",
    re.IGNORECASE,
)
#: A page counter: "00001 von 00004", "Blatt 2 von 4", "page 3 of 8".
_COUNTER_RE = re.compile(
    r"^(?:(?:blatt|seite|page|sheet|bl\.?|s\.|p\.)\s*)?\d{1,5}\s+(?:von|of|de|sur|di)\s+\d{1,5}$",
    re.IGNORECASE,
)
#: A heading of the document's own text ("## 2 Internet-Zugang", seen on a
#: 57-page contract): a section of this document, not a reference.
_HEADING_RE = re.compile(r"^#{1,6}\s")
#: A duration ("1 Monat", "14 Tage", "3 months") — a period of notice on six
#: contracts made them all "related".
_DURATION_RE = re.compile(
    r"^\d{1,3}\s*(?:tag|tage|tagen|woche|wochen|monat|monate|monaten|jahr|jahre|jahren|"
    r"day|days|week|weeks|month|months|year|years)\b\.?$",
    re.IGNORECASE,
)
#: A full date anywhere in the value ("23.11.2026 -ku-", an author stamp;
#: "11/07/2026 20:48:54", "2026-07-11" on English and ISO forms).
_HAS_DATE_RE = re.compile(
    r"\b\d{1,2}\.\d{1,2}\.(?:19|20)?\d{2}\b|\b\d{1,2}/\d{1,2}/(?:19|20)\d{2}\b|\b(?:19|20)\d{2}-\d{2}-\d{2}\b")
#: A count of something ("1 patch", "3 Stück"): a small number and one word.
_QUANTITY_RE = re.compile(r"^\d{1,3}\s+[^\W\d_]{2,}\.?$")


def is_noise(value: str) -> bool:
    """A value no other document can share meaningfully: a measurement, a part
    of this document, or a stamp with a date. Kept in the sidecar's list only
    when the model wrote it; never indexed (`_is_trivial`)."""
    v = " ".join((value or "").split())
    return bool(_MEASURE_RE.match(v) or _SELF_PART_RE.match(v) or _HAS_DATE_RE.search(v)
                or _COUNTER_RE.match(v) or _HEADING_RE.match(v) or _DURATION_RE.match(v)
                or _QUANTITY_RE.match(v))


#: Pages on which a value must stand in a different variant to count as a
#: page's own number.
PAGE_VARIANTS_MIN = 3


def varies_by_page(value: str, pages: list[dict] | None) -> bool:
    """The value is one page's variant of a number every page prints with a
    different count — a form number per sheet ("031214 G 001310101 / 007269"
    on page 1, "031215 G …" on page 3, …, #731). It refers to nothing outside
    the document. Judged on the page texts: one digit run of the value is
    allowed to vary, and at least `PAGE_VARIANTS_MIN` different variants stand
    on different pages. Two invoice numbers listed on one page stay."""
    v = " ".join((value or "").split())
    runs = list(re.finditer(r"\d{2,}", v))
    if not runs or not pages or len(pages) < PAGE_VARIANTS_MIN:
        return False
    texts = [str(p.get("page_text") or "") for p in pages]
    for run in runs:
        parts = []
        for i, ch in enumerate(v):
            if run.start() <= i < run.end():
                if i == run.start():
                    parts.append(f"(\\d{{{run.end() - run.start()}}})")
                continue
            parts.append(r"\s*" if ch == " " else re.escape(ch))
        pat = re.compile(r"(?<![\w])" + "".join(parts) + r"(?![\w])")
        variants = set()
        for t in texts:
            found = {m.group(1) for m in pat.finditer(t)}
            if len(found) == 1:   # one variant per page: a page's own number
                variants |= found
        if len(variants) >= PAGE_VARIANTS_MIN:
            return True
    return False


def _is_trivial(value: str) -> bool:
    v = " ".join(value.split())  # normalise whitespace
    if len(v) < 4:
        return True
    if _TRIVIAL_RE.match(v):
        return True
    return is_noise(v)


#: A report number with its year: "VS 2026/199" and "VS 26/199" are one report
#: (the same form prints both, the footer the short one).
_YEAR_ID_RE = re.compile(r"^([^\W\d_]{1,4})\s*(?:19|20)(\d{2})\s*/\s*(\d+\S*)$")


_NR_PREFIX_RE = re.compile(r"^[\s:#]*(?:nr|no|nummer|number|num)\b\.?[\s:#]*(?=\d)")


def _normalise(value: str) -> str:
    """Lookup key for a reference value: case, spaces and separators removed, so
    'DE89 3704 0044' and 'de8937040044', 'RE-2023/0815' and 'RE 2023 0815' meet;
    a four-digit year before a slash counts as its last two digits
    ('VS 2026/199' = 'VS 26/199')."""
    v = value.lower().strip()
    # "Nr.55099014" is "55099014": the model copies the form's "Nr." with it.
    v = _NR_PREFIX_RE.sub("", v)
    m = _YEAR_ID_RE.match(v)
    if m:
        v = f"{m.group(1)}{m.group(2)}/{m.group(3)}"
    return re.sub(r"[\s\-./:]+", "", v)


# Observed label synonyms the suffix rule cannot collapse.
_TYPE_ALIASES = {
    "idnummer": "identifikationsnummer",
    "mandatsreferenznummer": "mandatsreferenz",
    "gläubigerid": "gläubigeridentifikationsnummer",
}


#: An identifier of letters and digits needs this many characters (normalised).
ID_MIN_MIXED = 5
#: A digits-only identifier needs this many digits.
ID_MIN_DIGITS = 6

_AMOUNT_RE = re.compile(r"[€$£¥]|\b(?:EUR|USD|CHF|GBP|PLN)\b", re.IGNORECASE)
_DECIMAL_RE = re.compile(r"^[\d\s.]*\d,\d+$")
_DATE_RE = re.compile(r"^\s*(\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{4}-\d{2}-\d{2})\s*$")


#: A norm or a legal act, like a statute: "ISO 23369", "DIN EN 10204",
#: "Richtlinie (EU) 2018/1972". Every document citing it would be "related";
#: it links only under the same label.
_RULEBOOK_RE = re.compile(
    r"^(?:iso|din|en|iec|vde|vdi|astm|sae|ansi|bs|nf|önorm|oenorm|ece)\b|^un\s?r\s?\d|"
    r"\b(?:richtlinie|directive|verordnung|regulation|gesetz|act)\b|\((?:eu|eg|ewg|ec|eec)\)",
    re.IGNORECASE,
)
#: A company by its legal form ("Muster24 GmbH"): a name, not an identifier.
_COMPANY_RE = re.compile(
    r"\b(?:gmbh|ag|kg|kgaa|se|ug|ohg|gbr|e\.\s?v|ltd|inc|llc|plc|s\.?a\.?r\.?l|b\.?v|sp\.?\s?z\s?o\.?\s?o)\.?$",
    re.IGNORECASE,
)


def links_by_value(value: str) -> bool:
    """Whether `value` is an identifier that links documents whatever its label."""
    v = (value or "").strip()
    if ("§" in v or v.lower().startswith(("art.", "art ")) or _DATE_RE.match(v) or _AMOUNT_RE.search(v)
            or _RULEBOOK_RE.search(v) or _COMPANY_RE.search(v)):
        return False
    if _DECIMAL_RE.match(v):  # "16,17", "1.234,5" — a measured number
        return False
    n = _normalise(v)
    if not any(c.isdigit() for c in n):
        return False
    if n.isdigit():
        return len(n) >= ID_MIN_DIGITS
    return len(n) >= ID_MIN_MIXED


_PAIR_RE = re.compile(r"^(?P<a>[^()]+?)\s*\((?P<b>[^()]+)\)\s*$")


#: "VS 25/147, /158, 26/16": one prefix, numbers of the same series after it.
_SERIES_RE = re.compile(r"^(?P<pre>[^\W\d_]{1,4})\s*(?P<year>\d{2,4})\s*/\s*(?P<num>\d+[^\s,;]*)(?P<rest>(?:\s*[,;]\s*(?:\d{2,4})?\s*/\s*\d+[^\s,;]*)+)\s*$")
_SERIES_ITEM_RE = re.compile(r"(?:(\d{2,4})\s*)?/\s*(\d+[^\s,;]*)")


def _series(value: str) -> list[str]:
    """The report numbers of a list written with one prefix — "VS 25/147, /158,
    26/16" → VS 25/147, VS 25/158, VS 26/16 — or [] for anything else."""
    m = _SERIES_RE.match(value or "")
    if not m:
        return []
    pre, year = m.group("pre"), m.group("year")
    out = [f"{pre} {year}/{m.group('num')}"]
    for y, n in _SERIES_ITEM_RE.findall(m.group("rest")):
        year = y or year
        out.append(f"{pre} {year}/{n}")
    return out


def expand(refs: list[dict]) -> list[dict]:
    """A value naming two identifiers — "D 042.2205 (31932300)", a drawing
    number with its SAP number — becomes two references of the same type, so
    each links on its own; a list of report numbers with one prefix ("VS 25/147,
    /158, /161") becomes one reference each. Anything else stays as it is."""
    out: list[dict] = []
    for ref in refs or []:
        series = _series(str(ref.get("value") or ""))
        if len(series) > 1:
            out.extend({**ref, "value": v} for v in series)
            continue
        m = _PAIR_RE.match(str(ref.get("value") or ""))
        if m and links_by_value(m.group("a")) and links_by_value(m.group("b")):
            out.append({**ref, "value": m.group("a").strip()})
            out.append({**ref, "value": m.group("b").strip()})
        else:
            out.append(ref)
    return out


# ── Identifiers the form prints as "label: value" ─────────────────────────────

#: "Gehäuse: D 044.0101" on a test report's data page — the model lists some
#: such lines as cross-references and leaves others out. Code takes every line
#: whose value is an identifier (`links_by_value`), with these exceptions:
#: contact, bank, tax and register data identify the *sender* — on every letter
#: of a company — and would make all of them "related".
_SENDER_LABEL_RE = re.compile(
    r"\b(tel|telefon\w*|phone|fax|mobil\w*|handy|e-?mail|iban|bic|swift|konto\w*|"
    r"account|blz|bankleitzahl|sort\s*code|ust\w*|vat|mwst|steuer\w*|tax|hrb|hra|"
    r"amtsgericht|registergericht|handelsregister|register|plz|postleitzahl|postcode|zip|"
    r"gläubiger\w*|creditor|nip|regon|krs|www|web|internet)\b",
    re.IGNORECASE,
)
_STRUCK_RE = re.compile(r"~~[^~\n]+~~")
_LABEL_LINE_RE = re.compile(r"^\s*(?P<label>[^\W\d_][^:\n|]{1,40}?)\s*:\s*(?P<value>[^\n]+?)\s*$", re.MULTILINE)
#: A measured value, not a name for something: a unit after a number…
_UNIT_RE = re.compile(
    r"\d\s*(bar|mbar|psi|mm|cm|m|km|µm|kg|g|t|h|min|s|ms|%|°c|°|nm|kn|n|kw|w|v|a|hz|l|ml|stk|pcs)\b",
    re.IGNORECASE,
)
#: …a number grouped in thousands ("2 037 000", "1.240.000")…
_GROUPED_RE = re.compile(r"^\d{1,3}(?:[ .\u202f]\d{3})+(?:,\d+)?$")
#: …or several values in one field ("10 000 / 200 000 / 3 000 000", "1 / 90").
_LIST_RE = re.compile(r"\s[/|;=≥≤<>]\s|\s:\s")
#: …or a table row's numbers ("verbleiben 8.431 8.431", "76.629 21.048"):
#: several tokens, one of them grouped or with decimals.
_NUMBERS_RE = re.compile(r"^(?=.*\d[.,]\d)\d[\d.,]*(?:\s+\d[\d.,]*)+$")
LABEL_VALUE_MAX = 40


def label_refs(text: str) -> list[dict]:
    """The identifiers `text` prints as "label: value" lines, as references
    (type = the label). See `_SENDER_LABEL_RE` for what is left out."""
    out: list[dict] = []
    # Crossed-out text (~~…~~, extraction prompt 0.9) is no longer valid.
    text = _STRUCK_RE.sub(" ", text or "")
    for m in _LABEL_LINE_RE.finditer(text):
        label, value = m.group("label").strip(), m.group("value").strip().rstrip(".,;")
        if (
            len(label.split()) > 5
            or any(c.isdigit() for c in label)
            or _SENDER_LABEL_RE.search(label)
            or len(value) > LABEL_VALUE_MAX
            or len(value.split()) > 4
            or _UNIT_RE.search(value)
            or _GROUPED_RE.match(value)
            or _LIST_RE.search(value)
            or _NUMBERS_RE.match(value)
            or is_noise(value)
            or not links_by_value(value)
        ):
            continue
        out.append({"type": label, "value": value})
    return out


#: Values that are sender (or account) data by their shape, whatever label the
#: model gave them: an IBAN, a creditor id, a VAT id, a register number.
#: An IBAN: country, check digits, 11–30 more (an "X" or "*" masks a digit).
_IBAN_RE = re.compile(r"^[A-Z]{2}(?:\d{2}|XX)[A-Z0-9X*]{11,30}$")
_CREDITOR_ID_RE = re.compile(r"^[A-Z]{2}\d{2}\s?ZZZ\s?[A-Z0-9]{6,}$", re.IGNORECASE)
_VAT_ID_RE = re.compile(r"^(?:DE|AT|ATU|LU|NL|FR|BE|PL|IT|ES|CZ|CH)\s?(?:\d[\s.]?){8,11}(?:B\d{2})?$", re.IGNORECASE)
_REGISTER_RE = re.compile(r"^(?:HRB|HRA|GnR)\s?\d", re.IGNORECASE)
#: A web or mail address ("https://…", "www.…", "info@…") — the sender's
#: contact data; a "label: value" split at "https:" leaves "//www.…".
_WEB_RE = re.compile(r"://|^//|\bwww\.|^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$", re.IGNORECASE)
#: A street address ("Musterstr. 12, 86150 Augsburg") or a postcode and
#: town ("L-1234 Luxembourg"): where someone lives or sits.
_ADDRESS_RE = re.compile(
    r"(?:stra(?:ß|ss)e|str\.|weg|gasse|platz|allee|ring|damm|ufer|chaussee|street|road|avenue)\s*\d+\s*[a-z]?\b"
    r"|^(?:[A-Z]{1,2}-)?\d{4,5}\s+[^\W\d_][\w\s.-]+$",
    re.IGNORECASE,
)
#: Labels that only ever name sender, account or contact data. Narrower than
#: `_SENDER_LABEL_RE`: "Steuernummer" on a tax assessment and "Kontonummer"
#: of a building-society contract are the case's own numbers and stay.
_SENDER_ONLY_LABEL_RE = re.compile(
    r"\b(iban|bic|swift|blz|bankleitzahl|ust\w*|vat|umsatzsteuer\w*|hrb|hra|handelsregister\w*|"
    r"registernummer|registergericht|amtsgericht|gläubiger\w*|creditor|weee\w*|tel|telefon\w*|"
    r"telefax|fax|phone|mobil\w*|e-?mail|www|web|sitz|adresse|anschrift|address|stra(?:ß|ss)e|"
    r"strasse|serviceadresse|wohnort|plz|postleitzahl|postcode|zip)\b",
    re.IGNORECASE,
)


def _is_iban(value: str) -> bool:
    """An IBAN by its checksum (mod 97), or a masked one ("DEXX1203…XXX384")."""
    v = value.replace(" ", "").upper()
    if not _IBAN_RE.match(v):
        return False
    if "X" in v[2:] or "*" in v:
        return bool(re.search(r"(?:X{2,}|\*{2,})", v[2:]))
    digits = "".join(str(int(c, 36)) for c in v[4:] + v[:4])
    return int(digits) % 97 == 1


def is_sender_data(label: str, value: str) -> bool:
    """A bank account, creditor or VAT id, register number, phone number or
    address, web or mail address: it identifies a sender (or the archive owner), not a case. One
    company prints it on every letter, and the owner's own IBAN stood on 114
    documents — never a link. Judged by the value's shape first, then the label."""
    v = " ".join((value or "").split())
    if (_is_iban(v) or _CREDITOR_ID_RE.match(v) or _VAT_ID_RE.match(v)
            or _REGISTER_RE.match(v) or _ADDRESS_RE.search(v) or _WEB_RE.search(v)):
        return True
    return bool(_SENDER_ONLY_LABEL_RE.search(label or ""))


def complete(refs: list[dict], pages: list[dict] | None, *, sender: bool = False) -> list[dict]:
    """`refs` (the model's, `expand`ed) plus every `label_refs` identifier of
    `pages` whose value is not among them yet — compared normalised, so the
    model's "Teile-Nummer: D 042.0221" and the form's "Kopfteil: D 042.0221"
    are one reference. Sender data (`is_sender_data`) is left out, the model's
    too — unless `sender` (a field rule may well look for an IBAN)."""
    out, seen = [], set()
    # One reference per value: "IdNr." and "IdNr" with the same number are one.
    for r in expand(refs or []):
        key = _normalise(str(r.get("value") or ""))
        if key and key in seen:
            continue
        seen.add(key)
        out.append(r)
    for page in pages or []:
        for ref in label_refs(page.get("page_text") or ""):
            key = _normalise(ref["value"])
            if key not in seen:
                seen.add(key)
                out.append(ref)
    return [r for r in out
            if not _NUMBERS_RE.match(" ".join(str(r.get("value") or "").split()))
            and (sender or not is_sender_data(str(r.get("type") or ""), str(r.get("value") or "")))
            and not varies_by_page(str(r.get("value") or ""), pages)]


def _normalise_type(type_label: str) -> str:
    """Collapse type-label variants: "Rechnungs-Nr." == "rechnungsnummer"."""
    t = re.sub(r"[^a-z0-9äöüß]", "", (type_label or "").lower())
    if t.endswith("nr"):
        t = t[:-2] + "nummer"
    return _TYPE_ALIASES.get(t, t)


class CrossRefIndex:
    def __init__(self) -> None:
        # normalised value → set of (doc_id, normalised type) carrying this value
        self._index: dict[str, set[tuple[int, str]]] = defaultdict(set)
        # doc_id → raw cross_refs list from sidecar
        self._doc_refs: dict[int, list[dict]] = {}

    # ── Build ─────────────────────────────────────────────────────────────────

    def build(self, sidecar_dir: str) -> None:
        """Scan all sidecars and populate the index."""
        index: dict[str, set[tuple[int, str]]] = defaultdict(set)
        doc_refs: dict[int, list[dict]] = {}

        for filename in os.listdir(sidecar_dir):
            if filename == "index.json" or not filename.endswith(".json"):
                continue
            path = os.path.join(sidecar_dir, filename)
            try:
                with open(path) as f:
                    data = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue

            doc_id = data.get("paperless_id")
            if not isinstance(doc_id, int):
                continue

            # Older sidecars get the form's identifiers too, without a re-ingest.
            refs = complete(data.get("cross_refs") or [], data.get("pages"))
            doc_refs[doc_id] = refs
            for ref in refs:
                val = (ref.get("value") or "").strip()
                if val and not _is_trivial(val):
                    index[_normalise(val)].add(
                        (doc_id, _normalise_type(ref.get("type", "")))
                    )

        self._index = index
        self._doc_refs = doc_refs

    def rebuild(self, sidecar_dir: str) -> None:
        """Alias for build — call after ingesting new documents."""
        self.build(sidecar_dir)

    # ── Query ─────────────────────────────────────────────────────────────────

    def get_related(self, doc_id: int) -> list[dict]:
        """Return enriched cross-ref list for *doc_id*.

        Each item: ``{"type": str, "value": str, "matching_ids": list[int]}``
        where ``matching_ids`` are other docs sharing the same reference value —
        for an identifier (`links_by_value`) under any label, for anything else
        under the same (normalised) reference type.
        Items whose value is trivial or has no matches are included but have an
        empty ``matching_ids`` list (so the dialog can still display raw refs).
        """
        refs = self._doc_refs.get(doc_id, [])
        result = []
        for ref in refs:
            val = (ref.get("value") or "").strip()
            if not val:
                continue
            if _is_trivial(val):
                matching: list[int] = []
            else:
                ref_type = _normalise_type(ref.get("type", ""))
                any_type = links_by_value(val)
                matching = sorted(
                    {
                        d
                        for d, t in self._index.get(_normalise(val), set())
                        if d != doc_id and (any_type or t == ref_type)
                    }
                )
            result.append(
                {
                    "type": ref.get("type", ""),
                    "value": val,
                    "matching_ids": matching,
                }
            )
        return result

    def find_by_value(self, value: str) -> set[int]:
        """Return doc_ids carrying a cross-ref whose value matches *value*.

        Value-based lookup (not doc-based): used by the analytic search tool to
        resolve a literal reference (Aktenzeichen, Rechnungsnummer, …) to every
        document that shares it. Trivial values (bare years, <4 chars) are not
        indexed, so they return an empty set.
        """
        if not value or not value.strip():
            return set()
        return {d for d, _t in self._index.get(_normalise(value), set())}

    def entries_for(self, key: str) -> list[dict]:
        """Every raw reference whose value has this key (`_normalise`), each
        with its document: the spellings and labels one reference has across
        the archive (a field rule drafted from it starts from these)."""
        out = []
        for doc_id in sorted({d for d, _t in self._index.get(key, set())}):
            for ref in self._doc_refs.get(doc_id, []):
                if _normalise(str(ref.get("value") or "")) == key:
                    out.append({**ref, "doc_id": doc_id})
        return out

    def values_with_type(self, type_label: str, limit: int = 8) -> list[str]:
        """Other values filed under this label (normalised), most used first —
        more examples of a reference's shape."""
        want = _normalise_type(type_label)
        counts: dict[str, list] = {}
        for refs in self._doc_refs.values():
            for ref in refs:
                if _normalise_type(ref.get("type", "")) == want:
                    v = str(ref.get("value") or "").strip()
                    if v:
                        counts.setdefault(_normalise(v), [v, 0])[1] += 1
        ranked = sorted(counts.values(), key=lambda vc: -vc[1])
        return [v for v, _n in ranked[:limit]]

    def refs_of(self, doc_id: int) -> list[dict]:
        """The raw cross-references of one document (a copy)."""
        return list(self._doc_refs.get(doc_id, []))

    def has_related(self, doc_id: int) -> bool:
        """Quick check: does *doc_id* have any non-trivial cross-refs with matches?"""
        for r in self.get_related(doc_id):
            if r["matching_ids"]:
                return True
        return False

    # ── Incremental update ────────────────────────────────────────────────────

    def add_document(self, doc_id: int, refs: list[dict]) -> None:
        """Incrementally add or replace one document's entries in the index."""
        self.remove_document(doc_id)
        refs = expand(refs)
        self._doc_refs[doc_id] = list(refs)
        for ref in refs:
            val = (ref.get("value") or "").strip()
            if val and not _is_trivial(val):
                self._index[_normalise(val)].add(
                    (doc_id, _normalise_type(ref.get("type", "")))
                )

    def remove_document(self, doc_id: int) -> None:
        """Remove a document from the index (call before deleting its sidecar)."""
        old_refs = self._doc_refs.pop(doc_id, [])
        for ref in old_refs:
            val = (ref.get("value") or "").strip()
            if val and not _is_trivial(val):
                key = _normalise(val)
                s = self._index.get(key)
                if s is not None:
                    s.discard((doc_id, _normalise_type(ref.get("type", ""))))
                    if not s:
                        del self._index[key]
