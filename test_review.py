"""Verify the Vertex request and report using a simulated network response."""
import base64
import io
import json
import shutil
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
import workflow as w

class ReviewTest(unittest.TestCase):
    def test_wire_format(self):
        fixture = w.ROOT / "review-tests" / "c2a04def"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            shutil.copy(fixture / "video.mp4", folder)
            card = json.loads((fixture / "card.json").read_text(encoding="utf-8-sig"))
            def respond(req, timeout):
                parts = json.loads(req.data)["contents"][0]["parts"]
                self.assertIn(card["script"], parts[0]["text"])
                self.assertEqual(base64.b64decode(parts[1]["inlineData"]["data"]),
                                 (folder / "video.mp4").read_bytes())
                result = dict(verdict=w.VERDICTS[0], comment="simulated", scores=w.LIMITS,
                              evidence=[dict(start=0,end=1,note="test")])
                return io.BytesIO(json.dumps({"usageMetadata":{"promptTokenCount":1000,"cachedContentTokenCount":100,"candidatesTokenCount":100,"thoughtsTokenCount":50},"candidates":[{"content":{"parts":[
                    {"text":json.dumps(result)}]}}]}).encode())
            with patch.object(w,"CFG",{"vertex_project":"test"},create=True), patch.object(
                w,"DEMO",False,create=True), patch.object(w,"access_token",return_value="test"), patch.object(
                w.urllib.request,"urlopen",side_effect=respond):
                w.review(folder, card)
            report = json.loads((folder / "review.json").read_text(encoding="utf-8"))
            self.assertEqual(report["review"]["total"],100)
            self.assertAlmostEqual(report["review"]["vertex_cost"]["estimated_usd"],0.004965)
            self.assertEqual(len(list(folder.glob("vertex-usage-*.json"))),1)
            self.assertEqual(report["card"],card)

    def test_segment_with_wrong_face_is_redrawn_within_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            folder = home / "plan-x-g01-v01"
            folder.mkdir()
            shutil.copy(w.ROOT / "review-tests" / "c2a04def" / "video.mp4", folder)
            sheet = home / "sheet.png"
            w.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=1",
                   "-frames:v", "1", "-update", "1", str(sheet)])
            card = dict(kind="video", project="plan-x", segment=1, version=1, seconds=1.5,
                        refs=[dict(name="余男", role="cast", path=str(sheet))], first_frame=str(sheet), next_frame=None,
                        scene=dict(name="坡下", look="夜"), cast=[dict(name="余男", look="短发")],
                        shots=[dict(shot=7, window=[0, 1.5], cast=["余男"], script="侧身。", visual="余男侧身。", check="侧身")])
            row = dict(id=folder.name, deps='["plan-x-g01-key"]')
            def respond(req, timeout):
                parts = json.loads(req.data)["contents"][0]["parts"]
                self.assertIn("视频之后的图片依次是：余男、首帧。", parts[0]["text"])
                self.assertEqual([p["inlineData"]["mimeType"] for p in parts[1:]], ["video/mp4", "image/jpeg", "image/jpeg"])
                fine = dict(ok=True, note="一致")
                result = dict(verdict=w.VERDICTS[0], comment="动作对，人换了", scores=w.LIMITS,
                              evidence=[dict(start=0, end=1, note="侧身")], opening=fine, seam=fine,
                              shots=[dict(shot=7, start=0, end=1.4, usable=True, note="")],
                              identity=dict(ok=False, note="脸与参考图不是同一人"))
                return io.BytesIO(json.dumps({"candidates":[{"content":{"parts":[{"text":json.dumps(result)}]}}]}).encode())
            with patch.object(w,"CFG",{"vertex_project":"test"},create=True), patch.object(
                w,"DEMO",False,create=True), patch.object(w,"HOME",home,create=True), patch.object(
                w,"access_token",return_value="test"), patch.object(w.urllib.request,"urlopen",side_effect=respond):
                w.init_db()
                w.review(folder, card)
                with closing(w.db()) as c, c:
                    c.execute("INSERT INTO jobs(id,card,kind,stage) VALUES(?,?,'video','done')", (folder.name, json.dumps(card)))
                    c.execute("INSERT INTO budgets(shot,cap,used) VALUES('plan-x-g01',2,2)")
                    w.follow_up(c, row, card)
                    self.assertEqual(c.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)
                    c.execute("UPDATE budgets SET used=1")
                    w.follow_up(c, row, card)
                    again = c.execute("SELECT kind,stage,deps,card FROM jobs WHERE id='plan-x-g01-v02'").fetchone()
                    self.assertEqual(tuple(again[:3]), ("video", "generate", row["deps"]))
                    self.assertEqual(json.loads(again["card"])["version"], 2)
            pick = json.loads((home / "plan-x-picks.json").read_text(encoding="utf-8"))["segments"][0]
            self.assertEqual((pick["job"], pick["redraw"], pick["shots"][0]["end"]), (folder.name, True, 1.4))

if __name__ == "__main__":
    unittest.main()

