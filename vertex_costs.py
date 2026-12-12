"""Summarize recorded review calls, excluding demo data."""
import json
from pathlib import Path
root = Path(__file__).resolve().parent
folders = [root / "output", root / "review-tests"]
calls = [json.loads(p.read_text(encoding="utf-8")) for f in folders for p in f.glob("*/vertex-usage-*.json")]
legacy = sum("vertex_cost" not in json.loads(p.read_text(encoding="utf-8"))["review"] for f in folders for p in f.glob("*/review.json"))
priced = [r["estimated_usd"] for r in calls if r["estimated_usd"] is not None]
print(f"已计价调用 {len(priced)} 次；已记录的预估费用合计 USD {sum(priced):.9f}")
print(f"未能计价的调用记录 {len(calls)-len(priced)} 条；缺少历史用量的品鉴报告 {legacy} 份（以上均未计入金额）")
