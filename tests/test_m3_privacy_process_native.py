"""Real owned process/FD/EOF boundary; no application, credentials or model calls."""

import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from gridcrew_observability.privacy_process import parent_waitpid_observation
from gridcrew_observability.privacy_process_seal import replay_process_eof

CHILD = """
import base64
import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from uuid import uuid4
from gridcrew_observability import privacy_process as source

rows, guard = [], threading.Lock()
def sink(kind, metadata, raw=b""):
    with guard:
        rows.append((kind, json.loads(json.dumps(metadata)), base64.b64encode(raw).decode()))

script, output = map(Path, sys.argv)
binding = source.StartupBinding(
    role="agent", source_directory=str(script.parent),
    source_checksum=hashlib.sha256(Path(source.__file__).read_bytes()).hexdigest(),
    descriptor_checksum=hashlib.sha256(script.read_bytes()).hexdigest(),
)
capture = source.ProcessOutputCapture(binding, sink, enabled=True)
capture.start()
os.write(1, b"bootstrap-out")
os.write(2, b"bootstrap-err")
opening = capture.open_window(str(uuid4()), "a" * 64, "b" * 64)
if not opening["opening_available"]:
    raise RuntimeError("actual owned opening did not acknowledge")
os.write(1, b"business-out")
os.write(2, b"business-err")
os.write(1, b"closing-tail")
capture.stop(timeout=3)
closing = capture.close_window()
output.write_text(json.dumps({"closing": closing, "records": rows}))
os.write(1, b"parent-tail-out")
os.write(2, b"parent-tail-err")
"""


def test_actual_fd_eof_and_native_exit_preserve_all_tails(tmp_path: Path) -> None:
    script, output = tmp_path / "owned_capture.py", tmp_path / "originals.json"
    script.write_text(CHILD)
    process = subprocess.Popen(  # noqa: S603 -- fixed self-owned test child, no inherited secrets
        [sys.executable, str(script), str(output)],
        env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    # Preserve the real native wait status rather than synthesizing one from exit_code.
    waited_pid, wait_status = os.waitpid(process.pid, 0)
    process.returncode = os.waitstatus_to_exitcode(wait_status)
    stdout, stderr = process.communicate(timeout=5)
    assert process.returncode == 0, stderr
    assert stdout == b"parent-tail-out"
    assert stderr == b"parent-tail-err"
    originals = json.loads(output.read_bytes())
    closing = originals["closing"]
    assert closing["gaps"] == []
    assert closing["output_slice_consistent"]
    assert closing["native_exit"] is None  # The capture cannot claim its own process exited.
    native = parent_waitpid_observation(
        closing["identity"],
        waited_pid,
        wait_status,
        hashlib.sha256(json.dumps([waited_pid, wait_status]).encode()).hexdigest(),
    )
    assert native["exit_code"] == 0 and native["signal"] is None and native["gaps"] == []
    records = [
        (kind, metadata, base64.b64decode(raw)) for kind, metadata, raw in originals["records"]
    ]
    sealed = replay_process_eof(records)
    assert not sealed.unavailable_codes
    assert sealed.stdout == b"business-outclosing-tail"
    assert sealed.stderr == b"business-err"
    # Removing one actual original cannot leave a complete source result.
    incomplete = [r for r in records if not (r[0] == "output_chunk" and r[1]["stream"] == "stderr")]
    with pytest.raises(ValueError):
        replay_process_eof(incomplete)
