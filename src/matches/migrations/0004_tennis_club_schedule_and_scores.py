# Generated for tennis club singles requirements (UC-08, UC-11, UC-13)

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("matches", "0003_tournament_event_type_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="tournament",
            name="event_type",
            field=models.CharField(
                choices=[("singles", "网球单打")],
                default="singles",
                max_length=12,
            ),
        ),
        migrations.AddField(
            model_name="tournament",
            name="format_note",
            field=models.CharField(
                blank=True, default="", max_length=80, verbose_name="赛制说明"
            ),
        ),
        migrations.AddField(
            model_name="fixture",
            name="interval_minutes",
            field=models.PositiveSmallIntegerField(
                default=0, verbose_name="场次间隔（分钟）"
            ),
        ),
        migrations.AddField(
            model_name="fixture",
            name="score_summary",
            field=models.CharField(
                blank=True, default="", max_length=60, verbose_name="比分"
            ),
        ),
    ]
