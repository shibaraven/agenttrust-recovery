#!/usr/bin/env bash
set -euo pipefail
cd /work
mkdir -p "$AGENTTRUST_EVIDENCE_DIR"
# Trust only inside this disposable Linux container, never in the host OS.
python - <<'PY'
import os, time
from pathlib import Path
p = Path(os.environ["AGENTTRUST_HTTPS_CA"])
for _ in range(60):
    if p.is_file(): break
    time.sleep(0.5)
else: raise RuntimeError("Caddy test CA was not created")
PY
cp "$AGENTTRUST_HTTPS_CA" /usr/local/share/ca-certificates/agenttrust-test.crt
update-ca-certificates >/dev/null
mkdir -p /root/.pki/nssdb
certutil -N --empty-password -d sql:/root/.pki/nssdb
certutil -A -d sql:/root/.pki/nssdb -n AgentTrustLocalTest -t "C,," -i "$AGENTTRUST_HTTPS_CA"
python -m pytest tests/https -q --tb=short --junitxml="$AGENTTRUST_EVIDENCE_DIR/https-junit.xml"
