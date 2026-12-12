"""Offline integration check in an isolated workspace."""
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing

root = Path(__file__).resolve().parent
with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp)
    for name in ("workflow.py", "continuity.py", "config.json", "example.txt"):
        shutil.copy(root / name, work)
    cli = [sys.executable, str(work / "workflow.py"), "--demo"]
    proc = subprocess.Popen(cli + ["run", "--watch"], cwd=work)
    try:
        # Submit after the resident worker has initialized its database.
        database = work / "demo-output" / "queue.sqlite"
        deadline = time.monotonic() + 60
        while not database.exists() and time.monotonic() < deadline:
            time.sleep(.1)
        subprocess.run(cli + ["submit", "example.txt", "--annotated"], cwd=work, check=True)
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("worker exited")
            with closing(sqlite3.connect(database)) as db:
                rows = db.execute("select id,stage,card from jobs order by id").fetchall()
            if len(rows) == 2 and all(stage == "done" for _,stage,_ in rows):
                break
            time.sleep(.25)
        else:
            raise RuntimeError("timed out waiting for demo reviews")
        for key, _, card in rows:
            folder = database.parent / key
            report = json.loads((folder / "review.json").read_text(encoding="utf-8"))
            assert report["card"] == json.loads(card)
            assert report["video"] == "video.mp4" and (folder / report["video"]).stat().st_size
            assert report["review"]["scores"] is None
        print("PASS: resident worker processed two matching MP4 / shot card pairs offline.")
    finally:
        proc.terminate()
        proc.wait(timeout=10)

