"""在线问答开关与外部服务预留扩展接口。

职责边界说明（对应《网球社版本交接清单》第 2 节）：
- 赛事助手默认运行在本地只读查询模式，离线状态下即可完成全部办赛与问答（周启泰负责）。
- 在线助手开关（AI_ONLINE_ENABLED）与外发限制策略由配置负责人（荣欣欣）在部署配置中统一注入与管控；
  当未注入外部处理器或开关关闭时，本接口始终返回离线状态并在异常时抛出 LLMGatewayError 触发本地回退。
"""
import os

from django.conf import settings


class LLMGatewayError(Exception):
    pass


def is_online_switch_disabled():
    flag = getattr(settings, "AI_ONLINE_ENABLED", None)
    if flag is None:
        flag = os.environ.get("AI_ONLINE_ENABLED", "false")
    if isinstance(flag, bool):
        return not flag
    return str(flag).strip().lower() in {"", "0", "false", "no", "off", "disabled"}


def is_live_llm_configured():
    if is_online_switch_disabled():
        return False
    handler = getattr(settings, "AI_PUBLIC_QA_HANDLER", None)
    return callable(handler)


def call_chat_completion(messages, *, temperature=0.2, max_tokens=500):
    if not is_live_llm_configured():
        raise LLMGatewayError("在线问答未启用，使用本地查询结果")
    handler = getattr(settings, "AI_PUBLIC_QA_HANDLER", None)
    try:
        reply = handler(messages, temperature=temperature, max_tokens=max_tokens)
    except Exception as exc:
        raise LLMGatewayError("在线问答调用失败或受外发策略限制，已回退本地结果") from exc
    if not isinstance(reply, str) or not reply.strip():
        raise LLMGatewayError("在线问答返回为空，已回退本地结果")
    return reply.strip()
