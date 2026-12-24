from django.db import migrations, models


def backfill_snapshots(apps, schema_editor):
    LeaveRequest = apps.get_model("leave", "LeaveRequest")
    db = schema_editor.connection.alias
    rows = LeaveRequest.objects.using(db).values_list(
        "pk", "applicant_id", "fixture__scheduled_at", "fixture__player_a_id",
        "fixture__player_b_id", "fixture__referee_id",
    )
    batch = []
    # 旧单无法证明原时段和原身份，按迁移时关联场次推断并标记待核实。
    for pk, applicant, start, a, b, referee in rows.iterator(chunk_size=500):
        role = "player" if applicant in (a, b) else "referee" if applicant == referee else ""
        batch.append(LeaveRequest(pk=pk, original_start=start, original_role=role, snapshot_inferred=True))
        if len(batch) == 500:
            LeaveRequest.objects.using(db).bulk_update(batch, ["original_start", "original_role", "snapshot_inferred"])
            batch.clear()
    if batch:
        LeaveRequest.objects.using(db).bulk_update(batch, ["original_start", "original_role", "snapshot_inferred"])


class Migration(migrations.Migration):
    dependencies = [("leave", "0003_leave_notification")]
    operations = [
        migrations.AddField(
            model_name="leaverequest", name="original_start",
            field=models.DateTimeField("请假原时段", null=True, editable=False),
        ),
        migrations.AddField(
            model_name="leaverequest", name="original_role",
            field=models.CharField(
                "请假时场上身份", max_length=16,
                choices=[("", "待核实"), ("player", "选手"), ("referee", "主裁")],
                blank=True, default="", editable=False,
            ),
        ),
        migrations.AddField(
            model_name="leaverequest", name="snapshot_inferred",
            field=models.BooleanField("历史信息待核实", default=False, editable=False),
        ),
        migrations.RunPython(backfill_snapshots, migrations.RunPython.noop),
    ]
