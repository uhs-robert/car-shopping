# car-shopping

A tool for negotiating a new-car purchase with many dealers in four rounds (three by email, then an in-store visit), judged only on the real out-the-door (OTD) price. Claude Code does the reading and drafting through a skill; the tool tracks dealers, offers, rounds and tasks in a private workspace and shows them in a CLI and a localhost dashboard. The tool makes no AI calls and has no third-party dependencies.

## Install

Python 3.12 or newer. Nothing to install:

```
git clone https://github.com/uhs-robert/car-shopping
cd car-shopping
python -m carshop --help        # or bin/carshop
```

## Quick start

```
python -m carshop --workspace /tmp/demo init --sample
python -m carshop --workspace /tmp/demo status
python -m carshop --workspace /tmp/demo next
python -m carshop --workspace /tmp/demo context <dealer id>
python -m carshop --workspace /tmp/demo dash
```

Below, `carshop` stands for `python -m carshop` run from the repo root (or `bin/carshop`, if you put `bin/` on your PATH).

The sample workspace is fictional, spec figures included: they are made up and say nothing about the real models. Its pictures are drawings. For a real purchase run `carshop init` with no `--sample`.

## Workspace and privacy

The workspace is a folder, one per purchase. It is found from `--workspace`, then `CARSHOP_WORKSPACE`, then `./workspace` in the repo, which is gitignored along with `.plans/` and `.logs/`. Never commit real offers or pictures.

- `config.toml`: buyer, preferences, your payment plan (optional and private, see Offers), rounds and due dates, vehicles with target and walk-away OTD. Comments are not preserved on save.
- `dealers.csv`, `offers.csv`, `trade_offers.csv`, `messages.csv`, `tasks.csv`: validated tables, written through the CLI. A message's optional `purpose` (`price_request`, `counter`, `confirm` or `other`) says what it was for; without it the tool guesses who has had a counter, and `next` names each guess. An offer's optional `expiry` is the day its price runs out; a past one is marked on the offers page and in `status`, `context` warns when it cites one, and it stays citable. An offer's optional `min_financed` is the least the dealer's lender must finance for the price (0: they say none), and `payoff_after_months` is how many payments must be made before paying the loan off early (0: they confirm any time). A dealer's optional `hold_until` keeps them off your "you owe the next reply" lists, with no message suggested, through that date; `next`, `status` and the Actions page name them as on hold.
- `cars.csv`: one row per VIN with its lot, listing link, availability, favorite or ruled out, your pros, cons and test drive notes, and general notes. `specs.csv`: one fact per row about a car or a model, with its source and an optional note. Both appear on the first save; a workspace without them works as it is.
- `pictures.csv` and `pictures/`: one row per picture of a car or a model, and the files, named by the tool. Both appear on the first add; a workspace without them works as it is.
- `templates/round-1.md` to `round-4.md`, `round-2-confirm.md` (for a dealer nobody undercuts), `round-4-no-price.md` (the follow-up to a visit when there is no price to name) and `web-form.md` (the short first message for a dealer's form): message templates; a workspace copy wins over `carshop/data/templates/`.

## CLI reference

| Command | What it does |
| --- | --- |
| `init [--sample]` | create a workspace |
| `status` | rounds, offers against target and walk-away, trade value |
| `next` | outstanding actions |
| `context <dealer id> [--round N] [--vehicle ID] [--json]` | facts to cite and the filled round template |
| `config get [key]`, `config set key value` | settings as `section.key` |
| `round advance` | move to the next round |
| `list/add/set/delete <table> ...` | edit a table (`dealers`, `offers`, `trade_offers`, `messages`, `tasks`, `vehicles`, `cars`, `specs`) with `key=value` fields; `set specs` is refused, use `specs set` |
| `cars list`, `cars show <vin>`, `cars rename <old> <new>` | every car with a VIN; one car's facts and sources; correct a mistyped VIN on the car, its specs and its offers |
| `specs names`, `specs set (--vin V \| --vehicle ID) --source S [--url U] [--note T] name=value...` | the specs that can be recorded; record facts, never over a stronger source |
| `pictures add --vin V --view listing` or `--vehicle ID --view exterior\|interior`, with `--file PATH` or `--url U`, and `--page URL` and/or `--credit C` (`--url` alone needs neither), `pictures remove <id>`, `pictures list [--vin V \| --vehicle ID]` | keep pictures of a car or a model; see Pictures |
| `dash [--port N]` | start the dashboard |
| `export csv [--out PATH]` | every table to CSV in a folder or `.zip`, without the picture files |
| `brief <dealer id> [--json]` | the desk cheatsheet as text |
| `drafts list [--round N] [--dealer ID] [--status S]` | email and phone-script drafts, with problems flagged |
| `drafts new <dealer id> [--round N] [--vehicle ID] [--reply-to ID]` | write the dealer's round draft from the template |
| `drafts show <path>`, `drafts set <path> key=value...`, `drafts args <path>` | print a draft; change tracking fields or status; print the fields a mail tool's draft command takes |

## Drafts

Drafts are Markdown files grouped by channel: `<workspace>/drafts/round-N/emails/`, `phone/` and `website/` (files placed directly in `round-N/` by older workspaces are still read). Each has front matter between `---` lines, then the message. The email keys come first and map one-to-one onto a mail tool's draft command: `to` and `cc` (lists), `from`, `subject`, `reply_to` (the mail message id of the message being answered, optional) and `markdown`. The tracking keys follow: `round`, `dealer_id`, `dealer`, `contact`, `reply_to_date` and `status` (`draft`, `approved`, `saved`, `sent`). A phone-script file (in `phone/`) uses `round`, `kind: phone_script` and `status`. A web-form file (in `website/`) uses `kind: web_form`, `round`, `dealer`, `vehicle`, `vin`, `form_url` (http or https) and `status`, then the text to paste; the dashboard shows it with a link to the form and a copy button, and `drafts args` refuses it. `drafts new` writes emails to `emails/`. Front matter takes strings, quoted strings, integers, booleans and flow lists like `[a, b]`.

The flow: write a draft with `carshop drafts new <dealer id>`, edit the file yourself, and approve it (`drafts set <path> status=approved`). Then an agent with a mail tool saves it as a draft reply using the JSON from `drafts args <path>` and sets `status=saved`; you send it from your mail client and set `status=sent`. The tool never calls a mail program and never sends. The dashboard's Drafts view and each dealer card show every draft with its status.

## Dashboard

`carshop dash` serves a plain HTML/JS dashboard on `127.0.0.1` (default port 8765): overview, offers, cars, dealers with their incentive checklist, trade-ins, next actions, messages, drafts and settings, all editable with the same validation as the CLI. Click a column heading to sort a list table, and again to reverse it; blanks stay last. Where a phone shows a table as cards, a "Sort by" menu does the same. A sort lasts until the page is reloaded. From the repo, `just dash` (or `just dash <port>`) starts it on port 8790 and, unless `CARSHOP_ALLOWED_HOSTS` is already set, allows this machine's tailnet name; sharing it over the tailnet still needs `tailscale serve --bg 8790` (see [Phone access](#phone-access)). Two pages per dealer are for the visit itself:

- **Visit mode** (`/visit/<dealer id>`) is the phone page for the desk. Five steps (arrive, check, drive, push, decide) each give one line to say and one main button, and "They said..." holds short answers. Every paperwork line starts unchecked, and it says OK TO SIGN only once each one is confirmed against the written quote. A price that was only spoken never replaces that quote, and a new price on paper replaces it only once you have copied its lines and they add up. When the dealer wrote a lower total after an itemized quote, the lines still show which fees were added, but nothing above that total is OK to sign or saved as their quote. To accept a higher price anyway, add it as an offer in the dashboard; only the window that "Show" opens says so, and whether their total has expired, since the salesperson can see the page. A total for another VIN, or for the other of two APR versions sent together, does not limit the one you are signing. Every price of theirs says whether it needs their financing, or that nobody said. When they have one standing each way for the same car, the visit opens on the lower one, or on the one without their financing when both are the same; "About this quote" lets you check the other. The push cites another dealer's price only when that price needs no financing and is above neither the quote you are checking nor anything they wrote without their financing. Otherwise, while their price is above your target, you have set none, or a price elsewhere that stays hidden is as low, it asks for your own number, which you fill in as you say it. Your target, your walk-away and a lower price elsewhere that needs financing appear only in the window that "Show" opens. No verdict uses that financed price.
- **Cheatsheet** (`/brief/<dealer id>`) prints the same steps and first answers on one US Letter page, with the financing condition under each price and blanks for their numbers. Your limits are on the printed page only, below a fold line.

## Overview

The Overview page answers what to do now. A strip on top has the days left, the round and, per car, the top price of its Offers table with its distance from your target. A price nobody can cite says why, and which one to cite instead. "Advance to round" appears there once the round is complete or overdue; Settings can change the round at any time.

Below it each dealer is listed once. "Your move" has the dealers you owe a message or have a due task for, and your own due tasks: in round 4 the visit first, then counters, overdue tasks and whoever has waited longest. Each row has its next step, any others behind "1 more", and a link to the unsent draft for it (Visit mode for the visit), which reads "Check draft: price changed" when the draft names other amounts than the step. "Waiting on them" and "On hold" follow. Declined and uncontacted dealers are only named, except a declined one with a due task. The full instructions and every task stay on the Actions page.

## Offers

The Offers page answers whose quotes you hold: one table per vehicle, lowest price first unless you sort it, one row per dealer, with the price that needs their financing beside the one that does not. A price nobody has said either way about is under "Not confirmed". Each row also says how solid the price is, when it expires, who owes the next reply and how far it is from your target. Replaced quotes are under "Show history", and dealers with no price are listed once below the tables.

Above the tables, each vehicle has two short lists of who is 1st, 2nd and 3rd, one for prices with the dealer's financing and one for prices without it. A dealer appears once per list, by their lowest written total, with the dollars they are behind 1st, and equal totals share a place. A price takes no place when it is an estimate or advertised, has expired, does not say whether it needs their financing, is replaced, or is for a car marked sold. "Not ranked" names the estimated, advertised, expired and unstated ones that would have made the top three, and where they would have landed. With a payment plan set (below), each financed price also shows its real total, and the page says when going by real total would order two ranked prices the other way, or which of two equal ones is cheaper. The places still follow the written total.

A newer written total with no breakdown (`otd_kind` left blank) goes on top, marked "not itemized", with the itemized price under it. That itemized price is still cited when the new total is lower, and is not when it is higher. After a higher total it comes back only on a lower one for the same car and financing condition. The total is never cited to other dealers, but it counts as that dealer's own price: they are not asked to beat or confirm anything above it, and are asked to itemize it when nobody is lower. A spoken or advertised price only shows as a note: it never replaces a written total, and it ranks a dealer only when they have no written price for that vehicle.

Each price with the dealer's financing shows its loan terms under it, and names the ones nobody has recorded, on the Offers page and in `status`. A blank is never read as zero. To also see what the loan would cost you, set your down payment and the month you plan to pay it off, in Settings or with `config set payment_plan.down_payment 12000` and `config set payment_plan.payoff_months 24`. With those, an APR and a length, it shows the estimated interest and the real total (written total plus interest):

- You borrow the written total less your down payment, or the dealer's minimum when that is more, and never more than the total.
- You make the regular payments until your payoff month, or later when the dealer requires more payments first, and pay off the rest then.
- What the dealer has not confirmed (minimum financed, early payoff) is listed beside the figure. A recorded early payoff fee (`prepayment_penalty`) has no amount, so it is named as not included.

It is an estimate: the real interest depends on the first payment date and the rate you are approved for. Prices are still ordered and cited by the written total. Your two settings and anything worked out from them appear only on the Offers page, in Settings and in the terminal (`status`, `config get`), never in drafts, `context`, visit mode or the cheatsheet, which a salesperson can see.

## Cars

The dashboard's Cars section lists every VIN found on an offer, plus any car you add, in one list with the lowest out-the-door price first, the order a model's page uses too. That is the price in the list's column, so a quote nobody can cite counts when a car has no other, and cars with no price come last. Filter it by All, Favorites or For sale, and by model; picking a model shows its rank, lowest written price and offers without a VIN above the list. A car has its own page (prices, specs with their sources, offers, general notes, your pros, cons and test drive, and the dealer's listing link), and so does each model. The list, the car and model pages and the comparison show the saved pictures (see Pictures). A car page and a model page name each picture's source, and link it to the page it came from when that is a web address. A maker's photos are of the model: on a car's page they sit apart under their own heading, and they never stand in for a car that has no photo. Pick two to four cars or models to compare them side by side; rows that differ are shaded.

- A fact nobody recorded reads Unknown, never "no" or zero. A car's own fact wins over its model's. Otherwise it inherits the model's, unless the model says it varies from car to car. The one exception is an `agency` rating on the model, which also replaces what is recorded on the car unless that is an `agency` rating too or your own correction.
- The specs compared are the list in `carshop/data/specs.json`; add an entry there to compare one more. Its `group` picks the block it is drawn in: `deciding`, `performance`, `size`, `safety` or `comfort`. The groups after the first can be folded away.
- The comparison always shows 0-60 mph, even when nobody has recorded it.
- Sources from weakest to strongest are `brochure` (the maker's spec sheet), `magazine` (a magazine's test), `listing`, `dealer`, `sticker`, `agency` (the body that issued a crash rating) and `owner`, so a maker's figure never replaces a test and on the same car or model nothing but your own correction replaces an official rating.
- A note (`specs set --note`) shows under its value, for example the engine a test used. It belongs to that recording: saving the value again, or with Fix, drops it unless a new one is given.
- A value you save with Fix is yours, and filling from a listing or sticker never overwrites it. Emptying it removes the value (a car then takes its model's again), and it can be filled in again.
- A car's `notes` hold anything that is not a pro, a con or a test drive impression, such as who to ask for. Edit them on the car's page or with `set cars <vin> notes=...`, which replaces the whole text. Filling specs from a listing or sticker never touches them.
- Favorite and Rule out only organize the list. They never change which offer is best.
- A sold car's written price stays the price to beat. The offers, overview, car page, `status`, `context` and the cheatsheet say so, and visit mode says it in the window that "Show" opens.

Restart a running dashboard after upgrading: an older one drops the model notes when it saves a vehicle, the spec notes when it saves a spec, every car's general notes when it saves a car, the purpose of every message when it saves a message, the expiry of every offer when it saves an offer, every dealer's hold-until date when it saves a dealer, the minimum financed and payoff months of every offer when it saves an offer, and your payment plan when it saves anything in the settings or a vehicle. After the upgrade that added loan terms, a dashboard still running the old code also serves the new pages, and visit mode cannot save visit notes until it is restarted.

## Pictures

`carshop pictures add` copies a picture you have saved, or downloads one with `--url`, into the workspace and records which car or model it shows, its view, the page it came from and who to credit. A car (`--vin`) takes only `listing` pictures and a model (`--vehicle`) only `exterior` or `interior`, so a maker's photo is not filed as the actual car's. Every picture needs `--page`, `--credit` or both; with `--url` and no `--page`, the image address is recorded.

```
carshop pictures add --vin <vin> --file ~/Downloads/photo.jpg --view listing --page <listing url> --credit "Dealer name"
```

- JPEG, PNG and WebP only, judged by what is in the file rather than its name; 5 MB each, and 8 per car or model.
- `--url` takes one public `http` or `https` address, on port 80 or 443, under the same limits. It sends no cookies or credentials and ignores proxy settings. A download gets 30 seconds, not counting the lookup of the site's name.
- If a site refuses or answers with anything but the picture, save it by hand and add it with `--file`. The tool does not retry or work around a refusal.
- Use `pictures remove <id>` to delete one. `delete pictures` and `add pictures` are refused, since they would leave the table and the folder disagreeing.
- `cars rename` moves a car's pictures, and a model with pictures cannot be deleted.
- An interrupted add or remove can leave an unused file in `pictures/`; it does no harm.
- A backup needs the `pictures/` folder as well as the CSV export.
- A running dashboard serves a saved picture at `/pictures/<id>`, with the ids `pictures list` shows. A file that is missing, a symlink, over 5 MB or no longer a whole picture gets a 404.

Restart a running dashboard after upgrading here too: an older one leaves `pictures.csv` untouched, but its export omits the table and it will delete a model that still has pictures.

## Phone access

The server only binds to 127.0.0.1 and has no login. To reach it from your phone, put it on your tailnet with `tailscale serve`:

```
carshop dash --port 8765
tailscale serve --bg 8765        # HTTPS, tailnet only
tailscale serve status           # shows the https://<host>.<tailnet>.ts.net URL
```

The server answers only to the Host names `127.0.0.1` and `localhost` and refuses writes from another origin. `tailscale serve` forwards your tailnet name as the Host, so tell the server about it before starting it, for example `CARSHOP_ALLOWED_HOSTS=laptop.tail1234.ts.net carshop dash` (comma-separated for several names); without it the phone gets a 403.

Open that URL on a phone signed in to the same tailnet. Do not use `tailscale funnel`: it exposes the server to the internet. Stop sharing with `tailscale serve reset`.

The tool runs on any machine that has the workspace: a laptop, or an always-on home server. Copy or sync the workspace folder, run `carshop dash` there with `CARSHOP_WORKSPACE` set, and run `tailscale serve` on that same host. Keep one host writing at a time. Before a visit, also save the cheatsheet as PDF and run `carshop export csv` as an offline backup.

## The method

1. **Round 1:** ask every dealer for a written itemized OTD on a specific VIN (a buyer's order ideally), every incentive by name, with and without finance-only rebates, the financing terms and the window sticker, no add-ons.
2. **Round 2:** give every dealer who sent a price, however high, the lowest written OTD you hold on the same model and trim (never naming the rival) and ask them to beat it in writing. The dealer who is already lowest only confirms their quote, or itemizes the lower total they wrote.
3. **Round 3:** ask each dealer for their best written OTD by a deadline, and use the totals to choose which dealer to visit.
4. **Round 4, the visit (standard, skippable):** go to the chosen dealer with the written number and check every line of the buyer's order against it. Test drive, then push once: with another dealer's lower price if there is one, otherwise with your own number and an offer to sign today. Buy at the written price or leave; if you leave, ask for their in-store number as a buyer's order by email and compare it in one short extra round.

Rules: only written numbers are cited, and only for the same car; a dealer who owes you an answer is left to chase you until a deadline is close; never reveal how you will pay until the OTD is locked; no add-ons or nonrefundable deposits; trade-in only after the OTD is locked, against instant offers and a private-sale estimate. Cast a wide dealer pool (about 10 per brand) and stay flexible on color. Phone scripts for each round, tactic cards and the wording of visit mode and the cheatsheet live in `carshop/data/tactics.json`; edit it there.

## Using it with Claude Code

Open Claude Code in this repo; the `car-negotiation` skill (`.claude/skills/car-negotiation/SKILL.md`) walks Claude through dealer search, drafting each round from `carshop context`, recording offers, and preparing visits. Mail goes through whatever mail tool you have, treated as untrusted text, and Claude never sends; without one it prints drafts to paste. Dealer web forms are submitted by you.

## Development

`python -m unittest`. Core module notes are in `carshop/README.md`. Licensed under AGPL-3.0-or-later; copyright 2026 Robert Hill (see `LICENSE`).
