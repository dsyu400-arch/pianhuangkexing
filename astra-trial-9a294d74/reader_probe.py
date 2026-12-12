"""Live routing check for the two chapter readers, using original test prose."""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import uuid
from workflow import access_token, cloud_command

ROOT = Path(__file__).resolve().parent
PROMPT = """独立读完下面的测试短文。请用中文写两句简短读后感，并逐字引用一个触发这种感受的片段。暂不讨论拍法，不新增对白。直接回答，无需工具。
钥匙转了半圈，又退了回去。屋里的人把第二只碗放回柜子，只留下两双筷子。"""
A = FABLE = "gpt-6.3-astra"
B = "gemini-4-carbon"
APPROVERS = {FABLE, "claude-fable-5.2"}  # Preserve earlier approved handoffs.

def fable(prompt):
    return astra_reply(FABLE, prompt)

def opus(prompt=None):
    return astra_reply(A, prompt or PROMPT)

def astra_reply(model, prompt):
    exe = shutil.which("codex.cmd") or shutil.which("codex")
    if not exe:
        raise RuntimeError("Codex CLI not found")
    with tempfile.TemporaryDirectory() as scratch:
        out = Path(scratch) / "reply.txt"
        result = subprocess.run(
            [exe, "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
             "--model", model, "-c", 'model_reasoning_effort="high"',
             "--output-last-message", str(out), "-"],
            cwd=scratch, input=("Do not use tools. Follow the requested output format.\n" + prompt).encode("utf-8"),
            capture_output=True, timeout=300, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode or not out.is_file():
            raise RuntimeError(result.stderr.decode("utf-8", "replace")[-1400:] or "Codex returned no file")
        answer = out.read_text(encoding="utf-8-sig").strip()
        if not answer:
            raise ValueError("Empty Codex reply")
        return answer


def carbon(prompt=None):
    cfg = json.loads((ROOT/"config.json").read_text(encoding="utf-8-sig"))
    project = cfg.get("vertex_project") or os.getenv("GOOGLE_CLOUD_PROJECT") or cloud_command("config","get-value","project")
    region = cfg.get("vertex_location","global")
    host = "" if region=="global" else region+"-"
    url = f"https://{host}aiplatform.googleapis.com/v1/projects/{project}/locations/{region}/publishers/google/models/{B}:generateContent"
    body = {"contents":[{"role":"user","parts":[{"text":prompt or PROMPT}]}],
            "generationConfig":{"thinkingConfig":{"thinkingLevel":"HIGH"}}}
    req = urllib.request.Request(url,data=json.dumps(body).encode(),headers={
        "Authorization":"Bearer "+access_token(),"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=150) as response:
        data=json.load(response)
    answer="".join(p.get("text","") for p in data["candidates"][0]["content"]["parts"] if not p.get("thought")).strip()
    if not answer:
        raise ValueError("Vertex 未返回正文")
    return dict(text=answer,modelVersion=data.get("modelVersion"),usage=data.get("usageMetadata"))


if __name__=="__main__":
    folder=ROOT/"reader-tests"/uuid.uuid4().hex[:10]
    folder.mkdir(parents=True)
    import hashlib
    path=Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/"test.txt"
    raw=path.read_bytes()
    try: chapter=raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        chapter=raw.decode("utf-16" if raw.startswith((b"\xff\xfe",b"\xfe\xff")) else "gb18030")
    if not chapter.strip(): raise ValueError("空文件")
    PROMPT="独立阅读以下完整原文，写两句中文读后感。用《引文》标记一段逐字引用，例如《原文中的短句》。不要改写剧情。\n"+chapter
    print(path,len(chapter),"字符",flush=True)
    results={}
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        calls={pool.submit(fn):model for model,fn in [(A,opus),(B,carbon)]}
        for f in concurrent.futures.as_completed(calls):
            model=calls[f]
            try:
                import re
                answer=f.result()
                body=answer if isinstance(answer,str) else answer["text"]
                quotes=[q for q in re.findall("《([^》]+)》",body) if q in chapter]
                results[model]={"ok":bool(quotes),"answer":answer,"verified_quotes":quotes}
            except Exception as e: results[model]={"ok":False,"error":str(e)}
            print(model,results[model],flush=True)
    (folder/"input.json").write_text(json.dumps(dict(file=str(path),sha256=hashlib.sha256(raw).hexdigest())),encoding="utf-8")
    (folder/"result.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
    print(folder)
    sys.exit(0 if all(r["ok"] for r in results.values()) else 1)


