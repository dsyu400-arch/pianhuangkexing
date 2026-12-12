"""Transfer an approved plan without giving the language model editorial control."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

MODEL = "gpt-6.3-astra"
EFFORT = "low"

def acknowledge(digest):
    exe = shutil.which("codex.cmd") or shutil.which("codex")
    if not exe:
        raise RuntimeError("Codex CLI 未安装")
    with tempfile.TemporaryDirectory() as tmp:
        response = Path(tmp)/"receipt.txt"
        result = subprocess.run([exe,"exec","--ephemeral","--skip-git-repo-check",
            "--sandbox","read-only","--model",MODEL,"-c",'model_reasoning_effort="low"',
            "--output-last-message",str(response),"-"],cwd=tmp,
            input=f"Receipt request for SHA256 {digest}. Do not use tools. Reply exactly ACK.",
            encoding="utf-8",errors="replace",capture_output=True,timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode or not response.exists() or response.read_text(encoding="utf-8").strip()!="ACK":
            raise RuntimeError("Codex 未确认搬运，不切换模型，不交付。"+result.stderr[-500:])

def transfer(source, root, accept=acknowledge):
    data=source.read_bytes()
    key=hashlib.sha256(data).hexdigest()
    folder=root/key; folder.mkdir(parents=True,exist_ok=True)
    dest=folder/"handoff.json"
    if dest.exists():
        if dest.read_bytes()!=data: raise ValueError("已交付文件校验失败")
        return dest
    # Transport is deterministic. Track the requested model's receipt separately.
    with tempfile.NamedTemporaryFile(dir=folder,delete=False) as f:
        tmp=Path(f.name); f.write(data)
    try:
        if tmp.read_bytes()!=data or source.read_bytes()!=data: raise ValueError("源文件已变化或搬运校验失败")
        pending=folder/"pending.json"
        os.replace(tmp,pending)
        if pending.read_bytes()!=data or source.read_bytes()!=data:
            raise ValueError("确认期间文件已变化，暂停交付")
        os.replace(pending,dest)
        receipt=folder/"codex-receipt.json"
        def record(state):
            temp=receipt.with_suffix(".tmp")
            temp.write_text(json.dumps(dict(sha256=key,model=MODEL,effort=EFFORT,status=state)),encoding="utf-8")
            os.replace(temp,receipt)
        record("pending")
        try:
            accept(key)
        except (OSError,RuntimeError,subprocess.SubprocessError):
            record("unconfirmed")
        else:
            record("confirmed")
    finally:
        tmp.unlink(missing_ok=True)
    return dest
