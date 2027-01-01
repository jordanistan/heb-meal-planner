#!/usr/bin/env bash
# Run once on the trusted host. Never print or commit the generated data key.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
if [[ -e .env.private ]]; then
  printf '%s\n' '.env.private exists; preserving its encryption key.'
  exit 0
fi
python3 - <<'PY'
import base64, secrets, os
key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
fd = os.open(".env.private", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
with os.fdopen(fd, "w") as f:
    f.write("MEAL_DATA_KEY=" + key + "\nMEAL_TIMEZONE=America/Chicago\n")
PY
printf '%s\n' 'Created .env.private (mode 600). Back it up securely; losing this key makes saved data unreadable.'
