"""The 即梦 adapter must never pay twice: check what it submits, and what it only observes."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import dreamina_adapter as a

SETTINGS = dict(video_model="seedance_2.5", video_resolution="720p", image_model="gemini_3_image_pro",
                image_resolution="2K", ratio="9:16", video_credits_per_second=20, image_credit_ceiling=30)
DONE = (0, {"data": {"state": "succeeded", "resources": [{"resourceId": "video-1", "state": "succeeded"}]}})


class Adapter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "config.json").write_text(json.dumps({"dreamina": SETTINGS}), encoding="utf-8")
        for name in ("sheet.png", "key.png"):
            (self.root / name).write_bytes(name.encode())
        self.job = dict(id="plan-x-g01-v01", kind="video", role=None, novel="样章", title="plan-x-g01-v01", seconds=12,
                        prompt="- 余男（参考图 {{ref:余男}}）：短发\n以 {{ref:首帧}} 作为视频的第一帧，从这一画面开始。\n余男侧身。",
                        refs=[dict(name="余男", role="cast", path=str(self.root / "sheet.png"))],
                        first_frame=str(self.root / "key.png"), state=str(self.root / "pending.json"))
        (self.root / "job.json").write_text(json.dumps(self.job, ensure_ascii=False), encoding="utf-8")
        self.out = self.root / "render.partial.mp4"
        self.calls, self.replies = [], {}
        for target, value in (("ROOT", self.root), ("cli", self.cli)):
            patcher = patch.object(a, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def cli(self, *args, timeout=120):
        self.calls.append(args)
        if args[:2] == ("resource", "upload"):
            return 0, {"data": {"resourceId": "up-" + Path(args[args.index("--file") + 1]).stem}}
        if args[:2] == ("resource", "download"):
            Path(args[args.index("--output") + 1]).write_bytes(b"video")
            return 0, {}
        return self.replies.get(args[:2], [(0, {})]).pop(0)

    def run_adapter(self):
        self.calls.clear()
        try:
            a.main([str(self.root / "job.json"), str(self.out)])
        except a.Stop as stop:
            return stop
        return None

    def sent(self, *prefix):
        return [call for call in self.calls if call[:len(prefix)] == prefix]

    def test_modes_follow_the_material(self):
        handles = {"余男": "h-sheet", a.continuity.FIRST_FRAME: "h-key"}
        args, _ = a.command(self.job, SETTINGS, "p", handles, "s")
        self.assertEqual(args[args.index("--mode") + 1], "m2v")
        self.assertEqual([args[i + 1] for i, x in enumerate(args) if x == "--ref"], ["res:h-key", "res:h-sheet"])
        self.assertIn("余男（参考图 {{res:h-sheet}}）", args[args.index("--prompt") + 1])
        self.assertEqual(args[args.index("--credit-ceiling") + 1], "240")
        bare = dict(self.job, refs=[], prompt=self.job["prompt"] + "\n字面的 {{花括号}}")
        args, _ = a.command(bare, SETTINGS, "p", {a.continuity.FIRST_FRAME: "h-key"}, "s")
        self.assertEqual(args[args.index("--mode") + 1], "first_last_frame")
        self.assertEqual(args[args.index("--prompt") + 1], "- 余男：短发\n余男侧身。\n字面的 \\{{花括号}}")
        args, _ = a.command(dict(bare, first_frame=None), SETTINGS, "p", {}, "s", node="node_1")
        self.assertEqual((args[1], args[args.index("--mode") + 1], args[args.index("--node-id") + 1]),
                         ("edit", "t2v", "node_1"))

    def test_first_frame_can_use_its_own_model(self):
        (self.root / "config.json").write_text(json.dumps({"dreamina": dict(
            SETTINGS, keyframe_model="jm_image_model_gg_bp_21", keyframe_resolution="1K")}), encoding="utf-8")
        frame, sheet = a.settings("keyframe"), a.settings("ref")
        self.assertEqual((frame["image_model"], frame["image_resolution"], frame["image_credit_ceiling"]),
                         ("jm_image_model_gg_bp_21", "1K", 30))
        self.assertEqual((sheet["image_model"], sheet["image_resolution"]), ("gemini_3_image_pro", "2K"))

    def test_credit_ceiling_stop_reuses_the_saved_node(self):
        self.replies[("node", "create")] = [(10, {"error": {"code": 40018, "message": "approval"},
                                                  "creditConfirmation": {"minimumCreditCeiling": 300},
                                                  "partialData": {"items": [{"nodeId": "node_a", "submitId": "kept"}]}})]
        stop = self.run_adapter()
        self.assertEqual(stop.code, 10)
        self.assertIn("300", str(stop))
        self.assertFalse(Path(self.job["state"]).exists())
        self.assertEqual(len(self.sent("resource", "upload")), 2)
        self.replies[("operation", "wait")] = [DONE]
        self.assertIsNone(self.run_adapter())
        [edit] = self.sent("node", "edit")
        self.assertEqual((edit[edit.index("--node-id") + 1], edit[edit.index("--submit-id") + 1]), ("node_a", "kept"))
        self.assertEqual((self.sent("node", "create"), self.sent("resource", "upload")), ([], []))
        self.assertEqual(self.out.read_bytes(), b"video")
        self.assertEqual(sorted(p.name for p in self.root.glob("*.json")), ["config.json", "job.json"])

    def test_resume_observes_and_never_submits_again(self):
        self.replies[("node", "create")] = [(20, {"error": {"code": 50000, "message": "wait budget expired"}})]
        self.replies[("operation", "wait")] = [(20, {"error": {"code": 50000, "message": "still running"}}), DONE]
        self.assertEqual(self.run_adapter().code, 20)
        submit = json.loads(Path(self.job["state"]).read_text(encoding="utf-8"))["submit"]
        self.assertIsNone(self.run_adapter())
        self.assertEqual([call[:2] for call in self.calls], [("operation", "wait"), ("resource", "download")])
        self.assertEqual(self.calls[0][2], submit)
        self.assertFalse(Path(self.job["state"]).exists())

    def test_unknown_submission_waits_for_a_person(self):
        self.replies[("node", "create")] = [(1, {"error": {"code": 50000, "message": "transport"}})]
        self.replies[("operation", "wait")] = [(20, {"error": {"code": 40012, "message": "no record"}})]
        self.assertEqual(self.run_adapter().code, 10)
        self.assertTrue(Path(self.job["state"]).exists())

    def test_failed_generation_frees_the_job_for_a_new_draw(self):
        self.replies[("operation", "wait")] = [(0, {"data": {"state": "failed", "resources": [
            {"resourceId": "x", "state": "failed", "message": "moderation", "serviceCode": 2038}]}})]
        stop = self.run_adapter()
        self.assertEqual(stop.code, 1)
        self.assertIn("moderation", str(stop))
        self.assertFalse(Path(self.job["state"]).exists())


if __name__ == "__main__":
    unittest.main()
