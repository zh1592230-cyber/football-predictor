#!/usr/bin/env python3
"""
推送通道 (v0.9.7+)
当前支持：本地文件推送 + 控制台 + 预留 Telegram / 飞书 / 钉钉接口
"""

import json
import os
from typing import Any, Dict, Optional

from src.runtime_config import FEISHU_WEBHOOK_ENV, TELEGRAM_BOT_TOKEN_ENV, TELEGRAM_CHAT_ID_ENV
from src.utils import ensure_dir, get_data_dir


class ReportPusher:
    def __init__(self, config: Optional[Dict] = None):
        self.config = config or {}
        self.enabled = self.config.get("enabled", False)
        self.channels = self.config.get("channels", ["local"])

    def format_summary(self, report: Dict) -> str:
        """研究用概率摘要。只列出 1X2，不标出单一选项。"""
        versions = report.get("versions") if isinstance(report.get("versions"), dict) else {}
        git_sha = report.get("git_commit") or versions.get("git_commit")
        header = (
            f"模型: {report.get('model_version')} | 流水线: {report.get('pipeline_version', 'n/a')}"
        )
        if git_sha:
            header += f" | git: {git_sha}"
        lines = [
            f"竞彩赛前概率 {report.get('date')}",
            header,
            f"共 {report.get('predictions_count', 0)} 场概率",
            "概率尚未校准，大约 200 场向前样本之前只供回看。",
            "",
        ]
        empty = report.get("empty_reason")
        if empty:
            lines.append(str(empty).strip())
            lines.append("")
        for item in report.get("predictions", [])[:8]:
            outcomes = item.get("prediction", {}).get("outcomes", {})
            coverage = item.get("data_coverage") or {}
            provenance = item.get("provenance") or {}
            lines.append(
                f"• {item.get('match')} ({item.get('competition')}) "
                f"主{outcomes.get('home', 0):.0%} 平{outcomes.get('draw', 0):.0%} 客{outcomes.get('away', 0):.0%}"
            )
            lines.append(
                "  数据: "
                f"赔率{'有' if coverage.get('odds_present') else '无'} "
                f"战绩{'有' if coverage.get('form_present') else '无'} "
                f"历史{'有' if coverage.get('history_present') else '无'}"
            )
            if provenance.get("odds_label"):
                lines.append(f"  赔率类型: {provenance.get('odds_label')}")
            adjustment = item.get("lambda_adjustment")
            if isinstance(adjustment, dict):
                applied = adjustment.get("applied_delta") or {}
                lines.append(
                    "  λ调整: "
                    f"主{applied.get('home')} 客{applied.get('away')} "
                    f"出处 {adjustment.get('source')} {adjustment.get('captured_at')}"
                )
        insufficient = report.get("insufficient_data") or report.get("skipped_fixtures") or []
        if insufficient:
            lines.append("")
            lines.append("数据不足，不输出概率:")
            for skipped in insufficient[:8]:
                lines.append(f"• {skipped.get('match')}: {skipped.get('reason')}")
        lines.append("")
        lines.append(f"生成于 {report.get('generated_at', '')}")
        return "\n".join(lines)

    def push_local(self, report: Dict) -> str:
        """写入本地推送文件（模拟推送成功）"""
        text = self.format_summary(report)
        out_dir = ensure_dir(get_data_dir("reports"))
        path = out_dir / f"push_{report.get('date')}.txt"
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"[Pusher] 本地推送已写入: {path}")
        return path

    def push_console(self, report: Dict) -> None:
        print("\n========== 推送内容 ==========")
        print(self.format_summary(report))
        print("==============================\n")

    def push_telegram(self, report: Dict, bot_token: str = None, chat_id: str = None) -> bool:
        """Remote Telegram delivery is not enabled in this build."""
        token = os.environ.get(TELEGRAM_BOT_TOKEN_ENV, "") if bot_token is None else bot_token
        chat = os.environ.get(TELEGRAM_CHAT_ID_ENV, "") if chat_id is None else chat_id
        if not token or not chat:
            print(
                f"[Pusher] Telegram skipped: {TELEGRAM_BOT_TOKEN_ENV} or "
                f"{TELEGRAM_CHAT_ID_ENV} is unset"
            )
        else:
            print("[Pusher] Telegram delivery is not implemented; skipped")
        return False

    def push_feishu(self, report: Dict, webhook: str = None) -> bool:
        """Remote Feishu delivery is not enabled in this build."""
        hook = os.environ.get(FEISHU_WEBHOOK_ENV, "") if webhook is None else webhook
        if not hook:
            print(f"[Pusher] Feishu skipped: {FEISHU_WEBHOOK_ENV} is unset")
        else:
            print("[Pusher] Feishu delivery is not implemented; skipped")
        return False

    def push(self, report: Dict) -> Dict[str, Any]:
        results = {"local": None, "console": False, "telegram": False, "feishu": False}
        if "local" in self.channels or not self.channels:
            results["local"] = self.push_local(report)
        if "console" in self.channels:
            self.push_console(report)
            results["console"] = True
        if self.enabled:
            if "telegram" in self.channels:
                results["telegram"] = self.push_telegram(report)
            if "feishu" in self.channels:
                results["feishu"] = self.push_feishu(report)
        return results


if __name__ == "__main__":
    report_path = get_data_dir("reports", "report_2026-12-03.json")
    if report_path.is_file():
        with report_path.open(encoding="utf-8") as handle:
            report = json.load(handle)
        pusher = ReportPusher({"enabled": False, "channels": ["local", "console"]})
        pusher.push(report)
    else:
        print("无报告可写入本地副本")
