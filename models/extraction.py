from pydantic import BaseModel


class PageImage(BaseModel):
    page_number: int
    total_pages: int
    image_bytes: bytes


class ExtractedContent(BaseModel):
    page: int
    page_text: str
    tables: list[dict]
    actions: list[dict]
    page_summary: str
    cross_references: list[dict]
    document_type: str
    # Raw picture entries as the model returned them ({description, belongs_to,
    # box}); ingest validates the boxes and stores them per page.
    images: list[dict] = []


class JsonSidecar(BaseModel):
    paperless_id: int
    full_text: str
    full_summary: str
    full_summary_summarized: str = ""
    pages: list[dict]
    tables: list[dict]
    actions: list[dict]
    cross_refs: list[dict]
    chunks: int
    prompt_version: str
    # The ingestion profile it was read with (services/ingest_profiles.py);
    # {} for a sidecar from before profiles.
    ingest_profile: dict = {}
    # The hybrid path (pipelines/hybrid_read.py): "hybrid", its versions, and
    # the document's scan score (its worst scanned page, 0–100; None without
    # scanned pages). Per page: extractor, route_reason, scan_quality, …
    extractor: str = "vision"
    hybrid_version: str = ""
    document_prompt_version: str = ""
    scan_score: int | None = None
    # A document longer than the full-read limit (pipelines/doc_reading.py):
    # the pages the model read ({"limit", "pages", "head", "tail"}), and the
    # headings of all pages ([{"page", "level", "heading"}]). Empty otherwise.
    excerpt: dict = {}
    outline: list[dict] = []
