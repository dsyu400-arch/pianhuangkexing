"""Queue behavior for reviewed plans: lanes, dependency order, and draws that are not charged twice."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
import continuity
import workflow as w

ROOT = Path(__file__).resolve().parent
FAKE = '''import json, subprocess, sys
from pathlib import Path
job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
mode, state = sys.argv[3], Path(job["state"])
if mode == "hold":
    sys.stderr.write("needs approval")
    sys.exit(10)
if not state.exists():
    state.write_text("{}")
    sys.exit(1)
subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24",
                "-t", str(job["seconds"]), "-c:v", "libx264", sys.argv[2]], check=True)
'''


def sample_plan():
    def shot(n, scene, cast, continues, text):
        who = "和".join(cast)
        return dict(shot=n, script=text, check="可见", seconds=1.5, scene=scene, cast=cast, continues=continues,
                    opening=f"中景，{who}在画面中央。" if cast else "空镜，一条夜路。",
                    visual=f"{who}向前走了一步。" if cast else "夜路上的雾气缓缓流动。")
    plan = dict(format=2, approved=True, released_by="claude-fable-5.2", rhythm_review=dict(approved=True),
                novel="样章", style="写实电影感",
                cast=[dict(name="余男", kind="人物", look="短发女性"), dict(name="纸人", kind="道具", look="白纸小人")],
                scenes=[dict(name="坡下", look="夜，土坡下的碎石路"), dict(name="车内", look="夜，驾驶室")],
                shots=[shot(1, "坡下", [], False, "坡下。\n"), shot(2, "坡下", ["余男", "纸人"], True, "纸人立了起来。\n"),
                       shot(3, "车内", ["余男"], False, "她握住方向盘。")])
    plan["source_sha256"] = hashlib.sha256("".join(s["script"] for s in plan["shots"]).encode()).hexdigest()
    plan["segments"] = [dict(g, draw_assessment=dict(level="简单"), max_draws=2) for g in continuity.pack(plan)]
    return plan


def workspace(tmp, **config):
    for name in ("workflow.py", "continuity.py", "porter.py", "reader_probe.py"):
        shutil.copy(ROOT / name, tmp)
    (tmp / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return lambda *args: subprocess.run([sys.executable, str(tmp / "workflow.py"), *args], cwd=tmp, check=True,
                                        capture_output=True, env=dict(os.environ, PYTHONIOENCODING="utf-8"))


def rows(database, query):
    with closing(sqlite3.connect(database)) as db:
        return db.execute(query).fetchall()


class Queue(unittest.TestCase):
    def test_claim_respects_lanes_and_dependencies(self):
        def job(key, kind="video", stage="generate", deps=()):
            return dict(id=key, kind=kind, stage=stage, deps=json.dumps(list(deps)))
        queued = [job("ref", "ref"), job("key", "keyframe", deps=["ref"]),
                  *(job(f"v{i}", deps=["old-key"]) for i in range(5)), job("check", "keyframe", "review")]
        limits = dict(image=4, video=3, review=2)
        first = w.claim(queued, {"old-key"}, {}, limits)
        self.assertEqual([r["id"] for r in first], ["ref", "v0", "v1", "v2", "check"])
        later = w.claim(queued[1:], {"old-key", "ref"}, {"v0": "video", "v1": "video", "check": "review"}, limits)
        self.assertEqual([r["id"] for r in later], ["key", "v2"])

    def test_plan_runs_offline_in_dependency_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            cli = workspace(tmp)
            (tmp / "handoff.json").write_text(json.dumps(sample_plan(), ensure_ascii=False), encoding="utf-8")
            cli("--demo", "accept-plan", "handoff.json")
            cli("--demo", "accept-plan", "handoff.json")
            cli("--demo", "run")
            home = tmp / "demo-output"
            jobs = rows(home / "queue.sqlite", "select id,kind,stage,deps from jobs")
            self.assertEqual(sorted(kind for _, kind, _, _ in jobs), ["keyframe"] * 2 + ["ref"] * 4 + ["video"] * 2)
            self.assertEqual({stage for _, _, stage, _ in jobs}, {"done"})
            made = {key: next((home / key).glob("image.png" if kind != "video" else "video.mp4")).stat().st_mtime_ns
                    for key, kind, _, _ in jobs}
            for key, _, _, deps in jobs:
                self.assertTrue(all(made[dep] < made[key] for dep in json.loads(deps)), key)
            self.assertEqual(sorted(p.stem for p in (home / "bible" / "样章" / "refs").glob("*.png")),
                             ["余男", "坡下", "纸人", "车内"])
            picks = json.loads(next(home.glob("plan-*-picks.json")).read_text(encoding="utf-8"))["segments"]
            self.assertEqual([p["segment"] for p in picks], [1, 2])
            sheet = home / "bible" / "样章" / "refs" / "余男.png"
            sheet.unlink()
            cli("--demo", "accept-plan", "handoff.json")
            self.assertEqual(rows(home / "queue.sqlite", "select count(*) from jobs where stage='generate'"), [(1,)])
            cli("--demo", "run")
            self.assertTrue(sheet.exists())

    def test_changed_look_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            cli = workspace(tmp)
            plan = sample_plan()
            (tmp / "one.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            cli("--demo", "accept-plan", "one.json")
            plan["cast"][0]["look"] = "长发女性"
            plan["segments"] = [dict(g, draw_assessment={}, max_draws=2) for g in continuity.pack(plan)]
            (tmp / "two.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(subprocess.CalledProcessError) as failed:
                cli("--demo", "accept-plan", "two.json")
            self.assertIn("设定表冲突", failed.exception.stderr.decode("utf-8", "replace"))

    def test_hold_refunds_and_resume_is_not_a_new_draw(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "fake.py").write_text(FAKE, encoding="utf-8")
            (tmp / "one.txt").write_text('门开了。\n@{"seconds":1,"max_draws":2}', encoding="utf-8")
            database = tmp / "output" / "queue.sqlite"
            state = "select id,stage,tries,used,error from jobs,budgets"

            def generator(mode):
                return workspace(tmp, generator_argv=["{python}", "{root}/fake.py", "{job}", "{output}", mode])
            cli = generator("hold")
            cli("submit", "one.txt", "--annotated")
            cli("run", "--stage", "generate")
            [(_, stage, _, used, error)] = rows(database, state)
            self.assertEqual((stage, used), ("held_generate", 0))
            self.assertIn("needs approval", error)
            cli = generator("resume")
            cli("retry", "all")
            cli("run", "--stage", "generate")
            self.assertEqual(rows(database, state)[0][1:4], ("generate", 1, 1))
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("update jobs set ready=0")
            cli("run", "--stage", "generate")
            self.assertEqual(rows(database, state)[0][1:4], ("review", 0, 1))


if __name__ == "__main__":
    unittest.main()
