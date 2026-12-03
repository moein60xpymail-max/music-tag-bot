# TEST REPORT — Music Tag Bot v8.3.8

## Static validation
- ZIP integrity checked after packaging.
- Reset operation validates source key and deletes rows scoped by owner_id + source.
- UI callbacks map Source 1 to `source_a` and Source 2 to `source_b`.
- Both reset buttons are positioned immediately below Check Access.
- Telegram channel messages are not modified by the reset operation.
- All Python files passed AST syntax parsing.
- `tests_v838.py` covers source/owner isolation and invalid-source rejection.

## Manual Telegram verification
- Not run: live bot credentials and configured Telegram channels are required.
- Verify each button independently, verify the other source count remains unchanged, and verify newly posted audio is counted after reset.
