from contextlib import closing
from pathlib import Path
import json, shutil, sqlite3, time, uuid
from review_summary import format_review

root = Path(__file__).resolve().parent
src = root / 'review-tests' / 'c2a04def'
out = root / 'output'
key = 'summary-check-' + uuid.uuid4().hex[:12]
folder = out / key
folder.mkdir()
card = json.loads((src / 'card.json').read_text(encoding='utf-8-sig'))
card['project'] = key
shutil.copyfile(src / 'video.mp4', folder / 'video.mp4')
with closing(sqlite3.connect(out / 'queue.sqlite', timeout=30)) as db:
    with db:
        db.execute("insert into jobs(id,card,stage) values(?,?,'review')",
                   (key,json.dumps(card,ensure_ascii=False)))
    print(key, flush=True)
    for _ in range(450):
        stage, error = db.execute('select stage,error from jobs where id=?',(key,)).fetchone()
        if stage == 'done':
            report = json.loads((folder/'review.json').read_text(encoding='utf-8-sig'))
            summary = (folder/'review_summary.txt').read_text(encoding='utf-8-sig').strip()
            cost = report['review']['vertex_cost']
            if (summary != format_review(report) or report['card'] != card
                    or cost['estimated_usd'] is None or not cost['usage']['totalTokenCount']):
                raise RuntimeError('摘要、用量或金额校验失败')
            print(summary, flush=True)
            print(folder/'review_summary.txt')
            break
        if stage != 'review':
            raise RuntimeError(error)
        time.sleep(2)
    else:
        raise TimeoutError('任务仍在队列，请勿重复提交')
