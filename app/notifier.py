"""Universal Webhook notifier (auto-adapts to Feishu, DingTalk, WeCom, ServerChan, Bark, or generic JSON)."""

import logging
from typing import Any, Dict, Optional
import httpx

from app.db import get_all_app_settings

logger = logging.getLogger(__name__)


def get_runtime_webhook_url(db_path: Optional[str] = None) -> str:
    saved = get_all_app_settings(db_path=db_path)
    return (saved.get("webhook_url") or "").strip()


def send_webhook_notification(
    title: str,
    body: str,
    webhook_url: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    url = (webhook_url if webhook_url is not None else get_runtime_webhook_url(db_path=db_path)).strip()
    if not url:
        return {"ok": False, "skipped": True, "message": "未配置 Webhook 通知地址"}

    full_text = f"【{title}】\n{body}"
    low = url.lower()

    try:
        with httpx.Client(timeout=12.0, follow_redirects=True) as client:
            if "feishu.cn" in low or "larksuite.com" in low:
                payload = {"msg_type": "text", "content": {"text": full_text}}
                r = client.post(url, json=payload)
            elif "oapi.dingtalk.com" in low:
                payload = {"msgtype": "text", "text": {"content": full_text}}
                r = client.post(url, json=payload)
            elif "qyapi.weixin.qq.com" in low:
                payload = {"msgtype": "text", "text": {"content": full_text}}
                r = client.post(url, json=payload)
            elif "sctapi.ftqq.com" in low:
                r = client.post(url, data={"title": title, "desp": body})
            else:
                payload = {"title": title, "content": body, "text": full_text}
                r = client.post(url, json=payload)

            r.raise_for_status()
            return {"ok": True, "status_code": r.status_code, "message": "通知发送成功"}
    except Exception as e:
        logger.warning("Webhook notification failed: %s", e)
        return {"ok": False, "message": f"通知发送失败：{e}"}
