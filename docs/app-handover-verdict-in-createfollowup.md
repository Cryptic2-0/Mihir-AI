# Show the verdict that comes back with `createFollowUp_v4`

Handover for the Retail CRM app (Flutter, `ssmlretailcrm`), written against the checkout on branch `uncompiled_visit_v1`.
Depends on: the service behind `createFollowUp_v4.php` returning a `photo_check` field (`docs/node-handover-intake-at-createfollowup.md`). **The app is safe to ship before that:** without the field it behaves exactly as it does now.
Design: `docs/superpowers/specs/2026-11-03-intake-at-createfollowup-design.md`.

## 1. What this is for

Today, after the visit is filed, the result page opens and polls `GET /api/v1/intake/visit/{dh_id}` every 5 s for up to a minute until the check is done. Once the service starts the check from inside `createFollowUp_v4`, its answer arrives in that call's response as `photo_check`. The app should use it, so in the common case the result page opens already showing accepted or refused.

Nothing else changes: the polling, the challenge call (`check.intake_id`), the Photo checks list and the result dialog all stay.

## 2. What the response carries

The follow-up response gains one field. It is the same object `GET /intake/visit/{dh_id}` returns:

```json
{ "code": "1", "status": "success", "msg": "…", "photo_check": {
    "dh_id": 4242, "state": "accepted", "ahead": null, "message": "",
    "reasons": [], "check": { "intake_id": "3f9c…", "challenged": false } } }
```

- `photo_check` is also present on the follow-up's error responses (S0, S2), because the photo is saved before those checks.
- It is absent or `null` when there is no answer: the check was skipped, the service was slow, or the backend does not have the change yet. Treat both as "no answer".
- `state` is `not_seen`, `checking`, `accepted`, `refused` or `failed`.

## 3. The changes

**3.1 `lib/features/visit_plan/data/services/photo_check_service.dart` (lines 278-300).** Move the JSON-to-`VisitPhotoCheck` code out of `visitCheck` into `VisitPhotoCheck.fromJson(Map json, {String imageBase64 = ''})`: the state switch, the `reasons` list and `PhotoCheckResult.fromCheck`. `visitCheck` calls it. Behaviour does not change. This is the one parser both paths use.

**3.2 `lib/shared/network_manager.dart`, `submitTmtVisit` (lines 741-769).** The follow-up's response is awaited at line 748 and then dropped: both branches at 750 and 752 return the filing call's `data`. Parse the follow-up's `data` and, if `photo_check` is a map, return it on the `ReturnValue`:

```dart
final Object? raw = _photoCheckOf(followUpResponse.data);   // Map<String, dynamic>? from json['photo_check']
return ReturnValue(status: true, message: …, data: response.data, model: raw);
```

`_photoCheckOf` is a small private helper that returns null on any parse error. Do it on both return paths. The error branch of `_submitTmtVisitFollowUp` (line 790) also returns `data`, so S0 and S2 answers are read too. Leave `_submitTmtVisitFollowUp` itself alone.

**3.3 `lib/features/visit_plan/state/visit_submit/tmt_visit_submit_provider.dart` (line 615, and `FiledVisit` at 667-674).** The provider has the photo, so it builds the typed value:

```dart
class FiledVisit {
  final String dhId;
  final String photoBase64;
  final VisitPhotoCheck? photoCheck;           // new
  const FiledVisit({required this.dhId, this.photoBase64 = '', this.photoCheck});
}
```

```dart
final Object? raw = filed.model;
final VisitPhotoCheck? answer = raw is Map<String, dynamic>
    ? VisitPhotoCheck.fromJson(raw, imageBase64: body['selfieimage'] ?? '') : null;
return ReturnValue(status: true, message: filed.message, data: filed.data,
    model: FiledVisit(dhId: dhId, photoBase64: body['selfieimage'] ?? '', photoCheck: answer));
```

The existing guards stay: not a call, account type IHB owner, a valid `dh_id`.

**3.4 `lib/features/visit_plan/presentation/screens/tmt_visit_submit_page.dart` (line 1721).** Pass `initialCheck: model.photoCheck` to `PhotoCheckResultPage`.

**3.5 `lib/features/visit_plan/presentation/screens/photo_check_result_page.dart` (constructor line 40, `initState` lines 64-80).** Add `final VisitPhotoCheck? initialCheck;`. In `initState`, when it is non-null, set `_check = widget.initialCheck!` and call `_loadProgressIfAccepted()`. Then:

- if `_check.isSettled` (accepted, refused or failed): do not poll; `_polling = false`;
- otherwise (`checking`, `not_seen`, or no `initialCheck`): do what `initState` does today and poll.

Everything below that already reads `_check`, so the accepted/refused screen, the reasons, the challenge button and the progress card need no change. The existing guard at line 105 already stops a failed refresh from replacing a settled answer.

## 4. Things to know

- **The spinner is longer.** `ProgressDialog` stays up while the service waits for the check: about 7 s typically, up to the backend's wait budget (proposed 15 s). The app has no timeout of its own on `createFollowUp_v4`, so this is bounded only by that budget. If it feels too long, the budget is a backend setting.
- **An old backend or an old app is fine in both directions.** An old app ignores the new field; a new app without the field polls as today.
- **Do not call `POST /intake/visit/{dh_id}` from the app.** The service does that now.

## 5. How to check it

The repo has only the default `test/widget_test.dart`, so add a unit test for `VisitPhotoCheck.fromJson` (all five states, a missing `check`, a malformed body) and check the rest by hand against stage:

| # | Backend returns | Expect |
|---|---|---|
| 1 | `photo_check` `accepted` | Result page opens already accepted; no `GET /intake/visit/{dh_id}` in the log |
| 2 | `photo_check` `refused` with reasons | Reasons shown; Challenge works (it needs `check.intake_id`) |
| 3 | `photo_check` `checking` | Page opens, polls every 5 s as today |
| 4 | no `photo_check`, or `null` | Page polls as today |
| 5 | `photo_check` that is not a map | Treated as absent; no crash |
| 6 | follow-up error (S0) with `photo_check` | Result page still shows the verdict |
