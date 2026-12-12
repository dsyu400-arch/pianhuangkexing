from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib,json,unittest
from chapter_watch import process
class TestInbox(unittest.TestCase):
 def test_resume_and_dedup(self):
  with TemporaryDirectory() as tmp:
   r=Path(tmp); raw=b'one'; h=hashlib.sha256(raw).hexdigest()
   out=r/'chapter-plans'/h[:16]/'handoff.json'
   steps=[]
   def run(root,script,args,log):
    steps.append(script)
    if script=='chapter_exchange.py':
     out.parent.mkdir(parents=True);out.write_text('{}')
   for i in range(2):process(r,r/'chapter.txt',raw,run)
   self.assertEqual(steps,['reader_probe.py','chapter_exchange.py','workflow.py'])
   self.assertEqual(json.loads((r/'chapter-jobs'/h/'status.json').read_text())['stage'],'queued')
if __name__=='__main__':unittest.main()
