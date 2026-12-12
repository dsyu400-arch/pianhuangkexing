import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import chapter_exchange as e

times=json.dumps(dict(shots=[dict(shot=1,seconds=1.25)]))
beat=json.dumps(dict(approved=True,reason="节奏通过"))

def final(visual,cast=(),look="短发女性，深色工装外套"):
    return json.dumps(dict(style="写实电影感",cast=[dict(name=n,kind="人物",look=look) for n in cast],
        scenes=[dict(name="门口",look="夜，走廊尽头的一扇木门")],
        shots=[dict(shot=1,scene="门口",cast=list(cast),continues=False,opening="固定机位，"+"".join(cast)+"面前是一扇关着的门。",visual=visual,cut="门开时切出")]),ensure_ascii=False)
delivery=final("固定机位，门打开。")

class Exchange(unittest.TestCase):
 def test_repair_resume(self):
    text="门开了。\r\n\r\n他没回头。"
    ex=json.dumps(dict(observation="门",uncertainty="未知",decision="停留",quote="门开了。"),ensure_ascii=False)
    shot=dict(layer="一",direction="固定",check="门",end_line=3)
    responses=[ex,json.dumps(dict(shots=[shot])),json.dumps(dict(fixes=[dict(shot=1,replacement=shot)]))]
    audits=[ex,json.dumps(dict(approved=False,issues=[dict(shot=1,reason="须复核")])),json.dumps(dict(approved=True,issues=[]))]
    with tempfile.TemporaryDirectory() as d,patch.object(e.readers,"opus",side_effect=responses+[times]) as a,patch.object(e.readers,"carbon",return_value=ex) as b,patch.object(e.readers,"fable",side_effect=[audits[1],json.dumps(dict(decision="return",reason="叙事",edits=[])),audits[2],beat,delivery]) as f:
        for _ in range(2):
            cards=e.pipeline(text,{e.A:"A",e.B:"B"},Path(d))
            self.assertEqual(cards[0]["script"],text)
        self.assertEqual((a.call_count,b.call_count,f.call_count),(4,1,5))
 def test_missing_lines(self):
    with self.assertRaises(ValueError):e.make_plan("甲\n乙",[dict(layer="一",direction="固定",check="甲",end_line=1)])
 def test_fable_edits_only_direction(self):
    text="门开了。"
    ex=json.dumps(dict(observation="门",uncertainty="未知",decision="停留",quote=text))
    shot=dict(layer="一",direction="全暗",check="门可见",end_line=1)
    audit=json.dumps(dict(approved=False,issues=[dict(shot=1,reason="看不见")]))
    edit=json.dumps(dict(decision="release",reason="保持可见",edits=[dict(shot=1,direction="保留底光")]))
    with tempfile.TemporaryDirectory() as d,patch.object(e.readers,"opus",side_effect=[ex,json.dumps(dict(shots=[shot])),times]),patch.object(e.readers,"carbon",return_value=ex),patch.object(e.readers,"fable",side_effect=[audit,edit,beat,delivery]):
        card=e.pipeline(text,{e.A:"A",e.B:"B"},Path(d))[0]
        self.assertEqual(card["seconds"],1.25)
        segment=e.load(Path(d)/"handoff.json")["segments"][0]
        self.assertEqual((segment["shots"],segment["seconds"]),([1],4))
        self.assertTrue(segment["video_prompt"].endswith("画面中：没有人物，空镜。固定机位，门打开。"))
        self.assertEqual(e.load(Path(d)/"edit-plan.json")["shots"][0]["edit_prompt"],"1.25秒，固定机位，门打开。")
        self.assertEqual((card["script"],card["check"],card["layer"],card["direction"]),(text,"门可见","一","保留底光"))
 def run_final(self,drafts,bible=None):
    text="门开了。"
    ex=json.dumps(dict(observation="门",uncertainty="未知",decision="停留",quote=text))
    shot=dict(layer="一",direction="固定",check="门可见",end_line=1)
    audit=json.dumps(dict(approved=True,issues=[]))
    with tempfile.TemporaryDirectory() as d,patch.object(e.readers,"opus",side_effect=[ex,json.dumps(dict(shots=[shot])),times]),patch.object(e.readers,"carbon",return_value=ex),patch.object(e.readers,"fable",side_effect=[audit,beat,*drafts]) as f:
        e.pipeline(text,{e.A:"A",e.B:"B"},Path(d),bible=bible)
        return e.load(Path(d)/"handoff.json"),f.call_args_list[-1].args[0]
 def test_missing_subject_goes_back_once(self):
    plan,ask=self.run_final([final("短促硬切，拍侧身。",["余男"]),final("余男侧身，肩背转向门。",["余男"])])
    self.assertIn("镜1 visual 没有写出出镜者“余男”",ask)
    self.assertIn("画面中：余男。余男侧身，肩背转向门。",plan["segments"][0]["video_prompt"])
    with self.assertRaises(ValueError):
        self.run_final([final("膝部特写，节奏和上一镜一致。",["余男"])]*2)
 def test_locked_look_wins(self):
    bible=dict(style="水墨动画",cast=[dict(name="余男",kind="人物",look="长发，红色风衣")],scenes=[])
    plan,_=self.run_final([final("余男推开门。",["余男"])],bible)
    self.assertEqual((plan["style"],plan["cast"][0]["look"]),("水墨动画","长发，红色风衣"))
    self.assertIn("- 余男（参考图 {{ref:余男}}）：长发，红色风衣",plan["segments"][0]["keyframe_prompt"])
if __name__=="__main__":unittest.main()

