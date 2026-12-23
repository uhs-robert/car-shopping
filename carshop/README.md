# carshop core

Standard library only, Python 3.12+. The CLI (`carshop/cli.py`) and the HTTP server call the same functions below, so validation and numbers never differ between them. Rows are dicts of strings (CSV cells); money is stored as `"31890"` or `"31890.50"`, dates as `YYYY-MM-DD`, yes/no as `"yes"`/`"no"`, lists as `"a; b"`.

## Modules

- `schema.py`: `TABLES` (dealers, offers, trade_offers, messages, tasks, vehicles, cars, specs, pictures; each with `columns`, field kinds and choices), `SPECS` (read from `data/specs.json`), `car_id(vin)` (the one way a VIN field is matched), `CONFIG_FIELDS`, `validate_row(table, row, dealer_ids=None, vehicle_ids=None)` returns a normalized row or raises `ValidationError` (`.errors` is a list of strings), `validate_config_value(section, key, raw)`.
- `workspace.py`: `Workspace(path)` with `read_config()`, `write_config(cfg)`, `get_setting("a.b")`, `set_setting("a.b", raw)`, `read_table(t)`, `write_table(t, rows)`, `add_row(t, fields)` (assigns an id when absent), `update_row(t, id, changes)`, `delete_row(t, id)`, `save_car(vin, changes)` (adds the row on the first save), `set_specs(values, source, vin=, vehicle_id=, note=)`, `rename_car(old, new)`, `pictures_lock()`, `read_template(name)` (a round number or an extra template), `init(sample=False)`. `resolve_workspace_path(flag)` picks the folder: flag, then `CARSHOP_WORKSPACE`, then `./workspace` in the repo. `vehicles` is a table stored in `config.toml` as `[[vehicles]]`; the row functions treat it like the CSV tables, except that they refuse to add or delete `pictures` rows and change only a picture's `view`, `source_url` and `credit`. Errors: `ValidationError` for bad input, `WorkspaceError` for a missing workspace.
- `analysis.py`: `build_state(ws, today=None)`, `check_line_items_for_offer(ws, offer_id, paperwork)`, `visit_decision(ws, dealer_id, request, words)`. The state's `actions` carry the full `text` that `next` prints and a one-line `step`, and its `overview` (`analysis.overview`) is everything the Overview page decides: the price per car and which group, order and step each dealer has. It also has the pure helpers `citable_level`, `analyze_offer`, `pick_best`, `current_offers`, `offer_board`, `best_deals`, `competing_prices`, `price_step`, `price_steps`, `on_hold`, `who_owes`, `best_trade`, `net_cost`, `derive_actions`, `check_line_items`, `visit_verdict`, `default_quote`, `offer_fields`, `loan_terms(offer, payment_plan)` and `loan_sentences(terms)`.
- `cars.py`: `with_cars(ws, state)` adds `spec_list`, `cars` and `models` (with their picture records, never a file name) to the state. The car list is built on every read and nothing is written, which is what lets an older workspace load unchanged.
- `pictures.py`: `add_picture(ws, source, view, vin=, vehicle_id=, source_url=, credit=)`, `add_picture_from_url(ws, url, view, ...)` (the only code that reaches the network; the server does not call it), `remove_picture(ws, id)` (returns the row and a warning when a file stayed), `list_pictures(ws, vin=, vehicle_id=)`, `read_picture(ws, row)` (the bytes and type to serve, or None), `image_type(data)`, and `stored_file(ws, row)`, the only safe way to get from a row to a path. Whatever writes pictures.csv holds `ws.pictures_lock()`, and so does deleting a model.
- `draft.py`: `draft_context(ws, dealer_id, round=None, today=None, vehicle_id="")`; fills `{{placeholder}}` templates (`first_name`, `contact_name`, `dealer_name`, `vehicle`, `cited_offers`, `best_otd`, `deadline`, `from_email`, and for a dealer's own quote or written total `their_otd` and `their_car`). `cited_offers` is one or two whole sentences naming the car and each price's financing condition; `best_otd` is the first number alone, for templates written before it, with its financing condition in brackets. A placeholder with no value stays visible.
- `drafts.py`: draft files under `<workspace>/drafts/round-N/{emails,phone,website}/` (files directly in `round-N/` are still read; kinds are email, `phone_script` and `web_form`; `new_draft` writes to `emails/`). `list_drafts(ws, round, dealer_id, status, with_body)`, `read_draft`, `show_draft`, `validate_front_matter(front)` (list of problems), `update_draft(ws, path, changes)` (tracking keys and status only; body untouched), `new_draft(ws, dealer_id, round, reply_to, vehicle_id=)`, `draft_args(ws, path)` (mail-tool fields plus a body-only copy under `drafts/.body/`). Paths are relative to the drafts folder. API: `GET/POST /api/drafts` (`?round=&dealer=&status=&body=1`), `GET/PATCH /api/drafts/round-N/<channel>/file.md`.
- `export.py`: `export_csv(ws, out)` (folder, or a zip when `out` ends in `.zip`), `visit_brief(ws, dealer_id, today=None)`, `build_cheatsheet(...)`, `render_brief_text(brief)`, `load_tactics_data()`. The visit page and cheatsheet read only the visit brief, never the state or the settings.

## Contract for the server

Call these from handlers; return their results as JSON. Map `ValidationError` to HTTP 400 with `{"errors": [...]}`, `KeyError` (unknown dealer or offer) to 404.

| Endpoint idea | Call |
| --- | --- |
| GET state | `cars.with_cars(ws, analysis.build_state(ws))` |
| PATCH a car, known from offers or saved | `ws.save_car(vin, changes)` |
| POST spec-facts (the owner's correction) | `ws.set_specs(..., "owner")` |
| POST/PATCH/DELETE a row | `ws.add_row` / `ws.update_row` / `ws.delete_row` (any table, including `vehicles`) |
| GET/PUT settings | `ws.read_config()` / `ws.set_setting("section.key", value)` |
| POST line-item check | `analysis.check_line_items_for_offer(ws, offer_id, paperwork)` |
| GET tactics and phone scripts | `export.load_tactics_data()` |
| GET CSV export | `export.export_csv(ws, tmp_dir_or_zip)` |
| GET `/pictures/<id>` (not under `/api/`) | the row with that id, then `pictures.read_picture(ws, row)`; None is a 404 |
| GET visit brief | `export.visit_brief(ws, dealer_id)` |
| POST visit decision | `analysis.visit_decision(ws, dealer_id, request, words)` |
| GET draft context | `draft.draft_context(ws, dealer_id, round)` |
| round advance | `ws.set_setting("rounds.current", n + 1)` |

`carshop dash` imports `carshop.web.server` and calls `server.serve(ws, port=...)`; the server must bind 127.0.0.1 only.

### State JSON (`build_state`)

```
today, config {buyer, preferences, payment_plan, rounds}, vehicles [row], dealers [row + on_hold], trade_offers [row],
messages [row], tasks [row], incentive_names [str],
offers [offer row + car_id, car_sold, otd_number, dealer_discount ({amount, pct, rating, may_include_rebates, dealer_msrp}|null; amount, pct and rating are null for no discount), citable ("signed"|"written"|"none"),
        financing ("without"|"with"|""), superseded, outdated_by (offer id|""), expired,
        target_status ("at_or_below_target"|"between"|"above_walk_away"|"no_target")],
board (what the Offers page shows; see offer_board. Each price in a cell has `loan_sentences`, its loan in words, empty unless it needs their financing), holds [{dealer_id, until}],
best_deals (the lists above the Offers tables, with real totals and gaps by written total; see analysis.best_deals),
best {overall: offer id|null, overall_citable: offer id|null, by_vehicle: {vehicle id: offer id|null}},
trade {best: trade row|null, net_cost_best_offer: number|null},
round {current, due, complete, overdue, awaiting_dealers [dealer id]},
waiting {dealer id: {owes ("dealer"|"buyer"), since}}, guessed_counters [{dealer_id, message_id}],
actions [{dealer_id, round, kind, text, step, vehicle_id}, a task also due]   kinds: first_contact, follow_up, set_vehicle, ask_itemized, confirm_financing, confirm_quote, counter, final_bid, buyers_order, task
overview {days_left, round_ends_in, cars, your_move, your_move_shown, waiting, on_hold, declined, not_contacted, quiet}   what the Overview page says; see analysis.overview
```

### Which price is cited to whom

`price_step` decides it for one dealer and one car, and the actions, drafts and `context` all use it. The visit uses `competing_prices`, the same lookup without the "lower than theirs" rule, and `beat_limit` to keep a price above the dealer's own written price off the screen. That limit is their lowest price without their financing, itemized or not, or their lowest with it when they wrote no other: the rule `price_step` cites by.

- The same car is the same vehicle entry in the config. An offer with no vehicle matches nothing.
- A price is cited only when it is lower than the dealer's own price, itemized or a standing written total. Add-ons in their price are taken off before comparing.
- A dealer's standing written total with no breakdown (`own_totals`) limits only what that dealer is asked. When nobody is lower and the total is below their itemized quote on the same financing condition, with unwanted add-ons taken off the quote, the step is `ask_itemized` with the total as `own`, the round 2 draft uses `round-2-itemize.md`, and round 4 holds them to `hold`, the lowest of these totals and their citable quote. It is none when any quote or total of theirs for that car is below it, on either financing condition and with add-ons left in, so round 4 never holds them to a price above one they wrote. `itemize` lists one total per financing condition, each a request of its own in `next`; the draft is about the first and its warnings name the rest. A dealer with no standing itemized quote is still only asked to itemize, never countered.
  - Totals with and without their financing limit only prices on the same condition; one that states no condition limits both.
  - With two cars of one model the lowest total counts for counters. A visit is about one car, so there a total for another known VIN does not count. One that names no vehicle counts for every car it may be about.
  - An expired total still counts, and the action and the draft's warnings say it has expired.
- Up to two prices: the lowest without a financing condition (`cash`, `outside_loan`), and the lowest with one (`dealer_financing`) when that is lower still. A financed price is never cited alone to a dealer who quoted only an unfinanced one.
- A price with no `payment_method` is not cited to anyone until its dealer says whether it depends on financing. As that dealer's own price it is compared only with unfinanced ones, which holds whichever way they answer.
- A dealer's later itemized quote replaces their earlier one on the same car, unless both name different VINs or different financing conditions. One that does not state its condition or its vehicle replaces either. Two quotes with the same stated date, the same round (or none on both), the same vehicle, the same known financing condition and two different stated APRs are a choice the dealer offered, so both stand; a visit is checked against the cheaper of the choice. When a price with and a price without their financing stand for one car, `default_quote` opens the visit on the lower, itemized or not, counting a lower total on the same terms and leaving out unwanted add-ons; a tie goes to the one without. A replaced offer is `superseded` and never cited.
- A later written total with no breakdown (blank `otd_kind`) that is higher than an itemized quote supersedes it too, and is named in its `outdated_by`. A later lower total brings the quote back only when it states the same financing condition and leaves no doubt about the VIN. Estimates and advertised prices never do this. A total that was itself replaced is history, not a price; a visit is then checked against the latest quote standing on the same terms, else on the same car, and `next` asks for itemizing only while a written total stands for that car.
- A quote that is not itemized is superseded by any later priced quote for the same thing, except that an estimate or advertised price never supersedes a written total (blank `otd_kind`). A dealer's row ranks by an itemized or written total whenever they have one for that vehicle.
- A dealer on hold (`hold_until` is today or later) is left out of `waiting` when the buyer owes them, and gets no message action; `holds` lets `next`, `status` and the Actions page say so.
- A dealer nobody undercuts is asked to confirm the quote (`round-2-confirm.md`) and gets no price. In visit mode and on the cheatsheet, a price to beat above theirs, with add-ons taken off, appears only with the limits. The round 4 follow-up then holds them to their own written price (`hold`): a written total below their quote, else the quote, or none when that is not citable or a lower quote or total of theirs stands. With no price to name, the follow-up is `round-4-no-price.md`, which asks for their best price in writing.

`config.payment_plan` and any figure from `loan_terms` are private to the buyer. They go to the board, `best_deals` and `status` only: keep them off offer rows, which `draft_context` and `visit_brief` copy. `tests/test_loan_privacy.py` holds this.

`price_steps` adds `done`, read from the message log. A message's optional `purpose` settles it: `price_request`, `counter`, `confirm` or `other`. Only an outbound `counter` counts as the counter, in any round, and only a round 2 `confirm` sent after their latest quote as the confirmation. Set it when logging, for example `carshop add messages dealer_id=... direction=out round=2 purpose=counter ...`.

With no purpose, the tool guesses: a counter is a round 2 message sent when there was a lower price to cite, unless it says "confirm" and not "counter". `next` and the Actions page name each counter that is only a guess (`guessed_counters`). A message file without the column loads as it is and gains it on the next save. Restart a running dashboard after upgrading, since an older one drops the column when it saves a message.

A message that names another configured car never counts. With a dealer who quoted several cars it must name the model and trim, and the year when two differ only by that. A counter in a thread titled with another configured trim therefore stays listed until its summary names this car. So does one with no purpose that the log cannot place, for instance when an offer has no date and the dealer's reply is not logged.

A counter that was due before the round 3 request stays listed in later rounds.

`waiting` comes from each dealer's latest message: by date, then by order in the table, with an undated message placed where it was logged. While the dealer owes the reply, only a counter or the first request of a new round is suggested, until the round's due date or the buying deadline is within 3 days or past.

### Cars and models (added by `with_cars`)

```
spec_list [{key, label, kind, choices?, unit?, group, car_only?}]
cars [{id, vin_complete, vehicle_id, dealer_id, quoted_by, listing_url, availability, checked_on, checked_days, stale,
       interest, pros [str], cons [str], drive_notes, notes, saved (the stored row), days_on_lot, msrp, msrp_source, msrp_disagrees,
       offer_ids, best_offer, other_offer, advertised, specs {key: fact}, pictures [picture]}]
models [{id, car_ids, loose_offer_ids, offer_ids, best_offer, other_offer, advertised, specs {key: fact}, pictures [picture]}]
picture {id, view, source_url, credit, saved_on}
fact {value|null, varies, source, source_url, checked_on, note, from_model}
```

`cars`, and each model's `car_ids`, are ordered by the price the dashboard shows for each (`best_offer`, else `other_offer`), then advertised price, then id; `carshop cars list` and its `--json` follow it. `best_offer` is the lowest citable offer that has not been replaced and `other_offer` the lowest one nobody can cite. A null `value` is unknown and is never compared.

### Line-item check

Paperwork is `[{category, label, amount}]` with category one of `price`, `tax`, `fee`, `add_on`, `incentive` and amounts entered positive (incentives are subtracted). Offer columns `fees`, `add_ons` and `incentives` hold `"Label:amount; Label:amount"`. An offer's `sale_price` may be recorded before or after its `incentives`; `price_reading` tells which by the one that adds up to `otd`. For an after-discount price the quote's price line is raised by the discounts and labelled `Price before discounts`. Price lines pair by category, whatever their label. Result: `{flags [{kind, label, quoted, paperwork}], quote_otd, paperwork_otd, otd_change, matches_quote}`; flag kinds are `new_fee`, `new_add_on`, `new_line`, `price_change`, `changed`, `removed`.

### Visit brief (`visit_brief`)

`{today, dealer, vehicles, offers (+ lines, itemized, quote_total, is_written_quote, financing_words, lower_total {otd, date, expiry, expired, financing, financing_words}|null), quote_id, new_price_words, rival_words, best_competing {otd, vehicle_id, citable, sold, on_screen}|null, incentives [{name, asked, offered}], messages, trade, tactics, phone_scripts, visit_lines, visit_replies, cheatsheet}`. The brief never carries a rival dealer's name. `cheatsheet` is ready-made text that the printed page and `carshop brief` both render. The financing words belong to the number they stand beside, so a lower total has its own, and a price new on their paper has `new_price_words`.

### Visit decision (`POST /api/verdict/<dealer id>`)

Sign, counter, your call or leave is decided here and unit tested; the page only shows it. The body is `{offer_id, paperwork [{category, label, amount|null, extra}], own_quote, every_line, spoken, pushed, refused, new_total}`, where a null amount is a line not checked yet and amounts follow the line-item check. The answer is `{code, cls, word, why, line, push_line, beat_on_screen, bad_rows, unsettled, unchecked, itemized, adopted, total, limits}`, plus `new_offer` (the columns to save a new written price with) once the lines copied for `new_total` reach it.

- Every quoted line must be confirmed before `sign`, and a spoken price never signs.
- `limits.own_total` is the dealer's lowest standing written total for the quote's car, financing condition and APR (`own_total_for`), and `limits.own_total_expired` the day it ran out, if it has. The page shows that day, and that a higher price can be accepted by adding an offer, only in the limits window. A total for the other of two APR versions sent together is left out. The quote's lines are still checked for added fees, but a paper, new or spoken price above that total answers `over_own_total`, never `sign`, and a new price above it returns no `new_offer`. A quote with no lines is checked against the total instead.
- `limits.financed_beat` is the lowest price elsewhere that needs financing, when it is below what this dealer wrote (`financed_rival`), and `limits.financed_beat_sold` whether that car is gone. No verdict uses them, and the page shows them only in the limits window.
- A quote whose lines do not add up to its total counts as a total only: the buyer copies the lines from the dealer's paper until they reach it.
- A price said out loud is saved as an `estimate`, and no estimate or advertised price is ever the written quote.
- A quote saved from a new sheet is known by its note, and is described as adding up to its total rather than matching.
- A new price on paper (`new_total`) is judged like a total only. The old quote stays the written one, and nothing is saved, until the copied lines reach the new total.
- `word`, `why` and `line` never name or hint at the target or walk-away, since the salesperson can see the screen.
- `limits.sold_note` is set when the car behind the price to beat is sold. It is shown only in the limits window; the page itself just marks that there is a note.

## For the skill and data-file authors

- Round templates: `carshop/data/templates/round-N.md` are the defaults copied into a new workspace's `templates/`; the workspace copy wins when present. Round 4 is the in-store visit and its written follow-up. `round-2-confirm.md` goes to a dealer who is asked to confirm a quote instead of beating a price, `round-2-itemize.md` to one who is asked to itemize a total they wrote, `round-4-no-price.md` replaces the round 4 follow-up when there is no price to name, and `web-form.md` is the short round 1 text for a dealer's form. A workspace made before those four existed uses the defaults for them.
- `carshop/data/tactics.json` must be an object with `tactics` (list of cards with a `name`), `phone_scripts` (list), `visit_lines` (the one line to say per situation; `{beat}`, `{price}`, `{total}` and `{label}` are filled in) and `visit_replies` (`they`, `say`, `also`, `why`, the `tactics` card names it answers, and `first` for the ones shown first and printed). The dashboard and the skill read `tactics` and `phone_scripts`.
- Citable rule: `signed` needs `otd_kind=itemized`, `buyers_order=yes` and a VIN; `written` needs `otd_kind=itemized`, no add-ons when `preferences.exclude_add_ons` is yes, and a stated, accepted payment method (`signed` needs the last two as well); anything else is `none` and is never cited.
- Dealer discount: MSRP minus the price before discount lines, plus the lines labelled `Dealer discount` or `Discount`; every other discount line is maker money. A complete quote where the dealer took nothing off reads as no dealer discount. `analysis.dealer_discount` has the rating cutoffs and when a quote cannot tell, which shows nothing. It is shown only and changes no citing or ranking.
