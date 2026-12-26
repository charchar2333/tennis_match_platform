"""与 leave 模块（主责：卢杨鹏）的只读缺席查询接口适配层。主责：周启泰。

协作约定（对应《网球社版本交接清单》第 2 节）：
- 请假原时段（original_start）与场上身份的持久化由 leave 模块负责；本模块不建表、不挂信号、不存储请假副本。
- 若 leave 模块已合入 active_leave_query() 或 LeaveRequest.original_start 字段，本适配层自动按原时段精确比对；
  在 leave 模块尚未合入 original_start 前，降级使用关联场次时间（调赛编辑时传入原开赛时刻 pre_edit_start 比对）。
- 全程绝不读取 LeaveRequest.reason 私人事由。
"""
from datetime import timedelta
from hashlib import sha256

from django.db.models import Exists, F, OuterRef, Q

from leave import models as leave_models
from leave.models import LeaveRequest, LeaveStatus
from matches.models import Fixture, claimable_fixture_q


def has_native_original_start():
    return any(f.name == "original_start" for f in LeaveRequest._meta.concrete_fields)


def effective_start_expr():
    if has_native_original_start():
        return F("original_start")
    return F("fixture__scheduled_at")


def active_leave_subquery():
    """优先调用 leave 模块原生提供的 active_leave_query()；否则按约定字段只读查询仍待处理的获批缺席。"""
    native_fn = getattr(leave_models, "active_leave_query", None)
    if callable(native_fn):
        return native_fn()
    qs = LeaveRequest.objects.filter(
        Q(applicant_id=OuterRef("player_a_id"))
        | Q(applicant_id=OuterRef("player_b_id"))
        | Q(applicant_id=OuterRef("referee_id")),
        fixture_id=OuterRef("pk"),
        status=LeaveStatus.APPROVED,
    )
    if has_native_original_start():
        qs = qs.filter(original_start=OuterRef("scheduled_at"))
    return qs


def claimable_fixtures(now=None):
    """统一的可认领主裁场次查询集（UC-12、UC-18）：
    满足基础可认领条件，且不存在尚未调赛处理的获批请假缺席。
    """
    return (
        Fixture.objects.filter(claimable_fixture_q(now))
        .annotate(_has_active_leave=Exists(active_leave_subquery()))
        .filter(_has_active_leave=False)
    )


def active_absent_user_ids(fixture):
    """返回该场次当前仍待处理的获批缺席人员 ID 集合（不含私人事由）。"""
    if fixture.scheduled_at is None or fixture.result_published:
        return set()
    participant_ids = [
        uid for uid in (fixture.player_a_id, fixture.player_b_id, fixture.referee_id) if uid
    ]
    if not participant_ids:
        return set()
    qs = LeaveRequest.objects.filter(
        fixture_id=fixture.pk,
        status=LeaveStatus.APPROVED,
        applicant_id__in=participant_ids,
    )
    if has_native_original_start():
        qs = qs.filter(original_start=fixture.scheduled_at)
    return set(qs.values_list("applicant_id", flat=True))


def has_approved_leave_conflict(
    user_ids, when, spacing_minutes=0, *, editing_fixture_id=None, pre_edit_start=None
):
    """检查候选人员在目标时刻 when 是否存在获批缺席冲突。

    当 leave.LeaveRequest 尚未合入 original_start 时，对正在编辑的场次使用编辑前的 pre_edit_start 作为该场请假的原时段，
    既能拦截未改期的半套换人（R02），又允许完整改期至新时段。
    """
    clean_ids = [uid for uid in user_ids if uid]
    if not clean_ids or when is None:
        return False
    delta = timedelta(minutes=max(int(spacing_minutes or 0), 0)) or timedelta(microseconds=1)

    if has_native_original_start():
        return LeaveRequest.objects.filter(
            status=LeaveStatus.APPROVED,
            applicant_id__in=clean_ids,
            original_start__isnull=False,
            original_start__gt=when - delta,
            original_start__lt=when + delta,
        ).exists()

    other_qs = LeaveRequest.objects.filter(
        status=LeaveStatus.APPROVED,
        applicant_id__in=clean_ids,
        fixture__scheduled_at__isnull=False,
        fixture__scheduled_at__gt=when - delta,
        fixture__scheduled_at__lt=when + delta,
    )
    if editing_fixture_id is not None:
        other_qs = other_qs.exclude(fixture_id=editing_fixture_id)
    if other_qs.exists():
        return True

    if editing_fixture_id is not None and pre_edit_start is not None:
        if abs(when - pre_edit_start) < delta:
            return LeaveRequest.objects.filter(
                fixture_id=editing_fixture_id,
                status=LeaveStatus.APPROVED,
                applicant_id__in=clean_ids,
            ).exists()
    return False


def approved_leave_busy_slots(exclude_fixture_id=None, pre_edit_start=None):
    """收集所有已获批缺席的 (applicant_id, start_time) 对（绝不读取 reason）。"""
    if has_native_original_start():
        return list(
            LeaveRequest.objects.filter(status=LeaveStatus.APPROVED, original_start__isnull=False)
            .values_list("applicant_id", "original_start")
        )
    qs = LeaveRequest.objects.filter(
        status=LeaveStatus.APPROVED, fixture__scheduled_at__isnull=False
    )
    slots = []
    for fid, uid, f_start in qs.values_list("fixture_id", "applicant_id", "fixture__scheduled_at"):
        slot = pre_edit_start if (exclude_fixture_id is not None and fid == exclude_fixture_id and pre_edit_start) else f_start
        if slot is not None:
            slots.append((uid, slot))
    return slots


def leave_state_signature():
    """用于检测获批请假集合是否发生变更的版本摘要（SEC-REQ-13 / R01）。"""
    rows = list(
        LeaveRequest.objects.annotate(_orig_start=effective_start_expr())
        .filter(status=LeaveStatus.APPROVED)
        .order_by("pk")
        .values_list("pk", "fixture_id", "applicant_id", "_orig_start")
    )
    normalized = [
        (pk, fid, uid, dt.timestamp() if dt else None)
        for pk, fid, uid, dt in rows
    ]
    return sha256(repr(normalized).encode()).hexdigest()
