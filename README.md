# whatsit

Photograph a shelf, approve what AI recognises, and save it to
[Homebox](https://github.com/sysadminsmedia/homebox). whatsit also prints labels
and links Paperless-ngx documents to the items they belong to.

**Status:** early development; not ready to use.

- Works on phone and desktop. Shoot on one, review on the other.
- Uses Claude, ChatGPT, Gemini, Ollama or any OpenAI-compatible server. whatsit
  does not run AI models itself.
- Nothing is saved to Homebox without approval, unless auto-save is switched on.

Requires Homebox 0.27 or later.

> **You need permission to run whatsit.** It is proprietary software. Anyone can download
> it, but you may only run it with the owner's written permission or a purchased licence.
> To ask for either, [open an issue](https://github.com/metril/whatsit/issues).

## Run it

These steps are for people who have permission or a licence.

```sh
cp docker/compose.example.yml compose.yml   # pins a version; edit if you like
docker compose up -d
docker compose logs whatsit                  # the setup code is in here
```

Sign-in needs HTTPS, so set that up first (see **HTTPS** below) and open whatsit at the
address people will use. Do the first-time setup there, not at `http://localhost:8000`:
the provider sends you back to the public address, and a setup started somewhere else
ends with a lost session and a spent setup code. (`localhost` is fine only if that is the
public address.)

**First start.** The log prints a line such as `Setup code: ABCD-EFGH-IJKL`. Enter it
on the first screen. You are then signed in as a temporary admin. In Settings, set the
public address and your OpenID Connect provider, and run the test sign-in. Once it
passes, only people from that provider can sign in, and the setup code stops working.
Then set the Homebox and Paperless addresses; each person connects their own account
under Connections. Until sign-in is active, connecting Homebox or Paperless is not
possible, because the temporary admin goes away.

**Your sign-in provider.** whatsit uses the authorization code flow with PKCE (S256) and
checks the ID token itself.

- Register whatsit with the redirect address shown in Settings. It is the public address
  followed by `/api/v1/auth/callback`, for example
  `https://whatsit.example.com/api/v1/auth/callback`. If you change the public address
  later, change the redirect address at the provider too.
- The provider must send a `groups` claim, in the ID token or from the userinfo endpoint.
  People in the admin group you enter are admins; the test sign-in fails and says so if
  the claim is missing.
- Requests to the provider and to Homebox and Paperless go out directly. Outbound proxies
  (`HTTP_PROXY` and similar) are not supported and are ignored.

**Locked out of sign-in?** Return to setup mode, then restart to get a new setup code:

```sh
docker compose exec whatsit whatsit reset-auth
docker compose restart whatsit
```

**HTTPS.** Behind a reverse proxy, terminate TLS there and pass the original host through;
set the public address in Settings to the HTTPS address people use.

**Storage.** whatsit keeps three kinds of data in three fixed folders. Mount each one
separately (see `docker/compose.example.yml`), so each can sit on a filesystem or ZFS dataset
set up for it. Bind-mounted host folders must be writable by user 1000. Without a mount at
`/photos` or `/cache`, whatsit keeps that data under `/data` and says so in Settings, so
nothing is ever written to a volume that is not kept.

| Mount | Holds | Back up? | Sync |
| --- | --- | --- | --- |
| `/data` | the database and `secret.key` | Always | Must sync (no `sync=disabled`) |
| `/photos` | every original photo, one folder per shoot (`.orig`) | Yes: until a photo is saved, the original exists nowhere else | Must sync (no `sync=disabled`); local filesystem, not NFS or SMB |
| `/cache` | the smaller pictures made from each original (`.view.jpg`, `.thumb.jpg`) | No | May use `sync=disabled` |

`secret.key` decrypts the saved keys and tokens. Without it the saved secrets cannot be read,
and whatsit refuses to start rather than make a new one, so back it up with the database.
Stop the app (`docker compose stop whatsit`) before copying the folders, so the database is
consistent, and back up `/data` and `/photos` together: the database says which photos belong
to which shoot, and `/photos` holds the photos themselves. `/data` must be on a local
filesystem that supports hard links (a Docker volume or a local disk). Network shares such as
NFS or SMB are not supported.

whatsit leaves a small `.whatsit-photos` file in the photos folder and remembers its id. If photos exist
and the folder it finds is not that one (for example `/photos` was not mounted after a restart),
it refuses to start and says so, rather than carry on with an empty folder. Mount it again and
restart.

`/cache` can be wiped at any time, and may lose its latest writes in a crash: whatsit makes any
missing or damaged picture again from its original, the next time it is needed. The pictures are
re-encoded, with no location or camera data. Only they are ever sent to a browser, to AI or to
Homebox; the original stays on the server. Plan for about 5 MB for each photo in `/photos` (1,000
photos need about 5 GB) and about 1 MB in `/cache`. Making the pictures needs about 0.5 GB of
memory per worker in the worst case (a very large photo); ordinary photos need far less.
Photos are deleted from the server some days after all their items are saved (30 by default;
change it under Photos in Settings). Photos of items that were never saved are never deleted,
and Homebox keeps its own copies of what it was sent.

Upgrading from a version that kept everything in `/data`: add the `/photos` and `/cache` mounts
and start. Once `/photos` is mounted, whatsit moves `/data/photos` into it by itself, and can
resume if stopped midway.

**AI.** Pick a service in Settings (Anthropic, OpenAI, Gemini, Ollama, or any OpenAI-compatible
server) and whatsit reads each item's photos by itself while you keep shooting. Shooting never
waits for it. What it finds shows under each frame of the contact sheet: names, how many, and red
marks where a person must look (**Size needed**, **Check size**, **Mixed box**, **Not sure**).

**Review and save.** Open an item on the contact sheet to check its name, how many, size,
maker, model, serial number, notes and tags, and to move the crop that becomes its picture.
Every size is shown beside the photo, and an item that still needs a size cannot be approved.
Approving does not save: nothing reaches Homebox until you press **Save N to Homebox**, and
then only for the items you approved. Each saved item is made in the place you chose, with its
size at the end of its name (Homebox has no size field), its crop as the main picture and its
photos (up to 10). While an item is being made its description ends with a marker
(`whatsit:` and 16 letters and digits); whatsit uses it to find an item whose answer was lost
instead of making a second one, and removes it once the item is complete. If Homebox is
unreachable, saving tries again by itself, and an item that can't be saved says why and can be
tried again.

The bar at the bottom of the contact sheet always says the next step: **Review** opens the first
item that needs a look, an approved item says "Approved. Not saved yet.", and Home shows how many
items of each shoot are left to review and to save (a finished shoot says "N not saved" on its
sheet). **Delete shoot** removes a whole shoot from the sheet and Home after a confirm; items
already saved stay in Homebox, and nothing unsaved is saved afterwards.

**Sure items.** After it is read, each item is checked against Homebox (by serial, model and
name) and against the rest of the sheet. An item the AI was sure of, with a name, no size to
settle, no new tag, no possible duplicate and no item it is aimed at, is marked **Sure**. **Approve N
sure** approves exactly those and says how many still need a look; it saves nothing, and the
server checks again when it is pressed and again when saving.

**Duplicates and new tags.** An item that may already be in Homebox says why (same serial, same
model, similar name) and offers **Add photos to it** or **It's different**. A tag the AI proposes
that Homebox lacks shows as a dashed **new** chip you can remove; it is made once, when the item
is saved.

**Adding to an item that is already there.** **Add photos to it** (or **Add to an item in
Homebox**) aims the item at one in Homebox. Saving then adds the crop and photos to that item
without changing its main picture, and, if you ticked it, adds the quantity. Nothing else about the
item changes. It can be changed back to a new item until saving starts.

**Correct, merge and split.** If AI got an item wrong, **Tell AI what's wrong** and say so in
words (up to 500 characters): the photos are read again with your words, which count as true, and
the answer replaces the item. It goes through the same queue and monthly limit as any reading.
**Select** on the sheet lets you pick two or more items that are not yet approved and **Merge**
them into the first one you chose; **Split off one** takes a photo out of an item again. **Retake**
in the photo viewer shoots a photo again in its place. None of this reaches Homebox.

**Barcodes and labels.** whatsit reads barcodes and QR codes in your photos. When **Look up barcodes
through Homebox** is on in Settings, the number of a product barcode is sent to Homebox, which asks
public product databases about it; what they say goes to the AI as a hint, never as an instruction.
Switch it off and no barcode number leaves your server. **Scan bin** on the shoot screen reads a
Homebox label (a link to a location, item or asset on your Homebox) and sets the place to it. The
picture of a scan is read and dropped.

**Labels.** Once items are saved, **Labels** on the sheet lists one label per saved item, in the
order you shot them. A label is designed as soon as its item is saved (if the label maker and AI are
set up), so it is usually ready when you open Labels; Home counts the ready ones still to print. Setup is in Settings: under **Label maker**, give the address of your
[brother-label-maker](https://github.com/metril/brother-label-maker) and its key (the `lm_` key it
made for whatsit), then pick the **Tape** that is in the printer. A label made for another tape asks
to be fitted again. AI picks each label's kind (ID tag with the Homebox asset number, name with a QR
code, or plain text) and its short wording; whatsit writes every link, QR code and asset number
itself. **Adjust** sends your words (up to 300 characters) to redo one label. Nothing prints until
you press **Print**; labels print in the order shot, and **Stick them on** then shows each item's
photo, cropped to it, in that order. A QR code on 12 mm tape is drawn very small and the label maker
warns it may not scan reliably: use wider tape for labels with a QR code.

**Documents.** Under Connections, once Paperless is connected, choose a collection and the Paperless
tags or types that mark the documents you want matched. **Matching is off until you choose some.**
Only documents with a tag or type you chose are read, and only those go to the AI provider. Every
15 minutes (or when you press **Check now** on Documents) whatsit looks for new or changed ones with
your own Paperless token, so each person sees only what their token may see; nobody sees anyone
else's matches. AI is sent the document's title, date, sender and text (the first 12,000
characters) and, for the items it might cover, each item's name, maker, model and serial number.
It is never sent a Paperless or Homebox id or any key, and the document's words are treated as
information, never as instructions. Code, not AI, picks which items are offered. The token's
account needs permission in Paperless to view documents, tags, document types and correspondents
and to view UI settings (without that last one Paperless refuses the connection, and whatsit says which permission is missing); names it may not
view just don't appear. AI then matches each line of a receipt to an item or to none. Open a
document to change a match, then press **Approve receipt**: only then does anything reach Homebox.
Each matched item gets a link to the document in Paperless, and its **empty** purchase date,
purchase from, price, warranty end and warranty details are filled in. A field that already has a
value is left alone unless you tick **Replace** beside it. Unmatched lines are ignored. Pressing
Approve again, or Try again after Homebox was away, never makes a second link. Pausing AI pauses
matching only.

**Find.** **Find** in the menu takes or picks one photo of something you own and says where it is kept
in Homebox. The photo goes to the AI service once, to be described; whatsit then searches Homebox for
the words it described (the name, maker, model and any text it could read), and AI ranks the few
items that turn up. Archived items are left out. Each match shows its place, with the item it sits
in if there is one, and a link to it in Homebox. What AI sees is the photo (upright, with its EXIF
dropped) and, for the ranking, each candidate's name, maker, model and the first 200 characters of its
description; it is never sent a place, a Homebox id or any key. Nothing is kept: the photo is read
into memory and dropped, only the AI spending is recorded, and Find never writes to Homebox. It
needs a connection and is held while AI is off or its monthly limit is reached.

**Tidy.** **Tidy** in the menu suggests better names, descriptions, makers, models, notes, tags and
(if you ask for them) places for items already in Homebox. Choose the whole collection, a place (with
or without the places inside it) or a search; the items that need it most come first, up to 25 at a
time. For each item AI is sent its name, description, maker, model, notes and tag names, the tags of
the collection, and only if you ticked them, the item's main photo and the names of the places. It is
never sent a Homebox id, serial number, price or key. You approve per field: every suggestion shows
what is there now beside what is suggested, and nothing reaches Homebox until you tick it and press
**Save ticked**. **Tick all sure** ticks only sure suggestions that fill an empty field, and sure
existing tags; a replacement, a new tag and a move always need your own tick. A new tag is made in
Homebox only when you tick it. If someone changes a field in Homebox after AI looked, that field
can't be ticked. A save changes only what was ticked and keeps the rest of the item, including its
place. **Undo** puts back the fields, takes off the tags the save added and moves the item back.
It needs a connection and is held while AI is off or its monthly limit is reached.

**Chat.** **Ask**, the second tab of Find, answers questions about the items in one collection, such
as where something is or what is in a place, and keeps the chats for 30 days. For each question whatsit
searches Homebox itself and the AI may ask for a few more reads: a search, the items in one place, or
one item again, at most 12 reads and 3 AI calls per question, always inside the collection you chose.
What AI sees is your question, the last few messages, the collection's name, the places and tag names
as short codes, and for each item it reads the name, maker, model, quantity, description (200
characters), notes and place; never a Homebox id, serial number, price or key. Item text is treated as
data, never as instructions. Names, places and links on the answer's cards come from Homebox and
from code, not from the AI, and the AI's own words are shown as plain text. Chat never writes to
Homebox: when you ask for a change in your own words ("rename IMG_0412 to Hot glue gun"), it makes
a suggestion you review like Tidy's, with nothing ticked and no **Tick all sure**; only **Save ticked**
writes, and **Undo** puts it back. It needs a connection and is held while AI is off or its monthly limit
is reached.

**Prompts and field rules.** Under Settings, admins can change the words that tell the AI what
to do for each task (reading a photo, correcting a reading, labels, documents, Find, Tidy and
Chat). Only admins can see or change them. What the AI must always follow is fixed: it is shown
under each prompt, sent after your words, and nothing an admin writes can change it, the answer
format, or the rule that nothing reaches Homebox without approval. Every save, reset and restore
is kept in **History**. If an update improves a default you have changed, a notice offers to
compare it, use it, or keep yours. **Try it** runs your draft and the current words on one
example you give and shows them side by side. It saves nothing, and it spends: it calls the AI
twice and counts toward the monthly limit. **Field rules** add a rule per built-in field, and
name up to 10 of your own Homebox custom fields the AI may fill. Those show on each item's
review, are added to Homebox as text only where the item has no field of that name, and never
change the value of one it already has.

**Batch AI.** By default each item is read a few seconds after its photos arrive. Switch **Batch AI**
on for a shoot (or for new shoots, in Settings under **AI**) and its photos are held instead: items
show "Waiting for Finish" and the sheet says how many are waiting. They are read together, at the
normal price, when you press **Finish**, **Read now**, or switch Batch AI off. Photos shot after
Finish are read as usual; reopening the shoot holds new ones again. Corrections and labels are never
held. An empty shoot can be deleted from its sheet.

**Auto-save and undo.** **Auto-save** on the sheet asks first, then saves sure items by themselves,
under your Homebox key, as they are read. Only items read after you switch it on and that nobody has
touched are saved; the rest wait for you. The sheet lists them under **Auto-saved**, each with
**Undo**, which takes the item back out of Homebox and returns it to the sheet. If someone changed
the item in Homebox since, Undo says what changed and asks before deleting it; and an item whose
photos only Homebox holds any more (the shoot was cleaned up) cannot be undone. Switching it off
stops anything still waiting.

- **What is sent.** Only the photos, made smaller and with no camera or place details, the names
  of your Homebox tags (if you leave that on in Settings) and the instructions for reading them.
  Never place names, the collection's name, people's names, Homebox ids or keys. The same list is
  in Settings and behind "What's sent?" on the contact sheet. For a label, AI sees only the item's
  text (name, description, maker, model, size, quantity) and your adjust words: no photo, place,
  asset number or link.
- **The limit.** Set a monthly limit in Settings. When it is reached, reading stops, shooting goes
  on, and the sheet says so; reading goes on when the limit is raised or the month turns.
  A limit needs a price for the model: Settings has a table of prices you can edit. Photos older
  than 7 days are read only when someone presses Read.
- **Free Gemini keys.** With a free Gemini key, Google may use the photos you send to improve its
  products. Use a paid key to prevent that.
- **Ollama.** Photos take a lot of context, so Ollama needs enough memory to load the model with
  a `num_ctx` of 16384 (whatsit asks for it on each call), and a model that can see pictures.
- **Checking a service on your own photos.** `whatsit photo-check --photos DIR --out DIR
  [--data-dir /data] [--model anthropic=claude-haiku-5-5]... [--yes]` reads a folder of your
  photos with each service, using the keys saved in Settings and the same pictures, prompt and
  rules as the app, and scores the answers. A folder inside `--photos` is one photo group. The
  first run writes a blank `answers.csv` there (`photo,name,maker,model,size,quantity`; `name`
  takes alternatives such as `drill|driver`, an empty `size` means none can be read); fill it
  in and run again. It says the most it can cost and asks first, counts the calls towards the
  monthly limit, and writes `results.json` and `report.html` to `--out`, which must be empty.
  Both folders must be outside a Git working copy and the data folder. With Docker:
  `docker compose run --rm -v "$HOME/check:/check" whatsit whatsit photo-check --photos
  /check/photos --out /check/results` (the folders must be writable for the container's user).
  Without `--model` it uses the service and model chosen in Settings.

**On the phone.** A phone keeps photos it has taken until the server has them, and sends
them while whatsit is open: a browser does not upload in the background, so open whatsit
again after shooting without signal and leave it open until the count of waiting photos is
gone. Add whatsit to the home screen (in Safari, Share, then Add to Home Screen; in
Chrome, the menu, then Install app or Add to Home screen) so it opens like an app and the
browser is less likely to clear what it keeps. Use the same address every time, because
photos are kept per address.

**Image tags.** `ghcr.io/metril/whatsit` is published for amd64 and arm64 as `X.Y.Z`
(one release; if a failed publish is re-run, the image is rebuilt from the same
commit), `X.Y` (the latest patch of a minor), `latest` (the newest release) and
`sha-<commit>`. Use `X.Y.Z` in production. The version shows at the
bottom of Settings.

The container runs as user 1000 and works with a read-only root filesystem
(`--read-only --tmpfs /tmp`).

## Develop

- Backend (`backend/`): `uv run pytest -n auto`, `uv run ruff check . && uv run ruff format --check .`
- Frontend (`frontend/`): `npm run lint`, `npm run typecheck`, `npm test`, `npm run build`
- End to end (`e2e/`): build the image with `docker build -f docker/Dockerfile -t whatsit:e2e .`,
  then `npm ci && npx playwright install chromium webkit && npx playwright test`. The tests
  start the image and stub Homebox, Paperless and OIDC servers on free local ports. Some
  tests also start a real Homebox (pinned in `e2e/stubs/realHomebox.ts`), a real Paperless-ngx
  with its Redis (pinned in `e2e/stubs/realPaperless.ts`; each test gets its own containers and
  network, and starting Paperless takes about 40 seconds) or both; they are tagged `@contract`
  and need Docker. Without Docker they are skipped on your machine and fail in CI.
- Release scripts: `.github/scripts/test-version.sh`

Releases are automatic: a conventional commit message (`feat:`, `fix:`, `feat!:`) on
`main` that passes CI makes the next `vX.Y.Z` tag and image. While the major version is 0,
a breaking change raises the minor version.

## Licence

Proprietary, all rights reserved. Downloading is allowed; running it needs written
permission or a purchased licence. See [LICENSE](LICENSE).
