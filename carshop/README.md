# carshop core

Standard library only, Python 3.12+. The CLI (`carshop/cli.py`) and the HTTP server call the same functions below, so validation and numbers never differ between them. Rows are dicts of strings (CSV cells); money is stored as `"31890"` or `"31890.50"`, dates as `YYYY-MM-DD`, yes/no as `"yes"`/`"no"`, lists as `"a; b"`.

## Modules

- `schema.py`: `TABLES` (dealers, offers, trade_offers, messages, tasks, vehicles; each with `columns`, field kinds and choices), `CONFIG_FIELDS`, `validate_row(table, row, dealer_ids=None, vehicle_ids=None)` returns a normalized row or raises `ValidationError` (`.errors` is a list of strings), `validate_config_value(section, key, raw)`.
- `workspace.py`: `Workspace(path)` with `read_config()`, `write_config(cfg)`, `get_setting("a.b")`, `set_setting("a.b", raw)`, `read_table(t)`, `write_table(t, rows)`, `add_row(t, fields)` (assigns an id when absent), `update_row(t, id, changes)`, `delete_row(t, id)`, `read_template(n)`, `init(sample=False)`. `resolve_workspace_path(flag)` picks the folder: flag, then `CARSHOP_WORKSPACE`, then `./workspace` in the repo. `vehicles` is a table stored in `config.toml` as `[[vehicles]]`; the row functions treat it like the CSV tables. Errors: `ValidationError` for bad input, `WorkspaceError` for a missing workspace.
- `analysis.py`: `build_state(ws, today=None)`, `check_line_items_for_offer(ws, offer_id, paperwork)`, `visit_decision(ws, dealer_id, request, words)`, plus the pure helpers `citable_level`, `analyze_offer`, `pick_best`, `best_trade`, `net_cost`, `derive_actions`, `check_line_items`, `visit_verdict`, `default_quote` and `offer_fields`.
- `draft.py`: `draft_context(ws, dealer_id, round=None, today=None)`; fills `{{placeholder}}` templates (`first_name`, `contact_name`, `dealer_name`, `vehicle`, `best_otd`, `deadline`, `from_email`).
- `drafts.py`: draft files under `<workspace>/drafts/round-N/{emails,phone,website}/` (files directly in `round-N/` are still read; kinds are email, `phone_script` and `web_form`; `new_draft` writes to `emails/`). `list_drafts(ws, round, dealer_id, status, with_body)`, `read_draft`, `show_draft`, `validate_front_matter(front)` (list of problems), `update_draft(ws, path, changes)` (tracking keys and status only; body untouched), `new_draft(ws, dealer_id, round, reply_to)`, `draft_args(ws, path)` (mail-tool fields plus a body-only copy under `drafts/.body/`). Paths are relative to the drafts folder. API: `GET/POST /api/drafts` (`?round=&dealer=&status=&body=1`), `GET/PATCH /api/drafts/round-N/<channel>/file.md`.
- `export.py`: `export_csv(ws, out)` (folder, or a zip when `out` ends in `.zip`), `visit_brief(ws, dealer_id, today=None)`, `build_cheatsheet(...)`, `render_brief_text(brief)`, `load_tactics_data()`.

## Contract for the server

Call these from handlers; return their results as JSON. Map `ValidationError` to HTTP 400 with `{"errors": [...]}`, `KeyError` (unknown dealer or offer) to 404.

| Endpoint idea | Call |
| --- | --- |
| GET state | `analysis.build_state(ws)` |
| POST/PATCH/DELETE a row | `ws.add_row` / `ws.update_row` / `ws.delete_row` (any table, including `vehicles`) |
| GET/PUT settings | `ws.read_config()` / `ws.set_setting("section.key", value)` |
| POST line-item check | `analysis.check_line_items_for_offer(ws, offer_id, paperwork)` |
| GET tactics and phone scripts | `export.load_tactics_data()` |
| GET CSV export | `export.export_csv(ws, tmp_dir_or_zip)` |
| GET visit brief | `export.visit_brief(ws, dealer_id)` |
| POST visit decision | `analysis.visit_decision(ws, dealer_id, request, words)` |
| GET draft context | `draft.draft_context(ws, dealer_id, round)` |
| round advance | `ws.set_setting("rounds.current", n + 1)` |

`carshop dash` imports `carshop.web.server` and calls `server.serve(ws, port=...)`; the server must bind 127.0.0.1 only.

### State JSON (`build_state`)

```
today, config {buyer, preferences, rounds}, vehicles [row], dealers [row], trade_offers [row],
messages [row], tasks [row], incentive_names [str],
offers [offer row + otd_number, discount, discount_pct, citable ("signed"|"written"|"none"),
        target_status ("at_or_below_target"|"between"|"above_walk_away"|"no_target")],
best {overall: offer id|null, overall_citable: offer id|null, by_vehicle: {vehicle id: offer id|null}},
trade {best: trade row|null, net_cost_best_offer: number|null},
round {current, due, complete, overdue, awaiting_dealers [dealer id]},
actions [{dealer_id, round, kind, text}]   kinds: first_contact, follow_up, ask_itemized, counter, final_bid, buyers_order, task
```

### Line-item check

Paperwork is `[{category, label, amount}]` with category one of `price`, `tax`, `fee`, `add_on`, `incentive` and amounts entered positive (incentives are subtracted). Offer columns `fees`, `add_ons` and `incentives` hold `"Label:amount; Label:amount"`. Result: `{flags [{kind, label, quoted, paperwork}], quote_otd, paperwork_otd, otd_change, discount, discount_pct, matches_quote}`; flag kinds are `new_fee`, `new_add_on`, `new_line`, `price_change`, `changed`, `removed`.

### Visit brief (`visit_brief`)

`{today, dealer, vehicles, offers (+ lines, itemized, quote_total, is_written_quote), quote_id, best_competing {otd, vehicle_id, citable}|null, incentives [{name, asked, offered}], messages, trade, tactics, phone_scripts, visit_lines, visit_replies, cheatsheet}`. The brief never carries a rival dealer's name. `cheatsheet` is ready-made text that the printed page and `carshop brief` both render.

### Visit decision (`POST /api/verdict/<dealer id>`)

Sign, counter, your call or leave is decided here and unit tested; the page only shows it. The body is `{offer_id, paperwork [{category, label, amount|null, extra}], own_quote, every_line, spoken, pushed, refused, new_total}`, where a null amount is a line not checked yet and amounts follow the line-item check. The answer is `{code, cls, word, why, line, push_line, bad_rows, unsettled, unchecked, itemized, adopted, total, limits}`, plus `new_offer` (the columns to save a new written price with) once the lines copied for `new_total` reach it.

- Every quoted line must be confirmed before `sign`, and a spoken price never signs.
- A quote whose lines do not add up to its total counts as a total only: the buyer copies the lines from the dealer's paper until they reach it.
- A price said out loud is saved as an `estimate`, and no estimate or advertised price is ever the written quote.
- A quote saved from a new sheet is known by its note, and is described as adding up to its total rather than matching.
- A new price on paper (`new_total`) is judged like a total only. The old quote stays the written one, and nothing is saved, until the copied lines reach the new total.
- `word`, `why` and `line` never name or hint at the target or walk-away, since the salesperson can see the screen.

## For the skill and data-file authors

- Round templates: `carshop/data/templates/round-N.md` are the defaults copied into a new workspace's `templates/`; the workspace copy wins when present. Round 4 is the in-store visit and its written follow-up.
- `carshop/data/tactics.json` must be an object with `tactics` (list of cards with a `name`), `phone_scripts` (list), `visit_lines` (the one line to say per situation; `{beat}`, `{price}` and `{label}` are filled in) and `visit_replies` (`they`, `say`, `also`, `why`, the `tactics` card names it answers, and `first` for the ones shown first and printed). The dashboard and the skill read `tactics` and `phone_scripts`.
- Citable rule: `signed` needs `otd_kind=itemized`, `buyers_order=yes` and a VIN; `written` needs `otd_kind=itemized`, no add-ons when `preferences.exclude_add_ons` is yes, and an accepted payment method; anything else is `none` and is never cited. `discount` is MSRP minus OTD.
