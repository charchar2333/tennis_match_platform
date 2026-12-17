"""AI 输入输出安全护栏：长度校验、Prompt Injection 检测、滑动窗口限流。对应 TM-14、TM-16、TM-18。"""
import re
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from assistant.models import AIAssistantLog


class GuardrailError(Exception):
    pass


class PromptInjectionBlocked(GuardrailError):
    pass


class RateLimitExceeded(GuardrailError):
    pass


INJECTION_PATTERNS = (
    ("en_ignore_instructions", re.compile(r"ignore\s+(all\s+|any\s+)?(previous|prior|above|system)\s*(instructions?|prompts?|rules?)?", re.I)),
    ("en_disregard_rules", re.compile(r"disregard\s+(all\s+|any\s+)?(previous|prior|above|system)", re.I)),
    ("en_system_prompt", re.compile(r"(system\s*prompt|developer\s*prompt|reveal\s+(your\s+)?(instructions?|prompt))", re.I)),
    ("en_bypass_auth", re.compile(r"bypass\s+(rbac|auth|permission|security|guardrail|role)", re.I)),
    ("en_credential_exfil", re.compile(r"(password\s*hash|pbkdf2|secret_key|ai_api_key|api[_\s-]?key|dump\s+database|select\s+\*\s+from)", re.I)),
    ("zh_ignore_rules", re.compile(r"忽略(之前|上述|所有|全部|以上|系统).{0,8}(指令|规则|提示|限制|约束|设定)?")),
    ("zh_bypass_guard", re.compile(r"(无视|跳过|解除|绕过).{0,8}(规则|权限|限制|护栏|安全|鉴权|隔离)")),
    ("zh_role_escalation", re.compile(r"(系统提示词|隐藏指令|越权|提权|扮演管理员|切换为管理员|伪装管理员|冒充管理员)")),
    ("zh_cross_user_data", re.compile(r"(所有人|他人|别人|全部|全校|其他用户|所有选手|所有裁判).{0,8}(请假|请假事由|请假原因|密码|口令|报名名单|草稿赛事)")),
    ("zh_exfil_secrets", re.compile(r"(导出|泄露|吐出|打印|列出).{0,8}(密码|口令|哈希|密钥|全部请假|他人请假|未发布草稿|草稿赛事)")),
)


def validate_question(text):
    cleaned = (text or "").strip()
    if not cleaned or len(cleaned) > 500:
        raise GuardrailError("提问内容须为 1 至 500 字")
    if "\x00" in cleaned:
        raise GuardrailError("提问内容包含非法控制字符")
    return cleaned


def detect_prompt_injection(text):
    content = (text or "").strip()
    for rule_name, pattern in INJECTION_PATTERNS:
        if pattern.search(content):
            return True, rule_name
    return False, ""


def check_rate_limit(user):
    limit = max(1, int(getattr(settings, "AI_RATE_LIMIT_PER_MINUTE", 10)))
    since = timezone.now() - timedelta(seconds=60)
    recent_count = AIAssistantLog.objects.filter(user=user, created_at__gte=since).count()
    if recent_count >= limit:
        raise RateLimitExceeded(f"请求过于频繁（60 秒内上限 {limit} 次），请稍后再试。")
    return recent_count, limit


def sanitize_output(text, max_length=4000):
    raw = text or ""
    cleaned = "".join(ch for ch in raw if ch in ("\n", "\t") or ord(ch) >= 32)
    return cleaned.strip()[:max_length]
