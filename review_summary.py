"""Display the newest formal review in three lines, or pass a review.json path."""
import json
import sys
from pathlib import Path


def format_review(report):
    r = report["review"]
    cost = r.get("vertex_cost") or {}
    usage = cost.get("usage") or {}
    tokens = usage.get("totalTokenCount")
    amount = cost.get("estimated_usd")
    token_text = f"{tokens:,} Token" if isinstance(tokens, int) else "Token 未记录"
    price = f"预估 {amount:.6f} 美元" if amount is not None else "美元金额未知"
    return f"1. 分数：{r['total']}/100\n2. 评论：{r['comment']}\n3. 费用：{token_text}，{price}"


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    path = Path(sys.argv[1]) if len(sys.argv)>1 else max(
        (p for name in ("output","review-tests") for p in (root/name).glob("*/review.json")),
        key=lambda p:p.stat().st_mtime_ns, default=None)
    if path is None:
        sys.exit("还没有正式报告")
    print(format_review(json.loads(path.read_text(encoding="utf-8-sig"))))
