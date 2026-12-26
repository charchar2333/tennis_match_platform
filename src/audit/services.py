"""审计写入与来源 IP。主责：荣欣欣。对应 SEC-REQ-07。"""
def client_ip(request):
    if request is None:
        return None
    return request.META.get("REMOTE_ADDR")


def record(*, actor=None, action, ip=None, before="", after="", target=None):
    from audit.models import AuditLog

    return AuditLog.objects.create(
        actor_id=getattr(actor, "pk", None),
        action=action,
        target=target,
        ip=ip or None,
        before_state=before or "",
        after_state=after or "",
    )
