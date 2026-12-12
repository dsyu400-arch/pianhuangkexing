"""Generator for 即梦 through dreamina-canvas: one job.json in, one media file out.

Usage: python dreamina_adapter.py <job.json> <output> [--dry-run]

Exit 0 means the file was written. Exit 10 means a person is needed and trying again will not help.
Any other exit may be retried. While the job's pending.json exists a submission is outstanding,
and the next call only observes it; it never submits a second time.
"""
import hashlib
import json
import math
import msvcrt
import re
import shutil
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
import continuity

ROOT = Path(__file__).resolve().parent
SPACE = uuid.UUID("6b1f7c0e-5d0a-4a57-9c1e-7d1f5a0b2c33")
LOGIN = "即梦登录已失效，请运行 dreamina-canvas auth login"


class Stop(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def cli(*args, timeout=120):
    exe = shutil.which("dreamina-canvas")
    if not exe:
        raise Stop(10, "未找到 dreamina-canvas，请先安装并登录")
    try:
        done = subprocess.run([exe, *args, "--format", "json", "--non-interactive"], capture_output=True,
                              timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return 20, {"error": {"message": "dreamina-canvas 超时未返回"}}
    for stream in (done.stdout, done.stderr):
        text = stream.decode("utf-8", "replace")
        start = text.find("{")
        if start >= 0:
            try:
                return done.returncode, json.JSONDecoder().raw_decode(text[start:])[0]
            except ValueError:
                continue
    return done.returncode, {"error": {"message": (done.stderr or done.stdout).decode("utf-8", "replace")[-500:]}}


def problem(reply):
    error = reply.get("error") or {}
    details = "；".join(d.get("detail", "") for d in error.get("diagnostics") or [])
    return f"{error.get('message', '未知错误')}（{error.get('code', '无代码')}）{details}"


def blocked(code, what, reply):
    """A failed setup call: bad input, sign-in and policy need a person, the rest can be retried."""
    return Stop(10 if code in (2, 11, 13) else 1, LOGIN if code == 11 else what + "：" + problem(reply))


@contextmanager
def ledger():
    """Canvases and uploaded files already known to 即梦, shared by concurrent jobs."""
    folder = ROOT / "output"
    folder.mkdir(exist_ok=True)
    file = folder / "dreamina-state.json"
    with (folder / "dreamina-state.lock").open("a+b") as lock:
        while True:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(0.2)
        state = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
        state.setdefault("canvases", {})
        state.setdefault("files", {})
        try:
            yield state
        finally:
            tmp = file.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(file)
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def canvas(state, novel):
    if novel not in state["canvases"]:
        project = str(uuid.uuid5(SPACE, "canvas:" + novel))
        code, reply = cli("canvas", "create", "片荒克星·" + novel, "--project-id", project)
        if code:
            listed = (cli("canvas", "ls")[1].get("data") or {}).get("items") or []
            if not any(item.get("projectId") == project for item in listed):
                raise blocked(code, "无法创建即梦画布", reply)
        state["canvases"][novel] = project
    return state["canvases"][novel]


def handle(state, project, path):
    """The Resource ID of a local image: one this adapter generated, or a fresh upload."""
    key = project + ":" + hashlib.sha256(Path(path).read_bytes()).hexdigest()
    if key not in state["files"]:
        code, reply = cli("resource", "upload", "--file", str(path), "--type", "image", "--project-id", project,
                          "--resource-id", str(uuid.uuid5(SPACE, key)), timeout=300)
        if code:
            raise blocked(code, f"参考图上传失败（{Path(path).name}）", reply)
        state["files"][key] = reply["data"]["resourceId"]
    return state["files"][key]


def settings(kind):
    """Settings for one kind of job. keyframe_ and ref_ entries override the shared image_ ones."""
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig")).get("dreamina") or {}
    image = kind != "video"
    for name in ("model", "resolution", "credit_ceiling") if image else ():
        if cfg.get(f"{kind}_{name}") not in (None, ""):
            cfg["image_" + name] = cfg[f"{kind}_{name}"]
    need = (("image_model", "image_resolution", "image_credit_ceiling", "ratio") if image else
            ("video_model", "video_resolution", "video_credits_per_second", "ratio"))
    missing = [k for k in need if cfg.get(k) in (None, "")]
    if missing:
        raise Stop(10, "请先在 config.json 的 dreamina 中填写：" + "、".join(missing))
    return cfg


def command(job, cfg, project, handles, submit, node=None):
    """The single dreamina-canvas call that saves, prices and submits this job.

    A node saved by an earlier call that stopped at the credit ceiling is edited and run in place.
    """
    image = job["kind"] != "video"
    refs = [handles[r["name"]] for r in job["refs"]]
    frame = handles.get(continuity.FIRST_FRAME)
    if image:
        mode, slots, named = ("i2i" if refs else "t2i"), refs, [r["name"] for r in job["refs"]]
        sheet = job["kind"] == "ref" and job.get("role") == "cast"
        ratio = cfg.get("sheet_ratio", "16:9") if sheet else cfg["ratio"]
        ceiling, minutes = cfg["image_credit_ceiling"], cfg.get("image_wait_minutes", 10)
    else:
        # Character sheets keep faces stable across cuts, so they outrank a bare first frame.
        if refs:
            mode, slots, named = "m2v", ([frame] if frame else []) + refs, list(handles)
        elif frame:
            mode, slots, named = "first_last_frame", [frame], []
        else:
            mode, slots, named = "t2v", [], []
        ratio = cfg["ratio"]
        ceiling = math.ceil(cfg["video_credits_per_second"] * job["seconds"])
        minutes = cfg.get("video_wait_minutes", 30)
    prompt = continuity.bind(re.sub(r"\{\{(?!ref:)", r"\\{{", job["prompt"]),
                             {name: "{{res:%s}}" % handles[name] for name in named})
    args = ["node", "edit" if node else "create", "image" if image else "video", "--project-id", project,
            *(["--node-id", node] if node else []), "--title", job["title"][:120],
            "--mode", mode, "--model", cfg["image_model" if image else "video_model"], "--ratio", ratio,
            "--resolution", cfg["image_resolution" if image else "video_resolution"], "--prompt", prompt]
    if not image:
        args += ["--duration", f"{job['seconds']:g}"]
    for slot in slots:
        args += ["--ref", "res:" + slot]
    return args + ["--run", "--submit-id", submit, "--credit-ceiling", str(ceiling)], minutes


def observe(record, minutes, pending):
    """Follow one submission to its end and return the finished Resource ID."""
    code, reply = cli("operation", "wait", record["submit"], "--project-id", record["project"],
                      "--timeout", f"{minutes}m", timeout=minutes * 60 + 120)
    data = reply.get("data") or {}
    items = data.get("resources") or []
    good = [r["resourceId"] for r in items if r.get("state") == "succeeded"]
    if code == 0 and good:
        return good[0]
    if code == 0 and data.get("state") in ("succeeded", "failed", "canceled", "rejected"):
        pending.unlink(missing_ok=True)
        why = "；".join(f"{r.get('message', '')}（{r.get('serviceCode', '')}）" for r in items) or data.get("state")
        raise Stop(1, "即梦生成失败：" + why)
    if code == 11:
        raise Stop(10, LOGIN)
    if (reply.get("error") or {}).get("code") == 40012:
        raise Stop(10, f"提交 {record['submit']} 的状态不明，可能并未提交。请在画布上确认没有这条生成后，"
                       f"删除 {pending} 再 retry；若已生成，保留该文件直接 retry")
    raise Stop(20, "即梦仍在生成，稍后继续等待：" + problem(reply))


def deliver(project, resource, out, image):
    tmp = out.with_name(out.name + ".download")
    code, reply = cli("resource", "download", resource, "--project-id", project, "--output", str(tmp), timeout=900)
    if code or not tmp.exists() or not tmp.stat().st_size:
        raise Stop(10 if code == 11 else 20, LOGIN if code == 11 else "下载失败，稍后重试：" + problem(reply))
    if image and tmp.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(tmp), "-frames:v", "1", "-update", "1",
                        "-f", "image2", "-c:v", "png", str(out)], check=True, capture_output=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        tmp.unlink()
    else:
        tmp.replace(out)
    if image:
        with ledger() as state:
            state["files"][project + ":" + hashlib.sha256(out.read_bytes()).hexdigest()] = resource


def main(argv):
    job = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    out, dry = Path(argv[1]), "--dry-run" in argv[2:]
    image = job["kind"] != "video"
    cfg = settings(job["kind"])
    pending = Path(job["state"])
    draft = pending.with_name("draft.json")
    if pending.exists():
        record = json.loads(pending.read_text(encoding="utf-8"))
        minutes = cfg.get("image_wait_minutes", 10) if image else cfg.get("video_wait_minutes", 30)
    else:
        files = {r["name"]: r["path"] for r in job["refs"]}
        if job.get("first_frame"):
            files[continuity.FIRST_FRAME] = job["first_frame"]
        if dry:
            project = str(uuid.uuid5(SPACE, "canvas:" + job["novel"]))
            handles = {name: str(uuid.uuid5(SPACE, path)) for name, path in files.items()}
        else:
            with ledger() as state:
                project = canvas(state, job["novel"])
                handles = {name: handle(state, project, path) for name, path in files.items()}
        saved = json.loads(draft.read_text(encoding="utf-8")) if draft.exists() and not dry else {}
        if saved.get("project") != project:
            saved = {}
        record = dict(project=project, submit=saved.get("submit") or str(uuid.uuid4()))
        args, minutes = command(job, cfg, project, handles, record["submit"], saved.get("node"))
        if dry:
            code, reply = cli(*args, "--dry-run")
            print(json.dumps(reply, ensure_ascii=False, indent=2))
            raise Stop(10 if code else 0, "参数未通过本地校验" if code else "")
        pending.write_text(json.dumps(record), encoding="utf-8")
        # One process writes the canvas draft at a time; the generations themselves run in parallel.
        with ledger():
            code, reply = cli(*args, timeout=300)
        if code in (2, 10, 11, 13):
            pending.unlink()
            if code != 10:
                raise Stop(10, LOGIN if code == 11 else "即梦拒绝了这次提交：" + problem(reply))
            kept = ((reply.get("partialData") or {}).get("items") or [{}])[0]
            if kept.get("nodeId") and kept.get("submitId"):
                draft.write_text(json.dumps(dict(project=project, node=kept["nodeId"], submit=kept["submitId"])),
                                 encoding="utf-8")
            need = (reply.get("creditConfirmation") or {}).get("minimumCreditCeiling")
            raise Stop(10, f"预计需要 {'未知数量的' if need is None else need} 积分，超过上限 "
                           f"{args[args.index('--credit-ceiling') + 1]}；未提交，未扣费。"
                           "调高 config.json 中 dreamina 的积分上限后 retry")
    deliver(record["project"], observe(record, minutes, pending), out, image)
    pending.unlink(missing_ok=True)
    draft.unlink(missing_ok=True)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        main(sys.argv[1:])
    except Stop as stop:
        if str(stop):
            print(stop, file=sys.stderr)
        sys.exit(stop.code)
