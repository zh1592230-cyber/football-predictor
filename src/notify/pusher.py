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
        """生成简洁推送文本"""
        lines = [
            f"📊 竞彩赛前报告 {report.get('date')}",
            f"模型: {report.get('model_version')} | 流水线: {report.get('pipeline_version', 'n/a')}",
            f"共预测 {report.get('predictions_count', 0)} 场",
            "",
        ]
        for p in report.get("predictions", [])[:8]:
            out = p.get("prediction", {}).get("outcomes", {})
            best = max(out, key=out.get) if out else "?"
            conf = p.get("prediction", {}).get("confidence", "")
            stakes = p.get("stakes", "")
            lines.append(
                f"• {p.get('match')} ({p.get('competition')}) → "
                f"{best} {out.get(best, 0):.0%} [{conf}] {stakes}"
            )
            inj = p.get("injury", {})
            if inj.get("status") == "override":
                lines.append(f"  伤停: {inj.get('impact_summary', '')[:60]}...")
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
