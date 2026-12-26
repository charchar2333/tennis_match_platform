"""在线问答开关与外部服务预留扩展接口。

职责边界说明（对应《网球社版本交接清单》第 2 节）：
- 赛事助手默认运行在本地只读查询模式，离线状态下即可完成全部办赛与问答（周启泰负责）。
- 在线助手开关（AI_ONLINE_ENABLED）与外发限制策略由配置负责人（荣欣欣）在部署配置中统一注入与管控；
  当未注入外部处理器或开关关闭时，本接口始终返回离线状态并在异常时抛出 LLMGatewayError 触发本地回退。
"""
from http import client as http_client
import json
import os
import ssl
from urllib.parse import urlparse

from django.conf import settings

ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_TIMEOUT_SECONDS = 25
MIN_ANTHROPIC_MAX_TOKENS = 2048


class LLMGatewayError(Exception):
    pass


def _anthropic_config():
    base_url = (os.environ.get("ANTHROPIC_BASE_URL") or "").strip()
    auth_token = (os.environ.get("ANTHROPIC_AUTH_TOKEN") or "").strip()
    model = (os.environ.get("ANTHROPIC_MODEL") or "").strip()
    return base_url, auth_token, model


def is_anthropic_env_configured():
    base_url, auth_token, model = _anthropic_config()
    return bool(base_url and auth_token and model)


def anthropic_public_qa_handler(messages, *, temperature=0.2, max_tokens=500, timeout=DEFAULT_TIMEOUT_SECONDS):
    """使用标准库通过 HTTPS 调用 Anthropic Messages API，仅用于经护栏筛选后的公开网球问答。"""
    base_url, auth_token, model = _anthropic_config()
    if not (base_url and auth_token and model):
        raise LLMGatewayError("未完整配置在线问答环境变量，已回退本地结果")

    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise LLMGatewayError("在线问答接口地址仅允许 HTTPS 协议")

    system_parts = []
    chat_messages = []
    for item in messages or []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role", "")).strip()
        content = str(item.get("content", "")).strip()
        if not content:
            continue
        if role == "system":
            system_parts.append(content)
        elif role in {"user", "assistant"}:
            chat_messages.append({"role": role, "content": content})

    if not chat_messages:
        raise LLMGatewayError("在线问答请求缺少有效消息内容")

    request_path = f"{parsed.path.rstrip('/')}/v1/messages"
    effective_max_tokens = max(int(max_tokens or 500), MIN_ANTHROPIC_MAX_TOKENS)
    payload = {
        "model": model,
        "max_tokens": effective_max_tokens,
        "temperature": float(temperature),
        "messages": chat_messages,
    }
    if system_parts:
        payload["system"] = "\n\n".join(system_parts)

    headers = {
        "Content-Type": "application/json",
        "anthropic-version": ANTHROPIC_VERSION,
        "x-api-key": auth_token,
        "Authorization": f"Bearer {auth_token}",
    }
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    conn = None
    try:
        conn = http_client.HTTPSConnection(
            parsed.hostname,
            port=parsed.port or 443,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
        conn.request("POST", request_path, body=body_bytes, headers=headers)
        resp = conn.getresponse()
        status_code = resp.status
        raw_body = resp.read().decode("utf-8", errors="replace")
    except (http_client.HTTPException, TimeoutError, OSError, ssl.SSLError) as exc:
        raise LLMGatewayError("在线问答接口请求失败或超时，已回退本地结果") from exc
    finally:
        if conn is not None:
            conn.close()

    if status_code >= 400:
        raise LLMGatewayError(f"在线问答接口返回异常状态 {status_code}")

    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        raise LLMGatewayError("在线问答接口返回非有效 JSON") from exc

    blocks = data.get("content") if isinstance(data, dict) else None
    if not isinstance(blocks, list):
        raise LLMGatewayError("在线问答接口返回结构缺少 content")

    texts = [
        str(block.get("text", "")).strip()
        for block in blocks
        if isinstance(block, dict) and block.get("type") == "text" and str(block.get("text", "")).strip()
    ]
    if not texts:
        raise LLMGatewayError("在线问答接口未返回文本内容")
    return "\n".join(texts)


def is_online_switch_disabled():
    flag = getattr(settings, "AI_ONLINE_ENABLED", None)
    if flag is None:
        flag = os.environ.get("AI_ONLINE_ENABLED", "false")
    if isinstance(flag, bool):
        return not flag
    return str(flag).strip().lower() in {"", "0", "false", "no", "off", "disabled"}


def _resolve_handler():
    handler = getattr(settings, "AI_PUBLIC_QA_HANDLER", None)
    if callable(handler):
        return handler
    if is_anthropic_env_configured():
        return anthropic_public_qa_handler
    return None


def is_live_llm_configured():
    if is_online_switch_disabled():
        return False
    return callable(_resolve_handler())


def call_chat_completion(messages, *, temperature=0.2, max_tokens=500):
    if not is_live_llm_configured():
        raise LLMGatewayError("在线问答未启用，使用本地查询结果")
    handler = _resolve_handler()
    try:
        reply = handler(messages, temperature=temperature, max_tokens=max_tokens)
    except LLMGatewayError:
        raise
    except Exception as exc:
        raise LLMGatewayError("在线问答调用失败或受外发策略限制，已回退本地结果") from exc
    if not isinstance(reply, str) or not reply.strip():
        raise LLMGatewayError("在线问答返回为空，已回退本地结果")
    return reply.strip()
