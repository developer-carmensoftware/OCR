# Versioning & releases

One number, **SemVer `MAJOR.MINOR.PATCH`**, stored once in the repo-root [`VERSION`](../VERSION) file.
Everything else derives from it. Bumping is **manual**; nothing bumps for you.

## The rule: a version is what customers run

Customers run the branch **`prod-deploy/vercel-render-neon`**: the frontend behind `app.carmen.blue` and
the backend `carmen-ocr-backend`, both deployed by hand. `main` is QA (`ocr-tau-five` and `-xntb`) and gets
every merge. Decided 2026-12-17.

- **A tag names the code on the prod branch.** Every prod deploy gets one, and only a prod deploy does.
- **One bump per prod deploy**, at the highest level of everything since the previous tag, lower
  digits reset to 0. A new capability or a breaking change since the last tag means MINOR
  (`0.1.2` → `0.2.0`). Otherwise PATCH (`0.1.2` → `0.1.3`): fixes, prompt tweaks, perf, or internal
  work only. Count the level once, not once per change.
- **No ordinary PR touches `VERSION`.** Refactors, CI, dependency bumps and comment cleanups ride along in
  the next prod deploy's tag. A hotfix is a prod deploy like any other: PATCH.
- **A release note is a separate thing from a tag.** The bell's Changelog entry is added only when the
  deploy carries something a user can see. A deploy of internal work alone gets a tag and no entry.
- **No fixed cadence.** Cut a version when you deploy prod, whether that is twice in a week or once in a
  quarter.
- **QA shows the last tag's number.** `main` runs newer code under that number until the next prod deploy.

The steps are under [How to deploy prod](#how-to-deploy-prod-and-cut-the-version).

## Current phase: `0.x.z`, until the PMS interface is complete

The product counts as complete only when the **PMS interface** is complete, so we stay in SemVer's
initial-development range. `0.1.0` is the baseline: it contains everything shipped up to 2026-11-05 (email
automation, settlement reports, PMS, new plans) and has one release-note entry.

- **MINOR** (`0.X.0`) = a new user-visible capability **or** a breaking contract change. Both are allowed
  at `0.x`; there is no MAJOR below 1.0.0.
- **PATCH** (`0.1.X`) = fix, prompt tweak, perf, copy.
- **`1.0.0`** is cut once, when the PMS interface is done and has passed QA (the gate below).
- Everything under "What each digit means" applies in full from `1.0.0` on.

What `0.1.0` contains, and why it counts as MINOR-level only, is in
[VERSION_AUDIT_2026-11-05.md](VERSION_AUDIT_2026-11-05.md).

`v0.1.0` and `v0.1.1` were tagged on `main` and never reached prod. Until the first deploy under these
rules, prod reports `1.0.2` (`/api/version`), an untagged number from the numbering used before `0.1.0`.
That first deploy is `0.1.2`, so the number customers see goes down once.

### The `1.0.0` gate: PMS is complete when it works end to end

`1.0.0` is cut only when the PMS interface works **end to end, with Carmen's side and ours connected
for real**, not simulated. Concretely, on a real BU in a real Carmen environment:

1. Carmen's PMS setting screen generates the key and sets auto-post through our Settings API.
2. The day reaches us: Carmen's hook calls `POST /api/v1/pms/events` with that key, or, when no
   hook came, our sweep opens yesterday's day from 06:00 ICT for that BU × PMS (decision-log #55).
   The hook only brings a day sooner; it is not required for the loop.
3. We read the day back from Carmen, map the rows, and park it for review or post it.
4. A person approves in the queue and Carmen's engine **posts** the day (no `Result:false`).
5. The JV number comes back and the queue's *Open JV* opens it.
6. This works for **every PMS that interfaces with Carmen**, not one vendor: every PMS that
   `interfaceThirdParties` lists for the BUs going live passes steps 1–5. Each BU's own list is read,
   so no Carmen-wide list is needed, and one PMS may reach Carmen differently per BU. It is on prod,
   not only QA.

**The user decides when 1.0.0 is cut**, after everything is fully tested, even if every step above
looks met (2026-11-12). Until then `VERSION` stays `0.x.z`.

Status as of 2026-11-12 (from [pms-interface/07-status.md](pms-interface/07-status.md)): **not met yet.**

- **Steps 3–5 work on QA** for HotelTime and Cloudbeds (JVs posted and voided, 2026-11-11). The 06:00
  sweep (#55) means step 2 no longer waits on the hook.
- **Step 1:** Carmen's setting screen is not confirmed (ask H).
- **Step 4 for Comanche:** Comanche.PMS refuses every post (ask K, a Carmen-side setting).
- **Not started:** the first real end-to-end (CA-120) and the prod release (CA-118).

The steps above are the checklist; update this block rather than writing a second definition.

## What each digit means (from 1.0.0)

| Digit | Bump when | Reset |
|---|---|---|
| **MAJOR** (`X.0.0`) | The change **breaks someone outside this repo**: the Carmen posting contract, the `/api/v1` response shape, a forced re-onboard | MINOR and PATCH → 0 |
| **MINOR** (`1.X.0`) | A **new user-visible capability**: a module, a bank, an admin page, a wizard step | PATCH → 0 |
| **PATCH** (`1.0.X`) | Bug fix, prompt tweak, perf, copy fix. Nothing new to learn | none |

No ceiling at 9: `1.0.10` is valid. Do not roll over into MINOR.

**Never raise the level above PATCH:** refactors, CI, dependency bumps, internal-only work. They get a
`changelog/` entry and no release note, and ship in the next prod deploy's tag.

Example (once at 1.0.0), one arrow per prod deploy: `1.0.0` → `1.0.1` (bug) → `1.0.2` (prompt) →
`1.1.0` (new bank, plus two fixes) → `1.1.1` (bug in that bank) → `2.0.0` (Carmen contract changes).

If a change fits two rows, take the higher one, and write the reason in that day's changelog.

## MINOR or MAJOR? Three questions, in order

A change is **MAJOR** only if the answer to **Q1 is yes** and **either Q2 or Q3 is yes**. Otherwise it is
MINOR (if it adds something users can see or do) or PATCH.

1. **Does an outside consumer already use this surface in a release we shipped?** Carmen calling our API,
   Carmen's posting contract, a customer's saved settings, a user's browser state. "Outside" = anything not
   in this repo. A surface that has never shipped, or that nobody outside has been handed (check the
   changelog and `docs/`), has no consumer: change it freely, it is not a break.
2. **Does a request, response, field, URL, status code or payload that worked before stop working?**
   Removing, renaming, retyping, making optional → required, or changing meaning all count.
   **Adding** an endpoint, an optional field or a new enum value does **not**.
3. **Must a person do something new to keep using it?** Re-onboard a BU, re-enter a credential, re-map settings. (A one-click re-consent modal is the one exception, see below.)

A forced re-onboard is MAJOR even when the API is untouched (Q1 yes via the user, Q3 yes). A forced **re-consent** is deliberately *not*: it is one modal click, so a `CONSENT_VERSION` bump is MINOR (decided 2026-11-05).

### Examples from this repo

| Change | Q1 | Q2 | Q3 | Level |
|---|---|---|---|---|
| New credit-card bank (e.g. KTC, GHL) | n/a | no | no | MINOR |
| New plan / top-up pack (Lite, Micro) | n/a | no | no | MINOR |
| New admin page, new role (`order_reviewer`) | n/a | no | no | MINOR |
| New Carmen-facing endpoint (`GET /carmen/ai-status`, `POST /pms/events`) | no (new) | no | no | MINOR |
| New optional field added to an existing response | yes | no | no | MINOR |
| Email automation: whole feature, review queue, settings screen | n/a | no | no | MINOR |
| Email/Settings API `host` → `uri`, `ingest_address` reshaped (08-05, 08-10) | **no**: nothing handed to Carmen yet | yes | no | **not a break** (MINOR with the feature) |
| Same rename **after** Carmen is calling it | yes | yes | no | MAJOR |
| `has_new` → `has_notification` the day `GET /notifications` was added (08-13) | no | yes | no | not a break |
| Same rename after Carmen polls it | yes | yes | no | MAJOR |
| Drop a field Carmen reads from `ai-status` | yes | yes | no | MAJOR |
| Change what the JV / invoice posted to Carmen contains or how it is shaped | yes | yes | no | MAJOR |
| Bump `CONSENT_VERSION` (one modal click; decided not a break) | n/a | no | no | MINOR |
| Force every BU to re-save its Carmen token | yes | no | yes | MAJOR |
| Bug fix, prompt tweak, slow query, wording | n/a | no | no | PATCH |
| Encrypt a column at rest, add RLS, add CSP | n/a | no | no | none (internal) |
| Rename folders, move components, CI, dependency bump | n/a | no | no | none (refactor) |

A prompt tweak that changes **what is extracted** (a different number lands in the same field) is PATCH
if it fixes a misread, and MINOR if it newly supports a document layout.

### Edge cases decided

- **Pre-consumer breaks are free.** Until a surface has shipped to someone outside, rewrite it as needed
  and record in the changelog that nobody had it. This is the ruling used in
  [VERSION_AUDIT_2026-11-05.md](VERSION_AUDIT_2026-11-05.md).
- **Internal DB migrations count as PATCH**, unless a person has to do something after them (Q3).
- **Behaviour users notice but nothing breaks** (new default sort, new wording, a moved button) is PATCH,
  or MINOR if there is a new capability behind it.
- **At `0.x`** the MAJOR outcome above becomes MINOR (see *Current phase*); the three questions are still
  asked, so the changelog line still says "breaking".

## How to deploy prod and cut the version

1. **Bump PR into `main`.** Set [`VERSION`](../VERSION) to the next number: the highest level since the
   previous tag, as above. If the deploy carries something a user can see, add its entry to
   [`frontend/src/shared/content/releaseNotes.ts`](../frontend/src/shared/content/releaseNotes.ts) in the
   same commit, with `version:` equal to the new number: New Features / Enhancements (Key Features for a
   baseline release like 0.1.0), each bullet `Name (Module): description`, EN + TH. The bullets come
   from what PRs parked in `changelog/` since the last tag. Add today's
   [`changelog/YYYY-MM-DD.md`](../changelog/) entry too (CI's `changelog-check` requires it).
2. **PR from that commit into `prod-deploy/vercel-render-neon`.** Push a branch at the bump PR's merge
   commit (`git push origin <sha>:refs/heads/release/v0.1.2`) and open the PR from it, so nothing merged
   to `main` after the bump rides along. Always merge: never reset the prod
   branch to `main`, because it holds the `perf_log_retention` migration (version `20260727000000`), applied
   on the prod database and missing from `main`. CI does not run on this PR; the code passed it on `main`.
3. **The tag is automatic.** The push to the prod branch runs
   [`release-tag.yml`](../.github/workflows/release-tag.yml), which creates `v$(cat VERSION)` on that
   commit. The workflow fails if the prod branch moved without a bump.
4. **Deploy from the prod branch:** `supabase db push` against the prod database first, then the backend,
   then the frontend.
5. **Check:** prod's `/api/version` and the version on Home both show the new number.

Between prod deploys, PRs bump nothing. A PR with a user-visible change parks its suggested EN + TH
bullets in its changelog file for whoever cuts the next version.

## What derives from `VERSION`

| Where | How |
|---|---|
| Backend | `backend/app/config.py` `_read_version()` → `app_version` → `GET /api/version` (and `/docs` where `EXPOSE_API_DOCS=true`). `APP_VERSION` env overrides, but it is an override, not the source |
| Frontend | `vite.config.ts` / `vitest.config.js` bake it in as `__APP_VERSION__`, shown on Home |
| GitHub | `release-tag.yml`, on push to `prod-deploy/vercel-render-neon` |

## The GitHub release / tag

On a push to `prod-deploy/vercel-render-neon`, [`release-tag.yml`](../.github/workflows/release-tag.yml):

1. `tag = v$(cat VERSION)` (e.g. `v0.1.2`).
2. The tag does not exist yet → `gh release create $tag --target <pushed commit> --generate-notes`.
   GitHub writes the notes: every PR merged since the previous tag.
3. The tag exists on this same commit → nothing to do (a re-run).
4. The tag exists on another commit → the job fails: prod moved without a `VERSION` bump. Bump and push
   again; nothing else depends on this job, so the deploy itself is not blocked.

`deploy.yml` (push to `main`, which deploys QA) creates no tags. Before 2026-12-17 it did, and that is
where `v0.1.0` and `v0.1.1` came from: their release pages carry that day's changelog file, not the PR
list.

## Dates are not versions

`changelog/YYYY-MM-DD.md` filenames and the release-note `date` (its identity and the notification
bell's seen-key) keep their own jobs. A date is never a version, and a version is never a date. Two
entries cannot share a date (`releaseNotes.test.ts`): a second prod deploy on the same day adds its
bullets to that day's entry and moves its `version:` to the new number.
