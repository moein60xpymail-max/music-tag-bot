# TEST REPORT — Music Tag Bot v9.0.0

## Automated checks
- Parsed and compiled every Python source file successfully.
- Existing default pytest suite: 11 passed.
- New v9-focused regression tests (`tests_v900.py`): 4 passed.
- v8.3.9 regression tests (`tests_v839.py`): 4 passed.
- Verified release metadata and the new scanner / auto-archive handlers are present.

## Not verified in this environment
- Telegram live API delivery, source/destination channel permissions, and real Flood Control behavior.
- End-to-end processing of real Telegram audio files; the test runtime does not include the Telegram Python package or live bot credentials.
- Queue progress is journaled in the persistent DATA_DIR and an interrupted queue can be resumed from Archive Mode. This recovery path has not been live-tested against a deployed Worker.

## Deployment note
- Keep the existing environment variables and persistent DATA_DIR.
- Configure Source A, Source B, and Destination under Archive Mode → مخزن کانال‌ها before using Auto Archive.
- The auto processor reads the currently saved Default Tags for the account starting the queue.
