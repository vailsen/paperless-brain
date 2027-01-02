# services/vision.py

"""Vision backends for document ingestion.

One page in, one ExtractedContent out. Three transports are supported and the
model is chosen in Settings > Processing from the same registry the chat uses:

    OllamaVisionClient           native /api/chat, `format` constrains decoding
    OpenAICompatibleVisionClient /v1/chat/completions, response_format json_schema
    AnthropicVisionClient        /v1/messages, a tool schema constrains the output

Everything above the transport — prompt assembly, the degenerate-output retry,
JSON parsing — lives in the base class. A new provider therefore cannot skip the
extraction guard by forgetting to call it, which is the failure that would be
invisible afterwards: a bad page reaches the sidecar and nothing ever says so.

All three force the model to emit the extraction schema rather than free-form
JSON. Dense pages otherwise produce output that will not parse, and the pipeline
has no way to recover a page it could not read.
"""

import base64
import logging
import json
import re
from abc import ABC, abstractmethod

import httpx

from config.extraction_rules import (
    CONDENSED_SUMMARY_PROMPT,
    EXTRACTION_JSON_SCHEMA,
    GLOSSARY_HINT,
    TABLE_CONTINUATION_CONTEXT,
    TITLE_DESCRIPTION_PROMPT,
    USER_READING_HINT,
    get_extraction_rules,
)
from services.extraction_guard import (
    MAX_PLAUSIBLE_PAGE_WORDS,
    inspect_page_text,
    salvage_page_text,
)
from services.gpu_yield import touch as _yield_touch
from services import model_host
from models.extraction import ExtractedContent, PageImage

# A local model occasionally drifts into another script mid-summary. Greek
# symbols (Δp, β, ν) are not drift — `services.script_drift` tells the two apart.
from services.script_drift import drifted as _drifted

_SCHEMA_TOOL_NAME = "emit_page_extraction"


def _archive_language_name() -> str:
    from i18n import language_name
    from werkbank.settings_store import get_archive_language
    return language_name(get_archive_language())


# The vision model reads; the chat model computes (with `calculate`). Asked for a
# sum, a vision model added the chain it saw and missed the one it did not
# (a floor plan: 430 + 375 + 909 = 1714 instead of 875 + 909 = 1784); asked
# only to read, the same model listed both chains.
_READ_RULE = (
    "You READ, you do not calculate. Give every value the question needs exactly as printed, "
    "each with where it stands (which label, line, row, axis or side), in the order it is printed. "
    "Where the picture prints a total or subtotal next to its parts, give both as printed. "
    "Never add, subtract, multiply, convert or derive a value, and never state a total the "
    "picture does not print — whoever asked does the arithmetic. A digit you cannot make out "
    "for certain: give your best reading and mark it with '?'."
)


class VisionClient(ABC):
    """Common interface — the pipeline only knows about this."""

    # ── Transport primitives ─────────────────────────────────────────────────

    @abstractmethod
    async def _vision_json(self, prompt: str, image_b64: str) -> str:
        """Page + prompt in, a JSON string matching EXTRACTION_JSON_SCHEMA out."""

    @abstractmethod
    async def _vision_text(self, prompt: str, image_b64: str) -> str:
        """Page + prompt in, free-form text out."""

    @abstractmethod
    async def _text(self, prompt: str) -> str:
        """Prompt in, free-form text out. No image."""

    async def _vision_quick(self, prompt: str, image_b64: str) -> str:
        """Image + prompt in, text out, without the model's thinking where the
        server can switch it off — for narrow reading tasks only (the number
        check of `services.number_check`). Default: `_vision_text`."""
        return await self._vision_text(prompt, image_b64)

    async def _text_quick(self, prompt: str) -> str:
        """`_text` without the model's thinking where the server can switch it
        off. Default: `_text`."""
        return await self._text(prompt)

    async def _ping(self) -> None:
        """The smallest request that makes the server load the model."""
        await self._text(WARM_UP_PROMPT)

    async def warm_up(self) -> float | None:
        """Load the model before the first page needs it (`ingest_job._run`
        starts this with the run, so the model loads while Docling converts).
        Seconds until it answered, or None — never raises: a model that cannot
        answer fails the first page with its own error."""
        import time as _time

        t0 = _time.monotonic()
        try:
            await self._ping()
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).info("[vision] warm-up failed: %s", exc)
            return None
        return _time.monotonic() - t0

    # ── Shared behaviour ─────────────────────────────────────────────────────

    async def analyze_document(
        self,
        page: PageImage,
        document_type: str,
        ai_doc_type: str,
        prev_table: dict | None = None,
        hint: str = "",
        text_layer: str = "",
        glossary: str = "",
        spelling_ref: str = "",
    ) -> ExtractedContent:
        """One page. ``text_layer`` is the page's own text when the PDF is
        born-digital (`services.text_layer.page_texts`): a spelling reference in
        the prompt, and the source of the corrections made after the answer.
        Like the reading hint it is not part of PROMPT_VERSION."""
        from services import text_layer as tl

        # Resolved per call: the profile is settable in Settings > Processing,
        # so binding the rules once at import would serve stale ones until restart.
        _rules_map = get_extraction_rules()
        rules = _rules_map.get(document_type, _rules_map["_default"])
        prompt = rules["prompt"] + (
            f"\n\nWrite page_summary and the image descriptions in {_archive_language_name()}. "
            "page_text is extracted verbatim and keeps the document's original language."
        )
        if prev_table and prev_table.get("rows"):
            prompt += TABLE_CONTINUATION_CONTEXT.format(
                caption=prev_table.get("caption", ""),
                columns=list(prev_table["rows"][-1].keys()),
            )
        if hint.strip():
            prompt += USER_READING_HINT.format(hint=hint.strip())
        prompt += tl.prompt_block(text_layer)
        if glossary.strip():
            prompt += GLOSSARY_HINT.format(lines=glossary.strip())
        result = await self._extract_once(page, prompt, ai_doc_type)

        # Guard against repetition loops. The sampling settings below keep
        # presence_penalty at 0 on purpose, which makes loops more likely; a
        # loop that reaches the sidecar is invisible afterwards, so catch it
        # here. Loops are sampling-dependent, so one retry usually suffices.
        verdict = inspect_page_text(result.page_text)
        if not verdict:
            print(
                f"[vision] page {page.page_number}: degenerate extraction "
                f"({verdict.reason}) — retrying once",
                flush=True,
            )
            result = await self._extract_once(page, prompt, ai_doc_type)
            retry_verdict = inspect_page_text(result.page_text)
            if not retry_verdict:
                print(
                    f"[vision] page {page.page_number}: still degenerate after "
                    f"retry ({retry_verdict.reason}) — truncating to the first "
                    f"{MAX_PLAUSIBLE_PAGE_WORDS} words",
                    flush=True,
                )
                result.page_text = salvage_page_text(result.page_text)
        # Misread words the PDF's own text spells right, and words drifting
        # into another script (always) — in the page text and the tables.
        # A scan has no text layer; its OCR words (`spelling_ref`, only words
        # OCR read alike twice in the document) correct the answer but stay out
        # of the prompt — the model would copy OCR's slips.
        ref = (tl.Reference(text_layer) if text_layer.strip()
               else tl.Reference(spelling_ref, max_edits=1) if spelling_ref.strip() else None)
        result.page_text, changes = tl.correct(result.page_text, ref)
        changes += tl.correct_tables(result.tables, ref)
        if changes:
            print(
                f"[vision] page {page.page_number}: corrected "
                + ", ".join(f"{a!r} → {b!r}" for a, b in dict(changes).items()),
                flush=True,
            )
        return result

    async def _extract_once(
        self, page: PageImage, prompt: str, ai_doc_type: str
    ) -> ExtractedContent:
        """One vision call for one page. Retried by analyze_document if degenerate."""
        image_b64 = base64.b64encode(page.image_bytes).decode("utf-8")
        _yield_touch()
        raw_text = await self._vision_json(prompt, image_b64)
        return self._parse_fields(raw_text, page, ai_doc_type)

    async def describe_page(self, page: PageImage, question: str) -> str:
        """Free-form visual analysis of a single page with a user-defined question."""
        image_b64 = base64.b64encode(page.image_bytes).decode("utf-8")
        prompt = (
            f"You are analyzing page {page.page_number} of {page.total_pages} "
            "of a scanned document.\n\n"
            f"Task: {question}\n\n"
            "Answer precisely. If the task cannot be answered directly, "
            "describe the relevant visible content of the page.\n\n" + _READ_RULE
        )
        _yield_touch()
        return (await self._vision_text(prompt, image_b64)).strip()

    async def describe_picture(
        self, jpeg: bytes, question: str, description: str = "", context: str = ""
    ) -> str:
        """One picture cut from a page, a question about it (chat tool
        `analyze_picture`). What the archive already says about the picture
        comes along, so the answer adds to it instead of repeating it."""
        known = description.strip()
        if context.strip():
            known += f"\nIn its document: {context.strip()}"
        prompt = (
            "You look at ONE picture cut out of a document page (a chart, diagram, drawing or photo).\n"
            + (f"What is already known about it:\n{known}\n\n" if known else "")
            + f"Question: {question}\n\n"
            "Answer from what the picture shows. " + _READ_RULE + " Copy labels exactly; a value "
            "you read off an axis or estimate from a curve is approximate — say so. If something "
            "cannot be made out, say that instead of guessing."
        )
        _yield_touch()
        return (await self._vision_text(prompt, base64.b64encode(jpeg).decode("utf-8"))).strip()

    async def describe_detail(
        self, jpeg: bytes, kind: str, first_description: str, page_text: str, language: str,
        about: str = "", glossary: str = "",
    ) -> str:
        """A chart, diagram or drawing cut out at high resolution, described again
        in detail (`picture_context.refine_details`). It sees its own page's text
        (axis labels, captions) and what the document is about — the summary with
        its numbers masked (`about`) — but no value from elsewhere in the document:
        a number it writes is read off the picture, never an echo of page 1.
        The glossary terms its page uses (`glossary`) are reading help, as in
        the page pass."""
        page_text = (page_text or "").strip()
        prompt = (
            f"You look at ONE {kind or 'picture'} cut out of a document page at high resolution.\n"
            + (f"The document is about (numbers left out on purpose): {about}\n" if about else "")
            + f"A first look at the whole page described it as:\n{first_description}\n\n"
            + ("The text printed on that page (labels and captions belong to the picture only "
               "where the picture shows them):\n<<<\n" + page_text[:4000] + "\n>>>\n\n"
               if page_text else "The page has no text besides its pictures.\n\n")
            + (f"Abbreviations on this page (reading help, not the picture's words):\n{glossary.strip()}\n\n"
               if glossary.strip() else "")
            + "Describe the picture in detail — it is the only place it exists as text. Start with "
            "one sentence saying what it shows (which quantity over which, for what item).\n"
            "- a chart: its type; each axis with label, unit, scale (linear/logarithmic) and range; "
            "every series by its legend entry (a legend printed beside the chart, in the page "
            "text, counts where colour and marker make the match certain; otherwise name the "
            "series by colour and marker and say the match is open); every printed value verbatim; "
            "how many data points each series has (say where points overlap); where each curve "
            "starts, bends, crosses another or a marked line, and ends — values read off the axes "
            "marked \"≈\"; no grid or background colours;\n"
            "- a diagram: its elements, their labels verbatim and how they connect;\n"
            "- a drawing: the part shown, the views, every dimension and tolerance verbatim, "
            "parts list, material, scale;\n"
            "- a photo: the object or scene; every marking, label, number and handwriting on it "
            "verbatim, and where it is (a test piece's marking such as \"5/120\" is evidence); any "
            "crack, fracture, deformation, detachment, wear, corrosion or discolouration, and exactly "
            "where on the object relative to its features (thread, flange, rib, seam, edge, end cap); "
            "arrows or circles added for the reader and what they point at.\n"
            "Only what the picture shows — never the page's text outside it (header, footer, "
            "captions elsewhere); where something cannot be read, say so. "
            f"Write in {language}, as plain text without Markdown. Answer with the description only."
        )
        _yield_touch()
        return (await self._vision_text(prompt, base64.b64encode(jpeg).decode("utf-8"))).strip()

    async def summarize_document(self, full_summary: str, glossary: str = "") -> str:
        prompt = (
            CONDENSED_SUMMARY_PROMPT.format(language=_archive_language_name())
            + (f"\n\nAbbreviations in this archive (use the meaning where it helps a reader):\n{glossary.strip()}"
               if glossary.strip() else "")
            + "\n\nPage summaries:\n" + full_summary
        )
        # Local models occasionally slip into another script mid-sentence
        # (e.g. Russian words in a German summary), or write a number the page
        # summaries do not hold — retry once, then drop the condensed summary
        # so consumers fall back to full_summary. The summary heads every
        # chunk; a made-up value there would be embedded into all of them.
        from services.picture_context import numbers_supported

        for _attempt in range(2):
            _yield_touch()
            result = (await self._text(prompt)).strip()
            if not _drifted(result) and numbers_supported(result, full_summary + "\n" + glossary):
                return result
        return ""

    async def read_rows(self, jpeg: bytes, prompt: str) -> str:
        """A narrow reading task on one image (rows of snippets), thinking off
        where the server allows it (`services.number_check`)."""
        _yield_touch()
        return (await self._vision_quick(prompt, base64.b64encode(jpeg).decode("utf-8"))).strip()

    async def text_answer(self, prompt: str, quick: bool = False) -> str:
        """One text-only request to the ingestion model (no image), e.g. the
        picture context pass (`services.picture_context`). `quick`: without
        the model's thinking, where the server can switch it off."""
        _yield_touch()
        return (await (self._text_quick if quick else self._text)(prompt)).strip()

    async def describe_for_title(self, summary: str) -> tuple[str, str]:
        """(document type, subject) for a document title, from its summary.

        Either part may come back empty — the caller decides what an
        unusable answer means. A reply in another script is treated as empty
        rather than written into someone's archive as a file name.
        """
        prompt = (
            TITLE_DESCRIPTION_PROMPT.format(language=_archive_language_name())
            + "\n\nSummary:\n" + (summary or "").strip()
        )
        _yield_touch()
        raw = (await self._text(prompt)).strip()
        if _drifted(raw):
            return "", ""
        doc_type = subject = ""
        for line in raw.splitlines():
            label, _, value = line.partition(":")
            key = label.strip().strip("*#_- ").upper()
            # Markdown emphasis around the label ("**TYPE:** invoice") leaves
            # its closing half on the value side.
            value = value.strip().strip("*_`\"' ")
            if key == "TYPE":
                doc_type = value
            elif key == "SUBJECT":
                subject = value
        return doc_type, subject

    def _parse_fields(
        self, raw_text: str, page: PageImage, ai_doc_type: str
    ) -> ExtractedContent:
        cleaned = re.sub(r"^```[^\n]*\n?|\n?```[^\n]*$", "", raw_text.strip())
        parsed = json.loads(repair_latex_escapes(cleaned))
        doc_type = ai_doc_type if ai_doc_type else (parsed.get("document_type") or "")
        return ExtractedContent(
            page=page.page_number,
            page_text=parsed.get("page_text", ""),
            tables=parsed.get("tables", []),
            actions=parsed.get("actions", []),
            page_summary=parsed.get("page_summary", ""),
            cross_references=parsed.get("cross_references", []),
            document_type=doc_type,
            images=[i for i in (parsed.get("images") or []) if isinstance(i, dict)],
        )


# LaTeX in a JSON string needs every backslash doubled, and models forget.
# "\sigma" is then an invalid escape (the page fails to parse); worse, "\frac",
# "\times", "\beta" and "\nabla" are *valid* escapes — form feed, tab,
# backspace, newline — and the formula silently loses its command. These are
# the commands that begin with one of those escape letters; the lookahead keeps
# "\n" + "otwendig" a newline.
_LATEX_AFTER_ESCAPE_RE = re.compile(
    r"(?:b(?:eta|inom|ar|ig|egin|oldsymbol|f)|f(?:rac|orall)|n(?:abla|eq|ot|orm|eg)"
    r"|r(?:ho|ightarrow|ight|angle|m)|t(?:imes|heta|au|ext|frac|an|ilde|o|op|riangle))"
    r"(?![A-Za-z])"
)
_HEX4_RE = re.compile(r"[0-9a-fA-F]{4}")


def repair_latex_escapes(raw: str) -> str:
    """Double the backslashes of LaTeX commands inside a model's JSON answer.

    Valid JSON stays byte-identical except for the escapes above.
    """
    if "\\" not in raw:
        return raw
    out: list[str] = []
    i, n = 0, len(raw)
    while i < n:
        c = raw[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        nxt = raw[i + 1 : i + 2]
        if nxt in ("\\", '"', "/"):
            out.append(raw[i : i + 2])
            i += 2
        elif nxt == "u" and _HEX4_RE.match(raw, i + 2):
            out.append(raw[i : i + 6])
            i += 6
        elif nxt and nxt in "bfnrt" and not _LATEX_AFTER_ESCAPE_RE.match(raw, i + 1):
            out.append(raw[i : i + 2])
            i += 2
        else:
            out.append("\\\\")
            i += 1
    return "".join(out)


WARM_UP_PROMPT = "Reply with the single word OK."


class OllamaVisionClient(VisionClient):
    """Native Ollama. `format` constrains decoding to the extraction schema."""

    def __init__(self, base_url: str = "", model: str = ""):
        self._base_url = base_url  # explicit override for scripts; empty = read from settings_store
        self._model = model

    @property
    def base_url(self) -> str:
        if self._base_url:
            return self._base_url
        from werkbank.settings_store import get_ingest_server
        return get_ingest_server()

    @property
    def model(self) -> str:
        if self._model:
            return self._model
        from werkbank.settings_store import get_ingest_model
        return get_ingest_model()

    def _oai_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/v1/chat/completions"

    def _chat_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/api/chat"

    async def _vision_json(self, prompt: str, image_b64: str) -> str:
        from services import inference_activity

        async with httpx.AsyncClient() as client, inference_activity.track(
                self.base_url, self.model, "ingest") as activity:
            response = await client.post(
                self._chat_url(),
                json={
                    "model": self.model,
                    "messages": [{
                        "role": "user",
                        "content": prompt,
                        "images": [image_b64],
                    }],
                    "format": EXTRACTION_JSON_SCHEMA,
                    # Qwen3 degrades under greedy decoding (temp 0 → skipped page
                    # regions); use the model-card sampling. presence_penalty must be
                    # 0 — the modelfile ships 1.5, which makes the model drop
                    # repetitive blocks (table rows, repeated JSON keys).
                    "options": {
                        "temperature": 0.7,
                        "top_p": 0.8,
                        "top_k": 20,
                        "presence_penalty": 0,
                    },
                    "stream": False,
                    "think": False,
                },
                headers=model_host.headers(),
                timeout=model_host.read_timeout(600),
            )
            response.raise_for_status()
            activity.usage(response.json())
        return response.json()["message"]["content"]

    async def _vision_text(self, prompt: str, image_b64: str) -> str:
        from services import inference_activity

        async with httpx.AsyncClient() as client, inference_activity.track(
                self.base_url, self.model, "ingest") as activity:
            response = await client.post(
                self._oai_url(),
                json={
                    "model": self.model,
                    "messages": [{
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                            {"type": "text", "text": prompt},
                        ],
                    }],
                    "stream": False,
                    "think": False,
                    # Ollama's /v1 ignores `think`; it honours this (as in the chat).
                    "reasoning_effort": "none",
                },
                headers=model_host.headers(),
                timeout=model_host.read_timeout(300),
            )
            response.raise_for_status()
            activity.usage(response.json())
        return response.json()["choices"][0]["message"]["content"]

    async def _text(self, prompt: str) -> str:
        from services import inference_activity

        async with httpx.AsyncClient() as client, inference_activity.track(
                self.base_url, self.model, "ingest") as activity:
            response = await client.post(
                self._oai_url(),
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": False,
                    "think": False,
                    # Ollama's /v1 ignores `think`; it honours this (as in the chat).
                    "reasoning_effort": "none",
                },
                headers=model_host.headers(),
                timeout=model_host.read_timeout(120),
            )
            response.raise_for_status()
            activity.usage(response.json())
        return response.json()["choices"][0]["message"]["content"]


def _content_text(message: dict) -> str:
    """Plain text of a message's content: a string, or the text parts of a list."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return "" if content is None else str(content)


class OpenAICompatibleVisionClient(VisionClient):
    """Any /v1/chat/completions endpoint: OpenAI, MiniMax, vLLM, LM Studio, …"""

    def __init__(self, base_url: str, model: str, api_key: str = "", sampling: dict | None = None):
        # base_url is stored with the /v1 suffix, exactly as the chat registry
        # keeps it, so the same registry entry works for both.
        self._base_url = base_url.rstrip("/")
        self.model = model
        self._api_key = api_key
        # The model entry's sampling overrides (`services.sampling.overrides`) —
        # what the chat and the benchmark send for this model. Empty: the
        # model's own values. The page pass leaves the penalties out: a
        # presence penalty makes the model drop repeated table rows.
        self._sampling = dict(sampling or {})

    def _page_sampling(self) -> dict:
        return {k: v for k, v in self._sampling.items() if not k.endswith("_penalty")}

    def _headers(self) -> dict:
        # Local servers accept and ignore a bearer header; sending it
        # unconditionally keeps one code path. The model_host headers are
        # hints for a wake-on-request proxy; other servers ignore them.

        h = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        return {**h, **model_host.headers()}

    def _url(self) -> str:
        base = self._base_url
        if not base.endswith("/v1"):
            base = f"{base}/v1"
        return f"{base}/chat/completions"

    @property
    def base_url(self) -> str:
        return self._base_url

    async def _post(self, payload: dict, timeout: int) -> dict:
        # Tracked like every model request (services/inference_activity.py):
        # untracked, the dashboard called the host idle while ingestion read.
        from services import inference_activity

        async with httpx.AsyncClient() as client, inference_activity.track(
                self._base_url or self._url(), self.model) as activity:
            response = await client.post(
                self._url(), json=payload, headers=self._headers(), timeout=timeout
            )
            response.raise_for_status()
            body = response.json()
            activity.usage(body)
        return body

    async def _vision_json(self, prompt: str, image_b64: str) -> str:
        # strict=False on purpose: strict mode demands additionalProperties:false
        # and every property required throughout, which the table rows ("any
        # object") cannot satisfy. Non-strict still pins the shape well enough,
        # and _parse_fields tolerates a fenced ```json wrapper from servers that
        # ignore response_format entirely.
        def _payload(text: str, with_schema: bool) -> dict:
            body = {
                "model": self.model,
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                        {"type": "text", "text": text},
                    ],
                }],
                "stream": False,
                **self._page_sampling(),
            }
            if with_schema:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "page_extraction",
                        "schema": EXTRACTION_JSON_SCHEMA,
                        "strict": False,
                    },
                }
            return body

        try:
            data = await self._post(_payload(prompt, True), timeout=600)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 400:
                raise
            # Plenty of OpenAI-compatible servers reject response_format wholesale.
            # Fall back to asking for JSON in the prompt rather than failing the
            # page — the parser strips code fences either way. Built fresh rather
            # than mutating the first payload, so the retry shares no state.
            data = await self._post(
                _payload(
                    prompt + "\n\nRespond with JSON only, no prose and no code fence.",
                    False,
                ),
                timeout=model_host.read_timeout(600),
            )
        return _content_text(data["choices"][0]["message"])

    async def _vision_text(self, prompt: str, image_b64: str) -> str:
        data = await self._post(
            {
                "model": self.model,
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                        {"type": "text", "text": prompt},
                    ],
                }],
                "stream": False,
                **self._sampling,
            },
            timeout=model_host.read_timeout(300),
        )
        return _content_text(data["choices"][0]["message"])

    async def _text(self, prompt: str) -> str:
        data = await self._post(
            {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                **self._sampling,
            },
            timeout=model_host.read_timeout(120),
        )
        return _content_text(data["choices"][0]["message"])

    async def _ping(self) -> None:
        # One token is enough to load the model; thinking would only spend it.
        await self._post({"model": self.model, "messages": [{"role": "user", "content": WARM_UP_PROMPT}],
                          "stream": False, "max_tokens": 1}, timeout=model_host.read_timeout(120))

    async def _post_quick(self, body: dict, timeout) -> str:
        # `reasoning_effort: "none"` turns thinking off on Ollama's /v1 and on
        # Basalt (measured: 0 reasoning tokens); a server that rejects the
        # field gets the request without it.
        try:
            data = await self._post({**body, "reasoning_effort": "none"}, timeout=timeout)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 400:
                raise
            data = await self._post(body, timeout=timeout)
        return _content_text(data["choices"][0]["message"])

    async def _text_quick(self, prompt: str) -> str:
        return await self._post_quick({
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            **self._sampling,
        }, model_host.read_timeout(120))

    async def _vision_quick(self, prompt: str, image_b64: str) -> str:
        return await self._post_quick({
            "model": self.model,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                    {"type": "text", "text": prompt},
                ],
            }],
            "stream": False,
            **self._page_sampling(),
        }, model_host.read_timeout(300))


class AnthropicVisionClient(VisionClient):
    """Claude via /v1/messages. A tool schema takes the place of `format`."""

    async def warm_up(self) -> float | None:
        return None   # a cloud model has nothing to load

    _API = "https://api.anthropic.com/v1/messages"
    _VERSION = "2023-06-01"

    def __init__(self, model: str, api_key: str, base_url: str = ""):
        self.model = model
        self._api_key = api_key
        self._base_url = (base_url or "").rstrip("/")

    def _url(self) -> str:
        return f"{self._base_url}/v1/messages" if self._base_url else self._API

    def _headers(self) -> dict:
        return {
            "x-api-key": self._api_key,
            "anthropic-version": self._VERSION,
            "content-type": "application/json",
        }

    @staticmethod
    def _image_block(image_b64: str) -> dict:
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",  # PdfExtractor renders JPEG
                "data": image_b64,
            },
        }

    @property
    def base_url(self) -> str:
        return self._base_url

    async def _post(self, payload: dict, timeout: int) -> dict:
        # Tracked like every model request (services/inference_activity.py):
        # untracked, the dashboard called the host idle while ingestion read.
        from services import inference_activity

        async with httpx.AsyncClient() as client, inference_activity.track(
                self._base_url or self._url(), self.model) as activity:
            response = await client.post(
                self._url(), json=payload, headers=self._headers(), timeout=timeout
            )
            response.raise_for_status()
            body = response.json()
            activity.usage(body)
        return body

    async def _vision_json(self, prompt: str, image_b64: str) -> str:
        # tool_choice forces the model through the schema — the Anthropic
        # equivalent of Ollama's `format`, and far more reliable than asking for
        # JSON in the prompt on a dense page.
        data = await self._post(
            {
                "model": self.model,
                "max_tokens": 8192,
                "tools": [{
                    "name": _SCHEMA_TOOL_NAME,
                    "description": "Return the structured extraction for this page.",
                    "input_schema": EXTRACTION_JSON_SCHEMA,
                }],
                "tool_choice": {"type": "tool", "name": _SCHEMA_TOOL_NAME},
                "messages": [{
                    "role": "user",
                    "content": [self._image_block(image_b64), {"type": "text", "text": prompt}],
                }],
            },
            timeout=600,
        )
        for block in data.get("content", []):
            if block.get("type") == "tool_use":
                return json.dumps(block.get("input") or {})
        # Refusals and max_tokens stops arrive as plain text; let the parser
        # raise so analyze_document's retry gets a chance.
        return "".join(
            b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"
        )

    async def _vision_text(self, prompt: str, image_b64: str) -> str:
        data = await self._post(
            {
                "model": self.model,
                "max_tokens": 4096,
                "messages": [{
                    "role": "user",
                    "content": [self._image_block(image_b64), {"type": "text", "text": prompt}],
                }],
            },
            timeout=300,
        )
        return "".join(
            b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"
        )

    async def _text(self, prompt: str) -> str:
        data = await self._post(
            {
                "model": self.model,
                "max_tokens": 2048,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=120,
        )
        return "".join(
            b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"
        )


def build_vision_client(username: str = "", token: str = "") -> VisionClient:
    """The vision client for the model chosen in Settings > Processing.

    The ingestion model is stored as a registry entry name, and the registry is
    per user and encrypted with that user's Paperless token — so the key can only
    be read while that user is signed in. Sync is always triggered from a signed-in
    session, and the credentials of whoever triggers it are used.

    Falls back to the Ollama client (settings_store server/model, then .env) when
    there is no user context, no stored name, or the name no longer resolves —
    that is the pre-registry behaviour and it keeps working untouched.
    """
    from werkbank.settings_store import get_ingest_model_name

    name = get_ingest_model_name()
    if not name or not (username and token):
        return OllamaVisionClient()

    try:
        from services.model_registry import get_by_name

        entry = get_by_name(name, username, token)
    except Exception:
        entry = None
    if not entry:
        return OllamaVisionClient()

    model = entry.get("model") or ""
    base_url = (entry.get("base_url") or "").rstrip("/")
    api_key = entry.get("api_key") or ""

    if entry.get("backend") == "anthropic":
        return AnthropicVisionClient(model=model, api_key=api_key, base_url=base_url)

    if not base_url:
        return OllamaVisionClient()
    from services.sampling import overrides

    return OpenAICompatibleVisionClient(
        base_url=base_url, model=model, api_key=api_key, sampling=overrides(entry)
    )
