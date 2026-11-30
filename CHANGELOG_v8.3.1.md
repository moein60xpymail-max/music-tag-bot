# CHANGELOG — Music Tag Bot v8.3.1

## Persian interface
- Main menu entry renamed to `🎡 گردونه آرتیست‌ها`.
- Roulette user-facing screens, navigation labels, confirmations and backup captions localized in Persian.

## Screen navigation
- Submenus edit the existing Roulette message instead of sending a new message for each navigation step.
- Add Artist uses the same bottom Reply Keyboard pattern as channel selection: send one or multiple names (one per line), then use the bottom «افزودن آرتیست‌ها» or «لغو» button.
- Successful add and cancellation return/update the same screen.
- Artist list, management, status changes, delete confirmation, backup and restore screens use the same-message navigation pattern where supported.

## History
- Added a dedicated history screen with Back and Clear History actions.
- Clear History requires explicit Yes/No confirmation.
- Clearing history only clears history and `last_result_id`; artist records and statuses are preserved.

## Spin animation
- Extended the animation with artist-name frames and gradually increasing delays (approximately 6.9 seconds total).
- The real random selection is committed before the animation; the final animation frame is the exact selected artist.
- Automatic JSON backup remains triggered once after each successful spin.

## Compatibility
- Updated runtime and shared config version identifiers to 8.3.1.
- Preserved the Archive Roulette JSON schema and existing manual/automatic backup and restore format.
- No changes intended to tag defaults, MP3 tag editing, or other bot modes.
