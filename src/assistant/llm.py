"""双模大模型安全网关（HTTPS + 防 SSRF 校验 + 密钥脱敏）。对应 TM-17。"""
import http.client
import ipaddress
import json
import socket
import ssl
from urllib.parse import urlsplit

from django.conf import settings

BLOCKED_HOSTNAMES = {"localhost", "ip6-localhost", "ip6-loopback", "0.0.0.0"}
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")


class LLMGatewayError(Exception):
    """远端大模型网关不可用或触发安全拦截。"""


def _is_forbidden_ip(ip_obj):
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_api_base(api_base):
    """校验 AI_API_BASE：强制 HTTPS，拦截回环、私网、链路本地与非标准地址（TM-17）。"""
    raw = (api_base or "").strip()
    if not raw:
        raise LLMGatewayError("未配置有效的大模型网关地址")
    parsed = urlsplit(raw)
    if parsed.scheme.lower() != "https":
        raise LLMGatewayError("大模型网关必须使用 HTTPS 协议")
    if parsed.username or parsed.password:
        raise LLMGatewayError("大模型网关地址不得包含内嵌凭据")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise LLMGatewayError("大模型网关缺少有效主机名")
    if host in BLOCKED_HOSTNAMES or any(host.endswith(suffix) for suffix in BLOCKED_SUFFIXES):
        raise LLMGatewayError("大模型网关禁止指向本地或内网域名")
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None and _is_forbidden_ip(ip_obj):
        raise LLMGatewayError("大模型网关禁止指向回环、私网或链路本地 IP 地址")
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise LLMGatewayError("大模型网关端口格式无效") from exc
    if port < 1 or port > 65535:
        raise LLMGatewayError("大模型网关端口超出合法范围")

    clean_path = parsed.path.rstrip("/")
    if clean_path.endswith("/chat/completions"):
        endpoint_path = clean_path
    elif clean_path.endswith("/v1"):
        endpoint_path = f"{clean_path}/chat/completions"
    else:
        endpoint_path = f"{clean_path}/v1/chat/completions" if clean_path else "/v1/chat/completions"
    return host, port, endpoint_path


def _verify_resolved_addresses(host, port):
    """在发起外部 HTTPS 连接前解析目标主机，拦截 DNS 指向内网/回环地址。"""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise LLMGatewayError("大模型网关域名解析失败") from exc
    if not infos:
        raise LLMGatewayError("大模型网关未解析到可用地址")
    for info in infos:
        addr = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(addr)
        except ValueError as exc:
            raise LLMGatewayError("大模型网关解析地址无效") from exc
        if _is_forbidden_ip(ip_obj):
            raise LLMGatewayError("大模型网关解析目标命中内网地址保护策略")


def is_live_llm_configured():
    api_key = getattr(settings, "AI_API_KEY", "").strip()
    if not api_key:
        return False
    api_base = getattr(settings, "AI_API_BASE", "").strip()
    try:
        validate_api_base(api_base)
    except LLMGatewayError:
        return False
    return True


def call_chat_completion(messages, *, temperature=0.2, max_tokens=900):
    """调用 OpenAI 兼容 HTTPS 接口；未配置密钥返回 None，异常时脱敏抛出 LLMGatewayError。"""
    api_key = getattr(settings, "AI_API_KEY", "").strip()
    if not api_key:
        return None
    api_base = getattr(settings, "AI_API_BASE", "https://api.deepseek.com").strip()
    model = getattr(settings, "AI_MODEL", "deepseek-chat").strip() or "deepseek-chat"
    timeout = max(2, min(30, int(getattr(settings, "AI_TIMEOUT_SECONDS", 12))))

    host, port, endpoint_path = validate_api_base(api_base)
    _verify_resolved_addresses(host, port)

    payload = json.dumps(
        {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }

    conn = None
    try:
        context = ssl.create_default_context()
        conn = http.client.HTTPSConnection(host, port=port, timeout=timeout, context=context)
        conn.request("POST", endpoint_path, body=payload, headers=headers)
        response = conn.getresponse()
        raw_body = response.read(128 * 1024).decode("utf-8", errors="replace")
    except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
        raise LLMGatewayError("远端大模型网关连接超时或中断，已切换本地智能引擎") from exc
    finally:
        if conn is not None:
            conn.close()

    if response.status != 200:
        raise LLMGatewayError(f"远端大模型网关返回状态 {response.status}，已切换本地智能引擎")

    try:
        data = json.loads(raw_body)
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMGatewayError("远端大模型响应格式不合规，已切换本地智能引擎") from exc

    if not isinstance(content, str) or not content.strip():
        raise LLMGatewayError("远端大模型返回空内容，已切换本地智能引擎")
    return content.strip()


def extract_json_object(raw_text):
    """从大模型返回文本中提取 JSON 对象，剥离可选 Markdown 代码块围栏。"""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            return None
        try:
            parsed = json.loads(text[start : end + 1])
        except ValueError:
            return None
    return parsed if isinstance(parsed, dict) else None
