"""Deterministic continuity rules shared by planning, queueing and adapters.

A video model sees one compiled prompt and its reference images, nothing else.
These rules keep every prompt self-contained, and fix what must match across
separate generations (cast, scene, opening frame) before any video is rendered.
"""
import math
import re

FIRST_FRAME = "首帧"
KINDS = ("人物", "道具")
DEFAULTS = dict(max_seconds=15, min_seconds=4, min_shot=1.0, max_chars=3500)
MARK = re.compile(r"\{\{ref:([^{}]+)\}\}")
UNITS = r"毫米|厘米|公分|米|mm|cm|m|度|°|倍|秒|帧|格|档"
CROSS = re.compile(
    r"[上下前后](?:一个?|个)镜(?:头|(?![子框片面像中里前台]))|镜头?\s*\d+(?![\d.]|\s*(?:" + UNITS + r"))"
    r"|第\s*[\d一二三四五六七八九十百]+\s*(?:镜|个镜头)"
    r"|同上|同前|沿用|如前所述|如上所述|前述|上文|前文|接上一|承接上|延续上")
PRONOUN = re.compile(r"(?<![其吉])[她他它]们?")
BODY = re.compile(r"侧脸|脸上|脸部|面部|眼睛|眼神|下颌|下巴|嘴唇|口型|肩头|肩膀|肩背|肩颈|躯干|膝盖|膝部"
                  r"|手指|手掌|双手|小手|双脚|背影|身体|侧身|屈膝|转身|回头|低头|抬头|女人|男人|女孩|男孩|女子|男子")
SECONDS = re.compile(r"\d+(?:\.\d+)?\s*秒")


def safe(name):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("._") or "default"


def limits(cfg):
    return dict(DEFAULTS, **{k: cfg[c] for k, c in (
        ("max_seconds", "max_segment_seconds"), ("min_seconds", "min_segment_seconds"),
        ("min_shot", "min_shot_seconds"), ("max_chars", "max_prompt_chars")) if c in cfg})


def lint(plan):
    """List what would leave a shot unreadable on its own. Empty means deliverable."""
    cast = [c["name"] for c in plan["cast"]]
    scenes = [s["name"] for s in plan["scenes"]]
    names = cast + scenes
    errors = [f"设定表里“{n}”重复出现" for n in dict.fromkeys(names) if names.count(n) > 1]
    errors += [f"设定表名字“{n}”不可用" for n in names if n == FIRST_FRAME or re.search(r"[{}]", n)]
    if len({safe(n) for n in names}) < len(set(names)):
        errors.append("设定表里有名字只差空格或标点，无法区分")
    errors += [f"{c['name']} 的 kind 只能是 {'或'.join(KINDS)}" for c in plan["cast"] if c["kind"] not in KINDS]
    for s in plan["shots"]:
        tag = f"镜{s['shot']}"
        if s["scene"] not in scenes:
            errors.append(f"{tag} 的 scene“{s['scene']}”不在 scenes 里")
        errors += [f"{tag} 的 cast“{n}”不在设定表里" for n in s["cast"] if n not in cast]
        for field in ("opening", "visual"):
            text = s[field]
            where = f"{tag} {field}"
            if "{" in text or "}" in text:
                errors.append(f"{where} 含花括号")
            if m := CROSS.search(text):
                errors.append(f"{where} 引用了别的镜头“{m.group()}”，请把沿用的内容直接写出来")
            if m := SECONDS.search(text):
                errors.append(f"{where} 含秒数“{m.group()}”")
            errors += [f"{where} 没有写出出镜者“{n}”" for n in s["cast"] if n not in text]
            first = min((text.find(n) for n in s["cast"] if n in text), default=len(text))
            pronoun = PRONOUN.search(text)
            if not s["cast"]:
                if m := pronoun or BODY.search(text):
                    errors.append(f"{where} 出现了“{m.group()}”，但 cast 为空；请在 cast 里写明是谁，并在句中写出名字")
            elif pronoun and pronoun.start() < first:
                errors.append(f"{where} 在写出名字之前用了“{pronoun.group()}”，主语请直接写名字")
    return errors


def settle(delivery, locked=None):
    """Merge locked settings with this chapter's, keeping only what its shots put on screen."""
    locked = locked or {}

    def pick(key, used, fields):
        table = {e["name"].strip(): {f: e[f].strip() for f in fields} for e in delivery[key]}
        table.update({e["name"]: e for e in locked.get(key, [])})
        return [e for name, e in table.items() if name in used]
    return dict(style=locked.get("style") or delivery["style"].strip(),
                cast=pick("cast", {n for s in delivery["shots"] for n in s["cast"]}, ("name", "kind", "look")),
                scenes=pick("scenes", {s["scene"] for s in delivery["shots"]}, ("name", "look")))


def union(shots):
    return list(dict.fromkeys(n for s in shots for n in s["cast"]))


def one_line(text):
    return " ".join(text.split())


def header(plan, scene, names, intro):
    look = next(s["look"] for s in plan["scenes"] if s["name"] == scene)
    lines = ["画风：" + plan["style"], f"场景「{scene}」（参考图 {{{{ref:{scene}}}}}）：{look}"]
    if names:
        table = {c["name"]: c["look"] for c in plan["cast"]}
        lines.append(intro)
        lines += [f"- {n}（参考图 {{{{ref:{n}}}}}）：{table[n]}" for n in names]
    return lines


def video_prompt(plan, shots, seconds, windows):
    names = union(shots)
    lines = header(plan, shots[0]["scene"], names, "人物与道具，全程保持以下造型不变：")
    lines.append(f"以 {{{{ref:{FIRST_FRAME}}}}} 作为视频的第一帧，从这一画面开始。")
    only = "画面中只出现上面列出的人物与道具" if names else "全程是空镜，画面中没有人物"
    who = ["、".join(s["cast"]) or "没有人物，空镜" for s in shots]
    if len(shots) == 1:
        lines.append(f"全片 {seconds} 秒，一个镜头。{only}，不出现字幕和水印。")
        lines.append(f"画面中：{who[0]}。{one_line(shots[0]['visual'])}")
    else:
        lines.append(f"全片 {seconds} 秒，共 {len(shots)} 个镜头，按顺序依次完成，镜头之间直接硬切。"
                     f"{only}，不出现字幕和水印。")
        lines += [f"镜头{i}（{a:g}–{b:g} 秒；画面中：{w}）：{one_line(s['visual'])}"
                  for i, (s, w, (a, b)) in enumerate(zip(shots, who, windows), 1)]
    return "\n".join(lines)


def keyframe_prompt(plan, shot):
    lines = header(plan, shot["scene"], shot["cast"], "画面中的人物与道具，造型如下：")
    lines.append("电影画面中的一帧，单幅完整画面，不分格，不出现文字、字幕和水印。"
                 + ("画面中只出现上面列出的人物与道具。" if shot["cast"] else "空镜，画面中没有人物。"))
    lines.append("画面：" + one_line(shot["opening"]))
    return "\n".join(lines)


def ref_prompt(style, entry, role):
    if role == "scene":
        brief = "场景设定图，空镜，画面铺满整个画幅，画面中没有任何人物，不出现文字和水印。"
    elif entry["kind"] == "人物":
        brief = ("角色设定图，纯白背景，不出现文字、标注和水印。同一个人、同一套服装的四个视图横向排开："
                 "面部正面特写、全身正面、全身侧面、全身背面，自然站姿，表情平静。")
    else:
        brief = "道具设定图，纯白背景，不出现文字、标注和水印，画面中没有人物。同一件物品的正面与侧面两个视图。"
    return f"画风：{style}\n{brief}\n{entry['name']}：{entry['look']}"


def bind(prompt, handles):
    """Resolve {{ref:名字}} markers; a name without a handle loses its mention."""
    lines = []
    for line in prompt.split("\n"):
        missing = [n for n in MARK.findall(line) if n not in handles]
        if FIRST_FRAME in missing:
            continue
        for n in missing:
            line = line.replace(f"（参考图 {{{{ref:{n}}}}}）", "")
        lines.append(MARK.sub(lambda m: handles[m.group(1)], line))
    return "\n".join(lines)


def timing(shots, lim):
    spans = [max(float(s["seconds"]), lim["min_shot"]) for s in shots]
    seconds = max(int(lim["min_seconds"]), math.ceil(sum(spans) - 1e-9))
    scale, edge, windows = seconds / sum(spans), 0.0, []
    for i, span in enumerate(spans):
        end = seconds if i == len(spans) - 1 else round(edge + span * scale, 1)
        windows.append([edge, end])
        edge = end
    return seconds, windows


def pack(plan, lim=None):
    """Group consecutive shots into segments. One segment is one video generation."""
    lim = dict(DEFAULTS, **(lim or {}))

    def fits(shots):
        seconds, windows = timing(shots, lim)
        return seconds <= lim["max_seconds"] and len(video_prompt(plan, shots, seconds, windows)) <= lim["max_chars"]
    groups = []
    for s in plan["shots"]:
        last = groups[-1] if groups else None
        if last and s["continues"] and s["scene"] == last[-1]["scene"] and fits(last + [s]):
            last.append(s)
        else:
            groups.append([s])
    segments = []
    for n, shots in enumerate(groups, 1):
        if not fits(shots):
            raise ValueError(f"镜{shots[0]['shot']} 单独成段仍超出时长或提示词长度上限")
        seconds, windows = timing(shots, lim)
        before = groups[n - 2][-1] if n > 1 else None
        segments.append(dict(
            segment=n, shots=[s["shot"] for s in shots], scene=shots[0]["scene"], cast=union(shots),
            seam=bool(before and shots[0]["continues"] and before["scene"] == shots[0]["scene"]),
            seconds=seconds, windows=windows, keyframe_prompt=keyframe_prompt(plan, shots[0]),
            video_prompt=video_prompt(plan, shots, seconds, windows)))
    return segments


def check_plan(plan):
    """Raise unless the plan is self-contained and its prompts are exactly what these rules compile."""
    if not plan["style"].strip() or not all(e["look"].strip() for e in plan["cast"] + plan["scenes"]):
        raise ValueError("缺少画风或外观设定")
    problems = lint(plan)
    if problems:
        raise ValueError("镜头描述未通过自足校验：" + "；".join(problems[:5]))
    by = {s["shot"]: s for s in plan["shots"]}
    segments = plan["segments"]
    if [n for g in segments for n in g["shots"]] != list(by):
        raise ValueError("分段没有按顺序覆盖全部镜头")
    for i, g in enumerate(segments, 1):
        shots = [by[n] for n in g["shots"]]
        edges = [t for w in g["windows"] for t in w]
        ok = (g["segment"] == i and type(g["seconds"]) is int and 4 <= g["seconds"] <= 600
              and len(g["windows"]) == len(shots) and g["seconds"] >= sum(s["seconds"] for s in shots)
              and edges[0] == 0 and edges[-1] == g["seconds"] and edges[1:-1:2] == edges[2::2]
              and all(a < b for a, b in g["windows"])
              and all(s["scene"] == g["scene"] for s in shots) and g["cast"] == union(shots)
              and g["video_prompt"] == video_prompt(plan, shots, g["seconds"], g["windows"])
              and g["keyframe_prompt"] == keyframe_prompt(plan, shots[0]))
        if not ok:
            raise ValueError(f"第{i}段与设定表或镜头不一致")
