"""Watch the project chapter inbox. One immutable job per source digest."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from contextlib import suppress

ROOT = Path(__file__).resolve().parent

def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

def has_readings(root, digest):
    from reader_probe import A, B
    for path in (root/"reader-tests").glob("*/input.json"):
        try:
            if json.loads(path.read_text(encoding="utf-8"))["sha256"] != digest:
                continue
            results=json.loads(path.with_name("result.json").read_text(encoding="utf-8"))
            if all(results[m]["ok"] for m in (A,B)):
                return True
        except (KeyError,ValueError,OSError):
            continue
    return False

def execute(root, script, args, log):
    python=Path(sys.executable).with_name("python.exe")
    with log.open("ab") as stream:
        subprocess.run([str(python),str(root/script),*map(str,args)],cwd=root,
                       stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,
                       creationflags=subprocess.CREATE_NO_WINDOW,check=True,
                       env=dict(os.environ,PYTHONIOENCODING="utf-8"))

def process(root, source, raw, run=execute):
    digest=hashlib.sha256(raw).hexdigest()
    job=root/"chapter-jobs"/digest
    job.mkdir(parents=True,exist_ok=True)
    state=job/"status.json"
    info=json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    if info.get("stage") in ("queued","needs_attention") or time.time()<info.get("retry_at",0):
        return
    snapshot=job/"chapter.txt"; snapshot.write_bytes(raw)
    info.update(source=str(source),sha256=digest)
    plan=root/"chapter-plans"/digest[:16]/"handoff.json"
    try:
        steps=[]
        from reader_probe import APPROVERS
        inbox=(root/"chapters").resolve()
        scope=Path(source).resolve()
        novel=scope.relative_to(inbox).parts[0] if inbox in scope.parents[1:] else "default"
        saved=json.loads(plan.read_text(encoding="utf-8")) if plan.exists() else {}
        if saved.get("format") != 2 or saved.get("released_by") not in APPROVERS or saved.get("rhythm_review",{}).get("approved") is not True or not saved.get("segments"):
            if not has_readings(root,digest):steps.append(("reading","reader_probe.py",[snapshot]))
            steps.append(("discussion","chapter_exchange.py",[snapshot,"--novel",novel]))
        steps.append(("delivery","workflow.py",["accept-plan",plan]))
        for stage,script,args in steps:
            info.update(stage=stage);save(state,info)
            run(root,script,args,job/"activity.log")
        info.update(stage="queued",handoff=str(plan))
    except Exception as e:
        n=info.get("failures",0)+1
        info.update(stage="needs_attention" if n>=3 else "waiting",failures=n,
                    error=str(e),retry_at=time.time()+300*n)
    save(state,info)

def watch(stop, root=ROOT):
    inbox=root/"chapters"; inbox.mkdir(exist_ok=True)
    seen={}
    while not stop.is_set():
        try:
            for p in sorted(inbox.rglob("*.txt")):
                if stop.is_set():return
                stat=p.stat(); sig=(stat.st_size,stat.st_mtime_ns)
                if seen.get(p)!=sig:
                    seen[p]=sig;continue
                raw=p.read_bytes()
                if raw.strip() and p.stat().st_mtime_ns==sig[1]:process(root,p,raw)
        except Exception as exc:
            with suppress(OSError):
                (root/"chapter-watcher-error.txt").write_text(str(exc),encoding="utf-8")
        stop.wait(5)
