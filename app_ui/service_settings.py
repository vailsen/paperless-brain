"""Admin area: where Docling, Whisper and SearXNG run — on this server, on
another machine, or not at all (`services/service_setup.py`).

Saving follows the settings' rule: where a service runs saves the moment it
changes; the address, key and model of a remote one have a Save button. Picking
"On this server" starts the model's download; the line below shows it.
"""

from __future__ import annotations

from datetime import datetime

from nicegui import ui

from app_ui.global_settings import _header, _hint, _saved
from services import docling_reader, service_setup, transcription, whisper_local

_WARN = "w-full text-xs px-2 py-1 adm-warn"


def install_line(_, status: dict, retry, *, gb: str = "") -> bool:
    """One line on a model's download; True while it runs."""
    state = status["state"]
    if state == "running":
        with ui.row().classes("items-center gap-2"):
            ui.spinner(size="xs")
            ui.label(_("Downloading the model …") + (f" {gb}" if gb else "")).classes("text-xs text-gray-400")
        return True
    if state == "ready":
        with ui.row().classes("items-center gap-2"):
            ui.icon("check_circle", size="xs").style("color:var(--c-accent-text)")
            ui.label(_("Installed on this server.")).classes("text-xs text-gray-400")
        return False
    with ui.column().classes("w-full gap-1"):
        ui.label(_("The download failed: {error}").format(error=status["error"]) if state == "failed"
                 else _("The model is not on this server yet.")).classes(_WARN)
        ui.button(_("Download"), icon="download", on_click=retry).props("flat dark dense no-caps")
    return False


def _watch(box: ui.refreshable, running: dict) -> None:
    """Redraw `box` every 2 s while a download runs."""
    def _tick() -> None:
        if running["on"]:
            box.refresh()
    ui.timer(2.0, _tick)


def _remote_form(_, service: str, *, placeholder: str, hint: str, key_hint: str = "", extra=None, test) -> None:
    """Address and key of a remote service, with Test and Save. Without a
    `key_hint` the service knows no key. `extra`: builds
    more fields, returns {name: element}. `test(url, key, values)` → (type, text)."""
    setup = service_setup.get(service)
    url = ui.input(_("Address"), value=setup["url"], placeholder=placeholder).props(
        "outlined dark dense").classes("w-full mt-2")
    _hint(hint)
    key = ui.input(_("API key"), password=True, password_toggle_button=True,
                   placeholder=_("stored — empty keeps it") if setup["has_key"] else "").props(
        "outlined dark dense stack-label autocomplete=new-password").classes("w-full mt-2")
    if key_hint:
        _hint(key_hint)
    drop = ui.checkbox(_("Remove the stored key")).classes("text-xs text-gray-400")
    drop.set_visibility(setup["has_key"])
    key.set_visibility(bool(key_hint))
    fields = extra() if extra else {}

    def _key() -> str | None:
        """What the form means: None = the stored key."""
        return (key.value or "").strip() or ("" if drop.value else None)

    def _address() -> str:
        try:
            return service_setup.normalize_url(url.value or "")
        except ValueError:
            ui.notify(_("Enter the address of the service."), type="warning")
            return ""

    async def _test() -> None:
        address = _address()
        if not address:
            return
        btn.props("loading")
        try:
            secret = _key()
            kind, text = await test(address, service_setup.key_of(service) if secret is None else secret,
                                    {n: f.value or "" for n, f in fields.items()})
        finally:
            btn.props(remove="loading")
        ui.notify(text, type=kind, multi_line=True)

    def _save() -> None:
        address = _address()
        if not address:
            return
        service_setup.save(service, use="remote", url=address, key=_key(),
                           **{n: f.value or "" for n, f in fields.items()})
        docling_reader.last_failure = None if service == service_setup.DOCLING else docling_reader.last_failure
        now = service_setup.get(service)
        url.set_value(now["url"])
        key.set_value("")
        drop.set_value(False)
        drop.set_visibility(now["has_key"])
        key.props(f'placeholder="{_("stored — empty keeps it") if now["has_key"] else ""}"')
        _saved(_)

    with ui.row().classes("gap-2 mt-2"):
        ui.button(_("Save"), icon="save", on_click=_save).props("unelevated dark dense").classes(
            "bg-primary text-white")
        btn = ui.button(_("Test"), icon="network_check", on_click=_test).props("flat dark dense")


def _use_toggle(options: dict, value: str, on_change) -> None:
    ui.toggle(options, value=value, on_change=lambda e: on_change(e.value)).props(
        "dense no-caps unelevated toggle-color=primary").classes("adm-use mt-2")


def docling_section(_) -> None:
    _header("description", "Docling", _("Reads text, tables and scans of your documents"))
    running = {"on": False}

    def _install() -> None:
        docling_reader.install()
        state.refresh()

    def _pick(use: str) -> None:
        shown["use"] = use
        if use == "remote" and not service_setup.get(service_setup.DOCLING)["url"]:
            body.refresh()  # saved with its address
            return
        service_setup.save(service_setup.DOCLING, use=use)
        docling_reader.last_failure = None
        if use == "local":
            docling_reader.install()
        _saved(_)
        body.refresh()

    async def _test(url: str, key: str, _values: dict) -> tuple[str, str]:
        return {
            "ok": ("positive", _("Docling answers.")),
            "asleep": ("positive", _("The proxy accepts the key. The machine behind it is asleep and was not woken.")),
            "key": ("warning", _("The API key was refused. Behind a proxy, the key must also be allowed to use Docling.")),
            "other": ("warning", _("Something answers at this address, but not Docling.")),
            "unreachable": ("warning", _("Nothing answers at this address.")),
        }[await docling_reader.check(url, key)]

    @ui.refreshable
    def state() -> None:
        running["on"] = install_line(_, docling_reader.status(), _install)

    @ui.refreshable
    def body() -> None:
        use = shown["use"]
        running["on"] = False
        _use_toggle({"local": _("On this server"), "remote": _("Remote"), "off": _("Off")}, use, _pick)
        if docling_reader.last_failure and use != "off":
            f = docling_reader.last_failure
            ui.label(_("Docling failed at {time}: {error}. The vision model read those pages instead.").format(
                time=datetime.fromtimestamp(f["at"]).strftime("%d.%m. %H:%M"), error=f["text"])).classes(_WARN)
        if use == "local":
            state()
            _hint(_("Runs on this server's processor, a few seconds per page. Its models (about 0.5 GB) "
                    "are downloaded automatically."))
        elif use == "remote":
            _remote_form(
                _, service_setup.DOCLING, placeholder="http://192.168.1.50:5001", test=_test,
                hint=_("A docling-serve on a stronger machine. If that machine sleeps, the address of a "
                       "wake-on-request proxy in front of it."),
                key_hint=_("Only if the service or the proxy asks for one."))
            _hint(_("The inbox still reads the first two pages of a new document on this server, so it "
                    "never wakes the other machine."))
        else:
            _hint(_("The vision model reads every page, whatever the ingestion profile says. That is slower "
                    "and needs a model that can read images."))

    shown = {"use": service_setup.get(service_setup.DOCLING)["use"]}
    body()
    _watch(state, running)


def whisper_section(_) -> None:
    from app_ui.memo_dialog import DICTATION_LANGUAGES

    _header("mic", _("Speech recognition (Whisper)"),
            _("For voice memos and the microphone in the chat. Optional"))
    running = {"on": False}

    def _setup() -> dict:
        return service_setup.get(service_setup.WHISPER)

    def _model() -> str:
        return _setup()["local_model"] or whisper_local.DEFAULT_MODEL

    def _install() -> None:
        whisper_local.install(_model())
        state.refresh()

    def _pick(use: str) -> None:
        shown["use"] = use
        if use == "remote" and not _setup()["url"]:
            body.refresh()  # saved with its address
            return
        service_setup.save(service_setup.WHISPER, use=use)
        if use == "local":
            whisper_local.install(_model())
        else:
            whisper_local.unload()
        _saved(_)
        body.refresh()

    def _pick_model(name: str) -> None:
        service_setup.save(service_setup.WHISPER, local_model=name)
        whisper_local.install(name)
        _saved(_)
        state.refresh()

    async def _test(url: str, key: str, values: dict) -> tuple[str, str]:
        why = await transcription.check(url, key, values["model"])
        return ("warning", _(why)) if why else ("positive", _("The service transcribes."))

    def _language(label_only: bool = False):
        now = _setup()["language"].lower()
        now = "" if now == "auto" else now
        options = {"": _("Detect"), **DICTATION_LANGUAGES}
        options.setdefault(now, now)
        sel = ui.select(options, value=now, label=_("Language, unless a user picks their own")).props(
            "outlined dark dense").classes("w-full mt-2")
        if not label_only:
            sel.on_value_change(lambda e: (service_setup.save(service_setup.WHISPER, language=e.value), _saved(_)))
        return sel

    @ui.refreshable
    def state() -> None:
        st = whisper_local.status(_model())
        running["on"] = install_line(_, st, _install, gb=_("{done} of {total} GB").format(
            done=f"{st['gb']:.1f}", total=st["total_gb"]))

    def _remote_fields() -> dict:
        model = ui.input(_("Model"), value=_setup()["model"], placeholder="whisper-1").props(
            "outlined dark dense").classes("w-full mt-2")
        _hint(_("The name the service expects. Many services ignore it."))
        return {"model": model, "language": _language(label_only=True)}

    @ui.refreshable
    def body() -> None:
        use = shown["use"]
        running["on"] = False
        _use_toggle({"off": _("Off"), "local": _("On this server"), "remote": _("Remote")}, use, _pick)
        if use == "local":
            ui.select({n: f"{n} ({gb} GB)" for n, (_repo, gb) in whisper_local.MODELS.items()},
                      value=_model(), label=_("Model"), on_change=lambda e: _pick_model(e.value)).props(
                "outlined dark dense").classes("w-full mt-2")
            state()
            _hint(_("large-v3-turbo recognises best. The smaller ones need less memory and time, and make more "
                    "mistakes. The model runs on this server's processor, is downloaded automatically and "
                    "leaves the memory ten minutes after the last recording."))
            _language()
        elif use == "remote":
            _remote_form(
                _, service_setup.WHISPER, placeholder="http://192.168.1.50:9000/v1", test=_test,
                extra=_remote_fields,
                hint=_("Any service with an OpenAI-compatible /v1/audio/transcriptions, with the /v1 at the end. "
                       "Ollama cannot do this."),
                key_hint=_("Only if the service or the proxy asks for one."))
        else:
            _hint(_("No voice memos: the microphone button is hidden for everyone. The chat can still use the "
                    "browser's own dictation."))

    shown = {"use": _setup()["use"]}
    body()
    _watch(state, running)


def searxng_section(_) -> None:
    from services.service_status import check_searxng

    _header("travel_explore", _("Web search (SearXNG)"), _("For the chat, deep research and insights. Optional"))

    def _pick(use: str) -> None:
        shown["use"] = use
        if use == "remote" and not service_setup.get(service_setup.SEARXNG)["url"]:
            body.refresh()  # saved with its address
            return
        service_setup.save(service_setup.SEARXNG, use=use)
        _saved(_)
        body.refresh()

    async def _test(url: str, _key: str, _values: dict) -> tuple[str, str]:
        return {
            "ok": ("positive", _("The web search answers.")),
            "json": ("warning", _("SearXNG refuses JSON answers. Add json under search > formats in its settings.yml.")),
            "other": ("warning", _("Something answers at this address, but not SearXNG.")),
            "unreachable": ("warning", _("Nothing answers at this address.")),
        }[await check_searxng(url)]

    @ui.refreshable
    def body() -> None:
        _use_toggle({"off": _("Off"), "remote": _("On")}, shown["use"], _pick)
        if shown["use"] == "remote":
            _remote_form(_, service_setup.SEARXNG, placeholder="http://192.168.1.50:8888", test=_test,
                         hint=_("Your own SearXNG. It must allow JSON answers."))
        else:
            _hint(_("The assistant cannot search the web. It can still open an address you give it."))

    shown = {"use": service_setup.get(service_setup.SEARXNG)["use"]}
    body()
