# Music Tag Bot v10.5.1

- Diagnostic release based directly on the supplied v10.5.0 source.
- Logs each channel post received by the Import intake handler.
- Logs missing registration file and registered-channel ID mismatches.
- Logs message classification (cover, summary, track) and API acceptance/failure.
- Logs missing API URL/secret configuration without exposing secret values.
- Logs API HTTP status and a truncated response body for failed event requests.
- Existing import behavior and other bot features are retained.
