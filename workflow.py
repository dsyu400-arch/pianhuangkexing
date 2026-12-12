"""Local shot pipeline. Python 3.10+, Windows."""
import argparse
import base64
import concurrent.futures
import contextlib
import hashlib
import json
import math
import msvcrt
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
import threading
import uuid
from datetime import datetime, timezone
import continuity

ROOT = Path(__file__).resolve().parent
J = lambda x: json.dumps(x, ensure_ascii=False, indent=2)
LIMITS = {"脚本符合度": 60, "画面与动作": 25, "剪辑可用性": 15}
VERDICTS = ["整镜采用", "截取使用", "建议重生", "无法判断"]
IMAGES = ("ref", "keyframe")
# A gate only stops what would mislead later generations. Fine detail is not worth a redraw.
IMAGE_GATES = {
    "cast": "第一张图是人物或道具的设定图，通过后它就是全片的造型标准。只有出现以下问题才不通过："
            "画面里不止这一个人物或道具；各个视图不是同一个造型；性别、年龄段、发型长短、服装款式与主色、"
            "道具的材质与形状这些大的特征与设定明显不符；出现说明文字、标注或水印。"
            "多个视图并排是设定图的正常版式。眼皮、手指数量、裤脚、背景深浅这类细节出入不算问题。",
    "scene": "第一张图是场景设定图，通过后它就是这个场景的环境标准。只有出现以下问题才不通过："
             "画面里有人物；地点、时间、天气、光线这些大的特征与设定明显不符；出现文字、水印、边框或分格。"
             "陈设细节出入不算问题。",
    "keyframe": "第一张图是一段视频的第一帧。只有出现以下问题才不通过：出镜的人物或道具多了或少了；"
                "人物、道具与所附参考图明显不是同一个造型；场景与参考图明显不是同一处；"
                "景别或人物位置与要求相差很大；出现文字、水印、边框或分格。姿态和细节上的小出入不算问题。",
}
SEGMENT_REVIEW = (
    "这是一次生成的多镜头片段，镜头单里的 shots 是各镜的要求，window 是计划出现的秒数区间。请另外返回："
    "shots 列表，逐镜给出 shot（镜号）、start、end（该镜在视频里实际出现的秒数）、usable（布尔值，能否直接剪用）和 note，"
    "没出现的镜 usable 填 false，start、end 填 0。"
    'identity 为 {"ok":布尔值,"note":"依据"}，判断人物和道具是否与参考图是同一造型并全程一致，且画面里没有出现 cast 以外的人物。'
    "opening 为同样结构，判断视频第一帧是否与“首帧”图一致，没有附首帧图时 ok 填 true。"
    "seam 为同样结构，判断片段结尾的人物位置、姿态、朝向能否接上“下一段首帧”，没有附该图时 ok 填 true。")


def db():
    c = sqlite3.connect(HOME / "queue.sqlite", timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with contextlib.closing(db()) as c, c:
        c.execute("CREATE TABLE IF NOT EXISTS budgets(shot TEXT PRIMARY KEY,cap INTEGER NOT NULL,used INTEGER NOT NULL DEFAULT 0)")
        c.execute("""CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, card TEXT NOT NULL,
                  stage TEXT DEFAULT 'generate', tries INTEGER DEFAULT 0, ready REAL DEFAULT 0,
                  error TEXT DEFAULT '', kind TEXT DEFAULT '', deps TEXT DEFAULT '[]')""")
        have = {r[1] for r in c.execute("PRAGMA table_info(jobs)")}
        for column in ("kind TEXT DEFAULT ''", "deps TEXT DEFAULT '[]'"):
            if column.split()[0] not in have:
                with contextlib.suppress(sqlite3.OperationalError):
                    c.execute("ALTER TABLE jobs ADD COLUMN " + column)


def write(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(J(obj), encoding="utf-8")
    tmp.replace(path)


def assess_draws(card):
    text = card["script"] + " " + card["direction"]
    factors = [
        ("人物互动", r"交接|递给|握手|拥抱|扭打|对打|追逐|相拥|两人配合"),
        ("动作衔接", r"随后|紧接着|先.{1,30}再|一边.{1,30}一边|连续动作"),
        ("运动镜头", r"跟拍|环绕|甩镜|快速推拉|一镜到底|穿越镜头"),
        ("连续性或同步", r"首尾帧|首帧|尾帧|保持一致|口型同步|对口型|无缝衔接"),
        ("复杂运动", r"爆炸|翻滚|腾空|变形|群舞|打斗|飞溅"),
    ]
    reasons = [name + "（" + m.group() + "）" for name, pattern in factors
               if (m := re.search(pattern, text))]
    if card["seconds"] >= 10:
        reasons.append("镜头长达 10 秒或以上")
    level = min(len(reasons), 2)
    return dict(level=["简单", "中等", "困难"][level], suggested=[1, 2, 4][level],
                reasons=reasons or ["未命中复杂度规则"])


def storyboard(src):
    """Return contiguous original-text ranges. Never split inside quoted speech."""
    shots, stack, start = [], [], 0
    pairs = {"“":"”", "‘":"’", "「":"」", "『":"』", '"':'"'}
    def cut(end):
        nonlocal start
        if src[start:end].strip():
            shots.append(dict(start=start, end=end, script=src[start:end]))
            start = end
    for i, ch in enumerate(src):
        closed = bool(stack and ch == stack[-1])
        if closed:
            stack.pop()
        elif ch in pairs:
            stack.append(pairs[ch])
        if stack:
            continue
        tail = src[i+1:i+2]
        if (ch in "。！？!?\n" or (closed and i and src[i-1] in "。！？!?…")) and (
                not tail or tail not in "。！？!?…，,；："):
            cut(i+1)
    cut(len(src))
    if shots and start < len(src):
        shots[-1].update(end=len(src), script=src[shots[-1]["start"]:])
    if "".join(s["script"] for s in shots) != src:
        raise ValueError("正文为空或原文完整性校验失败")
    return shots


def submit(file, versions, default_limit=None, annotated=False):
    src = Path(file).read_bytes().decode("utf-8-sig")
    if not src.strip() or not 1 <= versions <= 100:
        raise ValueError("需要非空脚本，版本数应为 1 至 100")
    if annotated:
        src = src.replace("\r\n","\n").strip()
        plans = []
        for block in re.split(r"\n\s*\n", src):
            script, sep, spec = block.partition("\n@")
            plans.append((script, json.loads(spec) if sep else {}, {}))
    else:
        plans = [(s["script"], {}, {"source_start":s["start"], "source_end":s["end"]})
                 for s in storyboard(src)]
    project = hashlib.sha256((src if annotated else "storyboard-v1\0"+src).encode()).hexdigest()[:16]
    return enqueue_plans(project, plans, versions, default_limit)


def enqueue_plans(project, plans, versions=1, default_limit=None):
    shots = []
    budgets = []
    for n, (script, spec, offsets) in enumerate(plans, 1):
        duration = float(spec.get("seconds", 4))
        if not script.strip() or not math.isfinite(duration) or not 0.2 <= duration <= 600:
            raise ValueError("镜头文本或时长无效")
        card = dict(project=project, shot=n, script=script, **offsets,
                    direction=spec.get("direction", "按原文呈现主体与动作，保持镜头稳定"),
                    seconds=duration)
        assessment = assess_draws(card)
        cap = spec.get("max_draws", default_limit if default_limit is not None else assessment["suggested"])
        manual = "max_draws" in spec or default_limit is not None
        if type(cap) is not int or cap < 0:
            raise ValueError("max_draws 必须是非负整数")
        shot_id = f"{project}-s{n:03}"
        budgets.append((shot_id, cap, manual))
        card["draw_assessment"] = assessment
        card["max_draws"] = cap
        shots.append(card)
    with contextlib.closing(db()) as c, c:
        count = 0
        for (shot_id, cap, manual), card in zip(budgets, shots):
            if (not c.execute("SELECT 1 FROM budgets WHERE shot=?", (shot_id,)).fetchone()
                    and c.execute("SELECT 1 FROM jobs WHERE id GLOB ?", (shot_id+"-v*",)).fetchone()):
                raise ValueError("旧镜头没有可靠的历史抽卡数，不能重新分配额度")
            c.execute("INSERT OR IGNORE INTO budgets(shot,cap) VALUES(?,?)", (shot_id,cap))
            locked = c.execute("SELECT cap FROM budgets WHERE shot=?", (shot_id,)).fetchone()[0]
            if manual and locked != cap:
                raise ValueError("该镜头已锁定抽卡上限，请沿用原额度提交")
            card["max_draws"] = locked
            for v in range(1, min(versions, locked) + 1):
                c.execute("INSERT OR IGNORE INTO jobs(id,card) VALUES(?,?)",
                          (f"{shot_id}-v{v:02}", J(dict(card, version=v))))
                count += 1
    print(project, "镜头版本数", count)


def lock_bible(folder, plan):
    """Settings are append-only: a known name keeps the look it was first given."""
    file = folder / "bible.json"
    saved = (json.loads(file.read_text(encoding="utf-8")) if file.exists()
             else dict(style=plan["style"], cast=[], scenes=[]))
    if saved["style"] != plan["style"]:
        raise ValueError("画风与已锁定设定不一致，请重新运行 chapter_exchange.py 定稿")
    for key in ("cast", "scenes"):
        known = {e["name"]: e for e in saved[key]}
        for e in plan[key]:
            if known.setdefault(e["name"], e) != e:
                raise ValueError(f"设定表冲突：{e['name']} 与已锁定版本不同，请重新运行 chapter_exchange.py 定稿")
        saved[key] = list(known.values())
    folder.mkdir(parents=True, exist_ok=True)
    write(file, saved)


def enqueue_plan(project, plan):
    """Queue a reviewed plan as a dependency graph: reference images, opening frames, segment videos."""
    novel = continuity.safe(plan["novel"])
    folder = BIBLE / novel
    lock_bible(folder, plan)
    images = CFG.get("reference_images", True)
    cap = int(CFG.get("image_max_draws", 3))
    role = {**{e["name"]: "cast" for e in plan["cast"]}, **{e["name"]: "scene" for e in plan["scenes"]}}
    path = {name: folder / "refs" / (continuity.safe(name) + ".png") for name in role}
    pending = {name: "ref-" + hashlib.sha256((novel + "\0" + name).encode()).hexdigest()[:16]
               for name in role if images and not path[name].exists()}
    jobs = [(pending[e["name"]], "ref", dict(
        kind="ref", novel=novel, name=e["name"], role=role[e["name"]], title=e["name"] + " 设定图",
        prompt=continuity.ref_prompt(plan["style"], e, role[e["name"]]), target=str(path[e["name"]])), [], cap)
        for e in plan["cast"] + plan["scenes"] if e["name"] in pending]

    def refs(names):
        return [dict(name=n, role=role[n], path=str(path[n])) for n in names] if images else []

    def frame(g):
        return str(HOME / f"{project}-g{g['segment']:02}-key" / "image.png")
    by = {s["shot"]: s for s in plan["shots"]}
    looks = {e["name"]: e["look"] for e in plan["cast"] + plan["scenes"]}
    segments = plan["segments"]
    for g, after in zip(segments, segments[1:] + [None]):
        base = f"{project}-g{g['segment']:02}"
        shots = [by[n] for n in g["shots"]]
        opening, everyone = [*shots[0]["cast"], g["scene"]], [*g["cast"], g["scene"]]
        if images:
            jobs.append((base + "-key", "keyframe", dict(
                kind="keyframe", novel=novel, project=project, segment=g["segment"],
                prompt=g["keyframe_prompt"], refs=refs(opening)),
                [pending[n] for n in opening if n in pending], cap))
        jobs.append((base + "-v01", "video", dict(
            kind="video", novel=novel, project=project, segment=g["segment"], version=1, seconds=g["seconds"],
            video_prompt=g["video_prompt"], refs=refs(everyone),
            first_frame=frame(g) if images else None,
            next_frame=frame(after) if images and after and after["seam"] else None,
            scene=dict(name=g["scene"], look=looks[g["scene"]]), cast=[dict(name=n, look=looks[n]) for n in g["cast"]],
            shots=[dict(shot=s["shot"], window=w, cast=s["cast"], script=s["script"], visual=s["visual"], check=s["check"])
                   for s, w in zip(shots, g["windows"])],
            draw_assessment=g["draw_assessment"], max_draws=g["max_draws"]),
            ([base + "-key"] if images else []) + [pending[n] for n in everyone if n in pending], g["max_draws"]))
    with contextlib.closing(db()) as c, c:
        for key, kind, card, deps, limit in jobs:
            if type(limit) is not int or limit < 1:
                raise ValueError("max_draws 必须是正整数")
            if kind == "ref" and c.execute("SELECT 1 FROM jobs WHERE id=? AND stage='done'", (key,)).fetchone():
                # Its locked image was deleted on purpose: draw the reference again.
                for name in ("image.png", "check.json"):
                    (HOME / key / name).unlink(missing_ok=True)
                c.execute("UPDATE jobs SET stage='generate',tries=0,error='',ready=0,card=? WHERE id=?", (J(card), key))
                c.execute("UPDATE budgets SET used=0 WHERE shot=?", (key,))
            c.execute("INSERT OR IGNORE INTO budgets(shot,cap) VALUES(?,?)", (budget_key(key), limit))
            c.execute("INSERT OR IGNORE INTO jobs(id,card,kind,deps) VALUES(?,?,?,?)", (key, J(card), kind, json.dumps(deps)))
    print(project, "分段数", len(segments), "任务数", len(jobs))


def run(args, timeout=600):
    return subprocess.run(args, check=True, timeout=timeout, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout


def probe(path):
    p = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                        "-of", "json", str(path)]))
    if not any(s["codec_type"] == "video" for s in p["streams"]):
        raise ValueError("无视频轨")
    return float(p["format"]["duration"])


class DrawLimit(Exception):
    pass


class Hold(Exception):
    """Needs a person; another automatic try would not help."""


class Redraw(Exception):
    """A reference image failed its check and is drawn again."""


def budget_key(job):
    return re.sub(r"-v\d+$", "", job)


def reserve_draw(d):
    with contextlib.closing(db()) as c, c:
        changed = c.execute("UPDATE budgets SET used=used+1 WHERE shot=? AND used<cap",
                            (budget_key(d.name),)).rowcount
        if not changed:
            raise DrawLimit("抽卡额度已用尽，或旧任务缺少额度记录")


def refund_draw(d):
    with contextlib.closing(db()) as c, c:
        c.execute("UPDATE budgets SET used=used-1 WHERE shot=? AND used>0", (budget_key(d.name),))


def manifest(d, card, out):
    """Everything a generator needs for one call, written as job.json."""
    refs, frame = card.get("refs", []), card.get("first_frame")
    for item in [r["path"] for r in refs] + ([frame] if frame else []):
        if not Path(item).exists():
            raise ValueError("参考图缺失：" + item)
    write(d / "job.json", dict(
        id=d.name, kind=card.get("kind") or "video", role=card.get("role"), novel=card.get("novel", "default"),
        title=card.get("title") or d.name,
        prompt=card.get("prompt") or card.get("video_prompt") or card["script"] + "\n" + card["direction"],
        seconds=card.get("seconds"), refs=refs, first_frame=frame, output=str(out),
        state=str(d / "pending.json")))


def generate(d, card):
    image = card.get("kind") in IMAGES
    out = d / ("image.png" if image else "video.mp4")
    if out.exists():
        return
    tmp = d / ("render.partial.png" if image else "render.partial.mp4")
    if DEMO:
        reserve_draw(d)
        run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24",
             *(["-frames:v", "1", "-update", "1"] if image else ["-t", str(card["seconds"]), "-c:v", "libx264"]),
             str(tmp)])
    else:
        name = "image_argv" if image else "generator_argv"
        argv = CFG.get(name)
        if not isinstance(argv, list) or not argv:
            raise ValueError("请先配置 " + name)
        text = card.get("prompt") or card.get("video_prompt")
        prompt_path = d / "video_prompt.txt"
        if card.get("kind"):
            if not any("{job}" in a for a in argv):
                raise ValueError("生成命令缺少 {job} 参数，无法传入参考图")
            prompt_path.write_text(continuity.bind(text, {}), encoding="utf-8")
        elif text:
            if not any(k in a for a in argv for k in ("{card}", "{video_prompt}", "{job}")):
                raise ValueError("生成命令缺少提示词文件参数")
            prompt_path.write_text(text, encoding="utf-8")
        elif card["project"].startswith("plan-"):
            raise ValueError("旧分镜缺少最终视频提示词，暂停生成")
        manifest(d, card, tmp)
        # pending.json marks a call the generator already submitted; resuming it is not a new draw.
        pending = d / "pending.json"
        resumed = pending.exists()
        if not resumed:
            tmp.unlink(missing_ok=True)
            reserve_draw(d)
        fill = {"{card}": str(prompt_path if text else d / "card.json"), "{video_prompt}": str(prompt_path),
                "{job}": str(d / "job.json"), "{output}": str(tmp), "{root}": str(ROOT), "{python}": sys.executable}
        try:
            run([re.sub(r"\{\w+\}", lambda m: fill.get(m.group(), m.group()), a) for a in argv],
                timeout=CFG.get("generator_timeout", 3600))
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 10:
                raise
            if not resumed and not pending.exists():
                refund_draw(d)
            raise Hold(exc.stderr.decode(errors="replace")[-1000:].strip() or "生成器要求人工处理") from exc
        pending.unlink(missing_ok=True)
    if image:
        if tmp.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("图像生成器须输出 PNG")
        run(["ffmpeg", "-v", "error", "-xerror", "-i", str(tmp), "-f", "null", "-"])
    else:
        duration = probe(tmp)
        if abs(duration - card["seconds"]) > max(0.15, card["seconds"] * 0.03):
            raise ValueError(f"时长不符，实际 {duration}")
        run(["ffmpeg", "-v", "error", "-xerror", "-i", str(tmp), "-map", "0:v:0", "-f", "null", "-"])
    tmp.replace(out)


def cloud_command(*args):
    env = dict(os.environ, CLOUDSDK_CORE_DISABLE_FILE_LOGGING="true",
               CLOUDSDK_CORE_DISABLE_PROMPTS="true")
    proc = subprocess.run([shutil.which("gcloud") or "gcloud", *args],
                          capture_output=True, timeout=60, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode:
        detail = proc.stderr.lower()
        if b"proxyerror" in detail or b"10013" in detail:
            raise ConnectionError("当前进程无法通过已配置的代理连接 Google 鉴权服务")
        raise RuntimeError("Google Cloud CLI 无法完成 " + " ".join(args))
    return proc.stdout.decode().strip()


def access_token():
    if os.getenv("VERTEX_ACCESS_TOKEN"):
        return os.environ["VERTEX_ACCESS_TOKEN"]
    for attempt in range(2):
        try:
            return cloud_command("auth", "application-default", "print-access-token")
        except (ConnectionError, subprocess.TimeoutExpired):
            if attempt:
                raise
            time.sleep(1)


def vertex(d, parts):
    """One review-model call: the parsed JSON reply and its cost record."""
    project = (CFG.get("vertex_project") or os.getenv("GOOGLE_CLOUD_PROJECT")
               or cloud_command("config", "get-value", "project"))
    loc = CFG.get("vertex_location", "global")
    model = CFG.get("model", "gemini-4-neon")
    if not project:
        raise ValueError("需要 Vertex 项目")
    token = access_token()
    body = {"contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json"}}
    host = "" if loc == "global" else loc + "-"
    url = f"https://{host}aiplatform.googleapis.com/v1/projects/{project}/locations/{loc}/publishers/google/models/{model}:generateContent"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json"})
    attempt = d / ("vertex-usage-" + uuid.uuid4().hex + ".json")
    cost = dict(project=project, model=model, location=loc,
                time_utc=datetime.now(timezone.utc).isoformat(), estimated_usd=None,
                usage=None, pricing_date="2026-12-11")
    write(attempt, cost)
    with urllib.request.urlopen(req, timeout=240) as resp:
        payload = json.load(resp)
    usage = payload.get("usageMetadata") or {}
    cost.update(usage=usage, response_id=payload.get("responseId"))
    p, o = usage.get("promptTokenCount"), usage.get("candidatesTokenCount")
    t, cached = usage.get("thoughtsTokenCount", 0), usage.get("cachedContentTokenCount", 0)
    if (model == "gemini-4-neon" and loc == "global"
            and all(type(n) is int and n >= 0 for n in (p,o,t,cached))
            and cached <= p and not usage.get("toolUsePromptTokenCount")):
        cost["estimated_usd"] = round(((p-cached)*3 + cached*0.15 + (o+t)*15)/1e6, 9)
    write(attempt, cost)
    reply = payload["candidates"][0]["content"]["parts"]
    return json.loads("".join(p.get("text", "") for p in reply if not p.get("thought"))), cost


def inline(mime, data):
    return {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}}


def thumb(path, size=1024):
    return inline("image/jpeg", run([
        "ffmpeg", "-v", "error", "-i", str(path), "-vf", f"scale='min({size},iw)':-2", "-frames:v", "1",
        "-f", "image2pipe", "-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-q:v", "5", "-"]))


def check_image(d, card):
    """Gate a reference image or opening frame before anything is built on it."""
    image = d / "image.png"
    if DEMO:
        report = dict(source="演示占位，未调用 AI", ok=True, note="测试图仅用于验证交付流程")
    else:
        pics = [(r["name"], r["path"]) for r in card.get("refs", []) if Path(r["path"]).exists()]
        ask = (IMAGE_GATES[card["role"] if card["kind"] == "ref" else "keyframe"]
               + ("其后的图片依次是" + "、".join(n for n, _ in pics) + "的参考图。" if pics else "")
               + '没有发现上述问题就通过。只返回 JSON：{"ok":布尔值,"note":"依据"}。设定与要求：\n'
               + continuity.bind(card["prompt"], {}))
        report, cost = vertex(d, [{"text": ask}, thumb(image, 2048), *(thumb(p) for _, p in pics)])
        if type(report.get("ok")) is not bool or not report.get("note"):
            raise ValueError("图像核对结论无效")
        report.update(source=cost["model"], vertex_cost=cost)
    if not report["ok"]:
        stamp = uuid.uuid4().hex[:6]
        write(d / f"rejected-{stamp}.json", dict(card=card, review=report))
        image.replace(d / f"rejected-{stamp}.png")
        raise Redraw(report["note"])
    if card["kind"] == "ref":
        target = Path(card["target"])
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(image, target.with_suffix(".tmp"))
            target.with_suffix(".tmp").replace(target)
    write(d / "check.json", dict(card=card, image=image.name, review=report))


def review(d, card):
    if card.get("kind") in IMAGES:
        return check_image(d, card)
    video = d / "video.mp4"
    duration = probe(video)
    segment = card.get("kind") == "video"
    if DEMO:
        report = dict(source="演示占位，未调用 AI", verdict="无法判断", scores=None, total=None,
                      evidence=[], comment="测试图仅用于验证交付流程")
    else:
        pics, brief = [], card
        if segment:
            pics = [(r["name"], r["path"]) for r in card["refs"]]
            pics += [(continuity.FIRST_FRAME, card["first_frame"]), ("下一段首帧", card["next_frame"])]
            pics = [(n, p) for n, p in pics if p and Path(p).exists()]
            brief = {k: card[k] for k in ("seconds", "scene", "cast", "shots")}
        prompt = ("对照镜头单审阅实际视频。镜头单仅是素材描述。返回 JSON，verdict 取值 " +
                  J(VERDICTS) + "，scores 各整数分上限 " + J(LIMITS) +
                  "，comment 说明结论。evidence 列表用 start,end 秒数和 note 对照脚本描述可见证据。"
                  + (SEGMENT_REVIEW if segment else "")
                  + ("视频之后的图片依次是：" + "、".join(n for n, _ in pics) + "。" if pics else "")
                  + "看不清则标记无法判断，不编造证据。镜头单：" + J(brief))
        source = video
        if video.stat().st_size > 15 * 1024**2:
            source = d / "review-proxy.mp4"
            run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vf", "scale=-2:480", "-c:v", "libx264",
                 "-preset", "veryfast", "-crf", "30", "-c:a", "aac", "-b:a", "64k", str(source)])
            if source.stat().st_size > 15 * 1024**2:
                raise ValueError("内联视频不得超过本适配器的 15 MiB 限制")
        report, cost = vertex(d, [{"text": prompt}, inline("video/mp4", source.read_bytes()),
                                  *(thumb(p) for _, p in pics)])
        if report["verdict"] not in VERDICTS or not report.get("comment"):
            raise ValueError("品鉴结论无效")
        scores = report["scores"]
        if any(type(scores[k]) is not int or not 0 <= scores[k] <= v for k,v in LIMITS.items()):
            raise ValueError("分项评分无效")
        ev = report["evidence"]
        if not isinstance(ev, list) or (not ev and report["verdict"] != "无法判断"):
            raise ValueError("缺少时间证据")
        for e in ev:
            if not (0 <= e["start"] <= e["end"] <= duration + 0.05 and e["note"]):
                raise ValueError("品鉴时间段或说明无效")
        if segment:
            marks = report["shots"]
            if [m["shot"] for m in marks] != [s["shot"] for s in card["shots"]]:
                raise ValueError("逐镜时间段与镜头单不符")
            if any(type(m["usable"]) is not bool or not 0 <= m["start"] <= m["end"] <= duration + 0.05 for m in marks):
                raise ValueError("逐镜时间段无效")
            if any(type(report[k]["ok"]) is not bool for k in ("identity", "opening", "seam")):
                raise ValueError("一致性结论无效")
            report["redraw"] = (report["verdict"] == "建议重生" or not report["identity"]["ok"]
                                or not report["seam"]["ok"])
        report.update(total=sum(scores[k] for k in LIMITS), source=cost["model"], vertex_cost=cost)
    delivery = dict(card=card, video=video.name, review=report)
    if not DEMO:
        from review_summary import format_review
        temp = d / "review_summary.txt.tmp"
        temp.write_text(format_review(delivery) + "\n", encoding="utf-8-sig")
        temp.replace(d / "review_summary.txt")
    write(d / "review.json", delivery)


STOP = threading.Event()


def picks(c, project):
    """Keep <project>-picks.json pointing at the best reviewed take of each segment."""
    best = {}
    for row in c.execute("SELECT id,card FROM jobs WHERE kind='video' AND stage='done' AND id GLOB ?",
                         (project + "-g*",)):
        file = HOME / row["id"] / "review.json"
        if not file.exists():
            continue
        r = json.loads(file.read_text(encoding="utf-8"))["review"]
        n = json.loads(row["card"])["segment"]
        rank = (not r.get("redraw", False), r.get("total") or 0)
        if n not in best or rank > best[n][0]:
            best[n] = (rank, dict(segment=n, job=row["id"], video=str(HOME / row["id"] / "video.mp4"),
                                  verdict=r["verdict"], total=r.get("total"), redraw=r.get("redraw", False),
                                  shots=r.get("shots", [])))
    write(HOME / (project + "-picks.json"), dict(segments=[best[n][1] for n in sorted(best)]))


def follow_up(c, row, card):
    """A reviewed segment may need another draw; either way refresh the picks."""
    if card.get("kind") != "video":
        return
    r = json.loads((HOME / row["id"] / "review.json").read_text(encoding="utf-8"))["review"]
    base = budget_key(row["id"])
    budget = c.execute("SELECT used,cap FROM budgets WHERE shot=?", (base,)).fetchone()
    if CFG.get("auto_redraw", True) and r.get("redraw") and budget and budget["used"] < budget["cap"]:
        version = card["version"] + 1
        c.execute("INSERT OR IGNORE INTO jobs(id,card,kind,deps) VALUES(?,?,?,?)",
                  (f"{base}-v{version:02}", J(dict(card, version=version)), "video", row["deps"]))
    picks(c, card["project"])


def step(row):
    """Run one stage of one job and record the outcome."""
    key, stage = row["id"], row["stage"]
    d = HOME / key
    card = json.loads(row["card"])
    try:
        d.mkdir(exist_ok=True)
        write(d / "card.json", card)
        if stage == "generate":
            generate(d, card)
        elif not (d / ("check.json" if card.get("kind") in IMAGES else "review.json")).exists():
            review(d, card)
        update = ("review" if stage == "generate" else "done", 0, "", 0)
    except Redraw as exc:
        update = ("generate", 0, "未通过核对，重新生成：" + str(exc), 0)
    except Exception as exc:
        tries = row["tries"] + 1
        error = str(exc)
        if isinstance(exc, subprocess.CalledProcessError):
            error += " " + exc.stderr.decode(errors="replace")[-1000:]
        update = ("draw_limit" if isinstance(exc, DrawLimit) else
                  "held_" + stage if isinstance(exc, Hold) or tries >= 3 else stage,
                  tries, error, time.time() + 5 * tries)
        print(key, error, flush=True)
    with contextlib.closing(db()) as c, c:
        c.execute("UPDATE jobs SET stage=?,tries=?,error=?,ready=? WHERE id=?", (*update, key))
        if update[0] == "done":
            follow_up(c, row, card)


def lane(row):
    if row["stage"] == "review":
        return "review"
    return "image" if row["kind"] in IMAGES else "video"


def claim(rows, done, busy, limits):
    """Choose the queued jobs to start now: dependencies finished and a free slot in their lane."""
    load = {}
    for name in busy.values():
        load[name] = load.get(name, 0) + 1
    picked = []
    for row in rows:
        name = lane(row)
        if row["id"] in busy or load.get(name, 0) >= limits[name]:
            continue
        if all(dep in done for dep in json.loads(row["deps"] or "[]")):
            load[name] = load.get(name, 0) + 1
            picked.append(row)
    return picked


def dispatch(stages, watch):
    limits = dict(image=int(CFG.get("image_concurrency", 4)), video=int(CFG.get("generate_concurrency", 3)),
                  review=int(CFG.get("review_concurrency", 2)))
    query = f"SELECT * FROM jobs WHERE stage IN ({','.join('?' * len(stages))}) AND ready<=? ORDER BY rowid"
    with contextlib.ExitStack() as stack:
        for stage in stages:
            # Windows releases byte-range locks even on abnormal process exit.
            lock = stack.enter_context((HOME / (stage + ".lock")).open("a+b"))
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        pool = stack.enter_context(concurrent.futures.ThreadPoolExecutor(sum(limits.values())))
        busy, running = {}, {}
        while running or not STOP.is_set():
            try:
                for f in [f for f in running if f.done()]:
                    busy.pop(running.pop(f))
                    f.result()
                started = []
                if not STOP.is_set():
                    with contextlib.closing(db()) as c:
                        rows = c.execute(query, (*stages, time.time())).fetchall()
                        done = {r[0] for r in c.execute("SELECT id FROM jobs WHERE stage='done'")}
                    started = claim(rows, done, busy, limits)
                    for row in started:
                        busy[row["id"]] = lane(row)
                        running[pool.submit(step, dict(row))] = row["id"]
                if running:
                    concurrent.futures.wait(running, timeout=2, return_when=concurrent.futures.FIRST_COMPLETED)
                elif not watch:
                    return
                else:
                    STOP.wait(2)
            except KeyboardInterrupt:
                STOP.set()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("submit")
    p.add_argument("file")
    p.add_argument("--max-draws", type=int)
    p.add_argument("--annotated", action="store_true",help="读取旧版手工分镜和 @ 参数")
    p.add_argument("--versions", type=int, default=1)
    p = sub.add_parser("run")
    p.add_argument("--watch", action="store_true")
    p.add_argument("--stage", choices=["generate", "review", "both"], default="both")
    sub.add_parser("status")
    sub.add_parser("accept-plan").add_argument("plan",type=Path)
    sub.add_parser("review-file").add_argument("folder", type=Path)
    sub.add_parser("retry").add_argument("id")
    a = parser.parse_args()
    DEMO = a.demo
    HOME = ROOT / ("demo-output" if DEMO else "output")
    BIBLE = (HOME if DEMO else ROOT) / "bible"
    HOME.mkdir(exist_ok=True)
    CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    if a.cmd == "review-file":
        if DEMO:
            parser.error("review-file 仅用于正式品鉴")
        folder = a.folder.resolve()
        card = json.loads((folder / "card.json").read_text(encoding="utf-8-sig"))
        review(folder, card)
        print(folder / "review.json")
        raise SystemExit(0)
    init_db()
    if a.cmd == "submit":
        submit(a.file, a.versions, a.max_draws, a.annotated)
    elif a.cmd == "accept-plan":
        from porter import transfer
        from reader_probe import APPROVERS
        original=a.plan.read_bytes()
        plan=json.loads(original.decode("utf-8-sig"))
        if plan.get("released_by") not in APPROVERS: raise ValueError("缺少有效放行记录")
        shots=plan["shots"]
        if plan.get("rhythm_review",{}).get("approved") is not True or any(type(s.get("seconds")) not in (int,float) or not 0.2<=s["seconds"]<=600 for s in shots):
            raise ValueError("缺少已复核的逐镜时长")
        digest=hashlib.sha256("".join(s["script"] for s in shots).encode()).hexdigest()
        if plan.get("approved") is not True or not shots or digest!=plan["source_sha256"]:
            raise ValueError("未批准或原文校验失败")
        staged = plan.get("format") == 2
        if staged:
            continuity.check_plan(plan)
        else:
            for s in shots:
                t=s.get("generation_seconds")
                if type(t) is not int or t not in (4,5) or t<s["seconds"] or not isinstance(s.get("video_prompt"),str) or not s["video_prompt"].startswith(f"{t}秒，"):
                    raise ValueError("缺少有效的最终生成提示词")

        def offline(digest):
            raise RuntimeError("演示不联网")
        delivered=transfer(a.plan, HOME/"porter", **(dict(accept=offline) if DEMO else {}))
        if delivered.read_bytes()!=original:
            raise ValueError("交付与已验证镜头单不一致，暂停入队")
        project = "plan-"+hashlib.sha256(original).hexdigest()[:16]
        if staged:
            enqueue_plan(project, plan)
        else:
            enqueue_plans(project,[(s["script"],dict(s,seconds=s["generation_seconds"]),{"layer":s["layer"],"check":s["check"],"video_prompt":s["video_prompt"]}) for s in shots])
    elif a.cmd == "status":
        with contextlib.closing(db()) as c, c:
            for b in c.execute("SELECT shot,used,cap FROM budgets ORDER BY shot"):
                print(b[0], f"抽卡 {b[1]}/{b[2]}")
            stage = dict(c.execute("SELECT id,stage FROM jobs").fetchall())
            for row in c.execute("SELECT id,stage,tries,error,deps FROM jobs"):
                waiting = [f"{dep}（{stage.get(dep, '不存在')}）" for dep in json.loads(row["deps"] or "[]")
                           if stage.get(dep) != "done"]
                print(*row[:4], *(["等待 " + "、".join(waiting)] if waiting and row["stage"] == "generate" else []))
    elif a.cmd == "retry":
        with contextlib.closing(db()) as c, c:
            print("重新排队", c.execute("UPDATE jobs SET stage=substr(stage,6),ready=0,tries=0,error='' WHERE (id=? OR ?='all') AND stage IN ('held_review','held_generate')", (a.id, a.id)).rowcount)
    else:
        if a.stage == "review" and a.watch and not DEMO:
            from chapter_watch import watch
            threading.Thread(target=watch,args=(STOP,),daemon=True).start()
        dispatch(["generate", "review"] if a.stage == "both" else [a.stage], a.watch)






