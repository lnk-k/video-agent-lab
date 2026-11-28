"""Offline replay benchmark measuring context pruning & tool-cache savings on real historical runs."""
import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from video_agent.context_pruning import cached_tool_stub, prune_messages, tool_cache_key
from video_agent.tool_payloads import serialize_tool_result


def _chars(messages):
    return sum(len(json.dumps(m, ensure_ascii=False, separators=(",", ":"))) for m in messages)


def replay_run(run_row, events):
    """Replay historical events through baseline vs pruned+cached message construction."""
    base_msgs = [
        {"role": "system", "content": "SYSTEM"},
        {"role": "user", "content": run_row["request_json"]},
    ]
    opt_msgs = [dict(m) for m in base_msgs]

    base_total_chars = 0
    opt_total_chars = 0
    rounds = 0
    tool_count = 0
    cache_hits = 0
    tool_cache = {}
    pending_tool_ids = []

    for ev in events:
        if "base_context" in ev:
            msg = {"role": "user", "content": json.dumps(ev["base_context"], ensure_ascii=False)}
            base_msgs.append(msg)
            opt_msgs.append(dict(msg))
        elif "model_output" in ev:
            rounds += 1
            base_total_chars += _chars(base_msgs)
            opt_total_chars += _chars(prune_messages(opt_msgs, keep_recent_tool_rounds=1))
            out = ev["model_output"]
            base_msgs.append(out)
            opt_msgs.append(out)
            pending_tool_ids = [t.get("id", f"tc-{rounds}-{i}") for i, t in enumerate(out.get("tool_calls") or [])]
        elif "tool" in ev:
            tool_count += 1
            tc_id = pending_tool_ids.pop(0) if pending_tool_ids else f"tc-extra-{tool_count}"
            name = ev["tool"]
            args = ev.get("arguments")
            raw_res = ev.get("result")
            serialized = serialize_tool_result(name, raw_res)
            base_msgs.append({"role": "tool", "tool_call_id": tc_id, "content": serialized})

            ckey = tool_cache_key(name, args)
            if ckey is not None and ckey in tool_cache:
                cache_hits += 1
                stub = cached_tool_stub(name, tool_cache[ckey])
                opt_content = json.dumps(stub, ensure_ascii=False, separators=(",", ":"))
            else:
                if ckey is not None:
                    tool_cache[ckey] = raw_res
                opt_content = serialized
            opt_msgs.append({"role": "tool", "tool_call_id": tc_id, "content": opt_content})

    saved_chars = base_total_chars - opt_total_chars
    reduction_pct = (saved_chars / base_total_chars * 100.0) if base_total_chars else 0.0
    return {
        "run_id": run_row["id"],
        "status": run_row["status"],
        "rounds": rounds,
        "tool_calls": tool_count,
        "cache_hits": cache_hits,
        "baseline_cumulative_chars": base_total_chars,
        "optimized_cumulative_chars": opt_total_chars,
        "saved_chars": saved_chars,
        "reduction_pct": round(reduction_pct, 2),
    }


def main():
    parser = argparse.ArgumentParser(description="重放历史真实 Agent 轨迹，量化上下文裁剪与缓存收益")
    parser.add_argument("--db", type=Path, default=Path("data/app.sqlite3"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise ValueError("输出目录已存在，请指定新目录保留历史")

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    runs = conn.execute("SELECT * FROM agent_runs ORDER BY created_at").fetchall()
    rows = []
    for run_row in runs:
        events = [
            json.loads(r[0])
            for r in conn.execute("SELECT event_json FROM agent_events WHERE run_id=? ORDER BY ordinal", (run_row["id"],))
        ]
        summary = replay_run(dict(run_row), events)
        if summary["rounds"] >= 2 and summary["tool_calls"] >= 2:
            rows.append(summary)

    total_base = sum(r["baseline_cumulative_chars"] for r in rows)
    total_opt = sum(r["optimized_cumulative_chars"] for r in rows)
    total_saved = total_base - total_opt
    total_pct = (total_saved / total_base * 100.0) if total_base else 0.0
    total_cache_hits = sum(r["cache_hits"] for r in rows)

    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_db": str(args.db),
        "replayed_runs": len(rows),
        "total_baseline_cumulative_chars": total_base,
        "total_optimized_cumulative_chars": total_opt,
        "total_saved_chars": total_saved,
        "overall_reduction_pct": round(total_pct, 2),
        "total_cache_hits": total_cache_hits,
        "runs": rows,
    }
    args.output.mkdir(parents=True)
    (args.output / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))

    md = [
        "# Agent 上下文裁剪与工具缓存离线重放报告",
        "",
        f"数据来源：`{args.db}` 中全部多轮（rounds ≥ 2，tool_calls ≥ 2）真实历史运行记录，共 **{len(rows)}** 条轨迹。",
        "",
        f"- 累计输入上下文体积（基线）：**{total_base:,}** 字符",
        f"- 累计输入上下文体积（裁剪+缓存）：**{total_opt:,}** 字符",
        f"- 总体累计上下文压缩：**-{total_saved:,} 字符（-{total_pct:.2f}%）**",
        f"- 拦截重复只读工具调用：**{total_cache_hits}** 次",
        "",
        "说明：本报告为基于历史真实轨迹的离线确定性重放（零额外 API 费用），用于衡量多轮对话中发送给模型的累计提示词体积降幅；不代替新模型在线生成质量评测。",
        "",
        "| Run ID | 状态 | 轮次 | 工具调用 | 缓存命中 | 基线累计字符 | 优化后累计字符 | 降幅 |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        md.append(
            f"| `{r['run_id'][:10]}` | {r['status']} | {r['rounds']} | {r['tool_calls']} | "
            f"{r['cache_hits']} | {r['baseline_cumulative_chars']:,} | "
            f"{r['optimized_cumulative_chars']:,} | -{r['reduction_pct']:.2f}% |"
        )
    (args.output / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "runs"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
