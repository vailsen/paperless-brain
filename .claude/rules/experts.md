---
paths:
  - "services/experts.py"
  - "services/expert_*.py"
  - "services/skills.py"
  - "services/briefings.py"
  - "app_ui/pages/experts.py"
  - "app_ui/multi_pick.py"
  - "app_ui/skill_wizard_dialog.py"
---

# Experts

## Experts

`docs/experts.md`. Code: `services/experts.py`, `services/expert_scope.py`,
`services/skills.py`, `services/briefings.py`, `services/expert_prompt.py`,
page `app_ui/pages/experts.py`.

- **The expert scope is enforced in the Paperless client, never in the prompt.**
  `chat_service._user_paperless()` returns a `ScopedPaperlessClient` for the
  turn's `_current_scope`; every document tool goes through it, and out of scope
  answers exactly like "no such document" (`tests/test_experts.py` pins five
  tools). The chat page's own lookups (citation titles, pins, downloads) use
  `_scoped_pl()`. A new document path goes through one of them.
- **Opt-in per dimension**: empty = no restriction; filled dimensions AND,
  values within one OR. **Opt-out** (`exclude_*`) takes documents out whatever
  else matches. A scope is focus, not security — that stays the token.
- **Long pickers on a phone go through `app_ui/multi_pick.MultiPick`** (a
  dialog with Done that the back gesture closes), not a `q-select` menu.
- **The personality is the old custom-instructions slot** (header, 2 000-char
  cap); scope, briefing and skill blocks come before it and are code-framed.
  Settings > AI no longer edits instructions; the Universal expert inherited
  them once (`custom_instructions_migrated`), the old value stays as fallback.
- **The Universal expert** (`expert_id: universal`) cannot be narrowed,
  renamed or deleted — not from the UI, not from an edited file; a deleted
  file is recreated.
- **An expert is fixed per conversation** (`chat_conversations.expert_id`);
  switching in the chat asks for a new conversation. Moving a whole conversation to
  another expert is a deliberate drawer action ("Move to another expert"), plain chats only.
- **Hiding the Experts module hides its page, nothing else** (2026-11-28): the chat's
  picker, the default expert and "Move to another expert" stay (`experts.enabled()` is
  gone). "Edit conversation" switches the open conversation's expert in place — the
  picker in the chat header still asks for a new conversation. The findings dock never
  inherits `/chat`'s last expert — dossier default (`expert`), else the user's
  default expert; picking one in a dossier's dock sets that dossier's default.
- **One default expert per user** (pref `default_expert_id`, read only through
  `experts.default_id()`, which falls back to Universal when the switch is off
  or the expert is gone). New chats start with it — never with the last one
  picked.
- **Every expert keeps memory and vault** (`experts.ALWAYS_ON_GROUPS`). Experts
  never run in the Werkbank (`use_skill` is in `forbidden_tools`).
- **Experts and skills are configuration, never embedded**
  (`vault.router.is_config_path`); identity is `expert_id` / `skill_id`, no
  `pbrain_id`. A shared skill (`common: true`) is read from its owner's folder
  at use time; un-sharing takes it away at once; "Duplicate" is the only copy.
- **Skills are inlined per skill, else listed for `use_skill`**: short ones
  always, the rest smallest first within a budget scaled to the model's context
  window (`skills.inline_budget`). A skill loaded with `use_skill` is inlined on
  every later turn of that conversation (`chat_turn_meta.skills`) — the history
  keeps only answer text, so the loaded body would otherwise be gone. The wizard drafts; only the user saves. Its lint flags tool
  names that do not exist; its trial runs read-only tools only.
- **The Universal expert's map is counts, not a study** (`briefings.MAP_HEADER`, not
  `BRIEFING_HEADER`): the top names spelled as in Paperless and the date range, so a
  filter hits on the first try; a name it lacks is answered by the tool's own name hint.
- **A briefing is a map, not evidence.** Archive map = code; orientation =
  model, checked by `briefings.validate` (studied ids only, numbers must be in
  the cited summaries, facts need a source) — dropped items are shown in the
  Briefing tab. Refs are `(#id)`, never `[^id]`, so they can never become
  citations. Built from sidecar summaries, in the app, yields to chat; a
  restart loses a running study, nothing restarts on its own.
