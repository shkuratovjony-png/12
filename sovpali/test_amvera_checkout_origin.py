"""Run the unchanged, mocked checkout regressions for the approved Amvera origin."""
from pathlib import Path
import subprocess
import sys
import tempfile

old = "https://one2-1o22.onrender.com"
new = "https://sovpali-test-shkuratovjony.msk1.amvera.tech"
for name in ("test_miniapp_direct_checkout_build.py", "test_checkout_bridge_build.py",
             "test_ozon_web_checkout_build.py"):
    original = Path(name).read_text(encoding="utf-8")
    assert old in original, "Missing existing regression origin"
    code = original.replace(old, new)
    compile(code, name, "exec")
    # Keep imports rooted in the original build directory. All bank calls in
    # these original regressions are mocked; no production credentials are used.
    subprocess.run([sys.executable, "-c", code], check=True)
    print("SOVPALI_AMVERA_ORIGIN_REGRESSION_OK", name, flush=True)
