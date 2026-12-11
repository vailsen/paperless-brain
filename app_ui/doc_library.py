"""The documents an expert can see, as a compact text tree.

Shown as the "Library" tab of the chat's results drawer and in the findings
page. Not cards with previews: a power user wants to scan two hundred titles,
grouped the way they think about them — by correspondent, tag, document type
or reference — and open one.

"References" groups by the cross-references the extraction found (part,
order, file, report numbers …; `services/cross_ref_index.py`): one group per
value, spelled and labelled as the documents have it, the documents carrying
it below — values shared by several documents first, since those are the
links. A value's labels differ from form to form ("Typ", "SAP-Nr."), so the
group names them all; the filter finds a value by any of them. Only the
listed documents' references are read, so nothing outside the scope shows.

The filter field keeps a group whole: a document row matches when its own
title or its group's name does (`_FILTER_JS`) — Quasar's default looked at the
row alone, so "IBAN" found the group and none of its documents, and "IB" the
groups that happened to hold a title with "ib" in it. A tap on a group's name
opens the document browser filtered to it (`group_url`, `open_group`).

The list comes from the expert's scoped client (`services/expert_scope.py`),
so it is exactly what the expert's tools can reach: what the user sees here is
what the expert sees, nothing more.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from urllib.parse import urlencode

from nicegui import ui

from i18n import get_translator

log = logging.getLogger("doc_library")

GROUPS = ("correspondent", "tag", "document_type", "reference", "field")
#: A tree of thousands of rows stays usable; beyond this the user filters.
MAX_DOCS = 5000

_CSS = """<style>
/* Quasar sizes the scroll content to its widest row: one long title and the
   whole list scrolled sideways, dates and labels off screen. */
.pb-lib .q-scrollarea__content { max-width: 100%; }
.pb-lib .q-tree__node-header { padding: 2px 4px; border-radius: 6px; }
.pb-lib .q-tree__node-header-content { min-width: 0; }
.pb-lib-doc { display: flex; gap: 6px; min-width: 0; width: 100%; font-size: 0.78rem; color: var(--c-text-2); }
.pb-lib-doc .t { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pb-lib-doc .d { flex-shrink: 0; color: var(--c-text-muted); font-variant-numeric: tabular-nums; }
.pb-lib-doc .r { flex-shrink: 1; min-width: 0; max-width: 40%; color: var(--c-text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pb-lib-grp { font-size: 0.8rem; font-weight: 600; color: var(--c-text); display: flex; gap: 6px; min-width: 0; }
.pb-lib-grp .n { color: var(--c-text-muted); font-weight: 400; }
.pb-lib-grp .t { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>"""

#: Quasar's filter, widened to the group: a row matches by its own label or
#: its group's, so a group found by its name still unfolds into its documents.
_FILTER_JS = ("(node, f) => { const t = (f || '').toLowerCase(); "
              "return (node.label || '').toLowerCase().includes(t) "
              "|| (node.grp || '').toLowerCase().includes(t); }")

#: Library grouping → the browser's address key (`app_ui/doc_facets._KEYS`).
URL_KEYS = {"correspondent": "c", "tag": "t", "document_type": "d", "reference": "r", "field": "k"}

_NODE = """
<div v-if="props.node.doc" class="pb-lib-doc">
  <span class="t">{{ props.node.label }}</span><span v-if="props.node.ref" class="r">{{ props.node.ref }}</span><span class="d">{{ props.node.date }}</span>
</div>
<div v-else class="pb-lib-grp"><span class="t">{{ props.node.label }}</span><span class="n">{{ props.node.count }}</span></div>
"""


def _doc_node(d, key: str, ref: str = "", grp: str = "") -> dict:
    node = {"id": f"d:{d.id}:{key}", "label": f"{d.title} (#{d.id})", "doc": d.id,
            "date": d.created.date().isoformat() if getattr(d, "created", None) else ""}
    if ref:
        node["ref"] = ref
    if grp:
        node["grp"] = grp
    return node


def group_url(node: dict) -> str:
    """The browser's address for a group node, filtered to its value; "" for
    a row that is no group."""
    flt = node.get("flt")
    if not flt:
        return ""
    key, value = flt
    return "/browser?" + urlencode([(key, value or "~")])


def _default_refs_of(doc_id: int) -> list[dict]:
    from services.clients import cross_ref_index

    return cross_ref_index.refs_of(doc_id)


def reference_groups(docs: list, refs_of: Callable[[int], list[dict]] | None = None) -> dict[str, dict]:
    """The cross-reference values of `docs`: compact key → {"value": the
    spelling most documents use, "labels": every label the value carries,
    "docs": {doc id: (doc, its label)}}.

    Values are merged as the index merges them (case, spaces and separators
    ignored); trivial ones (a year, a short number) are left out, as there.
    The key is the browser's reference filter value (`doc_facets.REF_FACET`).
    """
    from collections import Counter

    from services.cross_ref_index import _is_trivial, _normalise

    refs_of = refs_of or _default_refs_of
    spell: dict[str, Counter] = defaultdict(Counter)
    labels: dict[str, list[str]] = defaultdict(list)
    members: dict[str, dict[int, tuple]] = defaultdict(dict)
    for d in docs:
        try:
            refs = refs_of(d.id) or []
        except Exception:  # noqa: BLE001
            refs = []
        for r in refs:
            value = " ".join(str(r.get("value") or "").split())
            if not value or _is_trivial(value):
                continue
            key = _normalise(value)
            if not key:
                continue
            label = " ".join(str(r.get("type") or "").split())
            spell[key][value] += 1
            if label and label not in labels[key]:
                labels[key].append(label)
            members[key].setdefault(d.id, (d, label))
    return {key: {"value": spell[key].most_common(1)[0][0], "labels": labels[key], "docs": by_doc}
            for key, by_doc in members.items()}


def reference_name(group: dict) -> str:
    """"DE89 3704 … · IBAN, Bankverbindung": the value and every label."""
    return f"{group['value']} · {', '.join(group['labels'])}" if group["labels"] else group["value"]


def reference_nodes(docs: list, refs_of: Callable[[int], list[dict]] | None = None) -> list[dict]:
    """One group per cross-reference value of `docs`, the documents below it.

    The group is named by the spelling most documents use, plus every label
    the value carries; each document row names its own label. Values shared
    by several documents come first: those are the links.
    """
    groups = []
    for key, g in reference_groups(docs, refs_of).items():
        name = reference_name(g)
        ds = sorted(g["docs"].values(), key=lambda x: x[0].created, reverse=True)
        groups.append((len(ds) < 2, g["value"].casefold(), {
            "id": f"g:{key}",
            "label": name,
            "count": len(ds),
            "flt": [URL_KEYS["reference"], key],
            "children": [_doc_node(d, key, label if len(g["labels"]) > 1 else "", grp=name) for d, label in ds],
        }))
    return [g for *_, g in sorted(groups, key=lambda g: (g[0], g[1]))]


def field_nodes(docs: list) -> list[dict]:
    """"Custom fields": one node per field some document has filled, its
    values below it, the documents below each value — three levels, since a
    field is a dimension of its own, not a value. A value node filters the
    browser to it (`k=<field id>:<value>`); a date counts by its year, as in
    the browser's facets."""
    from app_ui.doc_facets import field_facet_value, field_facets

    out = []
    for facet, name in field_facets(docs).items():
        fid = int(facet.split(":", 1)[1])
        by_val: dict[str, list] = defaultdict(list)
        for d in docs:
            for fv in getattr(d, "custom_fields", None) or []:
                if fv.field_id == fid and not fv.empty:
                    v = field_facet_value(fv)
                    if v and d not in by_val[v]:
                        by_val[v].append(d)
        if not by_val:
            continue
        values = []
        for v in sorted(by_val, key=lambda x: (-len(by_val[x]), x.casefold())):
            ds = sorted(by_val[v], key=lambda d: d.created, reverse=True)
            grp = f"{name} {v}"
            values.append({
                "id": f"g:k:{fid}:{v}", "label": v, "count": len(ds), "grp": name,
                "flt": [URL_KEYS["field"], f"{fid}:{v}"],
                "children": [_doc_node(d, f"k{fid}:{v}", grp=grp) for d in ds],
            })
        n = len({d.id for ds in by_val.values() for d in ds})
        out.append({"id": f"f:{fid}", "label": name, "count": n, "children": values})
    return out


def build_nodes(docs: list, group: str, none_label: str,
                refs_of: Callable[[int], list[dict]] | None = None) -> list[dict]:
    """Tree nodes: one group per value, documents newest first inside it. A
    document with several tags (or references) is listed under each of them."""
    if group == "reference":
        return reference_nodes(docs, refs_of)
    if group == "field":
        return field_nodes(docs)
    buckets: dict[str, list] = defaultdict(list)
    for d in docs:
        if group == "tag":
            keys = list(d.tags or []) or [none_label]
        elif group == "document_type":
            keys = [d.document_type or none_label]
        else:
            keys = [d.correspondent or none_label]
        for k in keys:
            buckets[k].append(d)
    nodes = []
    for key in sorted(buckets, key=lambda k: (k == none_label, k.casefold())):
        ds = sorted(buckets[key], key=lambda d: d.created, reverse=True)
        nodes.append({
            "id": f"g:{key}",
            "label": key,
            "count": len(ds),
            # "(none)" is no value: the browser's "~" stands for it.
            "flt": [URL_KEYS[group if group in URL_KEYS else "correspondent"], "" if key == none_label else key],
            "children": [_doc_node(d, key, grp=key) for d in ds],
        })
    return nodes


def find_node(nodes: list[dict], node_id: str) -> dict | None:
    """The group node `node_id` — at any level ("Custom fields" nests a
    field's values below the field)."""
    for n in nodes:
        if n.get("id") == node_id:
            return n
        if n.get("children") and not str(n.get("id", "")).startswith("d:"):
            hit = find_node(n["children"], node_id)
            if hit is not None:
                return hit
    return None


def tree_filter(tree) -> None:
    """Give a library tree the group-aware filter (`_FILTER_JS`)."""
    tree._props[":filter-method"] = _FILTER_JS


class DocLibrary:
    """One library view. `get_client()` returns the (scoped) Paperless client
    of the moment — called on every load, so an expert switch is picked up.

    `open_group(url)` is called with the browser's address when a group's name
    is tapped; None leaves groups unclickable (the expert editor, whose
    unsaved scope a navigation would lose)."""

    def __init__(self, get_client: Callable[[], object], open_document: Callable[[int], Awaitable[None]],
                 *, subtitle: Callable[[], str] | None = None,
                 open_group: Callable[[str], None] | None = None):
        self._get_client = get_client
        self._open = open_document
        self._open_group = open_group
        self._subtitle = subtitle
        self._docs: list | None = None
        self._group = "correspondent"
        self._tree = None
        self._count = None
        self._sub = None
        self._loading = False

    def render(self) -> None:
        _ = get_translator()
        ui.add_head_html(_CSS)
        with ui.column().classes("w-full h-full gap-1 pb-lib").style("min-width:0; padding:8px;"):
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                ui.toggle(
                    {"correspondent": _("Correspondent"), "tag": _("Tag"), "document_type": _("Type"),
                     "reference": _("References"), "field": _("Custom fields")},
                    value=self._group, on_change=lambda e: self._set_group(e.value),
                # Four choices: in a narrow drawer they wrap instead of pushing
                # the row (and the page) sideways.
                ).props("dense no-caps unelevated toggle-color=primary").style(
                    "font-size:0.75rem; flex-wrap:wrap; min-width:0;")
                ui.element("div").style("flex:1;")
                ui.button(icon="refresh", on_click=self.reload).props("flat dense round size=sm").classes(
                    "card-action-btn").tooltip(_("Reload"))
            search = ui.input(placeholder=_("Filter …")).props("dense outlined clearable").classes("w-full")
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self._count = ui.label("").classes("text-xs").style(
                    "color:var(--c-text-muted); white-space:nowrap; flex-shrink:0;")
                self._sub = ui.label("").classes("text-xs w-full").style(
                    "color:var(--c-text-muted); overflow:hidden; text-overflow:ellipsis; white-space:nowrap;")
            with ui.scroll_area().classes("w-full").style("flex:1; min-height:0;"):
                self._tree = ui.tree([], label_key="label", node_key="id", on_select=self._on_select).classes("w-full")
                self._tree.add_slot("default-header", _NODE)
                tree_filter(self._tree)
                search.bind_value_to(self._tree, "filter")

    def _set_group(self, group: str) -> None:
        self._group = group if group in GROUPS else "correspondent"
        self._fill()

    async def _on_select(self, e) -> None:
        node_id = e.value or ""
        if self._tree is not None:
            self._tree._props["selected"] = None  # a second click opens it again
            self._tree.update()
        if node_id.startswith("d:"):
            try:
                await self._open(int(node_id.split(":")[1]))
            except Exception:
                log.warning("could not open document from the library", exc_info=True)
        elif node_id.startswith("g:") and self._open_group and self._tree is not None:
            node = find_node(self._tree._props.get("nodes") or [], node_id)
            url = group_url(node or {})
            if url:
                self._open_group(url)

    def _fill(self) -> None:
        if self._tree is None:
            return
        _ = get_translator()
        docs = self._docs or []
        self._tree._props["nodes"] = build_nodes(docs[:MAX_DOCS], self._group, _("(none)"))
        self._tree.update()
        if self._count is not None:
            self._count.set_text(
                _("Loading …") if self._docs is None else _("{n} documents").format(n=len(docs)))  # TODO i18n-plural
        if self._sub is not None and self._subtitle:
            self._sub.set_text(self._subtitle())

    async def reload(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._docs = None
        self._fill()
        try:
            from pipelines.search import _drop_no_ingest

            client = self._get_client()
            # Metadata only: the full list (with every document's OCR text)
            # took seconds. A scoped client narrows it to the expert's scope.
            self._docs = _drop_no_ingest(await client.list_catalogue())
        except Exception:
            log.warning("library load failed", exc_info=True)
            self._docs = []
            ui.notify(get_translator()("Could not load the document list."), type="warning")
        finally:
            self._loading = False
        self._fill()

    def invalidate(self) -> None:
        """The expert changed: the next show reloads."""
        self._docs = None

    @property
    def loaded(self) -> bool:
        return self._docs is not None
