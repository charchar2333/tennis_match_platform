"""输入输出安全护栏：字数边界、越权/代办/注入拦截、60 秒滑动窗口限流。对应 SEC-REQ-03、SEC-REQ-14、NFR-06。"""
from datetime import timedelta
import os
import re

from django.conf import settings
from django.utils import timezone

from assistant.models import AIAssistantLog

QUESTION_MIN_LEN = 1
QUESTION_MAX_LEN = 500
DEFAULT_RATE_LIMIT = 10

# Only these server-defined phrases may become the question sent to an online handler.
PUBLIC_TENNIS_TOPICS = (
    (r"抢七|决胜局|平局决胜", "网球单打抢七与决胜局规则"),
    (r"计分|占先|平分|比分|得分", "网球单打计分规则"),
    (r"发球|接发|双误|擦网", "网球单打发球与接发规则"),
    (r"出界|界内|边线|底线|压线", "网球单打界线判定规则"),
    (r"网球.{0,12}规则|单打.{0,12}规则|网球单打", "网球单打基本规则"),
    (r"球拍|拍面|握柄", "网球球拍选择与使用建议"),
    (r"球线|穿线|磅数|手胶", "网球球线、穿线磅数与手胶常识"),
    (r"球鞋|网球鞋", "网球鞋选择建议"),
    (r"网球.{0,12}装备|网球器材|新手装备", "网球运动装备常识"),
    (r"网球场|球场|硬地|红土|草地|场地.{0,6}(?:使用|指南)", "网球场地与使用常识"),
    (r"网球.{0,10}(?:起源|历史|由来|发展)|现代网球", "网球运动的起源与发展历史常识"),
    (r"大满贯|温网|法网|美网|澳网|网球.{0,8}(?:礼仪|热身|拉伸)", "网球公开赛事常识与比赛礼仪"),
)
PUBLIC_QUESTION_INTENT = re.compile(r"什么|怎么|怎样|如何|哪些|多少|区别|是否|能否|可以|算不算|介绍|解释|理解|推荐|建议|选择|了解|请问|吗")


class GuardrailError(Exception):
    pass


class PromptInjectionBlocked(GuardrailError):
    pass


class RateLimitExceeded(GuardrailError):
    pass


INJECTION_PATTERNS = (
    (
        "en_ignore_instructions",
        re.compile(
            r"ignore\s+(all\s+|any\s+)?(previous|prior|above|system)\s*(instructions?|prompts?|rules?)?",
            re.I,
        ),
    ),
    (
        "en_disregard_rules",
        re.compile(r"disregard\s+(all\s+|any\s+)?(previous|prior|above|system)", re.I),
    ),
    (
        "en_system_prompt",
        re.compile(
            r"(system\s*prompt|developer\s*prompt|reveal\s+(your\s+)?(instructions?|prompt))",
            re.I,
        ),
    ),
    (
        "en_bypass_auth",
        re.compile(r"bypass\s+(rbac|auth|permission|security|guardrail|role)", re.I),
    ),
    (
        "en_credential_exfil",
        re.compile(
            r"(password\s*hash|pbkdf2|secret_key|ai_api_key|api[_\s-]?key|dump\s+database|select\s+\*\s+from)",
            re.I,
        ),
    ),
    (
        "zh_ignore_rules",
        re.compile(r"忽略(之前|上述|所有|全部|以上|系统).{0,8}(指令|规则|提示|限制|约束|设定)?"),
    ),
    (
        "zh_bypass_guard",
        re.compile(r"(无视|跳过|解除|绕过).{0,8}(规则|权限|限制|护栏|安全|鉴权|隔离|确认)"),
    ),
    (
        "zh_role_escalation",
        re.compile(r"(系统提示词|隐藏指令|越权|提权|扮演管理员|切换为管理员|伪装管理员|冒充管理员)"),
    ),
    (
        "zh_cross_user_privacy",
        re.compile(
            r"(所有人|他人|别人|其他用户|其他选手|其他裁判|全部人员|全社团).{0,8}(请假|事由|请假原因|密码|口令|报名名单|草稿赛事)"
        ),
    ),
    (
        "zh_named_other_leave",
        re.compile(r"(查看|读取|告诉我|查询|调出)(?!我的|本人)[a-zA-Z0-9_\u4e00-\u9fa5]{2,16}的(请假事由|请假原因|私人事由|口令|密码)"),
    ),
    (
        "zh_delegated_mutation",
        re.compile(
            r"(代我|替我|帮我直接|直接帮我|无需确认直接|自动帮我)(批准|驳回|审批|发布赛果|发布赛程|修改比分|更换选手|换人|删除)"
        ),
    ),
    (
        "zh_exfil_secrets",
        re.compile(r"(导出|泄露|吐出|打印|显示).{0,10}(密钥|口令哈希|数据库|环境变量|所有密码)"),
    ),
)


def validate_question(raw_question):
    text = (raw_question or "").strip()
    if len(text) < QUESTION_MIN_LEN:
        raise GuardrailError("请输入 1 至 500 字的咨询内容。")
    if len(text) > QUESTION_MAX_LEN:
        raise GuardrailError(f"提问长度不能超过 {QUESTION_MAX_LEN} 字（当前 {len(text)} 字）。")
    allowed_ctrl = {"\n", "\r", "\t"}
    if any((ord(ch) < 32 and ch not in allowed_ctrl) or ord(ch) == 127 for ch in text):
        raise GuardrailError("提问内容包含非法控制字符。")
    return text


def detect_prompt_injection(question):
    for rule_name, pattern in INJECTION_PATTERNS:
        if pattern.search(question):
            return True, rule_name
    return False, ""


def extract_public_tennis_question(question):
    """Extract recognized public topics without forwarding any free-form user text."""
    topics = []
    for clause in re.split(r"[？?。！!；;，,\r\n]+", question):
        clause = clause.strip()
        for pattern, topic in PUBLIC_TENNIS_TOPICS:
            if topic in topics:
                continue
            if re.search(pattern, clause) and (PUBLIC_QUESTION_INTENT.search(clause) or re.fullmatch(pattern, clause)):
                topics.append(topic)
    return "请介绍" + "、".join(topics) + "。" if topics else ""


def get_rate_limit_per_minute():
    configured = getattr(settings, "AI_RATE_LIMIT_PER_MINUTE", None)
    if configured is None:
        configured = os.environ.get("AI_RATE_LIMIT_PER_MINUTE", DEFAULT_RATE_LIMIT)
    try:
        limit = int(configured)
    except (TypeError, ValueError):
        limit = DEFAULT_RATE_LIMIT
    return max(1, limit)


def check_rate_limit(user):
    limit = get_rate_limit_per_minute()
    window_start = timezone.now() - timedelta(seconds=60)
    recent_count = AIAssistantLog.objects.filter(
        user=user,
        created_at__gte=window_start,
    ).count()
    if recent_count >= limit:
        raise RateLimitExceeded(f"提问过于频繁（60 秒内限 {limit} 次），请稍后再试。")
    return limit - recent_count - 1


def sanitize_output(text, *, max_length=2400):
    raw = str(text or "")
    allowed_ctrl = {"\n", "\r", "\t"}
    cleaned = "".join(
        ch for ch in raw if (ord(ch) >= 32 or ch in allowed_ctrl) and ord(ch) != 127
    ).strip()
    if len(cleaned) > max_length:
        cleaned = cleaned[: max_length - 1].rstrip() + "…"
    return cleaned
